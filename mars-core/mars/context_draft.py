"""Per-request intermediate representation. Only the final rendered messages leave this layer."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field, replace
import json
import re
from time import perf_counter

VERSION = 'draft-v1'
BASELINE_ROLES = {'analysis', 'propose', 'peer', 'reviewer', 'judge', 'revision', 'joint', 'generation'}
MENU_ROLES = {'decision', 'next_change'}
MENU = '# 项目可用的诊断要求（完整清单）\n'
TOOLS = '# 可用诊断工具要求（完整清单）\n'
SCREEN = '# 候选来源\n'
COLUMNS = (
    'metric',
    'direction',
    'candidate_absolute',
    'baseline_absolute',
    'difference',
    'difference_convention',
    'thresholds',
    'passed',
)


def compact(value):
    return json.dumps(value, ensure_ascii=False, separators=(',', ':'), allow_nan=False)


def load_one(text):
    def unique(pairs):
        value = dict(pairs)
        if len(value) != len(pairs):
            raise ValueError('duplicate JSON key')
        return value

    return json.JSONDecoder(object_pairs_hook=unique).raw_decode(text)


def expand_table(table):
    if '基线二元数组列' in table:

        def restore(obj):
            if isinstance(obj, list):
                if len(obj) == 2 and isinstance(obj[0], str):
                    return dict(zip(table['基线二元数组列'], obj, strict=True))
                return [restore(v) for v in obj]
            if isinstance(obj, dict):
                return {k: restore(v) for k, v in obj.items()}
            return obj

        return restore(table['原结构'])
    fields = table['列'][1:]
    rows = table['数据']

    def expand(obj):
        if isinstance(obj, list):
            return [expand(v) for v in obj]
        if not isinstance(obj, dict):
            return obj
        if list(obj) == ['行号']:
            idx = obj['行号']
            row = rows[idx - 1]
            if row[0] != idx:
                raise ValueError('invalid reading reference')
            return {**table['下表每行均适用'], **dict(zip(fields, row[1:], strict=True))}
        return {k: expand(v) for k, v in obj.items()}

    return expand(table['按行号引用读数'])


def pack_readings(obj):
    """Use a shared header only when all fields can be reconstructed, including nulls and types."""
    from mars.context import dump

    if not isinstance(obj, dict) or not {'checks', 'readings'} <= obj.keys():
        return None
    if '基线读数中省略的字段均取以下值' in obj:
        # Current templates already factor identical defaults. Only encode remaining two-field leaves.
        def pairs(value):
            if isinstance(value, dict):
                if set(value) == {'metric', 'baseline_absolute'} and isinstance(value['metric'], str):
                    return [value['metric'], value['baseline_absolute']]
                return {k: pairs(v) for k, v in value.items()}
            if isinstance(value, list):
                if len(value) == 2 and isinstance(value[0], str):
                    raise ValueError('ambiguous existing array')
                return [pairs(v) for v in value]
            return value

        table = {'基线二元数组列': ['metric', 'baseline_absolute'], '原结构': pairs(obj)}
        encoded = compact(table)
        return encoded if dump(expand_table(json.loads(encoded))) == dump(obj) else None
    rows = []

    def visit(item):
        if isinstance(item, list):
            return [visit(x) for x in item]
        if not isinstance(item, dict):
            return item
        if '行号' in item:
            raise ValueError('ambiguous row reference')
        if set(item) == set(COLUMNS):
            rows.append(item)
            return {'行号': len(rows)}
        return {k: visit(v) for k, v in item.items()}

    tree = visit(obj)
    if len(rows) < 2:
        return None
    common = {k: rows[0][k] for k in COLUMNS if len({dump(row[k]) for row in rows}) == 1}
    fields = [k for k in COLUMNS if k not in common]
    table = {
        '下表每行均适用': common,
        '列': ['行号', *fields],
        '数据': [[i, *[r[k] for k in fields]] for i, r in enumerate(rows, 1)],
        '按行号引用读数': tree,
    }
    raw = compact(table)
    if dump(expand_table(json.loads(raw))) != dump(obj):
        raise ValueError('incomplete reading table')
    return raw


def paper_rows(body, entries):
    """Link the two representations by ID and verify every candidate before replacing either."""
    if body.count(SCREEN) != 1:
        return None
    before, tail = body.split(SCREEN)
    listing, end = load_one(tail)
    if not tail[end:].lstrip().startswith('# 要求') or not isinstance(listing, list):
        return None
    qs, _ = load_one(before.rsplit('# 调研问题\n', 1)[1])
    qmap = {}
    for q in qs:
        for term in [*q.get('paper_queries', []), *q.get('web_queries', [])]:
            qmap.setdefault(term, []).append(q['id'])
    by_id = {row['id']: row for row in listing}
    if not by_id or len(by_id) != len(listing):
        return None
    updated = []
    for entry in entries:
        if entry.kind != 'literature' or not entry.id.startswith('source:'):
            updated.append(entry)
            continue
        if entry.precision != 'full':
            return None
        record, n = load_one(entry.full)
        if entry.full[n:].strip():
            return None
        key = record['id']
        item = by_id.pop(key)
        if entry.id != 'source:' + key or item.get('abstract') or entry.source != record.get('url', ''):
            return None
        if any(record[k] != item[k] for k in ('id', 'year', 'source', 'title')):
            return None
        if set(item) - {'id', 'year', 'source', 'title', 'abstract'}:
            return None
        query = record.get('query', '')
        extra = {
            k: v
            for k, v in record.items()
            if k not in ('id', 'source', 'year', 'title', 'abstract', 'url', 'pdf_url', 'query')
        }
        row = [
            key,
            record['year'],
            record['source'],
            record['title'],
            record.get('abstract', ''),
            qmap.get(query, query),
        ]
        if extra:
            row.append(extra)
        text = compact(row)
        if json.loads(text)[:5] != [key, item['year'], item['source'], item['title'], record.get('abstract', '')]:
            return None
        updated.append(
            replace(
                entry,
                full=text,
                metadata={
                    **entry.metadata,
                    'draft_source_row': True,
                    'original_query': query,
                    'pdf_locator': record.get('pdf_url', ''),
                    'source_order': len(updated),
                },
            )
        )
    if by_id:
        return None
    guide = '按随附候选行筛选。每行依次为来源编号、年份、来源库、标题、原摘要、问题编号或原检索词、可选附加信息。空摘要仅按标题判断。按编号引用。'
    return before + SCREEN + guide + tail[end:], updated


@dataclass
class ContextDraft:
    plan: object
    messages: list
    params: dict
    entries: list
    changes: list = field(default_factory=list)
    started: float = field(default_factory=perf_counter)
    input_blocks: list = field(default_factory=list)
    final_entries: list = field(default_factory=list)

    def _change(self, i, text, reason):
        old = self.messages[i]['content']
        self.messages[i] = {**self.messages[i], 'content': text}
        self.changes.append({'message': i, 'action': reason, 'chars_before': len(old), 'chars_after': len(text)})

    def prepare(self):
        # Own the envelopes, never mutate a caller's retry history.
        self.messages = list(self.messages)
        self.entries = list(self.entries)
        self.input_blocks = [{'role': m.get('role'), 'chars': len(m.get('content') or '')} for m in self.messages]
        user = [i for i, m in enumerate(self.messages) if m.get('role') == 'user' and isinstance(m.get('content'), str)]
        if not user:
            return self
        first = user[0]
        body = self.messages[first]['content']
        agent = self.plan.agent
        try:
            if agent == 'paper_screen':
                result = paper_rows(body, self.entries)
                if result:
                    text, self.entries = result
                    self._change(first, text, 'paper_rows')
            if agent in BASELINE_ROLES:
                matches = list(re.finditer(r'(?m)^# 基线事实(?:（程序实测）)?\n', body))
                if len(matches) == 1:
                    start = matches[0].end()
                    obj, end = load_one(body[start:])
                    packed = pack_readings(obj)
                    if packed and len(packed) < end:
                        self._change(first, body[:start] + packed + body[start + end :], 'baseline_table')
            if agent in MENU_ROLES and body.count(MENU) == 1:
                before, tail = body.split(MENU)
                menu, n = load_one(tail)
                if isinstance(menu, list) and all(
                    isinstance(x, dict) and 'name' in x and 'parameters' in x for x in menu
                ):
                    self._change(first, before + MENU + compact(menu) + tail[n:], 'compact_menu')
                    for i in user[1:]:
                        msg = self.messages[i]['content']
                        if not msg.startswith('\n' + TOOLS):
                            continue
                        s = msg[len(TOOLS) + 1 :]
                        other, end = load_one(s)
                        if compact(other) == compact(menu):
                            self._change(i, '沿用本轮前文的诊断清单及参数定义。' + s[end:], 'shared_menu')
            if agent in {
                'change',
                'rework',
                'propose',
                'revision',
                'joint',
                'generation',
                'pretrain_repair',
                'diagnostic_repair',
                'user_proposal',
            }:
                for i in user:
                    msg = self.messages[i]['content']
                    if not msg.startswith('\n' + TOOLS):
                        continue
                    s = msg[len(TOOLS) + 1 :]
                    tools, end = load_one(s)
                    if isinstance(tools, list) and all(isinstance(t, dict) and 'parameters' in t for t in tools):
                        self._change(i, '\n' + TOOLS + compact(tools) + s[end:], 'compact_tools')
        except (ValueError, TypeError, KeyError, IndexError, AttributeError, RecursionError):
            # Unexpected templates are opaque. A failed optimization must not lose evidence.
            self.changes.append({'action': 'preserved_unrecognized_format'})
        return self

    def render(self, messages, packed, budget, cache=None):
        from mars.context import ContextBudgetExceeded, call_tokens, dump

        result = list(messages)
        if packed['text']:
            start = next((i for i, m in enumerate(result) if m.get('role') not in ('system', 'developer')), len(result))
            result.insert(start, {'role': 'user', 'content': packed['text']})

        def count(obj):
            s = dump(obj)
            return sum(call_tokens(s[i : i + 16000]) for i in range(0, len(s), 16000))

        costs = [
            (max(count(m), 4096 * len(m['content'])) if isinstance(m.get('content'), list) else count(m)) + 16
            for m in result
        ]
        params = count(self.params) + 32
        size = sum(costs) + params
        if size > budget:
            raise ContextBudgetExceeded(f'最终请求超过输入预算 ({size} > {budget})，需要分批或减少必带材料')
        self.final_entries = packed['entries']
        rendered = {e['id'] for e in self.final_entries}
        if any(e.metadata.get('draft_source_row') and e.id not in rendered for e in self.entries):
            raise ContextBudgetExceeded('部分论文候选未进入请求，需要分批筛选')
        packed['draft'] = {
            'version': VERSION,
            'agent': self.plan.agent,
            'blocks': self.input_blocks,
            'changes': self.changes,
            'message_tokens': costs,
            'parameter_tokens': params,
            'tokens': size,
            'budget': budget,
            'precision_counts': dict(Counter(e['precision'] for e in self.final_entries)),
            'cache': dict(cache.stats) if cache else {},
            'elapsed_ms': round((perf_counter() - self.started) * 1000, 3),
        }
        return result
