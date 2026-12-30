"""Step 1 — proposal generation: analysis → literature research → independent proposals → debate → judging → handoff.

Each stage writes its artifact under step1/r{round}/ and is skipped when the artifact exists (resumable).
"""

from __future__ import annotations

import json
import logging
import re
import sqlite3
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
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
from mars.run import Run, render as render_template
from mars.schemas import (
    Critique,
    PeerComparison,
    EvidenceCard,
    RevisionReview,
    RevisionSelection,
    ExploratoryProposal,
    proposal_type,
    Judgement,
    ProblemAnalysis,
    LocalProblemAnalysis,
    Proposal,
    Revision,
    Screening,
    ResearchQuestion,
)
from mars.project import research_settings
from mars.program_gate import verify_example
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


def _read_paper(run, role, messages, schema, *, entries, query, **kwargs):
    """Produce one evidence card per paper, with separate resumable source-grounded readings."""
    from mars.context_policy import VERSION, paper_batches
    from mars.project import digest

    if getattr(run, 'context_policy', None) != VERSION:
        return structured(run, role, messages, schema, entries=entries, query=query, **kwargs)
    batches = paper_batches(entries, run.llm.context_budget(role))
    if not batches:
        raise ValueError('未取得论文正文块，不能制卡')
    if len(batches) == 1:
        return structured(run, role, messages, schema, entries=entries, query=query, **kwargs)
    topic = set(tokenize(query))
    candidates = []
    tag = kwargs.pop('tag')
    for i, batch in enumerate(batches, 1):
        note = f'当前只读第 {i}/{len(batches)} 部分。仅凭本批正文提取机制和引句，无法判断全文时注明范围。'
        part_messages = [*messages, {'role': 'user', 'content': note}]
        key = digest([VERSION, part_messages, [(e.id, e.source, e.full) for e in batch]])
        path = f'step1/paper-parts/{key}.json'

        def extract():
            part = structured(
                run, role, part_messages, schema, entries=batch, query=query, tag=f'{tag}.part{i}', **kwargs
            )
            return {'chunks': [e.id for e in batch], 'card': part.model_dump()}

        record = _cached(run, path, extract)
        part = schema.model_validate(record['card'])
        if quote_found(part.quote, '\n'.join(e.full for e in batch)):
            score = len(topic.intersection(tokenize(part.mechanism + ' ' + part.relevance_to_problem)))
            candidates.append((score, i, part))
    if not candidates:
        raise ValueError('所有分批引句均未在对应原文中核实')
    _, index, card = max(candidates, key=lambda row: (row[0], -row[1]))
    return card.model_copy(
        update={'limitations': f'分批阅读，主引句来自第 {index}/{len(batches)} 批。' + card.limitations}
    )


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


def render(name, **values):
    from mars.readings import baseline_prompt

    if 'baseline_facts' in values:
        values['baseline_facts'] = baseline_prompt(values['baseline_facts'])
    return render_template(name, **values)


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
    if getattr(run, 'context_ids', None) and analysis.history_lessons:
        from mars.program_gate import seen

        valid |= run.context_ids & seen(run, getattr(run.llm._local, 'context_manifest', ''))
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


