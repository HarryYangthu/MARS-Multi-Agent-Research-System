"""Per-call evidence and budget policy. No domain knowledge or provider configuration lives here."""

from __future__ import annotations

from dataclasses import dataclass, replace
import re

VERSION = 'agent-v1'


@dataclass(frozen=True)
class Plan:
    agent: str
    route: str
    limit: int
    sources: tuple[str, ...] = ()
    background: bool = False
    working: bool = False
    comparison: bool = False
    repair: bool = False
    draft: bool = False


def _plan(agent, route, limit, sources='', **kwargs):
    return Plan(agent, route, limit, tuple(sources.split()), **kwargs)


# Exact names first, then the longest registered prefix. Suffixes never broaden permissions.
PLANS = {
    'onboarding.design': _plan('setup_design', 'setup', 1024, 'code'),
    'onboarding.evaluate': _plan('setup_evaluate', 'setup', 512, 'code'),
    'director.choice': _plan('intent', 'director', 0),
    'director.requirements': _plan('requirements', 'director', 2048, 'knowledge', background=True),
    'director.ask': _plan(
        'answer', 'director', 1536, 'knowledge experience trial reading reference code', comparison=True
    ),
    'director.minutes': _plan('minutes', 'director', 0),
    'director.plot': _plan('plot', 'director', 0),
    'director.gate': _plan('gate', 'director', 1024, 'knowledge experience trial', comparison=True),
    'step1.analyze': _plan(
        'analysis', 'analysis', 4096, 'knowledge experience trial reference code', background=True, working=True
    ),
    'step1.screen': _plan('paper_screen', 'paper_selection', 0),
    'step1.card': _plan('paper_card', 'paper_reading', 0),
    'step1.propose': _plan('propose', 'proposal', 2560, 'experience knowledge trial reference code', working=True),
    'step1.refine': _plan('user_proposal', 'proposal', 1024, 'knowledge experience', working=True),
    'step1.joint_proposal': _plan('joint', 'proposal', 1536, 'experience knowledge trial', working=True),
    'step1.generation': _plan('generation', 'proposal', 1536, 'experience trial knowledge', working=True),
    'step1.critique.reviewer': _plan(
        'reviewer', 'critique', 1536, 'experience trial knowledge reference', working=True
    ),
    'step1.critique.peer': _plan('peer', 'critique', 1024, 'knowledge experience reference', working=True),
    'step1.revise': _plan('revision', 'revision', 1536, 'experience knowledge trial reference', working=True),
    'step1.predict': _plan('prediction', 'prediction', 1024, 'reading trial experience', working=True, comparison=True),
    'step1.judge': _plan(
        'judge', 'review', 3072, 'reading experience trial knowledge reference', working=True, comparison=True
    ),
    'step2.change': _plan('change', 'change', 2048, 'experience trial knowledge code', working=True),
    'step2.change.repair': _plan('rework', 'change', 512, 'knowledge experience'),
    'coder.gateway': _plan('coding', 'coding', 1024, 'code knowledge experience', working=True),
    'step2.pretrain.description': _plan('duplicate_check', 'implementation_check', 0),
    'step2.pretrain.consistency': _plan('implementation_check', 'implementation_check', 0),
    'step2.pretrain.repair': _plan('pretrain_repair', 'implementation_check', 0),
    'step2.diagnostics.repair': _plan('diagnostic_repair', 'diagnostic_repair', 0),
    'step2.decide': _plan(
        'decision', 'decision', 2560, 'reading trial experience knowledge', working=True, comparison=True
    ),
    'step2.decide.change': _plan('next_change', 'decision', 1024, 'code experience'),
    'context.summary': _plan('summary_helper', 'context_summary', 0),
}

ALIASES = {
    'director.retry': 'director.ask',
    'director.chat': 'director.ask',
    'step1.critique': 'step1.critique.reviewer',
    'step1.memory.revise': 'step1.revise',
    'step2.user_proposal': 'step1.refine',
    'step2.change.gate_rework': 'step2.change.repair',
    'step2.implement': 'coder.gateway',
    'step2.pretrain': 'step2.pretrain.consistency',
    'step2.diagnostics': 'step2.diagnostics.repair',
    'analysis': 'step1.analyze',
    'proposal': 'step1.propose',
    'prediction': 'step1.predict',
    'critique': 'step1.critique.reviewer',
    'review': 'step1.judge',
    'decision': 'step2.decide',
    'change': 'step2.change',
    'revision': 'step1.revise',
    'coding': 'coder.gateway',
    'director': 'director.ask',
}


