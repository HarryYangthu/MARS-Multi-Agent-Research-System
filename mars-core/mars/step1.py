"""Step 1 — proposal generation: analysis → literature research → independent proposals → debate → judging → handoff.

Each stage writes its artifact under step1/r{round}/ and is skipped when the artifact exists (resumable).
"""

from __future__ import annotations

import json
import logging
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from itertools import islice
from pathlib import Path
from typing import Any

from mars.context import Entry, structured
from mars_memory.workflow import (
    transfer,
    options as memory_options,
    normalize_topics,
    register_proposal,
    proposal_check,
    ComponentValidationError,
)
from mars.knowledge import KnowledgeBase, tokenize
from mars.research import quote_found
from mars.run import Run, render
from mars.schemas import (
    Critique,
    EvidenceCard,
    Judgement,
    ProblemAnalysis,
    LocalProblemAnalysis,
    Proposal,
    Revision,
    Screening,
    ResearchQuestion,
)
from mars.project import research_settings
from mars.materials import declaration
from mars.control import StageBudgetExhausted
from mars.llm import ModelStopped, ModelUnavailable, StructuredOutputError
from mars.recovery import attempt, degraded, optional, transient
from mars.proposal_audit import tracking, record as audit_proposal
from mars.strategy import policy
from mars.gates import automatic

CRITERIA = ("innovation", "evidence", "constraints_feasible", "mechanism_clarity", "history_distinct")


def _dir(round_: int) -> str:
    return f"step1/r{round_}"


def _cached(run, path, call):
    if not run.has(path):
        run.save(path, call())
    return run.load(path)


def evidence_table(run, round_, proposal, *, quota=1500, required=False):
    from mars.strategy import policy
    from mars_memory.evidence import table, entry

    if not policy(run)['evidence_tables']:
        return []
    cards_path = f'{_dir(round_)}/cards.json'
    cards = run.load(cards_path) if run.has(cards_path) else []
    cited = {item['id'] for item in proposal.get('evidence', [])}
    material = {
        **proposal,
        'evidence': [
            *proposal.get('evidence', []),
            *(
                {'id': card['literature_ref']}
                for card in cards
                if card.get('id') in cited and card.get('literature_ref')
            ),
        ],
    }
    value = table(run.kernel.scope.root, material, quota=quota)
    run.save(f'{_dir(round_)}/evidence/{proposal["id"]}.json', value)
    return [entry(value, 'evidence:' + proposal['id'], required=required)] if value['text'] else []


def baseline_facts(run: Run) -> dict[str, Any]:
    """Measured facts about the bound baseline: the project's measure-time checks and cached baseline evaluations."""
    facts: dict[str, Any] = {"checks": run.kernel.baseline_facts()}
    local = {}
    for result in run.kernel.evals.glob("baseline-*/d*/mars_result.json"):
        item = json.loads(result.read_text(encoding="utf-8"))
        if item.get("ok") and item.get("binding_id") == run.kernel.context.binding["id"]:
            local[f"{item['dataset']} steps={item['steps'] or 'full'} seed={item['seed']}"] = item["metrics"]
    if local:
        facts["baseline_evaluations"] = local
    return facts


def _kb_excerpts(run: Run, queries: list[str], limit: int = 14) -> list[dict[str, str]]:
    return [
        {"id": c["id"], "source": Path(c["source"]).name, "kind": c["kind"], "title": c["title"]}
        for c in run.kb.search_many(queries, k=4, limit=limit)
    ]


def _common_context(run: Run) -> dict[str, Any]:
    from mars.readings import baseline_facts as baseline_readings

    run.check_integrity('stage:step1.context')
    cfg = run.kernel.cfg
    from mars.behavior import catalog
    from mars.blocks import save as save_blocks

    block_rows = save_blocks(run)
    behavior = catalog((cfg.get('evaluate', {}).get('training_loop') or {}).get('direct_patch'))
    return {
        "contract": "见上下文条目 contract。",
        "baseline_code": "见上下文中的项目关键文件条目。",
        "domain": cfg["prompts"].get("domain") or "（项目未提供领域说明，请依据基线代码、背景资料与研究约定理解问题）",
        "metrics": run.kernel.metrics,
        "lessons": json.dumps({'block_ledger': block_rows}, ensure_ascii=False) if block_rows else '见上下文记忆条目。',
        "baseline_facts": baseline_readings(run, baseline_facts(run)),
        "goal": goal(run),
        "config_scope": {
            **{key: cfg.get(key, {}) for key in ('editable_files', 'editable_config_keys', 'editable_configs')},
            **({'behavior': behavior} if behavior else {}),
        },
    }


def goal(run: Run) -> str:
    """The research goal in words, from the objective and the contract gates."""
    from mars.objectives import gates

    targets, fields = run.contract.get("targets") or {}, run.kernel.metrics["fields"]
    parts = [run.contract.get("objective") or run.kernel.cfg["objective"] or "（未写目标）"]
    for gate in gates(targets, run.kernel.metrics["primary"]):
        name = (
            f"{gate['check']}.{gate['field']}"
            if "check" in gate
            else fields[gate["metric"]].get("label", gate["metric"])
        )
        bounds = {k: gate[k] for k in ("min", "max", "max_worse", "acceptable") if k in gate}
        parts.append(
            f"{name} {json.dumps(bounds, ensure_ascii=False)}" + ("（不满足则不训练）" if gate.get("stop") else "")
        )
    return "；".join(parts)


def analyze(run: Run, round_: int, feedback: str = "") -> ProblemAnalysis:
    run.check_integrity('stage:step1.analyze')
    target = f"{_dir(round_)}/analysis.json"
    external = research_settings(run.contract, declaration(run.kernel.scope.root))['external_research']
    if run.has(target):
        return ProblemAnalysis.model_validate({**run.load(target), **({} if external else {'research_questions': []})})
    contract = run.contract
    queries = [
        contract.get("objective", ""),
        *contract.get("constraints", []),
        "实验 结论 失败 原因 归因",
        "结果 对比 基线",
    ]
    excerpts = _kb_excerpts(run, queries, limit=18)
    run.save(f"{_dir(round_)}/analysis_kb_context.json", excerpts)
    prompt = render("analyze", **_common_context(run), kb_excerpts=excerpts, feedback=feedback or "（第一轮，无）")
    if not external:
        prompt += '\n外部调研已关闭，仅使用项目资料、本地知识库与历史洞察。不得生成外部检索查询。'
    analysis = optional(
        run,
        'step1.analyze',
        lambda: structured(
            run,
            "strong",
            [{"role": "user", "content": prompt}],
            ProblemAnalysis if external else LocalProblemAnalysis,
            tag="step1.analyze",
            round_=round_,
            query=goal(run),
            project_material_ids={entry["id"] for entry in excerpts},
        ),
        lambda: ProblemAnalysis.model_validate(
            {
                'bottlenecks': [],
                'knowledge_gaps': [],
                'directions': [
                    {
                        'id': 'D0',
                        'name': goal(run),
                        'hypothesis_seed': '依据项目代码与已有资料提出满足研究约定的一项最小改动',
                    }
                ],
            }
        ),
        '问题分析未完成，依据研究约定和项目资料继续',
    )
    analysis = ProblemAnalysis.model_validate(
        {**analysis.model_dump(), **({} if external else {'research_questions': []})}
    )
    valid = {c["id"] for c in excerpts}
    for lesson in analysis.history_lessons:
        lesson.kb_ids = [i for i in lesson.kb_ids if i in valid]
    run.save(target, analysis)
    automatic(run, 'analysis', 'program', 'pass', '问题分析格式校验通过', artifacts=[target], tags=('step1.analyze',))
    run.event(
        "step1", f"问题分析完成：{len(analysis.directions)} 个方向、{len(analysis.research_questions)} 个调研问题"
    )
    return analysis


