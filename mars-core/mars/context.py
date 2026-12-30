"""Typed context packing with lazy model summaries and explicit precision receipts."""

from __future__ import annotations

import json
import logging
import sqlite3
import re
import uuid
import hashlib
import os
import tempfile
from dataclasses import dataclass, field, replace
from functools import lru_cache
from pathlib import Path
from typing import Any

from pydantic import BaseModel, field_validator

from mars.knowledge import KnowledgeBase
from mars.store import Store, records
from mars.project import digest
from mars.model_errors import ModelConfigurationError

FIXED = ("contract", "frontier", "parent_card", "user_note", "gate_feedback")
KINDS = (
    *FIXED,
    "family_history",
    "failed_attempt",
    "insight",
    "pending_insight",
    "skill",
    "project_material",
    "literature",
    "current_evidence",
    "negative_index",
    "evidence_table",
    "memory_library_core",
    "memory_library_stage",
    "memory_library_card",
)
LABELS = {
    "pending_insight": "待复核经验（旧条件下得到）",
    "insight": "有效经验",
    **{kind: '记忆库' for kind in ('memory_library_core', 'memory_library_stage', 'memory_library_card')},
}


def dump(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)


def tokens(text: str) -> int:
    # A byte upper bound avoids downloading tokenizers and undercounting mixed-language prompts.
    return len(text.encode("utf-8"))


@lru_cache(maxsize=1)
def _encoding():
    """Reuse a verified local vocabulary without downloading resources on an offline installation."""
    cache_dir = os.environ.get(
        'TIKTOKEN_CACHE_DIR', os.environ.get('DATA_GYM_CACHE_DIR', str(Path(tempfile.gettempdir()) / 'data-gym-cache'))
    )
    if not cache_dir:
        return None
    url = 'https://openaipublic.blob.core.windows.net/encodings/cl100k_base.tiktoken'
    path = Path(cache_dir) / hashlib.sha1(url.encode()).hexdigest()
    expected = '223921b76ee99bde995b7ff738513eef100fb51d18c93597a113bcffe865b2a7'
    try:
        if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != expected:
            return None
        import tiktoken  # supplied by the existing model-client dependency

        return tiktoken.get_encoding('cl100k_base')
    except (OSError, ValueError, ImportError):
        return None