def _screen_batches(sources, evaluate):
    """On overflow only, cover both halves and rerank all finalists together if possible."""
    from mars.context import ContextBudgetExceeded
    from itertools import zip_longest

    counter = 0

    def call(batch, tag):
        allowed = {s['id'] for s in batch}
        result = evaluate(batch, tag)
        return pick_sources(result.selected, allowed, len(batch))

    def one(batch):
        nonlocal counter
        counter += 1
        try:
            return call(batch, 'step1.screen' if counter == 1 else f'step1.screen.part{counter}')
        except ContextBudgetExceeded:
            if len(batch) < 2:
                raise
        middle = len(batch) // 2
        left = one(batch[:middle])
        right = one(batch[middle:])
        return [v for pair in zip_longest(left, right) for v in pair if v is not None]

    ranked = one(sources)
    if counter > 1 and 1 < len(ranked) < len(sources):
        by_id = {s['id']: s for s in sources}
        try:
            ranked = call([by_id[item.source_id] for item in ranked], f'step1.screen.part{counter + 1}')
        except ContextBudgetExceeded:
            pass  # keep balanced, question-aware order if the shortlist still cannot fit
    return Screening(selected=ranked)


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
        def evaluate(batch, tag):
            ids = {s['id'] for s in batch}
            return structured(
                run,
                "fast",
                [
                    {
                        "role": "user",
                        "content": render(
                            "screen",
                            problem=goal(run),
                            questions=[q.model_dump() for q in questions],
                            sources=[row for row in listing if row['id'] in ids],
                            limit=(
                                str(min(limit, len(batch)))
                                if not forced
                                else (
                                    f'{len(batch)}；由你决定值得精读的篇数'
                                    if requested == 'model'
                                    else f'{len(batch)}；需要至少 {min(minimum, len(batch))} 篇，按相关性排序并列出可替补的来源'
                                )
                            ),
                        ),
                    }
                ],
                Screening,
                tag=tag,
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
                    for s in batch
                ],
            )

        return optional(
            run,
            'step1.screen',
            lambda: _screen_batches(sources, evaluate)
            if getattr(run, 'context_draft', None)
            else evaluate(sources, 'step1.screen'),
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

    def fetch(selection):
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
        source.update(fetched['source'])
        library_log.extend(fetched['log'])
        return fetched['text'] if not forced or fetched['source'].get('full_text') else ''

    def read(selection, text=None):
        source = by_id[selection.source_id]
        if text is None:
            text = fetch(selection)
        if len(text) < 400:
            return {
                "source_id": source["id"],
                "title": source["title"],
                "error": "无可阅读的正文" if forced else "无可阅读的正文或摘要",
                "verified": False,
            }
        source_path = run.save(f"{_dir(round_)}/sources/{source['id']}.md", text)
        chunks = KnowledgeBase([(source_path, "literature")]).chunks
        try:
            card = _read_paper(
                run,
                "fast",
                [
                    {
                        "role": "user",
                        "content": render(
                            "card",
                            problem=goal(run),
                            question=question_text.get(selection.question_id, ""),
                            source_id=source["id"],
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

    def read_part(selection, text=None):
        path = f"{_dir(round_)}/parts/card-{selection.source_id}.json"
        if forced and prior.get('shortfall') and run.has(path) and not qualified(run.load(path)):
            run.save(path, read(selection, text))
        return _cached(run, path, lambda: read(selection, text))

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
            remaining = (
                sel
                for sel in priority.values()
                if sel.source_id not in finished
                and (prior.get('shortfall') or not run.has(f'{_dir(round_)}/parts/card-{sel.source_id}.json'))
            )
            completed = len(cards)
            ready = []
            replacing = False
            while completed < minimum:
                need = min(4, minimum - completed)
                if not ready:
                    # Only probe extra candidates after a miss. Preserve relevance order and never
                    # spend a model call on a fallback abstract or more full texts than still needed.
                    batch = list(islice(remaining, max(3, need) if replacing else need))
                    if not batch:
                        break
                    for sel, text in zip(batch, pool.map(fetch, batch)):
                        if len(text) >= 400:
                            ready.append((sel, text))
                        else:
                            read_part(sel, text)
                    replacing = len(ready) < need
                new_cards = list(pool.map(lambda pair: read_part(*pair), ready[:need]))
                del ready[:need]
                cards.extend(new_cards)
                passed = sum(1 for card in new_cards if qualified(card))
                replacing |= passed < len(new_cards)
                completed += passed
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
    valid_ids = valid_ids | materials | getattr(run, 'context_ids', frozenset())
    unknown = [e.id for e in proposal.evidence if e.id not in valid_ids]
    if unknown:
        problems.append(f"引用了不存在的证据：{unknown}")
    return problems


def normalize_overrides(proposal: Proposal, run: Run) -> Proposal:
    """Check merged proposals too, since revision fields can bypass the original diagnostic enum."""
    if proposal.diagnostics:
        from mars import diagnostics

        names = {item['name'] for item in diagnostics.catalog(run)}
        removed = [d.model_dump() for d in proposal.diagnostics if d.name not in names]
        if removed:
            proposal.diagnostics = [d for d in proposal.diagnostics if d.name in names]
            run.event(
                'diagnostics', '诊断工具越界，已去掉该诊断请求', proposal_id=proposal.id, removed=removed, repairs=0
            )
    allowed = set(run.kernel.cfg["editable_config_keys"])
    if set(proposal.training_overrides) - allowed:
        audit_proposal(
            'degraded', '去掉可编辑配置范围之外的 training_overrides', proposal.model_dump(), stage='step1.normalize'
        )
    proposal.training_overrides = {k: v for k, v in proposal.training_overrides.items() if k in allowed}
    from mars.blocks import normalize

    return normalize(run, normalize_topics(proposal, run))


def _directions(analysis):
    """Stable order for old analyses. Keep constraints and repeated mechanisms out of independent slots."""
    selected = {}
    seeds = set()
    priority = {'main': 0, 'alternative': 1}
    for d in sorted(analysis.directions, key=lambda d: priority.get(d.slot, 2)):
        seed = ''.join((d.hypothesis_seed or d.name).casefold().split())
        if d.slot in ('constraint', 'test') or d.id in selected or (seed and seed in seeds):
            continue
        selected[d.id] = d
        seeds.add(seed)
    return list(selected.values())


def _explore(index):
    return (
        '从基线最容易失败的具体输入反推缺失的能力。用最小结构变化消除原因，给出不应改善的负对照。',
        '挑战主案依赖的一个隐含前提。改变信息流或迁移异领域操作，指出主案做不到而本案能做到的输入。仅调参或增加验证不算新机制。',
        '从硬约束倒推可利用的不变量，移除一个通常认为必需的操作，说明何时等价、何时失效。',
    )[index % 3]


_CHECK_GUIDE = (
    'verification_example 优先验核心操作。更新算法代入初值算第一步，索引变换检查全覆盖或置换，勿只核对节省比例。'
    '语法示意勿照抄：保持常量 eq (x+x)/2=x（x 取 0.5、1、2、4），'
    '验证双射 perm 8 (i%2)*4+i//2（i 从 0 到 7），'
    '验证覆盖 cover 2 3 6 i+2*j（2×3 个零起始输入覆盖 0..5）。'
    '不支持符号赋值、函数和文字，不能代入则留空。'
)


def propose(run: Run, round_: int, analysis: ProblemAnalysis, cards: list[dict[str, Any]]) -> list[dict[str, Any]]:
    run.check_integrity('stage:step1.propose')
    target = f"{_dir(round_)}/proposals.json"
    if run.has(target):
        return run.load(target)
    verified_cards = [c for c in cards if c.get("verified")]
    count = int(run.contract["budget"]["proposers"])
    weak = run.llm.profile("strong")["tier"] == "weak"
    explore = policy(run)['step1_exploration']
    verify = explore and policy(run)['program_gate']
    ordered = _directions(analysis)
    if not ordered:
        raise ValueError('分析只有约束或验证步骤，请退回分析，补充可检验的机制方向')
    directions = [ordered[i % len(ordered)] for i in range(count)]
    context = _common_context(run)

    def one(index_direction: tuple[int, Any]) -> dict[str, Any]:
        index, direction = index_direction
        # Disjoint reserves let each author respond to new evidence without another selection call.
        reserves = ordered[count + (index - 1) % count :: count]
        query = f'只设计 {direction.id}「{direction.name}」{direction.hypothesis_seed}。写出核心操作、可行依据和能证伪它的读数。'
        brief = direction.model_dump()
        if explore:
            exploration = _explore(index)
            query += (
                exploration
                + '将方向种子作为对照，再构造一个有新能力的变体。淘汰等价或越界的做法，只展开胜者。用户固定实现时只探索允许的自由度。'
            )
            brief['探索任务'] = exploration
        if count > 1:
            other = directions[0 if index else 1]
            contrast = other.hypothesis_seed if other.id != direction.id else '同一机制下检验不同失效原因'
            brief['仅供比较，禁止照搬'] = contrast
            if index:
                query += f'仅作比较，勿实现：{contrast}。给一个相同输入，说明本案在哪个读数上与对照不同，为什么。'
                if reserves:
                    query += f'若等价或只增加了检查，改选 {reserves[0].id}：{reserves[0].hypothesis_seed}'
        if reserves:
            brief['备用'] = {d.id: d.hypothesis_seed for d in reserves}
        excerpts = _kb_excerpts(run, [direction.name, direction.hypothesis_seed, direction.risks], limit=10)
        topic = set(tokenize(direction.name + ' ' + direction.hypothesis_seed))
        paper = max(
            verified_cards, key=lambda c: len(topic.intersection(tokenize(c.get('mechanism', '')))), default=None
        )
        prompt = render(
            "propose",
            **context,
            # A previous reader's citation IDs are not evidence available to this author.
            analysis=analysis.model_dump(
                exclude={'directions': True, 'research_questions': True, 'history_lessons': {'__all__': {'kb_ids'}}}
            ),
            direction=brief,
            cards=[paper['id']] if paper else [],
            proposal_id=f"P{round_}{index}",
        )
        if explore:
            prompt += (
                '\n先在指定方向内比较两种实现，淘汰更接近既有方案或违反约束的一个，只交胜者。'
                '用户固定实现时不改结构。用一句话写明最接近的先例在哪种输入上失败，本案新增什么操作、付出什么代价。'
                '实现只留一条自洽路径，尽量在500字内写清操作、形状和初始化。实验用项目现有读数、同预算单变量对照和明确否定条件。'
            )
        if verify:
            prompt += '\n' + _CHECK_GUIDE
        messages = [{"role": "user", "content": prompt}]
        for correction in range(2):
            proposal = structured(
                run,
                "strong",
                messages,
                ExploratoryProposal if verify else Proposal,
                tag="step1.propose",
                round_=round_,
                subject=direction.name,
                draft=correction == 0,
                project_material_ids={entry["id"] for entry in excerpts},
                required_ids=[paper['id']] if paper else (),
                query=query,
            )
            proposal.id = f"P{round_}{index}"
            if proposal.direction_id not in {d.id for d in reserves}:
                proposal.direction_id = direction.id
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
        if verify:
            test = verify_example(proposal.model_dump())
            if 'error' in test:
                precheck.append('验算反例 ' + test['error'])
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

    capacity = int(run.llm.roles.get('strong', {}).get('concurrency', 1))
    if weak and (capacity < 2 or len(ordered) < 2):
        proposals = [saved(item) for item in enumerate(directions)]
    else:
        with ThreadPoolExecutor(max_workers=2 if weak else 4) as pool:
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
    """Only a complete review can dismiss a proposal's remaining issues as minor."""
    return (
        bool(critiques)
        and not any(c.get('status') == 'skipped' or c.get('verdict') == 'reject' for c in critiques)
        and not any(i["severity"] in ("fatal", "major") for c in critiques for i in c["issues"])
    )


def _proposal_materials(proposal, kb_context):
    return set(kb_context) | {entry["id"] for entry in proposal.get("evidence", [])}


def _regression(before, after, old_test, new_test):
    """The author cannot win by deleting a check, losing all support or hiding a counterexample."""
    if any(check not in after.get('behavior_checks', []) for check in before.get('behavior_checks', [])):
        return '修订删除或替换了原行为验收条件'
    if before.get('evidence') and not after.get('evidence'):
        return '修订丢失全部引用'
    if before.get('falsification') and not after.get('falsification', '').strip():
        return '修订删除了否定条件'
    if 'error' in new_test:
        return new_test['error']
    if 'target' in old_test and old_test['target'] != new_test.get('target'):
        return '修订移除或改变了原算例的验证目标'
    return ''


def _comparison(item):
    """Compare the actual fields of two versions, without exposing which was written last."""
    from mars.project import digest

    after = item['proposal']
    before = (item.get('debate_rounds') or [{}])[-1].get('proposal_before', item.get('original', after))
    order = 'AB' if int(digest(before)[:2], 16) % 2 else 'BA'
    versions = {'A': {}, 'B': {}}
    limits = {
        'mechanism_hypothesis': 280,
        'implementation_spec': 1100,
        'verification_example': 160,
        'falsification': 320,
        'evidence': 320,
    }
    remaining = 2500
    for key in dict.fromkeys([*limits, *after, *before]):
        if remaining <= 0:
            break
        limit = min(limits.get(key, 200), remaining)
        a, b = (str(p.get(key, '')) for p in (before, after))
        if a == b:
            if key in ('mechanism_hypothesis', 'implementation_spec'):
                versions.setdefault('共同', {})[key] = a[: min(400, limit)]
            continue
        first = next((i for i, (x, y) in enumerate(zip(a, b)) if x != y), min(len(a), len(b)))
        start = max(0, first - 100) if max(len(a), len(b)) > limit else 0
        for label, text in zip(order, (a, b)):
            versions[label][key] = text[start : start + limit]
        remaining -= limit
    return before, order, versions


def _review_revisions(run, round_, revised, elapsed):
    """One bounded peer pass over the actual revisions, before either judge sees them."""
    candidates = {}
    for item in revised:
        p = item['proposal']
        issues = [i for c in item['critiques'] for i in c['issues'] if i['severity'] in ('major', 'fatal')]
        if (
            issues
            and not item['precheck']
            and not item.get('selection')
            and item['revision_status'] in ('revised', 'field_replacement')
        ):
            candidates[p['id']] = (item, issues)
            if len(candidates) == 2:
                break
    if not candidates:
        return
    explore = policy(run)['step1_exploration']
    pairs = {pid: _comparison(item) for pid, (item, _) in candidates.items()} if explore else {}
    path = f'{_dir(round_)}/parts/revision-review.json'
    if not run.has(path):
        status = run.budget.snapshot()
        remaining = 60 * (status['limits']['step1_minutes'] - status['used']['step1_minutes'])
        if remaining <= max(30, 2 * elapsed) or run.llm.context_budget('fast') < 4096:
            return
        brief, entries = [], []
        for item, issues in candidates.values():
            p = item['proposal']
            entries.extend(evidence_table(run, round_, p, quota=500))
            brief.append(
                {
                    'id': p['id'],
                    **(
                        pairs[p['id']][2]
                        if explore
                        else {
                            'mechanism_hypothesis': p['mechanism_hypothesis'][:450],
                            'implementation_spec': p['implementation_spec'][:1500],
                            'falsification': p['falsification'][:500],
                        }
                    ),
                    '异议': [i['issue'][:160] for i in issues[:2]],
                }
            )
        if explore:
            prompt = (
                '逐案比较同一候选的 A/B 两个版本，顺序打乱。只给了变化片段和部分共同内容，勿根据长度或先后次序判断。'
                '先独立代入非单位输入，核对初始化、形状、约束和证据边界。区分异议是否成立、哪个版本真正解决且无新增矛盾。'
                '验算须对应真实方程，不能凭算例或篇幅加分。同等可行时优先能带来新能力、且有同条件判别实验和否定条件的版本。'
                'choices 中每个 id 恰一条，winner 填 A 或 B，证据不足填 tie。reason 一句具体差异或反例。'
                '只做选择，禁止另写方案，fixes 留空。\n' + json.dumps(brief, ensure_ascii=False)
            )
        else:
            prompt = (
                '独立复核实际修订稿。用最小边界例代入方程、初始化和索引，核对实现与机理。质询本身可能有误。'
                '逐案最多修一处会改变取舍的问题，优先处理可证明的矛盾，其次修正证据外推，最后才补判别实验。'
                '实验需在原有基线与方案间固定输入和预算，指出唯一变化、已有读数、竞争解释和推翻本案的结果。'
                '沿用原 id。gap 给可复核依据，old 逐字摘取字段中唯一的短句，new 给能直接替换的最小修正。'
                '修正方程或计数时，check 必须用非退化边界例代入修正后的原式，左边逐项保留运算，右边写独立预期。'
                '限数字、括号、+ - * / 和一个等号。禁止用答案等于自身代替检验。非算术修改留空。'
                '不改原机制、验收与训练配置，不加分支，不编造结果、探针、引用或阈值。'
                '已解决、证据不足或需要联动多处才能解决时跳过。fixes 可为空。\n' + json.dumps(brief, ensure_ascii=False)
            )
        try:
            result = structured(
                run,
                'fast',
                [{'role': 'user', 'content': prompt}],
                RevisionSelection if explore else RevisionReview,
                tag='step1.revise.review',
                round_=round_,
                subject=','.join(candidates),
                entries=entries,
                project_material_ids=set(),
            )
        except (RuntimeError, ValueError, OSError) as error:
            if isinstance(error, ModelStopped) and not isinstance(error, StageBudgetExhausted):
                raise
            degraded(run, 'step1.revise.review', error, '复核未完成，保留修订稿')
            result = RevisionReview()
        run.save(path, result.model_dump())
    review = RevisionSelection.model_validate(run.load(path))
    votes = Counter(choice.proposal_id for choice in review.choices)
    for choice in review.choices:
        pid = choice.proposal_id
        if pid not in pairs or votes[pid] != 1:
            continue
        item, _ = candidates[pid]
        before, order, _ = pairs[pid]
        if before == item['proposal']:
            continue
        keep = choice.winner in (order[0], 'tie')
        item['selection'] = {
            'selected': 'before' if keep else 'after',
            'reason': choice.reason,
            'before': order[0],
            'source': 'review',
        }
        if keep:
            item.update(proposal=before, revision_status='rolled_back', revision_reason=choice.reason, rebuttals=[])
    # Legacy receipts may contain a narrow correction instead of a vote. Never patch a chosen version.
    seen = set()
    for fix in review.fixes:
        pid = fix.proposal_id
        if pid in seen or pid not in candidates or pid in votes:
            continue
        seen.add(pid)
        item, _ = candidates[pid]
        p = item['proposal']
        try:
            patch = Revision(edits=[fix.model_dump(include={'field', 'old', 'new'})])
            candidate = patch.apply(p)
            # A valid numeric example cannot certify an equation or an implementation.
            # Leave substantive changes to the author. Only a test clarification can be applied here.
            if fix.field == 'falsification':
                item['proposal'] = candidate.model_dump()
            else:
                item['review_concern'] = fix.field
            item['review_gap'] = fix.gap
        except ValueError:
            run.event('step1', '复核补丁未能唯一匹配，保留修订稿', proposal_id=pid)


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
    explore = policy(run)['step1_exploration']
    verify = explore and policy(run)['program_gate']
    retrieved = {item["proposal"]["id"]: item.get("kb_context", []) for item in proposals}
    ids = list(current)
    history: dict[str, list[dict[str, Any]]] = {pid: [] for pid in ids}
    open_ids = list(ids)

    def previous_issues(pid):
        return [
            {
                "round": h["round"],
                "issues": [i for c in h["critiques"] for i in c["issues"]],
                "rebuttals": h["rebuttals"],
            }
            for h in history[pid]
        ]

    def critique(proposal, role, peer=None, *, both=False):
        proposal_ref, proposal_entry = transfer(run, "proposal", proposal)
        previous = previous_issues(proposal['id'])
        peer_ref, peer_entry = transfer(run, 'proposal', peer) if peer else ({}, None)
        if both:
            previous = {proposal['id']: previous, peer['id']: previous_issues(peer['id'])}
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
                if o["id"] != proposal["id"] and o is not peer
            ],
        )
        materials = _proposal_materials(proposal, retrieved[proposal["id"]])
        if peer:
            materials.update(_proposal_materials(peer, retrieved[peer["id"]]))
            if both:
                prompt += (
                    f"\n双向对照。reviews 分别包含 {proposal['id']}、{peer['id']} 各一份，按 proposal_id 归属意见。"
                    "先核对两案是否等价，若等价只要求替代案调整。每案仅写最能改变取舍的 1–2 项分歧和判别实验，"
                    "每项不超过两句，无问题则 issues 留空。"
                )
        reviewer = ("judge" if "judge" in run.llm.roles else "strong") if role == "reviewer" else "fast"
        entries = [proposal_entry]
        if peer:
            entries.append(peer_entry)
        else:
            entries.extend(evidence_table(run, round_, proposal, quota=800))
            if explore:
                prompt += (
                    '\n只报最影响成败的两项问题。独立按原式复算边界例，核对初值、分母、维度与索引。'
                    '若创新仅是复述方向或换名，指出一个能区分机制的输入，要求在原预算内修正。不要奖励篇幅。'
                )
        result = optional(
            run,
            f'step1.critique.{proposal["id"]}.{role}',
            lambda: structured(
                run,
                reviewer,
                [{"role": "user", "content": prompt}],
                PeerComparison if both else Critique,
                tag=f"step1.critique.{role}",
                project_material_ids=materials,
                required_ids=_proposal_materials(proposal, ()) | (_proposal_materials(peer, ()) if peer else set()),
                entries=entries,
                memory_options=memory_options(proposal),
                subject=proposal['title'],
            ),
            lambda: None,
            '此提案的补充质询未完成，继续评审',
        )
        if both:
            if result is not None and {c.proposal_id for c in result.reviews} == {proposal['id'], peer['id']}:
                return [{'role': role, **c.model_dump()} for c in result.reviews]
            if result is not None:
                run.event('step1', '同行返回的提案编号不匹配，逐案重试', status='degraded')
                return [critique(proposal, role, peer), critique(peer, role, proposal)]
            return [skipped(p, role) for p in (proposal, peer)]
        if result is None:
            return skipped(proposal, role)
        result.proposal_id = proposal["id"]
        return {"role": role, **result.model_dump()}

    def skipped(proposal, role):
        return {
            'role': role,
            'proposal_id': proposal['id'],
            'strengths': [],
            'issues': [],
            'verdict': 'revise',
            'status': 'skipped',
        }

    def revise(item: tuple[dict[str, Any], list[dict[str, Any]]]) -> dict[str, Any]:
        with tracking(run, round_, item[0]['id'], item[0]):
            return revise_tracked(item)

    def revise_tracked(item):
        proposal, mine = item
        if _settled(mine) and all(c['issues'] or c.get('verdict') == 'accept' for c in mine):
            return {'proposal': proposal, 'rebuttals': [], 'revision_status': 'unchanged'}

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
            if verify and 'error' in (test := verify_example(value.model_dump())):
                # Deterministic arithmetic errors must not trigger transport retries on the fallback.
                raise ValueError(
                    f"修正 implementation_spec 与 verification_example，{test['expression']}，{test['error']}",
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
        if verify:
            prompt += (
                '\n修正实现时同步更新 verification_example。已有可执行算例须保留验算目标与范围，禁止删检查或改预期。'
                '字段只写可代入的数字算式，不写实验步骤或变量赋值。无关字段不输出。'
            )
        try:
            revision = structured(
                run,
                "strong",
                [{"role": "user", "content": prompt}],
                Revision.for_proposal(proposal),
                tag="step1.revise",
                project_material_ids=_proposal_materials(proposal, retrieved[proposal["id"]]),
                required_ids=_proposal_materials(proposal, ()),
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
                mentioned = set(re.findall(r'[a-z_]+', str(error)))
                fields = {key: value for key, value in proposal.items() if key in mentioned}
                correction = (
                    '局部补丁无法应用，请只返回 fields（需修改字段的完整新值）与 rebuttals，不要输出 old。'
                    '省略未变字段，保留原验收与训练配置，不输出 behavior_checks 或未声明的诊断。具体错误：'
                    + str(error)
                    + '\n当前完整原文见上下文条目 '
                    + proposal_entry.id
                    + ('\n报错字段原值：' + json.dumps(fields, ensure_ascii=False) if fields else '')
                )

                def replace():
                    result = structured(
                        run,
                        'strong',
                        [{'role': 'user', 'content': prompt}, {'role': 'user', 'content': correction}],
                        Revision.replacement_schema(proposal),
                        tag='step1.revise.replace',
                        project_material_ids=_proposal_materials(proposal, retrieved[proposal["id"]]),
                        required_ids=_proposal_materials(proposal, ()),
                        entries=[proposal_entry, critique_entry],
                        memory_options=memory_options(proposal),
                    )
                    checked(proposal_type(proposal).model_validate({**proposal, **result.fields}))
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
            revised = proposal_type(proposal).model_validate({**proposal, **replacement.fields})
            rebuttals = [r.model_dump() for r in replacement.rebuttals]
            status = 'field_replacement'
        normalize_overrides(revised, run)
        return {"rebuttals": rebuttals, "proposal": revised.model_dump(), 'revision_status': status}

    for k in range(1, rounds + 1):
        if not open_ids:
            break
        started = time.monotonic()
        suffix = "" if k == 1 else f"_r{k}"  # round 1 keeps the original file name; saved rounds are replayed on resume
        critique_path = f"{_dir(round_)}/critiques{suffix}.json"
        revision_path = f"{_dir(round_)}/revisions{suffix}.json"
        parts = f"{_dir(round_)}/parts"
        mine = {pid: [] for pid in open_ids}
        checks = {pid: verify_example(current[pid]) if verify else {} for pid in open_ids}
        # All readers see the same version until every revision has finished.
        jobs = {}
        with ThreadPoolExecutor(max_workers=3) as pool:

            def ready(pid):
                mine[pid].sort(key=lambda c: c['role'] != 'reviewer')
                test = checks[pid]
                if 'error' in test and not any(c['role'] == 'program' for c in mine[pid]):
                    issue = {
                        'severity': 'major',
                        'criterion': test.get('source', 'verification_example'),
                        'issue': f"{test['expression']} 验算失败，{test['error']}",
                        'required_fix': '修正实现与算式，保留验算目标和范围',
                    }
                    mine[pid].append({'role': 'program', **Critique(proposal_id=pid, issues=[issue]).model_dump()})
                if not run.has(revision_path):
                    jobs[pid] = pool.submit(
                        _cached, run, f"{parts}/revision-{pid}-{k}.json", lambda: revise((current[pid], mine[pid]))
                    )

            if run.has(critique_path):
                for c in run.load(critique_path):
                    mine[c['proposal_id']].append(c)
                for pid in open_ids:
                    ready(pid)
            else:
                futures = []
                joint = len(ids) == len(open_ids) == 2 and not any(
                    run.has(f'{parts}/critique-{pid}-peer-{k}.json') for pid in ids
                )
                if joint:
                    futures.append(
                        pool.submit(
                            _cached,
                            run,
                            f'{parts}/comparison-{k}.json',
                            lambda: critique(current[ids[0]], 'peer', current[ids[1]], both=True),
                        )
                    )
                for pid in open_ids:
                    futures.append(
                        pool.submit(
                            _cached,
                            run,
                            f'{parts}/critique-{pid}-reviewer-{k}.json',
                            lambda pid=pid: critique(current[pid], 'reviewer'),
                        )
                    )
                    if len(ids) > 1 and not joint:
                        other = max((p for p in ids if p != pid), key=lambda p: _similarity(current[pid], current[p]))
                        futures.append(
                            pool.submit(
                                _cached,
                                run,
                                f'{parts}/critique-{pid}-peer-{k}.json',
                                lambda pid=pid, other=other: critique(current[pid], 'peer', current[other]),
                            )
                        )
                for future in as_completed(futures):
                    result = future.result()
                    for c in result if isinstance(result, list) else [result]:
                        pid = c['proposal_id']
                        mine[pid].append(c)
                        if len(mine[pid]) == min(len(ids), 2):
                            ready(pid)
                critiques = [c for pid in open_ids for c in mine[pid]]
                run.save(critique_path, critiques)
                run.event("step1", f"辩论第 {k} 轮：{len(critiques)} 份质询，{len(open_ids)} 个提案在辩论")
            revisions = _cached(run, revision_path, lambda: {pid: jobs[pid].result() for pid in open_ids})
        for pid in open_ids:
            before, after = current[pid], revisions[pid]["proposal"]
            selection = {}
            reason = ''
            if explore and before != after:
                updated = verify_example(after) if verify else {}
                # Some authors wrap the unchanged equation in prose. Restore only a verbatim,
                # delimited expression, never a changed target or a substring of another expression.
                if 'unverified' in updated and 'cases' in checks[pid]:
                    old = checks[pid]['expression']
                    expr = re.escape(old.removeprefix('eq '))
                    if re.search(rf'(?:^|[\s：，；]){expr}(?:$|[\s，；。])', after['verification_example']):
                        after = {**after, 'verification_example': old}
                        updated = checks[pid]
                reason = _regression(before, after, checks[pid], updated)
                if reason:
                    selection = {'source': 'program', 'selected': 'before', 'reason': reason}
                elif 'error' in checks[pid] or _check_proposal(Proposal.model_validate(before), run, valid):
                    selection = {'source': 'program', 'selected': 'after', 'reason': '旧版存在验算或预检问题，禁止回退'}
            history[pid].append(
                {
                    "round": k,
                    "proposal_before": current[pid],
                    "critiques": mine[pid],
                    "rebuttals": revisions[pid]["rebuttals"],
                    "settled": _settled(mine[pid]),
                    'revision_status': 'rolled_back' if reason else revisions[pid].get('revision_status', 'revised'),
                    'reason': reason or revisions[pid].get('reason', ''),
                    **({'selection': selection} if selection else {}),
                }
            )
            current[pid] = before if reason else after
        settled = [pid for pid in open_ids if history[pid][-1]["settled"]]
        open_ids = [pid for pid in open_ids if pid not in settled]
        run.event("step1", f"答辩与修订第 {k} 轮完成" + (f"：{settled} 已无致命/重要问题，结束辩论" if settled else ""))
        if k < rounds and open_ids and not run.has(f'{_dir(round_)}/critiques_r{k + 1}.json'):
            status = run.budget.snapshot()
            remaining = 60 * (status['limits']['step1_minutes'] - status['used']['step1_minutes'])
            # Use this round as a local estimate. Leave one comparable window for review.
            if remaining <= 2 * (time.monotonic() - started):
                run.event('step1', '剩余时间优先用于评审，跳过追加辩论', remaining_seconds=max(0, remaining))
                break
    revised = []
    for p in proposals:
        pid, last = p["proposal"]["id"], history[p["proposal"]["id"]][-1]
        revised.append(
            {
                "original": p["proposal"],
                "kb_context": retrieved[pid],
                "critiques": last["critiques"],
                "rebuttals": [] if last['revision_status'] == 'rolled_back' else last["rebuttals"],
                "proposal": current[pid],
                "precheck": _check_proposal(Proposal.model_validate(current[pid]), run, valid),
                "settled": last["settled"],
                "debate_rounds": history[pid],
                'revision_status': last['revision_status'],
                'revision_reason': last['reason'],
                **({'selection': last['selection']} if 'selection' in last else {}),
            }
        )
    if open_ids and k == rounds:
        _review_revisions(run, round_, revised, time.monotonic() - started)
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
            item["proposal"]["id"]: item.get("kb_context", []) for item in run.load(f"{_dir(round_)}/proposals.json")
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
                        proposal_type(original),
                        tag='step1.memory.revise',
                        project_material_ids=_proposal_materials(original, item.get('kb_context', [])),
                        required_ids=_proposal_materials(original, ()),
                        entries=[entry],
                        memory_options=memory_options(original),
                    ),
                    lambda: None,
                    '条件差异未补全，交由评审显式裁决',
                )
                if replacement is not None:
                    replacement.id = pid
                    try:
                        candidate = normalize_overrides(replacement, run).model_dump()
                        if 'verification_example' not in original or not _regression(
                            original, candidate, verify_example(original), verify_example(candidate)
                        ):
                            item['proposal'] = candidate
                    except ValueError:
                        item['proposal'] = original
                run.save(correction_path, item['proposal'])
            check = proposal_check(run, item['proposal'])
        item['memory_check'] = check
    for item in revised:  # re-derive prechecks with the current rules; debate.json stays as the debate wrote it
        proposal = normalize_overrides(proposal_type(item["proposal"]).model_validate(item["proposal"]), run)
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

    if run.has(target):
        forecast(run, round_, revised)
        if run.has(f'{_dir(round_)}/judgements.json'):
            return rank(run, round_, revised, run.load(f'{_dir(round_)}/judgements.json'))
        return rank(run, round_, revised, {})
    proposals = [r["proposal"] for r in revised]
    debates = [
        {
            "id": r["proposal"]["id"],
            "memory_check": r.get('memory_check'),
            "unresolved_fatal": [i["issue"] for c in r["critiques"] for i in c["issues"] if i["severity"] == "fatal"],
            "major": [i['issue'][:180] for c in r["critiques"] for i in c["issues"] if i["severity"] == "major"][:3],
            **({'review_gap': r['review_gap']} if r.get('review_gap') else {}),
            **({'unapplied_concern': r['review_concern']} if r.get('review_concern') else {}),
            "rebuttals": r["rebuttals"],
        }
        for r in revised
    ]
    judgements = run.load(f"{_dir(round_)}/judgements.json") if run.has(f"{_dir(round_)}/judgements.json") else {}
    roles = ('judge',) if 'judge' in run.llm.roles else ('strong', 'fast')
    compact = any(run.llm.context_budget(role) < 4096 for role in roles)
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
            card=(
                f"{p['mechanism_hypothesis'][:76]}\n约束 {p['constraints_argument'][:54]}\n"
                f"证据 {[ref['id'] for ref in p['evidence']]}\n实验 {p.get('falsification', '')[-96:]}"
                + (f"\n致命 {str(d['unresolved_fatal'])[:100]}" if d['unresolved_fatal'] else '')
                + (f"\n历史冲突 {d['memory_check']}" if not (d['memory_check'] or {}).get('allowed', True) else '')
            )
            if compact
            else (
                f"{p['one_sentence'][:120]}\n机理 {p['mechanism_hypothesis'][:120]}\n"
                f"资源 {p['resource_estimate'][:160]}\n约束 {p['constraints_argument'][:160]}\n"
                f"证据 {[ref['id'] for ref in p['evidence']]}\n致命意见 {d['unresolved_fatal']}\n"
                f"实验与否定条件 {p.get('falsification', '')[-280:]}\n"
                f"重大异议 {str(d['major'])[:140]}\n答辩 {str(d['rebuttals'])[:120]}"
                + (f"\n历史冲突 {d['memory_check']}" if not (d['memory_check'] or {}).get('allowed', True) else '')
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
    materials = {ref for item in revised for ref in _proposal_materials(item["proposal"], item.get("kb_context", []))}
    # Legacy calls predate reviewer checkpoints. Match the original, uncompressed prompt exactly.
    missing = {f'step1.judge.{role}': role for role in roles if role not in judgements}
    legacy = getattr(run, 'context_policy', 'legacy') == 'legacy'
    if missing and legacy:
        from mars.llm import extract_json
        from mars.observability import logged_prompt
        from mars.store import records

        full_prompt = None
        for _, call in records(run.run_dir / 'llm_calls.jsonl'):
            role = missing.get(call.get('tag'))
            if not role or not call.get('ok'):
                continue
            if full_prompt is None:
                full_prompt = render_template('judge', **context, proposals=proposals, debates=debates)
            if any(str(m.get('content', '')).startswith(full_prompt) for m in logged_prompt(run.run_dir, call)):
                try:
                    judgements[role] = Judgement.model_validate(extract_json(call['output'])).model_dump()
                except (ValueError, KeyError):
                    continue

    def judge_prompt(role):
        if not legacy and run.llm.context_budget(role) < 4096:
            from mars.readings import baseline_prompt

            facts = context['baseline_facts']
            # Only remove exact repeats of complete check readings, including thresholds and direction.
            checks = json.dumps(facts['checks'], sort_keys=True)
            readings = [
                row
                for row in facts['readings']
                if row.get('dataset')
                or json.dumps({k: v for k, v in row.items() if k not in ('dataset', 'stage')}, sort_keys=True)
                not in checks
            ]
            return (
                '逐案按创新、证据、可行性、机理、历史差异各打 1–10 整数分并说明。'
                '核对原致命意见，fatal_verdict 用 resolved、conflict 或 test，无则留空。'
                'experiment 按同条件对照、可测读数和否定条件的可执行性打分。历史冲突须裁决。\n'
                + context['domain']
                + '\n'
                + context['lessons']
                + '\n基线\n'
                + baseline_prompt({**facts, 'readings': readings})
            )
        return render(
            "judge",
            **context,
            proposals=[{"id": p['id'], "entry": f"judge:{p['id']}"} for p in proposals],
            debates="见对应方案上下文条目",
        )

    for role in roles:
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
                        [{"role": "user", "content": judge_prompt(role)}],
                        Judgement,
                        tag=f"step1.judge.{role}",
                        project_material_ids=materials,
                        required_ids={ref for p in proposals for ref in _proposal_materials(p, ())},
                        entries=panels,
                    ),
                )
            )
        except (StructuredOutputError, ModelUnavailable, StageBudgetExhausted) as error:
            degraded(run, f'step1.judge.{role}', error, '此评审未完成，使用已有分数；无分数时按预检和原顺序排序')
            result = Judgement(scores=[])
        judgements[role] = result.model_dump()
        run.save(f"{_dir(round_)}/judgements.json", judgements)
    # Preserve the review budget. Forecasts remain blind to scores and precede any pretest.
    forecast(run, round_, revised)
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
                dimensions = {c: getattr(score, c) for c in CRITERIA}
                if getattr(score, 'experiment', None) is not None:
                    dimensions['experiment'] = score.experiment
                scores[score.proposal_id].append(sum(dimensions.values()) / len(dimensions))
                reviewers[score.proposal_id].append(
                    {
                        'reviewer': role,
                        'score': scores[score.proposal_id][-1],
                        'raw': {'proposal_id': score.proposal_id, **dimensions},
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
                "judge_scores": values if any(values) else [],
                'reviewer_scores': reviewers[pid] or prior.get(pid, {}).get('reviewer_scores', []),
                'review_disagreement': max(values) - min(values) > float(policy(run)['review_disagreement_threshold']),
                "precheck": item["precheck"],
                'ranking_status': 'reviewed'
                if scores.get(pid)
                else prior.get(pid, {}).get('ranking_status', 'legacy' if any(values) else 'default_order'),
                'revision_status': item.get('revision_status', 'unchanged'),
            }
        )
    for row in ranking:
        item = next(item for item in revised if item['proposal']['id'] == row['id'])
        # A revision may add checks. Replacing the original acceptance criteria needs explicit review.
        original = (item.get('original') or {}).get('behavior_checks', [])
        checks = item['proposal'].get('behavior_checks', [])
        if any(check not in checks for check in original):
            problem = '修订删除或替换了原行为验收条件，需核对后选择'
            if problem not in row['precheck']:
                row['precheck'] = [*row['precheck'], problem]
        rulings = [
            score
            for judgement in judgements.values()
            for score in judgement.get('scores', [])
            if score.get('proposal_id') == row['id']
        ]
        if any(i['severity'] == 'fatal' for c in item.get('critiques', []) for i in c['issues']):
            verdicts = [score.get('fatal_verdict', '') for score in rulings]
            row['fatal_verdicts'] = verdicts
            if verdicts and all(v == 'conflict' for v in verdicts):
                problem = '评审确认修订后仍有致命冲突'
                if problem not in row['precheck']:
                    row['precheck'] = [*row['precheck'], problem]
            elif 'conflict' in verdicts:
                row['review_disagreement'] = True
        if not item.get('memory_check', {}).get('allowed', True):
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
    selected = default_selection(ranking, revised, int(run.contract['budget']['routes']))
    for row in ranking:
        row['selected_by_default'] = row['id'] in selected
    run.save(f"{_dir(round_)}/judgements.json", judgements)
    run.save(f'{_dir(round_)}/ranking.json', ranking)
    if judgements:
        missing = [row['id'] for row in ranking if not row['precheck'] and not scores[row['id']]]
        automatic(
            run,
            'ranking',
            'model',
            'pass' if any(scores.values()) and not missing else 'return',
            json.dumps(judgements, ensure_ascii=False),
            unscored=missing,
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
    if routes <= 1:
        return eligible[:routes]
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
    chosen.extend(pid for pid in eligible if pid not in chosen)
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
    if approved_ids is not None and (
        not approved_ids
        or len(set(approved_ids)) != len(approved_ids)
        or any(pid not in {r["id"] for r in ranking} for pid in approved_ids)
    ):
        raise ValueError("人工确认只能包含当前轮次中不重复的方案 ID")
    chosen = approved_ids or default_selection(ranking, revised, routes)
    tests_path = f'{_dir(round_)}/pretest.json'
    tests = {item['id']: item for item in run.load(tests_path).get('items', [])} if run.has(tests_path) else {}
    packages = []
    for pid in chosen:
        item = next(r for r in revised if r["proposal"]["id"] == pid)
        row = next(r for r in ranking if r['id'] == pid)
        packages.append(
            {
                "id": pid,
                "round": round_,
                "proposal": item["proposal"],
                "rebuttals": item["rebuttals"],
                "critiques": item["critiques"],
                "score": row['score'],
                'ranking_status': row.get('ranking_status'),
                'manual_override': bool(approved_ids is not None and row['precheck']),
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
                "review_ref": transfer(run, "review", row)[0],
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
        score = '未评分' if package['ranking_status'] == 'default_order' else f"评分 {package['score']}"
        lines += [
            f"## {p['id']} {p['title']}（{score}）",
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
    valid = {c["id"] for c in run.kb.chunks} | getattr(run, 'context_ids', frozenset())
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
        score = '未评分' if r.get('ranking_status') == 'default_order' else r['score']
        rows.append(f"{r['id']} [{score}] {p['title']} — {p['one_sentence']}（预检：{flags}）")
    return "\n".join(rows)