def pick_sources(selected: list[Any], valid_ids: set[str], limit: int) -> list[Any]:
    """Keep the budget without starving a research question: first pick per question, then the rest in model order."""
    unique = {}
    for sel in selected:
        if sel.source_id in valid_ids:
            unique.setdefault(sel.source_id, sel)
    first_per_question = {}
    for sel in unique.values():
        first_per_question.setdefault(sel.question_id, sel.source_id)
    kept = list(first_per_question.values())[:limit]
    remaining = [source_id for source_id in unique if source_id not in kept]
    kept.extend(remaining[: max(0, limit - len(kept))])
    return [sel for source_id, sel in unique.items() if source_id in kept]


def research(run: Run, round_: int, analysis: ProblemAnalysis, *, supplement: bool = False) -> list[dict[str, Any]]:
    run.check_integrity('stage:step1.research')
    target = f"{_dir(round_)}/cards.json"
    from mars_memory import library

    requested = run.contract.get('external_papers') if round_ == 0 else None
    if not research_settings(run.contract, declaration(run.kernel.scope.root))['external_research']:
        status = f'{_dir(round_)}/research_status.json'
        message = '外部调研已关闭，仅使用项目资料'
        if not run.has(status) or run.load(status).get('external_research') is not False:
            from mars.activity import Action

            Action(
                run.run_dir,
                {'zh': message, 'en': 'External research disabled, using project materials only'},
                tag='step1.research.local',
                round=f'r{round_}',
            ).finish({'external_research': False})
            run.save(status, {'external_research': False, 'local_only': True, 'reason': message})
        cards = []
        if run.contract.get('external_papers') == 0 and policy(run)['literature_memory']:
            for i, hit in enumerate(library.lookup(run.kernel.scope.root, run.contract['objective'])):
                cards.append(
                    {
                        **hit['card'],
                        'id': f'E{i:02d}',
                        'url': hit['url'],
                        'literature_ref': hit['object_id'],
                        'reused': True,
                    }
                )
        run.save(target, cards)
        run.save(f'{_dir(round_)}/research_log.json', [{'reused': len(cards), 'external_queries': 0}])
        return cards
    if run.has(target):
        saved = run.load(target)
        if not requested or sum(
            1 for c in saved if c.get('full_text') and c.get('verified') and not c.get('reused') and not c.get('error')
        ) >= (1 if requested == 'model' else requested):
            return saved
    # The explicit minimum belongs to the study. Meet it before the first proposal;
    # later proposal rounds use their own gaps and the usual literature budget.
    forced = requested is not None
    minimum = 1 if requested == 'model' else requested or 0
    status_path = f'{_dir(round_)}/research_status.json'
    prior = run.load(status_path) if forced and run.has(status_path) else {}
    reused, questions = {}, []
    if policy(run)['literature_memory']:
        for question in analysis.research_questions:
            hits = library.lookup(run.kernel.scope.root, question.question, same_question=True)
            for hit in hits:
                if hit['object_id'] in reused:
                    reused[hit['object_id']]['question_ids'].append(question.id)
                    continue
                reused[hit['object_id']] = {
                    **hit['card'],
                    'literature_ref': hit['object_id'],
                    'url': hit['url'],
                    'question_id': question.id,
                    'question_ids': [question.id],
                    'reused': True,
                }
            if forced or len(hits) < 2:
                questions.append(question)
        if not questions and not forced:
            cards = [{**card, 'id': f'E{index:02d}'} for index, card in enumerate(reused.values())]
            run.save(target, cards)
            run.save(f'{_dir(round_)}/research_log.json', [{'reused': len(cards), 'external_queries': 0}])
            return cards
    else:
        questions = analysis.research_questions
    if forced and not questions:
        objective = run.contract['objective']
        questions = [
            ResearchQuestion(id='RQ1', question=objective, why='研究约定要求外部调研', paper_queries=[objective])
        ]

    from mars import tools

    registry = tools.Registry(run.kernel.scope.root, contract=run.contract, run_dir=run.run_dir)
    cache_dir = (run.kernel.workspace / 'cache/literature').relative_to(run.kernel.scope.root).as_posix()
    paper_queries = [q for rq in questions for q in rq.paper_queries]
    web_queries = [] if forced else [q for rq in questions for q in rq.web_queries]
    sources_path = f"{_dir(round_)}/sources.json"
    log_path = f"{_dir(round_)}/search_log.json"
    sources = run.load(sources_path) if run.has(sources_path) else []
    library_log = run.load(log_path) if run.has(log_path) else []
    if prior.get('shortfall'):
        paper_queries = list(dict.fromkeys([*paper_queries, *(q.question for q in questions)]))
    if not run.has(sources_path) or prior.get('shortfall'):
        options = {'per_query': max(6, minimum * 2, prior.get('per_query', 0) * 2)} if forced else {}
        result = optional(
            run,
            'step1.search',
            lambda: registry.run(
                'search_papers',
                {'paper_queries': paper_queries, 'web_queries': web_queries, 'cache_dir': cache_dir, **options},
            ),
            lambda: {'sources': [], 'log': []},
            '外部检索不可用或无结果',
        )
        incoming = result['sources']
        if policy(run)['literature_memory']:
            known = {item['key'] for item in library.all_cards(run.kernel.scope.root)}
            incoming = [s for s in incoming if not s.get('url') or library.key(s['url']) not in known]
        if forced:
            # Stable IDs keep successful per-paper checkpoints valid across retries.
            titles = {s['title'].strip().casefold() for s in sources}
            by_url = {library.key(s['url']): s for s in sources if s.get('url')}
            for source in incoming:
                title = source['title'].strip().casefold()
                url = library.key(source['url']) if source.get('url') else None
                if not title or not url or source.get('source') == 'web':
                    continue
                if url in by_url:
                    if source.get('pdf_url') and not by_url[url].get('pdf_url'):
                        by_url[url]['pdf_url'] = source['pdf_url']
                    continue
                if title in titles:
                    continue
                by_url[url] = {**source, 'id': f'S{len(sources):03d}'}
                sources.append(by_url[url])
                titles.add(title)
        else:
            sources = incoming
        library_log.extend(result['log'])
        run.save(sources_path, sources)
        run.save(log_path, library_log)
        engines = sorted({e["engine"] for e in library_log if e.get("hits")})
        failed = sum(1 for e in library_log if "error" in e)
        run.event(
            "step1",
            f"检索完成：{len(paper_queries)} 条论文查询、{len(web_queries)} 条网页查询，去重后 {len(sources)} 个来源"
            f"（有结果的引擎 {engines}，失败请求 {failed}）",
        )
    if not sources and not forced:
        run.save(
            f'{_dir(round_)}/research_status.json',
            {'local_only': True, 'reason': '外部来源不可用或无结果，仅使用项目资料与本地知识库'},
        )
        run.event('step1', '外部来源不可用或无结果，仅使用项目资料与本地知识库', status='degraded')
    listing = [
        {"id": s["id"], "source": s["source"], "year": s["year"], "title": s["title"], "abstract": ""} for s in sources
    ]
    limit = len(sources) if forced else int(run.contract["budget"]["research_sources"])

    def screen():
        return optional(
            run,
            'step1.screen',
            lambda: structured(
                run,
                "fast",
                [
                    {
                        "role": "user",
                        "content": render(
                            "screen",
                            problem=goal(run),
                            questions=[q.model_dump() for q in questions],
                            sources=listing,
                            limit=(
                                str(limit)
                                if not forced
                                else (
                                    f'{limit}；由你决定值得精读的篇数'
                                    if requested == 'model'
                                    else f'{limit}；需要至少 {minimum} 篇，按相关性排序并列出可替补的来源'
                                )
                            ),
                        ),
                    }
                ],
                Screening,
                tag="step1.screen",
                query=goal(run),
                project_material_ids=set(),
                entries=[
                    Entry(
                        "source:" + s["id"],
                        "literature",
                        json.dumps(s, ensure_ascii=False),
                        card=s.get("abstract", ""),
                        index=s["title"],
                        source=s.get("url", ""),
                    )
                    for s in sources
                ],
            ),
            lambda: Screening(
                selected=[]
                if forced
                else [
                    {
                        'source_id': s['id'],
                        'question_id': questions[i % len(questions)].id if questions else '',
                        'reason': '采用检索顺序',
                    }
                    for i, s in enumerate(sources[:limit])
                ]
            ),
            '来源筛选未完成，按检索顺序保留来源',
        )

    screen_path = f'{_dir(round_)}/screen.json'
    if forced and prior.get('shortfall'):
        run.save(screen_path, screen())
    screening = Screening.model_validate(_cached(run, screen_path, screen))
    by_id = {s["id"]: s for s in sources}
    eligible = pick_sources(screening.selected, set(by_id), limit)
    if requested == 'model':
        minimum = prior.get('minimum') or max(1, len(eligible))
    chosen = pick_sources(eligible, set(by_id), minimum) if forced else eligible
    run.save(
        f"{_dir(round_)}/screening.json",
        {**screening.model_dump(), "limit": limit, "kept": [sel.source_id for sel in chosen]},
    )
    if len(chosen) < len(screening.selected):
        run.event(
            "step1",
            f"筛选选出 {len(screening.selected)} 个来源，按预算 {limit} 保留 {len(chosen)} 个，"
            f"覆盖调研问题 {sorted({sel.question_id for sel in chosen})}",
        )
    question_text = {q.id: q.question for q in questions}

    def read(selection: Any) -> dict[str, Any]:
        source = by_id[selection.source_id]
        fetched = optional(
            run,
            'step1.fetch.' + source['id'],
            lambda: registry.run(
                'read_pdf',
                {'source': source, 'cache_dir': cache_dir, **({'require_full_text': True} if forced else {})},
            ),
            lambda: {'text': source.get('abstract', ''), 'source': {}, 'log': []},
            '此来源正文读取失败，使用已有摘要',
            subject=source['title'],
        )
        text = fetched['text']
        source.update(fetched['source'])
        library_log.extend(fetched['log'])
        if len(text) < 400:
            return {
                "source_id": source["id"],
                "title": source["title"],
                "error": "无可阅读的正文或摘要",
                "verified": False,
            }
        source_path = run.save(f"{_dir(round_)}/sources/{source['id']}.md", text)
        chunks = KnowledgeBase([(source_path, "literature")]).chunks
        try:
            card = structured(
                run,
                "fast",
                [
                    {
                        "role": "user",
                        "content": render(
                            "card",
                            problem=goal(run),
                            question=question_text.get(selection.question_id, ""),
                            title=source["title"],
                            url=source.get("url", ""),
                            text="",
                        ),
                    }
                ],
                EvidenceCard,
                tag="step1.card",
                subject=source["title"],
                query=question_text.get(selection.question_id, ""),
                project_material_ids=set(),
                entries=[
                    Entry(
                        "reading:" + c["id"],
                        "literature",
                        c["text"],
                        card=c["title"],
                        index=c["title"] or c["id"],
                        source=str(source_path.relative_to(run.kernel.scope.root)),
                    )
                    for c in chunks
                ],
            )
        except (RuntimeError, ValueError, OSError) as error:
            if isinstance(error, ModelStopped) and not isinstance(error, StageBudgetExhausted):
                raise
            degraded(
                run, 'step1.card.' + source['id'], error, '此来源证据卡未完成，跳过此来源', subject=source['title']
            )
            return {"source_id": source["id"], "error": str(error)[:300], "verified": False}
        verified = quote_found(card.quote, text)
        automatic(
            run,
            'evidence',
            'program',
            'pass' if verified else 'return',
            card.quote,
            artifacts=[str(source_path.relative_to(run.run_dir)), f"{_dir(round_)}/parts/card-{source['id']}.json"],
            tags=('step1.card',),
            check='quote_found',
            source_id=source['id'],
        )
        return {
            **card.model_dump(),
            "source_id": source["id"],
            "title": source["title"],
            "url": source.get("url", ""),
            "question_id": selection.question_id,
            "full_text": source.get("full_text", False),
            "verified": verified,
        }

    def qualified(card):
        return card.get('full_text') and card.get('verified') and not card.get('error')

    def read_part(selection):
        path = f"{_dir(round_)}/parts/card-{selection.source_id}.json"
        if forced and prior.get('shortfall') and run.has(path) and not qualified(run.load(path)):
            run.save(path, read(selection))
        return _cached(run, path, lambda: read(selection))

    if forced:
        run.save(status_path, {**prior, 'requested': requested, 'minimum': minimum})
    with ThreadPoolExecutor(max_workers=4) as pool:
        if not forced:
            cards = list(pool.map(read_part, chosen))
        else:
            # Previously verified reads survive a fresh search and model re-ranking on resume.
            cards = []
            for source in sources:
                path = f"{_dir(round_)}/parts/card-{source['id']}.json"
                if run.has(path) and qualified(card := run.load(path)):
                    cards.append(card)
            finished = {card['source_id'] for card in cards}
            priority = {sel.source_id: sel for sel in [*chosen, *eligible]}
            remaining = (sel for sel in priority.values() if sel.source_id not in finished)
            completed = len(cards)
            while completed < minimum:
                batch = list(islice(remaining, minimum - completed))
                if not batch:
                    break
                new_cards = list(pool.map(read_part, batch))
                cards.extend(new_cards)
                completed += sum(1 for card in new_cards if qualified(card))
            missing = max(0, minimum - completed)
            run.save(
                status_path,
                {
                    'requested': requested,
                    'minimum': minimum,
                    'completed': completed,
                    'shortfall': missing,
                    'per_query': min(100, max(6, minimum * 2, prior.get('per_query', 0) * 2)),
                },
            )
    if forced and missing:
        run.save(f'{_dir(round_)}/research_log.json', library_log)
        if not supplement:
            run.event('step1', f'已核验 {completed}/{minimum} 篇外部论文，扩大候选范围补检')
            return research(run, round_, analysis, supplement=True)
        message = f'已完成外部论文全文精读 {completed}/{minimum} 篇，还差 {missing} 篇；进度已保存，可从检查点补检。'
        run.event('step1', message, status='interrupted')
        raise RuntimeError(message)
    if policy(run)['literature_memory']:
        for card in cards:
            source = by_id.get(card.get('source_id'))
            if source and source.get('url'):
                stored = library.remember(
                    run.kernel.scope.root,
                    source,
                    card,
                    question_text.get(card.get('question_id'), ''),
                    irrelevant=card.get('relevance') == 'irrelevant',
                )
                card['literature_ref'] = stored['object_id']
        cards = [*reused.values(), *cards]
    for index, card in enumerate(cards):
        card["id"] = f"E{index:02d}"
    run.save(f"{_dir(round_)}/research_log.json", library_log)
    run.save(target, cards)
    verified = sum(1 for c in cards if c.get("verified"))
    if not verified:
        run.save(
            f'{_dir(round_)}/research_status.json',
            {'local_only': True, 'reason': '外部资料没有可核验的证据卡，仅使用项目资料与本地知识库'},
        )
        run.event('step1', '外部资料没有可核验的证据卡，仅使用项目资料与本地知识库', status='degraded')
    run.event(
        "step1",
        f"本轮完成 {sum(not c.get('reused') and not c.get('error') for c in cards)} 张精读卡，复用 {len(reused)} 张，合计 {verified} 张引用核验通过",
    )
    return cards