def call_tokens(text: str) -> int:
    if tokens(text) > 65536:
        return tokens(text)
    encoding = _encoding()
    estimate = (
        len(encoding.encode(text, disallowed_special=()))
        if encoding
        else sum((len(piece.encode('utf-8')) + 1) // 2 for piece in re.findall(r'[A-Za-z0-9_]+|[^\s]', text))
    )
    return max(estimate, (tokens(text) + 2) // 3)


@dataclass(frozen=True)
class Entry:
    id: str
    kind: str
    full: str
    card: str = ""
    index: str = ""
    source: str = ""
    strength: float = 1.0
    recency: float = 1.0
    family: str = ""
    failed: bool = False
    required: bool = False
    references: tuple = ()
    priority: str = ""
    metadata: dict = field(default_factory=dict)
    precision: str = 'full'
    label: str = ''
    summary_limit: int = 0

    @property
    def tier(self):
        return self.priority or ("must" if self.required or self.kind in FIXED else "should")

    def forms(self):
        if self.precision == 'card':
            forms = (("card", self.card or self.full), ("index", self.index or self.id))
            return forms[:1] if self.tier == 'must' else forms
        if self.tier == "must":
            return (("full", self.full),)
        return (
            ("full", self.full),
            ("card", self.card or self.index),
            ("index", " ".join((self.index or self.id).splitlines())),
        )

    def render(self, value: str) -> str:
        return f"[{self.label or LABELS.get(self.kind, self.kind)} {self.id}]\n{value}\n路径: {self.source}\n"


class ContextBudgetExceeded(ModelConfigurationError, ValueError):
    status_code, code = 413, 'context_length_exceeded'


def assemble(
    entries: list[Entry],
    budget: int,
    *,
    query: str = "",
    family: str = "",
    reserve: int = 0,
    measure=tokens,
    summarize=None,
) -> dict:
    """Required facts are indivisible; preferred material precedes optional material."""
    if budget < 1 or reserve < 0 or reserve > budget:
        raise ContextBudgetExceeded(
            "当前指令或输出格式超过模型上下文预算，请缩短指令或必带 Skill，或体检并配置更大上下文的模型"
        )
    if len({e.id for e in entries}) != len(entries) or any(
        e.kind not in KINDS or e.tier not in {"must", "should", "may"} for e in entries
    ):
        raise ValueError("上下文条目类型或 ID 无效")
    kb = KnowledgeBase([], [{"source": e.id, "title": e.id, "text": e.full} for e in entries])
    scores = {x["source"]: x["score"] for x in kb.search(query, k=len(entries))}
    fixed = sorted(
        (e for e in entries if e.tier == "must"),
        key=lambda e: (
            FIXED.index(e.kind) if e.kind in FIXED else len(FIXED),
            e.recency if e.kind == "user_note" else 0,
            e.id,
        ),
    )
    optional = sorted(
        (e for e in entries if e not in fixed),
        key=lambda e: (
            1 if e.tier == "may" else 0,
            0 if e.kind == 'memory_library_stage' else 1,
            e.metadata.get('export_order', 0) if e.kind == 'memory_library_stage' else 0,
            0 if e.kind == "failed_attempt" and e.family == family and family else 1,
            -scores.get(e.id, 0) * e.strength * e.recency,
            e.id,
        ),
    )
    minimum = sum(measure(e.render(e.forms()[-1][1])) for e in fixed)
    if reserve + minimum > budget:
        raise ContextBudgetExceeded("固定上下文超过模型预算；请缩短约定、批注或必带 Skill")
    used, selected, dropped, text, downgraded = reserve, [], [], [], []
    for e in [*fixed, *optional]:
        is_fixed = e in fixed
        if is_fixed:
            minimum -= measure(e.render(e.forms()[-1][1]))
        available = budget - used - minimum
        summary_info = {}
        for precision, value in e.forms():
            if precision == 'card' and e.summary_limit:
                from mars.context_summary import head

                minimum_summary = '此段已降为摘要 / Reduced to summary\n' + 'x' * min(32, e.summary_limit, len(e.full))
                if measure(e.render(minimum_summary)) > available:
                    precision, value, summary_info = head(e, '本次上下文放不下最短摘要与条目路径开销，未调用摘要模型')
                else:
                    precision, value, summary_info = summarize(e) if summarize else head(e, '未提供摘要模型')
            if not value.strip():
                continue
            payload_chars = len(value)
            if precision != "full" and (e.tier == "should" or e.summary_limit):
                value = (
                    '程序截取开头 / Program head excerpt\n'
                    if summary_info.get('summarizer') == 'program:head' and precision == 'card'
                    else '索引 / Index only\n'
                    if e.summary_limit and precision == 'index'
                    else "此段已降为摘要 / Reduced to summary\n"
                ) + value
            rendered = e.render(value)
            cost = measure(rendered)
            if cost <= available:
                selected.append(
                    {
                        "id": e.id,
                        "kind": e.kind,
                        "tokens": cost,
                        "source": e.source,
                        "priority": e.tier,
                        "score": scores.get(e.id, 0) * e.strength * e.recency,
                        'references': list(e.references),
                        **{k: v for k, v in e.metadata.items() if k not in {'comparison_text', 'topics'}},
                        'content': value,
                        'original_chars': len(e.full),
                        'summary_chars': payload_chars if precision in ('summary', 'card') else 0,
                        'summarizer': '',
                        'summary_cached': False,
                        'summary_path': '',
                        **summary_info,
                        'precision': precision,
                    }
                )
                text.append(rendered)
                used += cost
                if precision != "full":
                    if e.precision == 'card':
                        downgraded.append(
                            {
                                'id': e.id,
                                'from': 'full',
                                'to': 'card',
                                'reason': 'deduplication' if e.metadata.get('deduplicated') else 'export',
                            }
                        )
                    if precision != e.precision:
                        downgraded.append({'id': e.id, 'from': e.precision, 'to': precision, 'reason': 'budget'})
                break
        else:
            dropped.append(
                {
                    "id": e.id,
                    "kind": e.kind,
                    "priority": e.tier,
                    "reason": "budget",
                    "source": e.source,
                    **{k: v for k, v in e.metadata.items() if k not in {'comparison_text', 'topics'}},
                    'original_chars': len(e.full),
                    'summary_chars': 0,
                    'summarizer': '',
                    'summary_cached': False,
                    'summary_path': '',
                    **summary_info,
                    'precision': 'dropped',
                }
            )
    return {
        "text": "".join(text),
        "budget": budget,
        "tokens": used,
        "reserved_tokens": reserve,
        "accounting": "utf8_byte_upper_bound",
        "entries": selected,
        "dropped": dropped,
        "downgraded": downgraded,
    }


def collect(
    project_root: Path,
    *,
    run=None,
    family: str = "",
    parent: str | list[str] = "",
    fixed_only: bool = False,
    query: str = "",
    project_material_ids: set[str] | None = None,
) -> list[Entry]:
    if run and getattr(getattr(run, "kernel", None), "context", None):
        from mars.insights import refresh_conditions

        refresh_conditions(run.kernel.context)
    store = Store(project_root)
    contract = run.contract if run else {}
    entries = [
        Entry(
            "contract",
            "contract",
            dump(contract),
            index="研究约定: " + str(contract.get("objective", "")),
            required=True,
        )
    ]
    from mars_memory.integration import prompt_material

    memory_index, memory_records = prompt_material(project_root)
    from mars_memory.service import snapshot

    current_epoch, negatives = '', []
    try:
        with snapshot(project_root) as (db, _):
            from mars_memory.database import get_meta

            current_epoch = get_meta(db, 'epoch', '')
            negatives = [
                {
                    "reference": row["object_id"],
                    "condition": json.loads(row["payload"]).get("condition_fingerprint", ""),
                }
                for row in db.execute(
                    "SELECT e.object_id,r.payload FROM entity_heads e JOIN records r ON r.id=e.record_id "
                    "WHERE e.kind='refutation' AND e.status='refuted' ORDER BY e.object_id"
                )
                if json.loads(row['payload']).get('evidence_level') == 3
            ]
    except (OSError, ValueError, RuntimeError, sqlite3.Error) as error:
        logging.getLogger(__name__).warning('记忆否定索引暂不可用：%s', error)
        entries.append(
            Entry(
                'memory:negative-status',
                'negative_index',
                '记忆否定索引不可用；已有原始记录保留，新增提案须先恢复索引。',
                required=True,
            )
        )
    if negatives:
        entries.append(
            Entry(
                'memory:negatives', 'negative_index', dump(negatives), source='runs/memory/memory.sqlite', required=True
            )
        )
    memory_cards = {key: item["card"] for key, item in memory_records.items() if item["active"]}
    parents = {p.removeprefix("cand/") for p in ([parent] if isinstance(parent, str) and parent else parent or [])}
    if not fixed_only:
        entries.append(
            Entry(
                'memory:index',
                'family_history',
                memory_index,
                card=memory_index,
                index=memory_index,
                source='runs/memory/memory.sqlite#index',
                required=True,
            )
        )
    candidates = [
        c
        for c in store.rows("candidates", limit=10000)
        if c["id"] not in memory_records or c["id"] in memory_cards or c["id"] in parents
    ]
    frontier = [c for c in candidates if c["frontier"] and (not run or c["details"].get("run") == run.run_dir.name)]
    experiments = store.rows(limit=10000)
    by_candidate: dict[str, list[dict]] = {}
    for experiment in experiments:
        by_candidate.setdefault(experiment["candidate_id"], []).append(experiment)
        if not fixed_only and not experiment["candidate_id"]:
            entries.append(
                Entry(
                    "experiment:" + experiment["id"],
                    "family_history",
                    memory_cards.get("evaluation:" + experiment["id"], experiment["status"]),
                    card=experiment["status"],
                    index=experiment["id"],
                    source=experiment["artifact_dir"],
                    strength=1 if experiment["external_import"] else 2,
                )
            )
    entries.append(
        Entry(
            "frontier",
            "frontier",
            dump(
                [
                    {"id": c["id"], "family": c["family"], "card": memory_cards.get(c["id"], c["summary"])}
                    for c in frontier
                ]
            ),
            card=dump([{k: c[k] for k in ("id", "family", "summary")} for c in frontier]),
            index="前沿: " + ", ".join(c["id"] for c in frontier),
            source="runs/mars.db#candidates",
        )
    )
    recent = sorted(
        candidates, key=lambda c: (max((e["created"] for e in by_candidate.get(c["id"], [])), default=0), c["id"])
    )
    recency = {c["id"]: 1 + pos / max(1, len(recent)) for pos, c in enumerate(recent)}
    for c in candidates:
        details = c["details"]
        current_family = c["family"] or details.get("route", "")
        failed = (
            details.get("decision") in ("refuted", "stop")
            or bool(details.get("stopped_at"))
            or details.get("feasible") is False
        )
        evidence = by_candidate.get(c["id"], [])
        failed |= any(e["status"] == "failed" for e in evidence)
        kind = "parent_card" if c["id"] in parents else "failed_attempt" if failed else "family_history"
        path = (
            (
                Path("runs")
                / str(details.get("run", run.run_dir.name if run else ""))
                / "step2"
                / current_family
                / f"i{details.get('iteration', '')}"
                / "record.json"
            ).as_posix()
            if details.get("iteration")
            else "runs/mars.db#candidates/" + c["id"]
        )
        card = memory_cards.get(c["id"], c["summary"] if c["id"] in memory_records else c["card"] or c["summary"])
        # Never replay raw diagnostics, diffs, coding transcripts or tool output from details.
        full = dump({"card": card, "commit": c["commit_hash"], "stage": c["stage"], "family": current_family})
        entries.append(
            Entry(
                "candidate:" + c["id"],
                kind,
                full,
                card=card,
                index=f"{c['id']} {current_family} {c['stage']}",
                source=memory_records.get(c["id"], {}).get("reference") or path,
                strength={"screen": 2, "verify": 3, "confirm": 4}[c["stage"]],
                recency=recency[c["id"]],
                family=current_family,
                failed=failed,
            )
        )
    for missing in sorted(parents - {c["id"] for c in candidates}):
        entries.append(
            Entry("parent:" + missing, "parent_card", missing, index=missing, source="runs/mars.db#candidates")
        )
    if run:
        from mars.control import notes, read

        through = read(run.run_dir).get("notes_seen", {}).get(family, 0)
        for n, note in enumerate(notes(run.run_dir, family)):
            if note["created"] > through:
                entries.append(
                    Entry(
                        f"control_note:{n:08d}",
                        "user_note",
                        note["text"],
                        index=note["text"],
                        recency=note["created"],
                        source=f"runs/{run.run_dir.name}/control.json#notes/{n}",
                    )
                )
        note_paths = [run.run_dir / "notes.jsonl"]
        if family:
            note_paths.append(run.run_dir / "step2" / family / "notes.jsonl")
        for path in note_paths:
            seen_path = path.with_name("notes.seen")
            seen = int(seen_path.read_text()) if seen_path.is_file() else 0
            for n, note in records(path):
                if n >= seen:
                    entries.append(
                        Entry(
                            f"note:{path.parent.name}:{n:08d}",
                            "user_note",
                            note["text"],
                            index=note["text"],
                            source=str(path.relative_to(project_root)),
                        )
                    )
    from mars.skills import context_items

    for item in context_items(query, required=contract.get("skills", []), project_root=project_root):
        entries.append(
            Entry(
                item["id"],
                "skill",
                item["description"] + "\n" + item["text"],
                card=item["description"],
                index=item["name"],
                source=item["source"],
                required=item["required"],
            )
        )
    if fixed_only:
        return [e for e in entries if e.kind in FIXED or e.required]
    for insight in store.rows("insights", limit=10000):
        if insight["disabled"] or insight["status"] == "refuted" or (family and insight["scope"] not in ("*", family)):
            continue
        kind = (
            "pending_insight"
            if insight["status"] == "pending_review" or current_epoch and insight['conditions'] != current_epoch
            else "insight"
        )
        entries.append(
            Entry(
                "insight:" + insight["id"],
                kind,
                dump(insight),
                card=insight["body"],
                index=insight["body"],
                source="runs/mars.db#insights/" + insight["id"],
                strength=3,
            )
        )
    if run:
        # The stage has already retrieved relevant sources. Also keep materials explicitly cited by the user.
        pinned = "\n".join(e.full for e in entries if e.required or e.kind in {'user_note', 'contract'})
        if project_material_ids is None and query:
            kinds = {c['kind'] for c in run.kb.chunks} - {'mars_history'}
            project_material_ids = {hit['id'] for hit in run.kb.search(query, kinds=kinds)} if kinds else set()
        for c in run.kb.chunks:
            if c["kind"] == "mars_history":
                continue
            if project_material_ids is not None and c["id"] not in project_material_ids:
                if c["id"] not in pinned and Path(c["source"]).name not in pinned:
                    continue
            entries.append(
                Entry(
                    c["id"],
                    "project_material",
                    c["text"],
                    summary_limit=600,
                    index=c["title"] or c["id"],
                    source=c["source"],
                    priority="may",
                )
            )
        from mars.api import review_contract

        paths = (
            sorted((run.run_dir / 'step1').glob('r*/cards.json'))
            if review_contract(contract, project_root=project_root)['external_research']
            else []
        )
        latest_cards = max(
            paths, key=lambda path: int(path.parent.name[1:]) if path.parent.name[1:].isdigit() else -1, default=None
        )
        for path in paths:
            for card in json.loads(path.read_text(encoding="utf-8")):
                if card.get("verified"):
                    entries.append(
                        Entry(
                            f"literature:{path.parent.name}:{card['id']}",
                            "literature",
                            dump(card),
                            card=card.get("mechanism", ""),
                            index=f"{card['id']} {card.get('title', '')}",
                            source=str(path.relative_to(project_root)),
                            references=tuple(
                                [
                                    *([card['id']] if path == latest_cards else []),
                                    *([card['literature_ref']] if card.get('literature_ref') else []),
                                ]
                            ),
                        )
                    )
    return entries


def _sections(messages, directory, root):
    """Move bulky evidence panels into the same deterministic precision ladder as project material."""
    packed, entries = [], []
    for number, message in enumerate(messages):
        content = message.get('content')
        if not isinstance(content, str):
            packed.append(message)
            continue
        if message.get('role') == 'assistant' and tokens(content) > 512:
            content = '# Previous structured output\n' + content
        parts = re.split(r'(?m)^(#{1,6} [^\n]+\n)', content)
        for index in range(1, len(parts), 2):
            heading, body = parts[index], parts[index + 1]
            if tokens(body) < 256 or any(
                word in heading.casefold()
                for word in ('要求', '任务', '指令', '用户', 'schema', 'requirements', 'instructions', 'task', 'user')
            ):
                continue
            path = directory / 'context/raw' / (digest(body) + '.md')
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(body, encoding='utf-8')
            identity = f'call-section-{number}-{index}'
            entries.append(
                Entry(
                    identity,
                    'current_evidence',
                    body,
                    summary_limit=240,
                    index=heading.strip(),
                    source=str(path.relative_to(root)),
                    strength=3,
                    required=any(
                        word in heading for word in ('约定', '硬约束', '原方案', '本轮质询', '取证结果', '批注')
                    ),
                )
            )
            parts[index + 1] = f'见上下文条目 {identity}。\n'
        packed.append({**message, 'content': ''.join(parts)})
    return packed, entries


def _read_sources(messages: list[dict]) -> dict[str, str]:
    sources = {}
    for message in messages:
        for call in message.get('tool_calls') or []:
            function = call.get('function') or {}
            if function.get('name') != 'Read' or not call.get('id'):
                continue
            arguments = function.get('arguments', {})
            if isinstance(arguments, str):
                try:
                    arguments = json.loads(arguments)
                except ValueError:
                    continue
            if isinstance(arguments, dict) and isinstance(arguments.get('file_path'), str):
                bounds = ' '.join(f'{k}={arguments[k]}' for k in ('offset', 'limit') if k in arguments)
                sources[call['id']] = f"{arguments['file_path']} {bounds}".rstrip()
    return sources


def _compact_tool_history(messages: list[dict], archived: dict[str, str]) -> list[dict]:
    """Fold completed Read/Bash exchanges whose results were evicted. Keep other tool protocol messages intact."""
    packed = []
    index = 0
    while index < len(messages):
        message = messages[index]
        calls = message.get('tool_calls') or []
        ids = [call.get('id') for call in calls]
        results = messages[index + 1 : index + 1 + len(ids)]
        if (
            message.get('role') == 'assistant'
            and ids
            and all(key in archived for key in ids)
            and all((call.get('function') or {}).get('name') in ('Read', 'Bash') for call in calls)
            and len(results) == len(ids)
            and all(result.get('role') == 'tool' for result in results)
            and {result.get('tool_call_id') for result in results} == set(ids)
            and isinstance(message.get('content') or '', str)
        ):
            history = ['[历史工具操作记录]', message.get('content') or '']
            for call in calls:
                if call['function']['name'] == 'Bash':
                    history.append(f"Bash {call['function'].get('arguments', '')}")
                history.append(archived[call['id']])
            packed.append({'role': 'assistant', 'content': '\n'.join(filter(None, history))})
            index += len(ids) + 1
        else:
            packed.append(message)
            index += 1
    return packed


def prepare_call(
    llm, role: str, messages: list[dict], tag: str, params: dict, *, requested_role: str | None = None
) -> tuple[list[dict], str]:
    """Final packing happens after schema instructions are attached, on every actual model call."""
    if llm.project_root is None:
        return messages, ""
    run = getattr(llm, "context_run", None)
    root = run.kernel.scope.root if run else Path(llm.project_root).resolve()
    directory = run.run_dir if run else root / "runs/director"
    if tag == 'context.summary':
        from mars.context_summary import prepare_summary_call

        return prepare_summary_call(llm, role, messages, params, directory, root)
    messages = list(messages)
    request = getattr(llm._local, "context_request", {})
    if tag.partition(':')[0] in ('coder.patch', 'step1.propose.behavior'):
        # Exact source and measurements are already in the user message. Retain required rules and gate feedback.
        request = {**request, 'fixed_only': True}
    coding = (requested_role or role) == "coder"
    tool_dir = request.get("tool_output_dir") if coding else None
    if tool_dir:
        tools_used = [
            (call.get('function') or {}).get('name') for message in messages for call in message.get('tool_calls') or []
        ]
        if len(tools_used) >= 6 and all(name in ('Read', 'Grep', 'Glob', 'Bash') for name in tools_used[-6:]):
            first_action = next(i for i, message in enumerate(messages) if message.get('tool_calls'))
            messages.insert(
                first_action,
                {
                    'role': 'user',
                    'content': 'MARS 编码进度提醒：已有多次工具调用。已定位就直接编辑；改动已完成就交回 MARS 检查和仿真。'
                    '如果仍无法落笔，请指出具体缺少哪个文件、符号或条件。',
                },
            )
    read_sources = _read_sources(messages) if tool_dir else {}
    archived = {}
    # Keep recent file reads available for the edit that follows them.
    remaining_reads = min(8192, llm.context_budget(role) // 8) if coding else 0
    for index in range(len(messages) - 2, -1, -1):
        message = messages[index]
        if message.get("role") == "tool" and message.get("content"):
            if remaining_reads:
                size = call_tokens(dump(message))
                if size <= remaining_reads:
                    remaining_reads -= size
                    continue
            if tool_dir:
                content = message["content"]
                raw = content if isinstance(content, str) else dump(content)
                source = read_sources.get(message.get('tool_call_id'))
                if source and re.match(r'^\s*\d+\t', raw):
                    # Re-archiving Read results makes the coder read copies of its own numbered output.
                    path = None
                    notice = f"先前 Read 使用了 {source}"
                    archived[message['tool_call_id']] = source
                elif source and len(raw) < 512:
                    continue  # Keep short responses, including file errors, verbatim.
                else:
                    path = Path(tool_dir) / (digest(raw) + ".txt")
                    notice = f"完整工具输出共 {len(raw)} 字符，可用 Read 按行读取 {path}"
                if remaining_reads >= 512:
                    excerpt = raw[: min(remaining_reads // 2, 2000)]
                    notice = excerpt + "\n…\n" + notice
                    remaining_reads = max(0, remaining_reads - call_tokens(excerpt))
                if not source and message.get('tool_call_id'):
                    archived[message['tool_call_id']] = notice
            else:
                path = directory / "context/raw" / (digest(message) + ".json")
                raw = dump(message)
                notice = "旧工具输出（按路径取回）: " + str(path.relative_to(root))
            if path is not None and not path.exists():
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(raw, encoding="utf-8")
            messages[index] = {**message, "content": notice}
    if archived:
        messages = _compact_tool_history(messages, archived)
    query = request.get("query") or " ".join(str(m.get("content", "")) for m in messages)
    family, parent = request.get("family", ""), request.get("parent", "")
    if not parent and run and family:
        rows = Store(root).rows("candidates", family=family, limit=10000)
        parent = rows[-1]["id"] if rows else "mars/base"
    from mars.skills import coding_entries

    if coding:
        entries = (
            list(request['skill_entries'])
            if 'skill_entries' in request
            else coding_entries(root, run.contract.get('skills', []) if run else [])
        )
    elif tag.startswith('director.'):
        entries = []
    else:
        entries = collect(
            root,
            run=run,
            family=family,
            parent=parent,
            fixed_only=request.get("fixed_only", False),
            query=query,
            project_material_ids=request.get('project_material_ids'),
        )
    for index, entry in enumerate(entries):
        if entry.kind == 'frontier':
            current = json.loads(entry.full)[:3]
            text = dump(current)
            entries[index] = replace(entry, full=text, card=text, index=dump([item['id'] for item in current]))
    memory = None
    if not tag.startswith('director.') and not request.get('fixed_only'):
        from mars_memory.assembly import stage_for
        from mars_memory.integration import stage_material
        from mars.strategy import policy

        stage = stage_for(tag, requested_role or role)
        memory = stage_material(
            root,
            stage,
            **{
                'settings': {'strategy_c': policy(run)['evidence_tables'], **run.contract.get('memory', {})}
                if run
                else {},
                'parent': parent,
                'task_id': run.run_dir.name if run else '',
                **request.get('memory_options', {}),
            },
        )
        if not memory.get('error'):
            entries = [
                entry
                for entry in entries
                if entry.kind not in {'family_history', 'failed_attempt', 'insight', 'pending_insight'}
            ]
        if stage in {'critique', 'review', 'coding'} and memory.get('index'):
            entries.append(
                Entry(
                    'memory:index',
                    'current_evidence',
                    memory['index'],
                    card=memory['index'],
                    index=memory['index'],
                    priority='should',
                )
            )
        proposal_panels = [entry for entry in request.get('entries', []) if entry.id.startswith('memory:review:')]
        if stage in {'critique', 'prediction'} and any(
            entry.kind == 'evidence_table' for entry in request.get('entries', [])
        ):
            memory['text'] = ''
        if proposal_panels:
            memory['proposal_references'] = {entry.id: list(entry.references) for entry in proposal_panels}
        if memory['text'] and not proposal_panels:
            entries.append(
                Entry(
                    'memory:' + stage,
                    'current_evidence',
                    memory['text'],
                    card=memory['text'],
                    index=memory.get('index') or '记忆目录',
                    source='runs/memory/memory.sqlite',
                    priority='should',
                    references=tuple(memory['references']),
                )
            )
    if not coding and not request.get("fixed_only"):
        entries.extend(request.get("entries", []))
    if run:
        from mars.gates import feedback_entries

        entries.extend(feedback_entries(run, tag, request))
    from mars import memory_library

    library_directory = directory if run else directory / 'calls' / uuid.uuid4().hex
    library = memory_library.initialize(root, library_directory)
    library_stage = memory_library.stage_for(tag, requested_role or role)
    library_info = memory_library.call_metadata(library, library_stage)
    library_info['snapshot_path'] = str((library_directory / 'memory_library/snapshot.json').relative_to(root))
    library_info['manifest'] = library.get('manifest')
    library_entries = memory_library.entries(library, library_stage, request.get('library_query') or query)
    if coding:
        # The task already carries the selected design. Supply optional background as its authored card.
        library_entries = [
            replace(e, full=e.card, precision='card') if e.kind == 'memory_library_card' and e.card else e
            for e in library_entries
        ]
    original_entries = entries
    entries = [*entries, *library_entries]
    budget = llm.context_budget(role)

    def message_tokens(text):
        return call_tokens(dump({'role': 'user', 'content': text})) + 16

    reserve = (
        sum(
            (4096 * len(m['content']) if isinstance(m.get('content'), list) else call_tokens(dump(m))) + 16
            for m in messages
        )
        + call_tokens(dump(params))
        + 32
    )
    minimum = sum(message_tokens(e.render(e.full)) for e in entries if e.tier == 'must')
    if run is not None and not coding and reserve + minimum > budget:
        messages, panels = _sections(messages, directory, root)
        entries.extend(panels)
        original_entries.extend(panels)
        reserve = (
            sum(
                (4096 * len(m['content']) if isinstance(m.get('content'), list) else call_tokens(dump(m))) + 16
                for m in messages
            )
            + call_tokens(dump(params))
            + 32
        )
    if not coding and llm.profile(role).get('supports_images'):
        from mars.materials import image_messages

        images = image_messages(root, limit=max(0, (budget - reserve - minimum) // 8192), query=query)
        if images:
            messages.insert(0, {'role': 'user', 'content': images})
            reserve += 4096 * len(images) + 16
    try:
        from mars.context_summary import Summaries

        summarize = Summaries(llm, root)
        if library.get('configured'):
            # A working card may defer only to an external entry actually delivered in this call.
            eligible = library_entries
            while True:
                entries = [*memory_library.reconcile(original_entries, eligible, library), *library_entries]
                result = assemble(
                    entries,
                    budget,
                    query=query,
                    family=family,
                    reserve=reserve,
                    measure=message_tokens,
                    summarize=summarize,
                )
                selected_ids = {e['id'] for e in result['entries'] if e['precision'] in ('full', 'card', 'summary')}
                remaining = [e for e in eligible if e.id in selected_ids]
                if len(remaining) == len(eligible):
                    break
                eligible = remaining
        else:
            result = assemble(
                entries,
                budget,
                query=query,
                family=family,
                reserve=reserve,
                measure=message_tokens,
                summarize=summarize,
            )
    except ContextBudgetExceeded as error:
        model = getattr(llm, 'roles', {}).get(role, {}).get('model', '未知')
        label = '编码角色' if coding else '模型角色'
        message = (
            f'{label} {role}（模型 {model}）上下文预算 {budget} token，固定内容需要约 {reserve + minimum}；'
            '请对该角色做模型体检或配置更大上下文的模型，修正后从检查点继续。'
        )
        error.args = (message,)
        error.role, error.model, error.budget, error.required_tokens = role, model, budget, reserve + minimum
        path = directory / 'context' / (uuid.uuid4().hex + '.json')
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            dump(
                {
                    'tag': tag,
                    'role': role,
                    'error': str(error),
                    'budget': budget,
                    'reserved_tokens': reserve,
                    'required_tokens': minimum,
                    'entries': [
                        {
                            'id': e.id,
                            'kind': e.kind,
                            'priority': e.tier,
                            'source': e.source,
                            'precision': 'dropped',
                            **{k: v for k, v in e.metadata.items() if k not in {'comparison_text', 'topics'}},
                            'original_chars': len(e.full),
                            'summary_chars': 0,
                            'summarizer': '',
                            'summary_cached': False,
                            'summary_path': '',
                        }
                        for e in entries
                    ],
                    'memory_library': library_info,
                }
            )
        )
        raise
    result['accounting'] = 'local_token_estimate_with_utf8_floor'
    # Keep JSON schema last (and native tool protocol messages in their original order).
    packed = list(messages)
    if result["text"]:
        packed.insert(0, {"role": "user", "content": result["text"]})
    result["entries"].insert(
        0,
        {
            "id": "current_call",
            "kind": "current_evidence",
            "precision": "full",
            "tokens": reserve,
            "source": tag,
            'original_chars': sum(len(str(m.get('content') or '')) for m in messages),
            'summary_chars': 0,
            'summarizer': '',
            'summary_cached': False,
            'summary_path': '',
        },
    )
    result["memory"] = memory
    result['memory_library'] = library_info
    for item in result['entries']:
        if item.get('kind', '').startswith('memory_library_'):
            item['dedup_working_entries'] = [
                e['id'] for e in result['entries'] if item.get('entry_id') in e.get('dedup_matches', [])
            ]
    result.update(role=role, tag=tag, family=family, parent=parent, iteration=request.get("iteration"))
    from mars.observability import node_id

    result.update(node_id=node_id(tag, role=role), messages=packed)
    path = directory / "context" / (uuid.uuid4().hex + ".json")
    path.parent.mkdir(parents=True, exist_ok=True)
    from mars.llm import redact

    receipt = {k: v for k, v in result.items() if k != 'text'}
    for provider in getattr(llm, 'providers', {}).values():
        receipt = redact(receipt, llm._key(provider))
    path.write_text(dump(receipt), encoding="utf-8")
    return packed, str(path.relative_to(root))


class Outline(BaseModel):
    plan: str

    @field_validator("plan")
    @classmethod
    def five_lines(cls, value):
        if not value.strip() or len(value.splitlines()) > 5:
            raise ValueError("草稿最多 5 行")
        return value


def structured(
    run,
    role,
    messages,
    schema,
    *,
    tag,
    query="",
    family="",
    parent="",
    iteration=None,
    round_=None,
    draft=False,
    entries=(),
    subject="",
    memory_options=None,
    project_material_ids=None,
):
    """Attach task-local retrieval options; weak proposal/change calls expand a fixed-context draft first."""
    llm = run.llm
    if hasattr(run, 'check_integrity'):
        run.check_integrity('stage:' + tag)
    previous = getattr(llm._local, "context_request", {})
    request = {
        "query": query,
        "family": family,
        "parent": parent,
        "iteration": iteration,
        "round": round_,
        "entries": list(entries),
        "subject": subject,
        "memory_options": memory_options or {},
        "project_material_ids": project_material_ids,
    }
    try:
        llm._local.context_request = request
        from mars import diagnostics

        tool_output = bool({'diagnostics', 'next_change'} & schema.model_fields.keys())
        menu = diagnostics.catalog(run) if tool_output else []
        if tool_output:
            request['diagnostic_names'] = [item['name'] for item in menu]
            messages = [*messages, {'role': 'user', 'content': diagnostics.instruction(menu)}]
        if (
            draft
            and ('propos' in tag or tag == 'proposal')
            and run.contract.get("context", {}).get("draft_then_expand", llm.profile(role)["tier"] == "weak")
        ):
            llm._local.context_request = {**request, "fixed_only": True}
            from mars.recovery import optional

            outline = optional(
                run,
                tag + '.draft',
                lambda: llm.structured(
                    role,
                    [{"role": "user", "content": "仅依据固定上下文，为下面的任务写不超过 5 行的草稿：\n" + query}],
                    Outline,
                    tag=tag + ".draft",
                ),
                lambda: Outline.model_construct(plan=query),
                '补充草稿未完成，直接处理原任务',
            )
            llm._local.context_request = {**request, "query": outline.plan}
            messages = [*messages, {"role": "user", "content": "展开草稿：\n" + outline.plan}]
        from mars.strategy import policy
        from mars.program_gate import seen
        from mars.proposal_audit import record as audit_proposal

        reference_repairs = policy(run)['reference_repairs'] if policy(run)['program_gate'] else 0
        for correction in range(max(diagnostics.REPAIRS, reference_repairs) + 1):
            answer = llm.structured(role, messages, schema, tag=tag)
            value = answer.model_dump()
            from mars.gates import model_result

            model_result(run, tag, value, request)
            citation_value = value.get('fields', value)
            references = citation_value.get('evidence', []) if isinstance(citation_value, dict) else []
            manifest = getattr(llm._local, 'context_manifest', '')
            visible = seen(run, manifest) if references and policy(run)['program_gate'] else None
            unseen = [item['id'] for item in references if visible is not None and item['id'] not in visible]
            if visible is not None:
                from mars.gates import automatic, gate_for_tag

                automatic(
                    run,
                    gate_for_tag(tag) or 'proposal',
                    'program',
                    'return' if unseen else 'pass',
                    dump({'unseen': unseen, 'references': references}),
                    artifacts=[manifest] if manifest else [],
                    tags=(tag,),
                    check='visible_references',
                    family=family,
                    iteration=iteration,
                )
            if unseen:
                audit_proposal('degraded', '引用未以卡片或全文进入本次调用：' + ', '.join(unseen), value, stage=tag)
                if correction < reference_repairs:
                    messages = [
                        *messages,
                        {'role': 'assistant', 'content': answer.model_dump_json()},
                        {
                            'role': 'user',
                            'content': '以下引用未见过卡片或全文，请去掉引用或改用已见过的编号，重新给出输出：'
                            + ', '.join(unseen),
                        },
                    ]
                    continue
                citation_value['evidence'] = [item for item in references if item['id'] not in unseen]
                run.event('step1', '去掉未见过的引用，保留提案', references=unseen, tag=tag)
                answer = schema.model_validate(value)
            names = request.get('diagnostic_names', [])
            bad = diagnostics.invalid(value, names) if tool_output else []
            if not bad:
                return answer
            if correction >= diagnostics.REPAIRS:
                return schema.model_validate(diagnostics.record_removal(run, value, names, tag))
            run.event('diagnostics', '诊断工具越界，正在重给', tag=tag, attempt=correction + 1, requests=bad)
            messages = [
                *messages,
                {'role': 'assistant', 'content': answer.model_dump_json()},
                {'role': 'user', 'content': '诊断工具名称越界，请从完整清单选择并重新给出输出。'},
            ]
    finally:
        llm._local.context_request = previous
