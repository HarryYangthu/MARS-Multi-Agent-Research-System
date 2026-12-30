"""Lazy summaries of raw project chunks and current-call evidence (never authored cards)."""

from __future__ import annotations

import json
import time
import uuid

from mars import jobs, osutil
from mars.context import ContextBudgetExceeded, call_tokens, dump
from mars.llm import ModelStopped, redact
from mars.model_errors import raise_configuration
from mars.project import digest

VERSION = 1
# New model summaries generated within one context assembly; the rest use the labelled head
# excerpt this time and get summarized on later calls (cache hits are not counted).
MAX_NEW_PER_CALL = 4


def head(entry, reason):
    text = entry.full[: entry.summary_limit]
    return (
        'card',
        text,
        {
            'summarizer': 'program:head',
            'summary_chars': len(text),
            'summary_cached': False,
            'summary_path': '',
            'summary_error': reason,
        },
    )


class Summaries:
    def __init__(self, llm, root, *, max_new=None):
        self.max_new = MAX_NEW_PER_CALL if max_new is None else max_new
        self.llm, self.root, self.results, self.generated = llm, root, {}, 0

    def __call__(self, entry):
        llm = self.llm
        spec = llm.roles.get('fast', {})
        identity = {
            'version': VERSION,
            'role': 'fast',
            'model': spec.get('model'),
            'provider': spec.get('provider'),
            'endpoint': llm.providers.get(spec.get('provider'), {}).get('api_base'),
            'source_hash': digest(entry.full),
            'limit': entry.summary_limit,
        }
        key = digest(identity)
        if key in self.results:
            return self.results[key]
        folder = self.root / 'runs/context-summaries'
        if getattr(self, 'draft_cache', None):
            # Read only completed atomic summaries. Never wait on a model or a writer lock.
            path = folder / (key + '.json')
            try:
                if not path.is_symlink() and path.stat().st_size < 65536:
                    record = json.loads(path.read_text(encoding='utf-8'))
                    cached = record['summary']
                    if (
                        record['identity'] == identity
                        and isinstance(cached, str)
                        and 0 < len(cached) <= entry.summary_limit
                    ):
                        return self._result(cached, record['summarizer'], path, True)
            except (KeyError, TypeError, OSError, ValueError):
                pass
            self.results[key] = self.draft_cache.excerpt(entry)
            return self.results[key]
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / (key + '.json')
        with (folder / f'.{key}.lock').open('a+', encoding='utf-8') as handle:
            # Serialize fills of the same source across calls/processes; different sources run in parallel.
            osutil.lock(handle, blocking=True)
            result = self._resolve(entry, identity, path)
        self.results[key] = result
        return result

    def _resolve(self, entry, identity, path):
        llm = self.llm
        try:
            cached = json.loads(path.read_text(encoding='utf-8'))
            text = cached.get('summary')
            if cached.get('identity') == identity and isinstance(text, str) and 0 < len(text) <= entry.summary_limit:
                return self._result(text, cached['summarizer'], path, True)
        except (OSError, ValueError):
            pass
        if self.max_new == 0:
            return head(entry, '本节点仅使用缓存摘要或原文摘录')
        messages = [
            {
                'role': 'user',
                'content': (
                    f'请将以下资料压缩为不超过 {entry.summary_limit} 个字符的摘要。覆盖全文，不要只取开头。'
                    '保留关键结论、数值、条件、反例与不确定性；不得补充资料外事实。只输出摘要正文。'
                    '\n<source>\n' + entry.full + '\n</source>'
                ),
            }
        ]
        input_tokens = sum(call_tokens(dump(m)) + 16 for m in messages) + 32
        output_tokens = entry.summary_limit
        reason = ''
        if 'fast' not in llm.roles:
            from mars.model_errors import ModelConfigurationError

            raise ModelConfigurationError('摘要缺少 fast 角色配置')
        if input_tokens + call_tokens(dump({'max_tokens': output_tokens})) > llm.context_budget('fast'):
            reason = 'fast 角色上下文预算不足'
        run = getattr(llm, 'context_run', None)
        if run:
            status = run.budget.snapshot()
            remaining = status['limits'].get('tokens', float('inf')) - status['used']['tokens']
            if (
                input_tokens + output_tokens > remaining
                or status['exhausted']
                or (getattr(run.budget, 'phase', '') == 'step1' and run.budget.step1_exhausted(status))
            ):
                reason = '研究预算不足以支付摘要调用'
        if not reason and self.generated >= self.max_new:
            reason = f'本次调用新生成摘要已达 {self.max_new} 条上限，其余先程序截取，后续调用补摘要'
        if reason:
            return self._fallback(entry, reason)
        self.generated += 1
        previous = llm._local.__dict__.copy()
        try:
            llm._local.context_request = {
                **previous.get('context_request', {}),
                'summary_entry': entry,
                'subject': entry.id,
            }
            # A summary is optional and bounded; it must never enter indefinite model outage waiting.
            deadline = min(time.monotonic() + 20, getattr(llm._local, 'recovery_deadline', float('inf')))
            with llm.interactive(deadline, seconds=20):
                text = llm.text('fast', messages, tag='context.summary', max_tokens=output_tokens).strip()
            if not text or len(text) > entry.summary_limit:
                return self._fallback(entry, '模型摘要为空或超过字符上限')
            manifest = getattr(llm._local, 'context_manifest', '')
            summarizer = 'model:fast/' + llm.roles['fast']['model']
            safe_text = text
            for provider in llm.providers.values():
                safe_text = redact(safe_text, llm._key(provider))
            jobs.atomic_json(
                path,
                {
                    'identity': identity,
                    'summary': safe_text,
                    'summarizer': summarizer,
                    'created_at': time.time(),
                    'context_manifest': manifest,
                },
            )
            return self._result(safe_text, summarizer, path, False)
        except ModelStopped:
            raise
        except Exception as error:
            raise_configuration(error)
            return self._fallback(entry, llm._error('fast', error))
        finally:
            llm._local.__dict__.clear()
            llm._local.__dict__.update(previous)

    def _result(self, text, summarizer, path, cached):
        return (
            'summary',
            text,
            {
                'summarizer': summarizer,
                'summary_chars': len(text),
                'summary_cached': cached,
                'summary_path': str(path.relative_to(self.root)),
            },
        )

    def _fallback(self, entry, reason):
        from mars.activity import Action, current

        item = Action(
            current(self.root, getattr(self.llm, 'context_run', None)),
            {'zh': '摘要未完成，程序截取开头', 'en': 'Summary unavailable; using head excerpt'},
            inputs={'entry_id': entry.id, 'source': entry.source},
            tag='context.summary',
            reason=reason,
            summarizer='program:head',
        )
        item.finish({'precision': 'card', 'summarizer': 'program:head', 'reason': reason}, status='degraded')
        self.llm._event('context_summary_fallback', tag='context.summary', entry_id=entry.id, reason=reason)
        return head(entry, reason)