def _check_proposal(proposal: Proposal, run: Run, valid_ids: set[str]) -> list[str]:
    from mars.behavior import problems as behavior_problems
    from mars.store import Store
    from mars_memory.service import snapshot

    problems = []
    if proposal.behavior_checks:
        spec = (run.kernel.cfg.get('evaluate', {}).get('training_loop') or {}).get('direct_patch')
        problems.extend(behavior_problems(spec, proposal.behavior_checks))
    if proposal.optimization_variables:
        from mars.tuning import problems as tuning_problems

        spec = (run.kernel.cfg.get('evaluate', {}).get('training_loop') or {}).get('direct_patch')
        problems.extend(tuning_problems(spec, proposal.optimization_variables, {c.module for c in proposal.changes}))
    if all(e.id in valid_ids for e in proposal.evidence):
        return problems
    store = Store(run.kernel.scope.root)
    materials = {key for key in valid_ids if key.startswith('K')}
    for insight in store.rows('insights', limit=10000):
        if not insight['disabled'] and insight['status'] != 'refuted':
            materials.update((insight['id'], 'insight:' + insight['id']))
    for record in store.rows(limit=10000):
        if record['status'] == 'completed' and not record['external_import']:
            materials.update((record['id'], 'experiment:' + record['id'], 'record:' + record['id']))
    try:
        with snapshot(run.kernel.scope.root) as (db, _):
            for row in db.execute('SELECT id,object_id FROM records'):
                materials.update(row)
            materials.update(row[0] for row in db.execute('SELECT name FROM summaries'))
    except (OSError, ValueError, sqlite3.DatabaseError) as error:
        logging.getLogger(__name__).warning('记忆证据索引不可用，保留原证据校验：%s', error)
    valid_ids = valid_ids | materials
    unknown = [e.id for e in proposal.evidence if e.id not in valid_ids]
    if unknown:
        problems.append(f"引用了不存在的证据：{unknown}")
    return problems