def resolve(tag, role='', *, continuation=False):
    name, _, suffix = tag.partition(':')
    name = re.sub(r'\.part\d+$', '', name)
    draft = name.endswith('.draft')
    name = name.removesuffix('.draft')
    direct_patch = name == 'coder.patch'
    if role == 'coder' or name.startswith('coder.'):
        name = 'coder.gateway'
    key = name
    while key and key not in PLANS and key not in ALIASES:
        key = key.rpartition('.')[0]
        if key == 'director':
            key = ''
            break
    plan = PLANS.get(ALIASES.get(key, key))
    if name.startswith('skills.'):
        plan = _plan('skill_lookup', 'skills', 1024)
    if not plan:
        if name in ('validation', 'screening', 'summary', 'step2.confirm', 'step2.verify', 'step2.screen'):
            from mars_memory.assembly import route_for

            plan = _plan(
                'evidence_review', route_for(name), 1024, 'reading trial knowledge', comparison=True, working=True
            )
        else:
            plan = _plan('unregistered', 'unregistered', 0)
    if direct_patch:
        # The direct implementation path supplies its source slices and current measurements.
        plan = replace(plan, limit=0, working=False, sources=())
    elif plan.agent == 'coding' and continuation:
        plan = replace(plan, limit=512)
    if plan.agent == 'gate':
        action = name.split('.')[2:3]
        if action == ['code']:
            plan = replace(plan, sources=('code', 'knowledge'), comparison=False)
        elif action in (['evaluation'], ['reverify'], ['conclusion'], ['ranking']):
            plan = replace(plan, sources=('reading', 'trial', 'experience', 'knowledge'))
    if draft or suffix.startswith('repair'):
        plan = replace(
            plan, limit=0, sources=(), background=False, working=False, draft=draft, repair=suffix.startswith('repair')
        )
    return plan


def supplement(entries, plan, *, supplied=(), cited=()):
    """Protect explicit task inputs and coalesce exact duplicates without merging distinct evidence."""
    supplied = {e.id for e in supplied}
    cited = set(cited or ())
    used, kept, redundant = {}, [], []
    seen_sources = set()
    for position, e in enumerate(entries):
        # Caller-owned evidence is distinct from a pool of optional retrieved material.
        needed = (
            e.id in supplied
            and plan.agent != 'unregistered'
            and (
                e.kind in ('literature', 'evidence_table')
                or (e.kind == 'current_evidence' and not e.id.startswith('memory:review:'))
            )
        )
        if needed and e.id.startswith('reading:') and e.source:
            # Preserve input order. A paper's path is printed once, with every chunk ID still visible.
            e = replace(e, metadata={**e.metadata, 'source_order': position, 'shared_source': e.source in seen_sources})
            seen_sources.add(e.source)
        referenced = e.id in cited or any(isinstance(ref, str) and ref in cited for ref in e.references)
        if needed and e.kind == 'literature' and e.precision == 'card' and e.card.strip():
            e = replace(
                e,
                priority='must',
                required=True,
                metadata={**e.metadata, 'locator_only': True},
                label='原文未送达，历史卡仅供定位',
            )
        if (needed or referenced) and e.precision == 'full' and e.full.strip():
            e = replace(e, priority='must', required=True)
        # Some historical Markdown chunks consist of the heading alone. Preserve the ID for
        # navigation, but do not let a heading pass the citation gate as a verified source.
        if e.kind in ('project_material', 'memory_library_card') and re.fullmatch(
            r'#{1,6}[ \t]+[^\n]+', e.full.strip()
        ):
            e = replace(e, label='仅标题，正文缺失，不可引用', metadata={**e.metadata, 'locator_only': True})
        if e.id.startswith('memory:review:') and plan.agent == 'judge':
            e = replace(e, metadata={**e.metadata, 'review_share': True})
        if e.tier != 'must' and e.kind in {'project_material', 'memory_library_card', 'literature'} and e.full:
            # No semantic dedup by similarity: retain scope/status, explicit citations and numeric identities.
            key = (
                e.kind,
                e.label,
                e.tier,
                e.full,
                e.precision,
                e.card,
                e.index,
                e.metadata.get('scope'),
                e.metadata.get('status'),
            )
            if (
                key in used
                and not e.references
                and e.id not in cited
                and e.metadata.get('category') not in ('reading', 'history', 'trial')
            ):
                redundant.append({'id': e.id, 'source': e.source, 'retained': used[key]})
                continue
            used[key] = e.id
        kept.append(e)
    return kept, redundant