def prepare_summary_call(llm, role, messages, params, directory, root):
    """Summary calls receive only their source, avoiding recursive collection/summarization."""
    used = sum(call_tokens(dump(m)) + 16 for m in messages) + call_tokens(dump(params)) + 32
    from mars.context_policy import VERSION as policy_version, input_budget

    enabled = getattr(getattr(llm, 'context_run', None), 'context_policy', policy_version) == policy_version
    capacity, budget = (
        input_budget(llm, role, params) if enabled else (llm.context_budget(role), llm.context_budget(role))
    )
    if used > budget:
        raise ContextBudgetExceeded('摘要输入超过 fast 上下文预算')
    entry = llm._local.context_request['summary_entry']
    row = {
        'id': entry.id,
        'kind': entry.kind,
        'precision': 'full',
        'source': entry.source,
        'original_chars': len(entry.full),
        'summary_chars': 0,
        'summary_cached': False,
        'summary_path': '',
        'summarizer': '',
        'content': entry.full,
    }
    value = {
        'role': role,
        'tag': 'context.summary',
        'node_id': 'context.summary',
        'entries': [row],
        'dropped': [],
        'downgraded': [],
        'messages': messages,
        'tokens': used,
        'budget': budget,
        **(
            {
                'policy': {
                    'version': policy_version,
                    'agent': 'summary_helper',
                    'limit': 0,
                    'supplement_tokens': 0,
                    'capacity': capacity,
                    'safety_margin': capacity - budget,
                }
            }
            if enabled
            else {}
        ),
        'accounting': 'local_token_estimate_with_utf8_floor',
    }
    from mars.context_draft import VERSION as DRAFT_VERSION

    if enabled and getattr(getattr(llm, 'context_run', None), 'context_draft', DRAFT_VERSION) == DRAFT_VERSION:
        value['draft'] = {
            'version': DRAFT_VERSION,
            'agent': 'summary_helper',
            'tokens': used,
            'budget': budget,
            'changes': [],
            'isolated': True,
        }
    for provider in llm.providers.values():
        value = redact(value, llm._key(provider))
    path = directory / 'context' / (uuid.uuid4().hex + '.json')
    path.parent.mkdir(parents=True, exist_ok=True)
    jobs.atomic_json(path, value)
    return messages, str(path.relative_to(root))