def normalize_overrides(proposal: Proposal, run: Run) -> Proposal:
    """Training overrides outside the project's editable_config_keys cannot be applied; they are dropped."""
    allowed = set(run.kernel.cfg["editable_config_keys"])
    if set(proposal.training_overrides) - allowed:
        audit_proposal(
            'degraded', '去掉可编辑配置范围之外的 training_overrides', proposal.model_dump(), stage='step1.normalize'
        )
    proposal.training_overrides = {k: v for k, v in proposal.training_overrides.items() if k in allowed}
    from mars.blocks import normalize

    return normalize(run, normalize_topics(proposal, run))


def propose(run: Run, round_: int, analysis: ProblemAnalysis, cards: list[dict[str, Any]]) -> list[dict[str, Any]]:
    run.check_integrity('stage:step1.propose')
    target = f"{_dir(round_)}/proposals.json"
    if run.has(target):
        return run.load(target)
    verified_cards = [c for c in cards if c.get("verified")]
    count = int(run.contract["budget"]["proposers"])
    weak = run.llm.profile("strong")["tier"] == "weak"
    directions = [analysis.directions[i % len(analysis.directions)] for i in range(count)]
    context = _common_context(run)

    def one(index_direction: tuple[int, Any]) -> dict[str, Any]:
        index, direction = index_direction
        excerpts = _kb_excerpts(run, [direction.name, direction.hypothesis_seed, direction.risks], limit=10)
        prompt = render(
            "propose",
            **context,
            analysis=analysis.model_dump(exclude={'directions'}),
            direction=direction.model_dump(),
            cards=[],
            kb_excerpts=excerpts,
            proposal_id=f"P{round_}{index}",
        )
        messages = [{"role": "user", "content": prompt}]
        for correction in range(2):
            proposal = structured(
                run,
                "strong",
                messages,
                Proposal,
                tag="step1.propose",
                round_=round_,
                subject=direction.name,
                draft=correction == 0,
                project_material_ids={entry["id"] for entry in excerpts},
                query=direction.name + " " + direction.hypothesis_seed,
            )
            proposal.id, proposal.direction_id = f"P{round_}{index}", direction.id
            with tracking(run, round_, proposal.id, proposal.model_dump()):
                if not any(e.id.startswith('E') for e in proposal.evidence):
                    audit_proposal(
                        'degraded',
                        '未列出引用，待实测假设' if not proposal.evidence else '仅使用项目资料',
                        stage='step1.propose',
                    )
            try:
                normalize_overrides(proposal, run)
                break
            except ComponentValidationError as error:
                run.event(
                    'step1',
                    '提案部件标签校验失败',
                    proposal=proposal.id,
                    error=str(error),
                    correction=correction,
                    status='retrying' if correction == 0 else 'discarded',
                )
                if correction:
                    raise
                messages.extend(
                    [
                        {'role': 'assistant', 'content': proposal.model_dump_json()},
                        {'role': 'user', 'content': str(error) + '。仅修正本提案的部件声明，重新给出完整提案。'},
                    ]
                )
        from mars.behavior import complete

        complete(run, proposal, round_)
        register_proposal(run, proposal)
        if not proposal.evidence:
            run.event('step1', f'{proposal.id} 未列出引用，作为待实测假设继续，不视为已有证据支持', status='degraded')
        elif not any(e.id.startswith('E') for e in proposal.evidence):
            run.event(
                'step1', f'{proposal.id} 未引用外部文献证据，仅依据项目资料提出假设，后续以实测判断', status='degraded'
            )
        valid = {c["id"] for c in verified_cards} | {c["id"] for c in excerpts} | {c["id"] for c in run.kb.chunks}
        precheck = _check_proposal(proposal, run, valid)
        automatic(
            run,
            'proposal',
            'program',
            'return' if precheck else 'pass',
            json.dumps(precheck, ensure_ascii=False),
            artifacts=[f'{_dir(round_)}/parts/proposal-{index}.json'],
            tags=('step1.propose',),
            proposal=proposal.id,
        )
        return {
            "proposal": proposal.model_dump(),
            "kb_context": [c["id"] for c in excerpts],
            "precheck": precheck,
        }

    def saved(item):
        with tracking(run, round_, f'P{round_}{item[0]}'):
            return save_tracked(item)

    def save_tracked(item):
        try:
            return _cached(
                run,
                f"{_dir(round_)}/parts/proposal-{item[0]}.json",
                lambda: attempt(run, 'step1.propose', lambda: one(item)),
            )
        except (RuntimeError, ValueError, OSError) as error:
            if not transient(error) and not isinstance(error, (StageBudgetExhausted, ValueError)):
                raise
            degraded(run, f'step1.propose.{item[0]}', error, '此提案未完成，跳过此提案')
            audit_proposal('skipped', error, stage='step1.propose')
            return None

    if weak:
        proposals = [saved(item) for item in enumerate(directions)]
    else:
        with ThreadPoolExecutor(max_workers=4) as pool:
            proposals = list(pool.map(saved, enumerate(directions)))
    proposals = [p for p in proposals if p]
    if not proposals:
        raise RuntimeError('所有提案均未完成，尚无可安全执行的方案；请检查模型连接或调整研究约定后从检查点继续')
    run.save(target, proposals)
    run.event("step1", f"{len(proposals)} 个独立提案完成", ids=[p["proposal"]["id"] for p in proposals])
    return proposals


def _similarity(a: dict[str, Any], b: dict[str, Any]) -> float:
    ta = set(tokenize(a["title"] + a["mechanism_hypothesis"] + a["one_sentence"]))
    tb = set(tokenize(b["title"] + b["mechanism_hypothesis"] + b["one_sentence"]))
    return len(ta & tb) / max(1, len(ta | tb))


def _settled(critiques: list[dict[str, Any]]) -> bool:
    """No critic raised a fatal or major issue: one more revision handles the minor ones, then the debate ends."""
    return (
        bool(critiques)
        and not any(c.get('status') == 'skipped' for c in critiques)
        and not any(i["severity"] in ("fatal", "major") for c in critiques for i in c["issues"])
    )


def _proposal_materials(proposal, kb_context):
    return set(kb_context) | {entry["id"] for entry in proposal.get("evidence", [])}