def input_budget(llm, role, params):
    budget = llm.context_budget(role)
    profile = llm.profile(role) if hasattr(llm, 'profile') else {}
    window = profile.get('context_length')
    output = params.get('max_tokens') or params.get('max_output_tokens') or params.get('max_completion_tokens')
    if isinstance(window, int) and isinstance(output, int):
        budget = min(budget, max(0, window - output))
    return budget, budget * 95 // 100


def compact_coding(messages, tool_dir, budget, *, extra=0, compact_index=False):
    """Checkpoint only *closed* tool exchanges. No synthetic calls or replay of side effects."""
    from pathlib import Path
    import json
    from mars.context import call_tokens, dump
    from mars.project import digest
    from mars.jobs import atomic_text

    sizes = [call_tokens(dump(msg)) + 16 for msg in messages]
    total = sum(sizes) + extra
    pressure = 'rebuild' if total * 100 >= 85 * budget else 'archive' if total * 100 >= 70 * budget else 'normal'
    info = {'pressure': pressure, 'before': total, 'closed_groups': 0, 'saved': 0}
    if not tool_dir:
        return messages, info
    cap = min(8192, budget // 5)
    groups = []
    for i, msg in enumerate(messages):
        if msg.get('role') != 'assistant':
            continue
        calls = msg.get('tool_calls') or []
        keys = [c.get('id') for c in calls]
        end = i + 1 + len(keys)
        tail = messages[i + 1 : end]
        if not keys or not all(keys) or len(set(keys)) != len(keys) or len(tail) != len(keys):
            continue
        if any(m.get('role') != 'tool' for m in tail) or {m.get('tool_call_id') for m in tail} != set(keys):
            continue
        if end < len(messages) and messages[end].get('role') == 'tool':
            continue
        # Unsupported / interactive tools and non-text results are never rewritten.
        if any(not isinstance(m.get('content') or '', str) for m in messages[i:end]):
            continue
        if any(
            c.get('function', {}).get('name')
            not in {'Read', 'Bash', 'Grep', 'Glob', 'Write', 'Edit', 'MultiEdit', 'TodoWrite'}
            for c in calls
        ):
            continue
        groups.append((i, end, sum(sizes[i:end])))
    # A resumed gateway can already contain old collapsed Read/Bash summaries with
    # whole shell scripts. Archive these too, preserving their original source pointers.
    folded = [
        i
        for i, m in enumerate(messages)
        if m.get('role') == 'assistant'
        and not m.get('tool_calls')
        and isinstance(m.get('content'), str)
        and m['content'].startswith('[历史工具操作记录]')
    ]
    for i in folded[:-2]:
        if sizes[i] > (190 if compact_index else 450):
            groups.append((i, i + 1, sizes[i]))
    groups.sort()
    live = sum(g[2] for g in groups)
    # Long sessions spend most of their window re-sending closed exchanges.
    # The recent pair is always protected, even when it alone exceeds this target.
    if len(groups) >= 6:
        cap = min(cap, 3072)
    info['history_limit'] = cap
    if len(groups) < 3 or (live <= cap and pressure == 'normal'):
        return messages, info
    path = Path(tool_dir)
    path.mkdir(parents=True, exist_ok=True)
    replacements = {}
    # Always keep the two most recent complete exchanges, plus any in-flight turn.
    for start, end, cost in groups[:-2]:
        if live <= cap and (pressure == 'normal' or total - info['saved'] <= budget * 60 // 100):
            break
        turn = messages[start:end]
        calls = turn[0].get('tool_calls', [])
        rows = {m['tool_call_id']: m for m in turn[1:]}
        summaries = []
        for call in calls:
            fn = call['function']
            args = fn.get('arguments', {})
            if isinstance(args, str):
                try:
                    args = json.loads(args)
                except ValueError:
                    args = {}
            if not isinstance(args, dict):
                args = {}
            location = str(
                args.get('file_path') or args.get('path') or args.get('command') or args.get('pattern') or ''
            )
            bounds = ' '.join(f'{k}={args[k]}' for k in ('offset', 'limit') if k in args)
            result = rows[call['id']].get('content') or ''
            error = re.search(r'(?im)^.*(?:error|failed|exception|traceback|失败|报错|异常|exit code [1-9]).*$', result)
            cue = error[0][:320] if error else result[-140:]
            summaries.append(f"{call['id']} {fn['name']} {location[:160]} {bounds} → {cue}")
        description = turn[0].get('content') or ''
        if not calls:
            parts = description.splitlines()
            paths = [s for s in parts if s.startswith(('完整工具输出', '先前 Read', '/', '工具 ID '))]
            failures = [s[:220] for s in parts if re.search('error|failed|异常|失败', s, re.I)]
            if compact_index:
                # Keep IDs and the actual error. The exact interaction, including scripts, is in the trace.
                ids = re.findall(r'工具 ID ([^\s，,]+)', description)
                cue = next((line for line in reversed(paths) if '工具 ID ' not in line), '')
                summaries.extend(
                    dict.fromkeys([description[:72], *failures[-2:], cue[-120:], *('工具 ID ' + key for key in ids)])
                )
            else:
                summaries.extend(dict.fromkeys([description[:145], *failures[-2:], *paths[-3:]]))
            description = ''
        if compact_index and calls:
            description = description[:120]
        # Only persist the observable exchange. Chain-specific provider metadata stays on live messages.
        trace = [
            {k: v for k, v in m.items() if k in ('role', 'content', 'tool_calls', 'tool_call_id', 'name')} for m in turn
        ]
        raw = dump(trace)
        filename = path / (digest(raw) + '.history.json')
        content = '\n'.join(
            [
                '[已完成的工具交互，仅作记录，勿重复执行。编辑前重读当前文件]',
                description,
                *summaries,
                '回读 ' + str(filename),
            ]
        )
        checkpoint = {'role': 'assistant', 'content': content}
        saving = cost - call_tokens(dump(checkpoint)) - 16
        if saving <= 0:
            continue
        replacements[start] = (end, trace, [description, *summaries])
        live -= cost
        info['saved'] += saving
        info['closed_groups'] += 1
    packed = []
    i = 0
    while i < len(messages):
        if i in replacements:
            # Coalesce adjacent completed turns only. Never cross a user instruction,
            # another assistant message or an unmatched tool result.
            trace, lines = [], ['[已完成的工具交互，仅作记录，勿重复执行。编辑前重读当前文件]']
            while i in replacements:
                i, part, summary = replacements[i]
                trace.extend(part)
                lines.extend(s for s in summary if s)
            raw = dump(trace)
            filename = path / (digest(raw) + '.history.json')
            if filename.is_symlink() or not filename.is_file() or filename.read_text(encoding='utf-8') != raw:
                atomic_text(filename, raw)
            packed.append({'role': 'assistant', 'content': '\n'.join([*lines, '回读 ' + str(filename)])})
        else:
            packed.append(messages[i])
            i += 1
    info['saved'] = sum(sizes) - sum(call_tokens(dump(msg)) + 16 for msg in packed)
    return packed, info


def paper_batches(entries, capacity):
    """Keep source order and whole chunks. Leave headroom for the actual task, schema and rules."""
    from mars.context import call_tokens, dump

    if not entries:
        return []
    target = capacity * 4 // 5
    sizes = [call_tokens(dump(f'[{item.id}]\n{item.full}\n')) for item in entries]
    # Balance adjacent parts instead of leaving an isolated final paragraph.
    total = sum(sizes)
    count = max(1, (total + max(1, target) - 1) // max(1, target))
    goal = (total + count - 1) // count
    batches, current, used = [], [], 0
    for item, size in zip(entries, sizes):
        if current and (used + size > target or (used >= goal and len(batches) + 1 < count)):
            batches.append(current)
            current, used = [], 0
        current.append(item)
        used += size
    return [*batches, current]