def debate(run: Run, round_: int, proposals: list[dict[str, Any]], cards: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Critique → rebuttal and revision, repeated: each round the reviewer and a peer question the current version
    (seeing the earlier issues and rebuttals), until no fatal/major issue is left or budget.debate_rounds is used up."""
    run.check_integrity('stage:step1.debate')
    target = f"{_dir(round_)}/debate.json"
    if run.has(target):
        return run.load(target)
    context = _common_context(run)
    verified_cards = [c for c in cards if c.get("verified")]
    valid = {c["id"] for c in verified_cards} | {c["id"] for c in run.kb.chunks}
    rounds = max(1, int(run.contract["budget"].get("debate_rounds", 3)))
    current = {p["proposal"]["id"]: p["proposal"] for p in proposals}
    retrieved = {item["proposal"]["id"]: item.get("kb_context", []) for item in proposals}
    ids = list(current)
    history: dict[str, list[dict[str, Any]]] = {pid: [] for pid in ids}
    open_ids = list(ids)

    def critique(pair: tuple[dict[str, Any], str, dict[str, Any] | None]) -> dict[str, Any]:
        proposal, role, peer = pair
        previous = [
            {
                "round": h["round"],
                "issues": [i for c in h["critiques"] for i in c["issues"]],
                "rebuttals": h["rebuttals"],
            }
            for h in history[proposal["id"]]
        ]
        proposal_ref, proposal_entry = transfer(run, "proposal", proposal)
        peer_ref = transfer(run, "proposal", peer)[0] if peer else {}
        prompt = render(
            "critique",
            **context,
            proposal=proposal_ref,
            role=role,
            previous=previous or "（第一轮，无）",
            peer=peer_ref,
            others=[
                {"id": o["id"], "title": o["title"], "one_sentence": o["one_sentence"]}
                for o in current.values()
                if o["id"] != proposal["id"]
            ],
        )
        materials = _proposal_materials(proposal, retrieved[proposal["id"]])
        if peer:
            materials.update(_proposal_materials(peer, retrieved[peer["id"]]))
        reviewer = ("judge" if "judge" in run.llm.roles else "strong") if role == "reviewer" else "fast"
        result = optional(
            run,
            f'step1.critique.{proposal["id"]}.{role}',
            lambda: structured(
                run,
                reviewer,
                [{"role": "user", "content": prompt}],
                Critique,
                tag=f"step1.critique.{role}",
                project_material_ids=materials,
                entries=[proposal_entry, *evidence_table(run, round_, proposal, quota=800)],
                memory_options=memory_options(proposal),
                subject=proposal['title'],
            ),
            lambda: None,
            '此提案的补充质询未完成，继续评审',
        )
        if result is None:
            return {
                'role': role,
                'proposal_id': proposal['id'],
                'strengths': [],
                'issues': [],
                'verdict': 'revise',
                'status': 'skipped',
            }
        result.proposal_id = proposal["id"]
        return {"role": role, **result.model_dump()}

    def revise(item: tuple[dict[str, Any], list[dict[str, Any]]]) -> dict[str, Any]:
        with tracking(run, round_, item[0]['id'], item[0]):
            return revise_tracked(item)

    def revise_tracked(item):
        proposal, mine = item

        def checked(value):
            added = (
                set(value.training_overrides)
                - set(proposal.get('training_overrides', {}))
                - set(run.kernel.cfg['editable_config_keys'])
            )
            problems = set(_check_proposal(value, run, valid)) - set(
                _check_proposal(Proposal.model_validate(proposal), run, valid)
            )
            if added or problems:
                raise StructuredOutputError(
                    'step1.revise', f'修订引入无效字段：training_overrides={sorted(added)}，证据问题={sorted(problems)}'
                )
            return normalize_overrides(value, run)

        proposal_ref, proposal_entry = transfer(run, 'proposal', proposal)
        critique_ref, critique_entry = transfer(run, 'critique', mine)
        prompt = render(
            "revise",
            **context,
            proposal=proposal_ref,
            critiques=critique_ref,
            cards=[],
            previous=[{"round": h["round"], "rebuttals": h["rebuttals"]} for h in history[proposal["id"]]]
            or "（第一轮，无）",
        )
        try:
            revision = structured(
                run,
                "strong",
                [{"role": "user", "content": prompt}],
                Revision.for_proposal(proposal),
                tag="step1.revise",
                project_material_ids=_proposal_materials(proposal, retrieved[proposal["id"]]),
                entries=[proposal_entry, critique_entry],
                memory_options=memory_options(proposal),
                subject=proposal['title'],
            )
            revised = checked(revision.apply(proposal))
            rebuttals = [r.model_dump() for r in revision.rebuttals]
            status = 'field_replacement' if revision.fields else 'revised' if revision.edits else 'unchanged'
        except (RuntimeError, ValueError, OSError) as error:
            if isinstance(error, ModelStopped) and not isinstance(error, StageBudgetExhausted):
                raise
            replacement = None
            if not isinstance(error, StageBudgetExhausted):
                degraded(run, f'step1.patch.{proposal["id"]}', error, '局部补丁未采纳，尝试整字段替换')
                audit_proposal('degraded', error, stage='step1.revise')
                correction = (
                    '局部补丁无法应用，请只返回 fields（需修改字段的完整新值）与 rebuttals，不要输出 old。'
                    '未修改字段不要输出。具体错误：'
                    + str(error)
                    + '\n当前全部原文：'
                    + json.dumps(proposal, ensure_ascii=False)
                )

                def replace():
                    result = structured(
                        run,
                        'strong',
                        [{'role': 'user', 'content': prompt}, {'role': 'user', 'content': correction}],
                        Revision.replacement_schema(proposal),
                        tag='step1.revise.replace',
                        project_material_ids=_proposal_materials(proposal, retrieved[proposal["id"]]),
                        entries=[proposal_entry, critique_entry],
                        memory_options=memory_options(proposal),
                    )
                    checked(Proposal.model_validate({**proposal, **result.fields}))
                    return result

                replacement = optional(
                    run, f'step1.replace.{proposal["id"]}', replace, lambda: None, '此提案未修订，保留原方案继续评审'
                )
            if replacement is None:
                degraded(run, f'step1.revise.{proposal["id"]}', error, '此提案未修订，保留原方案继续评审')
                audit_proposal('unrevised', error, stage='step1.revise')
                return {
                    'proposal': proposal,
                    'rebuttals': [],
                    'revision_status': 'unrevised',
                    'reason': '修订未采纳，保留原方案',
                    'details': str(error),
                }
            revised = Proposal.model_validate({**proposal, **replacement.fields})
            rebuttals = [r.model_dump() for r in replacement.rebuttals]
            status = 'field_replacement'
        normalize_overrides(revised, run)
        return {"rebuttals": rebuttals, "proposal": revised.model_dump(), 'revision_status': status}

    for k in range(1, rounds + 1):
        if not open_ids:
            break
        suffix = "" if k == 1 else f"_r{k}"  # round 1 keeps the original file name; saved rounds are replayed on resume
        if run.has(f"{_dir(round_)}/critiques{suffix}.json"):
            critiques = run.load(f"{_dir(round_)}/critiques{suffix}.json")
        else:
            pairs = []
            for pid in open_ids:
                peer = current[ids[(ids.index(pid) + 1) % len(ids)]] if len(ids) > 1 else None
                pairs.append((current[pid], "reviewer", None))
                if peer is not None:
                    pairs.append((current[pid], "peer", peer))
            with ThreadPoolExecutor(max_workers=3) as pool:
                critiques = list(
                    pool.map(
                        lambda pair: _cached(
                            run,
                            f"{_dir(round_)}/parts/critique-{pair[0]['id']}-{pair[1]}-{k}.json",
                            lambda: critique(pair),
                        ),
                        pairs,
                    )
                )
            run.save(f"{_dir(round_)}/critiques{suffix}.json", critiques)
            run.event("step1", f"辩论第 {k} 轮：{len(critiques)} 份质询（审稿人 + 同行），{len(open_ids)} 个提案在辩论")
        mine = {pid: [c for c in critiques if c["proposal_id"] == pid] for pid in open_ids}
        if run.has(f"{_dir(round_)}/revisions{suffix}.json"):
            revisions = run.load(f"{_dir(round_)}/revisions{suffix}.json")
        else:
            with ThreadPoolExecutor(max_workers=3) as pool:
                revisions = dict(
                    zip(
                        open_ids,
                        pool.map(
                            lambda item: _cached(
                                run, f"{_dir(round_)}/parts/revision-{item[0]['id']}-{k}.json", lambda: revise(item)
                            ),
                            [(current[pid], mine[pid]) for pid in open_ids],
                        ),
                    )
                )
            run.save(f"{_dir(round_)}/revisions{suffix}.json", revisions)
        for pid in open_ids:
            history[pid].append(
                {
                    "round": k,
                    "proposal_before": current[pid],
                    "critiques": mine[pid],
                    "rebuttals": revisions[pid]["rebuttals"],
                    "settled": _settled(mine[pid]),
                    'revision_status': revisions[pid].get('revision_status', 'revised'),
                    'reason': revisions[pid].get('reason', ''),
                }
            )
            current[pid] = revisions[pid]["proposal"]
        settled = [pid for pid in open_ids if history[pid][-1]["settled"]]
        open_ids = [pid for pid in open_ids if pid not in settled]
        run.event("step1", f"答辩与修订第 {k} 轮完成" + (f"：{settled} 已无致命/重要问题，结束辩论" if settled else ""))
        if run.budget.step1_exhausted():
            run.event('step1', '因时长预算提前收尾，跳过后续辩论轮次')
            break
    revised = []
    for p in proposals:
        pid, last = p["proposal"]["id"], history[p["proposal"]["id"]][-1]
        revised.append(
            {
                "original": p["proposal"],
                "kb_context": retrieved[pid],
                "critiques": last["critiques"],
                "rebuttals": last["rebuttals"],
                "proposal": current[pid],
                "precheck": _check_proposal(Proposal.model_validate(current[pid]), run, valid),
                "settled": last["settled"],
                "debate_rounds": history[pid],
                'revision_status': last['revision_status'],
                'revision_reason': last['reason'],
            }
        )
    run.save(target, revised)
    automatic(
        run,
        'proposal',
        'program',
        'return' if any(r['precheck'] for r in revised) else 'pass',
        json.dumps({r['proposal']['id']: r['precheck'] for r in revised}, ensure_ascii=False),
        artifacts=[target],
        tags=('step1.revise',),
        check='proposal_references',
    )
    automatic(
        run,
        'proposal',
        'model',
        'pass' if all(r['settled'] for r in revised) else 'return',
        json.dumps(
            [{'id': r['proposal']['id'], 'debate_rounds': r['debate_rounds']} for r in revised], ensure_ascii=False
        ),
        artifacts=[target],
        tags=('step1.critique', 'step1.revise'),
        check='debate',
    )
    run.event(
        "step1",
        "提案者完成答辩与修订",
        precheck={r["proposal"]["id"]: r["precheck"] for r in revised},
        rounds={r["proposal"]["id"]: len(r["debate_rounds"]) for r in revised},
    )
    return revised


def judge(run: Run, round_: int, revised: list[dict[str, Any]]) -> list[dict[str, Any]]:
    run.check_integrity('stage:step1.judge')
    target = f"{_dir(round_)}/ranking.json"
    context = _common_context(run)
    valid = {c["id"] for c in run.load(f"{_dir(round_)}/cards.json") if c.get("verified")} | {
        c["id"] for c in run.kb.chunks
    }
    if run.has(f"{_dir(round_)}/analysis_kb_context.json"):
        valid.update(c['id'] for c in run.load(f"{_dir(round_)}/analysis_kb_context.json"))
    # Debate checkpoints created before material IDs were carried forward retain them in the original proposals.
    if any("kb_context" not in item for item in revised) and run.has(f"{_dir(round_)}/proposals.json"):
        retrieved = {
            item["proposal"]["id"]: item.get("kb_context", [])
            for item in run.load(f"{_dir(round_)}/proposals.json")
        }
        for item in revised:
            item.setdefault("kb_context", retrieved.get(item["proposal"]["id"], []))
    for item in revised:
        try:
            check = proposal_check(run, item['proposal'])
        except Exception as error:
            from mars.model_errors import raise_configuration

            raise_configuration(error)
            run.event('step1', '记忆预检暂不可用，保留原评审流程', error=str(error))
            if policy(run)['evidence_tables']:
                item['memory_check'] = {
                    'allowed': False,
                    'reason': str(error),
                    'matches': [{'blocking': True, 'reason': '记忆索引不可用'}],
                }
            continue
        pid = item['proposal']['id']
        correction_path = f'{_dir(round_)}/memory-revision-{pid}.json'
        if not check['allowed']:
            if run.has(correction_path):
                item['proposal'] = run.load(correction_path)
            else:
                original = item['proposal']
                reference, entry = transfer(run, 'proposal', original)
                replacement = optional(
                    run,
                    'step1.memory.revise',
                    lambda: structured(
                        run,
                        'strong',
                        [
                            {
                                'role': 'user',
                                'content': '该提案重复已有否定结论。补写 condition_difference，明确改变的协议条件。已有条件相同须调整方案。\n'
                                + json.dumps({'proposal': reference, 'check': check}, ensure_ascii=False),
                            }
                        ],
                        Proposal,
                        tag='step1.memory.revise',
                        project_material_ids=_proposal_materials(original, item.get('kb_context', [])),
                        entries=[entry],
                        memory_options=memory_options(original),
                    ),
                    lambda: None,
                    '条件差异未补全，交由评审显式裁决',
                )
                if replacement is not None:
                    replacement.id = pid
                    try:
                        item['proposal'] = normalize_overrides(replacement, run).model_dump()
                    except ValueError:
                        item['proposal'] = original
                run.save(correction_path, item['proposal'])
            check = proposal_check(run, item['proposal'])
        item['memory_check'] = check
    for item in revised:  # re-derive prechecks with the current rules; debate.json stays as the debate wrote it
        proposal = normalize_overrides(Proposal.model_validate(item["proposal"]), run)
        item["proposal"], item["precheck"] = proposal.model_dump(), _check_proposal(proposal, run, valid)
    for item in revised:
        if not item.get('memory_check', {}).get('allowed', True):
            item['precheck'].append('记忆重复未解决，须显式裁决')
        from mars.program_gate import check as program_check

        item['program_gate'] = program_check(run, round_, item)
        item['precheck'].extend(item['program_gate'].get('errors', []))
        if policy(run)['evidence_tables']:
            evidence_table(run, round_, item['proposal'])
            item['evidence_table'] = run.load(f'{_dir(round_)}/evidence/{item["proposal"]["id"]}.json')
    run.save(f"{_dir(round_)}/judged_proposals.json", revised)
    if policy(run)['literature_memory']:
        from mars_memory.library import use

        cards = run.load(f'{_dir(round_)}/cards.json')
        for item in revised:
            cited = {row['id'] for row in item['proposal'].get('evidence', [])}
            for card in cards:
                if card.get('id') in cited and card.get('literature_ref'):
                    use(
                        run.kernel.scope.root,
                        card['literature_ref'],
                        research=run.run_dir.name,
                        proposal=item['proposal']['id'],
                    )
    from mars.predictions import forecast

    forecast(run, round_, revised)
    if run.has(target):
        if run.has(f'{_dir(round_)}/judgements.json'):
            return rank(run, round_, revised, run.load(f'{_dir(round_)}/judgements.json'))
        return rank(run, round_, revised, {})
    proposals = [r["proposal"] for r in revised]
    debates = [
        {
            "id": r["proposal"]["id"],
            "memory_check": r.get('memory_check'),
            "unresolved_fatal": [i["issue"] for c in r["critiques"] for i in c["issues"] if i["severity"] == "fatal"],
            "rebuttals": r["rebuttals"],
        }
        for r in revised
    ]
    judgements = run.load(f"{_dir(round_)}/judgements.json") if run.has(f"{_dir(round_)}/judgements.json") else {}
    full_prompt = render("judge", **context, proposals=proposals, debates=debates)
    panels = [
        Entry(
            f"judge:{p['id']}",
            "current_evidence",
            json.dumps(
                {
                    "proposal": p,
                    "debate": d,
                    "references": {
                        "proposal": transfer(run, "proposal", p)[0],
                        "debate": transfer(run, "critique", d)[0],
                    },
                },
                ensure_ascii=False,
            ),
            card=json.dumps(
                {
                    key: str(p[key])[:240]
                    for key in (
                        "id",
                        "one_sentence",
                        "mechanism_hypothesis",
                        "resource_estimate",
                        "constraints_argument",
                        "evidence",
                    )
                },
                ensure_ascii=False,
            ),
            index=p['id'] + " " + p['one_sentence'][:120],
            source=f"{_dir(round_)}/judged_proposals.json",
            priority='should',
        )
        for p, d in zip(proposals, debates)
    ]
    from mars_memory.integration import stage_material

    for proposal in proposals:
        memory = stage_material(
            run.kernel.scope.root,
            'review',
            settings={'strategy_c': policy(run)['evidence_tables'], **run.contract.get('memory', {})},
            **memory_options(proposal),
        )
        if memory['text']:
            panels.append(
                Entry(
                    'memory:review:' + proposal['id'],
                    'current_evidence',
                    memory['text'],
                    card=memory['text'],
                    index=memory['text'],
                    source='runs/memory/memory.sqlite',
                    priority='should',
                    references=tuple(memory['references']),
                )
            )
        panels.extend(evidence_table(run, round_, proposal, quota=800))
    materials = {
        ref for item in revised for ref in _proposal_materials(item["proposal"], item.get("kb_context", []))
    }
    for role in ("judge",) if "judge" in run.llm.roles else ("strong", "fast"):
        # Older runs saved successful calls before per-reviewer checkpoints existed. Reuse only an exact input match.
        if role not in judgements:
            from mars.llm import extract_json
            from mars.observability import logged_prompt
            from mars.store import records

            for _, call in records(run.run_dir / "llm_calls.jsonl"):
                if (
                    call.get("ok")
                    and call.get("tag") == f"step1.judge.{role}"
                    and any(str(m.get('content', '')).startswith(full_prompt) for m in logged_prompt(run.run_dir, call))
                ):
                    try:
                        judgements[role] = Judgement.model_validate(extract_json(call['output'])).model_dump()
                    except (ValueError, KeyError):
                        continue
        try:
            result = (
                Judgement.model_validate(judgements[role])
                if role in judgements
                else attempt(
                    run,
                    f'step1.judge.{role}',
                    lambda: structured(
                        run,
                        role,
                        [
                            {
                                "role": "user",
                                "content": render(
                                    "judge",
                                    **context,
                                    proposals=[{"id": p['id'], "entry": f"judge:{p['id']}"} for p in proposals],
                                    debates="见对应方案上下文条目",
                                ),
                            }
                        ],
                        Judgement,
                        tag=f"step1.judge.{role}",
                        project_material_ids=materials,
                        entries=panels,
                    ),
                )
            )
        except (StructuredOutputError, ModelUnavailable, StageBudgetExhausted) as error:
            degraded(run, f'step1.judge.{role}', error, '此评审未完成，使用已有分数；无分数时按预检和原顺序排序')
            result = Judgement(scores=[])
        judgements[role] = result.model_dump()
        run.save(f"{_dir(round_)}/judgements.json", judgements)
    return rank(run, round_, revised, judgements)


def rank(run, round_, revised, judgements):
    """Deterministic closeout also works with a partially saved reviewer panel."""
    from mars.strategy import policy

    prior = (
        {row['id']: row for row in run.load(f'{_dir(round_)}/ranking.json')}
        if not judgements and run.has(f'{_dir(round_)}/ranking.json')
        else {}
    )
    scores = {item['proposal']['id']: [] for item in revised}
    reviewers = {item['proposal']['id']: [] for item in revised}
    for role, value in judgements.items():
        for score in Judgement.model_validate(value).scores:
            if score.proposal_id in scores:
                scores[score.proposal_id].append(sum(getattr(score, c) for c in CRITERIA) / len(CRITERIA))
                reviewers[score.proposal_id].append(
                    {
                        'reviewer': role,
                        'score': scores[score.proposal_id][-1],
                        'raw': {'proposal_id': score.proposal_id, **{c: getattr(score, c) for c in CRITERIA}},
                    }
                )
    ranking = []
    for item in revised:
        pid = item["proposal"]["id"]
        values = scores.get(pid) or prior.get(pid, {}).get('judge_scores') or [prior.get(pid, {}).get('score', 0.0)]
        values = [value for value in values if isinstance(value, (int, float))] or [0.0]
        ranking.append(
            {
                "id": pid,
                "title": item["proposal"]["title"],
                'one_sentence': item['proposal'].get('one_sentence', ''),
                "score": sum(values) / len(values),
                "judge_scores": values,
                'reviewer_scores': reviewers[pid] or prior.get(pid, {}).get('reviewer_scores', []),
                'review_disagreement': max(values) - min(values) > float(policy(run)['review_disagreement_threshold']),
                "precheck": item["precheck"],
                'ranking_status': 'reviewed' if scores.get(pid) else 'default_order',
                'revision_status': item.get('revision_status', 'unchanged'),
            }
        )
    for row in ranking:
        item = next(item for item in revised if item['proposal']['id'] == row['id'])
        if not item.get('memory_check', {}).get('allowed', True):
            rulings = [
                score
                for judgement in judgements.values()
                for score in judgement.get('scores', [])
                if score.get('proposal_id') == row['id']
            ]
            accepted = bool(rulings) and all(
                score.get('memory_verdict') == 'accept' and score.get('memory_rationale', '').strip()
                for score in rulings
            )
            row['memory_rulings'] = [
                {'verdict': score.get('memory_verdict', ''), 'reason': score.get('memory_rationale', '')}
                for score in rulings
            ]
            if accepted and not any(match.get('blocking') for match in item.get('memory_check', {}).get('matches', [])):
                row['precheck'] = [problem for problem in row['precheck'] if problem != '记忆重复未解决，须显式裁决']
    from mars.strategy import policy, task_type

    measured_order = policy(run)['pretest'] or task_type(run) == 'configuration'
    test_path = f'{_dir(round_)}/pretest.json'
    tests = (
        {item['id']: item for item in run.load(test_path).get('items', [])}
        if measured_order and run.has(test_path)
        else {}
    )
    if measured_order:
        from mars.pretest import order
        from mars.store import Store
        from mars.objectives import numeric

        store = Store(run.kernel.scope.root)
        history = []
        while batch := store.rows('candidates', limit=10000, offset=len(history)):
            history.extend(batch)
        for row in ranking:
            proposal = next(item['proposal'] for item in revised if item['proposal']['id'] == row['id'])
            test = tests.get(row['id'])
            row['pretest'] = test
            if test and not test.get('passed'):
                row['precheck'] = [*row['precheck'], '小测未过']
            components = set(proposal.get('components', []))
            past = [
                candidate
                for candidate in history
                if components & set(candidate.get('details', {}).get('memory', {}).get('components', []))
                and candidate.get('details', {}).get('primary_improvement') is not None
                and not candidate.get('details', {}).get('duplicate_of')
            ]
            row['historical_success_rate'] = (
                sum(candidate['details'].get('level') == 'expected' for candidate in past) + 1
            ) / (len(past) + 2)
            cost = proposal.get('validation_cost', '')
            try:
                row['estimated_cost'] = float(cost)
                if not numeric(row['estimated_cost']) or row['estimated_cost'] < 0:
                    row['estimated_cost'] = None
            except (TypeError, ValueError):
                row['estimated_cost'] = None
            row['selection_order'] = 'measured' if test else 'pending_pretest'
        ranking.sort(key=order)
    else:
        ranking.sort(key=lambda r: (bool(r["precheck"]), -r["score"], r['id']))
    for i, a in enumerate(ranking):
        for b in ranking[:i]:
            pa = next(r["proposal"] for r in revised if r["proposal"]["id"] == a["id"])
            pb = next(r["proposal"] for r in revised if r["proposal"]["id"] == b["id"])
            if _similarity(pa, pb) > 0.55 and (
                not measured_order or pa.get('config_change') == pb.get('config_change')
            ):
                a["duplicate_of"] = b["id"]
    if measured_order:
        selected = default_selection(ranking, revised, int(run.contract['budget']['routes']))
        for row in ranking:
            row['selected_by_default'] = row['id'] in selected
    run.save(f"{_dir(round_)}/judgements.json", judgements)
    run.save(f'{_dir(round_)}/ranking.json', ranking)
    if judgements:
        automatic(
            run,
            'ranking',
            'model',
            'pass',
            json.dumps(judgements, ensure_ascii=False),
            artifacts=[f'{_dir(round_)}/judgements.json', f'{_dir(round_)}/ranking.json'],
            tags=('step1.judge',),
            check='judgement',
        )
    run.event("step1", "评审排序完成", ranking=[(r["id"], r["score"], len(r["precheck"])) for r in ranking])
    return ranking


def default_selection(ranking, revised, routes):
    proposals = {item['proposal']['id']: item['proposal'] for item in revised}
    eligible = [
        row['id']
        for row in ranking
        if not row['precheck']
        and not row.get('duplicate_of')
        and (not row.get('pretest') or row['pretest'].get('passed'))
    ]
    chosen = []
    for pid in eligible:
        if len(chosen) >= routes - 1:
            break
        components = set(proposals[pid].get('components', []))
        overlap = [
            len(components & set(proposals[other].get('components', [])))
            / max(1, len(components | set(proposals[other].get('components', []))))
            for other in chosen
        ]
        if not overlap or max(overlap) <= 0.7:
            chosen.append(pid)
    new = next((pid for pid in eligible if pid not in chosen and proposals[pid].get('new_components')), None)
    if len(chosen) < routes and new:
        chosen.append(new)
    elif len(chosen) < routes:
        remaining = next((pid for pid in eligible if pid not in chosen), None)
        if remaining:
            chosen.append(remaining)
    if len(chosen) > 1:
        main = {proposals[pid].get('primary_block') for pid in chosen}
        alternative = next(
            (
                pid
                for pid in eligible
                if pid not in chosen and proposals[pid].get('primary_block') not in (*main, None, '', '未归类')
            ),
            None,
        )
        if len(main) == 1 and alternative:
            chosen[-1] = alternative
    return chosen[:routes]


def handoff(
    run: Run,
    round_: int,
    revised: list[dict[str, Any]],
    ranking: list[dict[str, Any]],
    approved_ids: list[str] | None = None,
    *,
    actor: str = 'human',
) -> list[dict[str, Any]]:
    run.check_integrity('stage:step1.handoff')
    routes = int(run.contract["budget"]["routes"])
    eligible = [r["id"] for r in ranking if not r["precheck"] and "duplicate_of" not in r]
    if approved_ids is not None and (
        not approved_ids
        or len(set(approved_ids)) != len(approved_ids)
        or any(pid not in {r["id"] for r in ranking} for pid in approved_ids)
    ):
        raise ValueError("人工确认只能包含当前轮次中不重复的方案 ID")
    from mars.strategy import policy, task_type

    chosen = approved_ids or (
        default_selection(ranking, revised, routes)
        if policy(run)['pretest'] or task_type(run) == 'configuration'
        else eligible[:routes]
    )
    tests_path = f'{_dir(round_)}/pretest.json'
    tests = {item['id']: item for item in run.load(tests_path).get('items', [])} if run.has(tests_path) else {}
    packages = []
    for pid in chosen:
        item = next(r for r in revised if r["proposal"]["id"] == pid)
        packages.append(
            {
                "id": pid,
                "round": round_,
                "proposal": item["proposal"],
                "rebuttals": item["rebuttals"],
                "critiques": item["critiques"],
                "score": next(r["score"] for r in ranking if r["id"] == pid),
                'manual_override': bool(
                    approved_ids is not None and next(r['precheck'] for r in ranking if r['id'] == pid)
                ),
                **(
                    {
                        'pretested': tests[pid]['prepared'],
                        'pretest': tests[pid],
                    }
                    if tests.get(pid, {}).get('prepared')
                    else {}
                ),
                "proposal_ref": transfer(run, "proposal", item["proposal"])[0],
                "critique_ref": transfer(run, "critique", item["critiques"])[0],
                "review_ref": transfer(run, "review", next(r for r in ranking if r["id"] == pid))[0],
            }
        )
    run.save(f"{_dir(round_)}/handoff.json", packages)
    if approved_ids is not None:
        from mars_memory.decisions import record

        record(
            run.kernel.scope.root,
            f'selection:{run.run_dir.name}:{round_}',
            'selection',
            ', '.join(chosen),
            references=[package['proposal_ref']['reference'] for package in packages],
            impact={'selected': chosen, 'research': run.run_dir.name},
            actor=actor,
        )
    if approved_ids is not None:
        run.event(
            'step1',
            '主控选择已保存' if actor == 'director' else '人工选择已保存',
            actor=actor,
            chosen=chosen,
            overrides=[pid for pid in chosen if next(r for r in ranking if r['id'] == pid)['precheck']],
        )
    cited = {e["id"] for item in revised for e in item["proposal"].get("evidence", [])} | {
        i for item in revised for i in item.get("kb_context", [])
    }
    run.save(f"{_dir(round_)}/kb_cited.json", [c for c in run.kb.chunks if c["id"] in cited])  # what each K id meant
    lines = [f"# Step1 交接包（第 {round_} 轮）\n"]
    for package in packages:
        p = package["proposal"]
        lines += [
            f"## {p['id']} {p['title']}（评分 {package['score']}）",
            f"- 一句话：{p['one_sentence']}",
            f"- 机制假设：{p['mechanism_hypothesis']}",
            f"- 改动的基线部分：{p['removed_or_shrunk']}",
            f"- 补回的能力：{p['added_capability']}",
            f"- 资源估计：{p['resource_estimate']}",
            f"- 约束论证：{p['constraints_argument']}",
            f"- 与历史的区别：{p['history_relation']}",
            f"- 否定条件：{p['falsification']}",
            "- 证据：" + "；".join(f"{e['id']} {e['how_used']}" for e in p["evidence"]),
            "",
        ]
    run.save(f"{_dir(round_)}/handoff.md", "\n".join(lines))
    run.event("step1", f"交接包：{chosen}")
    return packages


REFINE_SCOPE = (
    "这是用户给出的方案（方案完善模式）：每轮改动只在该方案附近做小幅调整（初始化、规模、局部结构、训练配置），"
    "不更换核心机制；若核心机制被实测否定，判 refuted 或 stop 并说明原因。"
)


def structure_user_proposal(run: Run, text: str, proposal_id: str = "U00") -> list[dict[str, Any]]:
    """Refine-mode Step1: turn the user's own design into a Proposal (no research, no debate) and
    write the round-0 artifacts the approval/handoff nodes read."""
    run.check_integrity('stage:step1.structure_user_proposal')
    target = f"{_dir(0)}/debate.json"
    if run.has(target):
        return run.load(target)
    excerpts = _kb_excerpts(run, [text, "实验 结论 失败 原因 归因", "初始化 收敛"], limit=10)
    prompt = render("refine", **_common_context(run), kb_excerpts=excerpts, user_proposal=text, proposal_id=proposal_id)
    proposal = structured(
        run, "strong", [{"role": "user", "content": prompt}], Proposal, tag="step1.refine", draft=True, query=text
    )
    proposal.id, proposal.direction_id = proposal_id, "user"
    normalize_overrides(proposal, run)
    from mars.behavior import complete

    complete(run, proposal, 0)
    valid = {c["id"] for c in run.kb.chunks}
    proposal.evidence = [e for e in proposal.evidence if e.id in valid]  # drop invented ids
    precheck = _check_proposal(proposal, run, valid)
    item = {
        "proposal": {**proposal.model_dump(), "refine_scope": REFINE_SCOPE},
        "kb_context": [c["id"] for c in excerpts],
        "precheck": precheck,
        "critiques": [],
        "rebuttals": [],
    }
    run.save(f"{_dir(0)}/proposals.json", [item])
    run.save(target, [item])
    run.save(
        f"{_dir(0)}/ranking.json",
        [{"id": proposal_id, "title": proposal.title, "score": "用户方案", "precheck": precheck}],
    )
    run.event("step1", "用户方案已结构化", ids=[proposal_id], precheck=precheck)
    return [item]


def summarize_for_approval(ranking: list[dict[str, Any]], revised: list[dict[str, Any]]) -> str:
    rows = []
    for r in ranking:
        p = next(x["proposal"] for x in revised if x["proposal"]["id"] == r["id"])
        flags = "；".join(r["precheck"]) or "通过"
        rows.append(f"{r['id']} [{r['score']}] {p['title']} — {p['one_sentence']}（预检：{flags}）")
    return "\n".join(rows)
