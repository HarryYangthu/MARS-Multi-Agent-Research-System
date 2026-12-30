"""Cheap candidate checks shared by proposal pretests and evolution."""

from __future__ import annotations

from mars.model_errors import raise_configuration

import ast
import hashlib
import json
import time
from contextlib import nullcontext

import yaml
from pydantic import BaseModel, Field

from mars.config_edit import unmet_assignments
from mars.context import structured
from mars.llm import ModelStopped
from mars.objectives import check_gates, field, gates
from mars.osutil import io_path, retry_sharing
from mars.strategy import protocol
from mars.workspace import git


CONSISTENCY_QUESTION = (
    '检查代码是否实现所述结构、形状、参数与资源规格。以 researcher_updates 的明确修订为准。'
    '若有条件分支，按本次评测入口的实参和默认值判断实际分支。'
    'change 是待核验声明，只有 diff 和 checks 是实现证据。空 diff 不能推出源码现状。'
    '按规格逐项核对，尤其要检查实际构造的形状和维度、前后向依赖与参数更新是否一致、明确要求的测试和资源变化有无证据。'
    '区分 diff 中新增、删除和保留行。不能用注释、符号名或检查的 ok 代替实现证据。'
    '只要一项必需条件矛盾或缺证，passed=false。在 reason 中优先指出首个可定位的反例或缺证项，'
    '原样引用代码或检查字段并对照具体要求，禁止推断未展示的源码。全部符合才可通过。'
)


class CheckVerdict(BaseModel):
    passed: bool = Field(description='true only when the proposed distinction or implementation is substantiated')
    reason: str = ''


def fast_check(run, tag, payload, fallback):
    scope = run.llm.interactive(time.monotonic() + 15, seconds=15) if hasattr(run.llm, 'interactive') else nullcontext()
    try:
        with scope:
            answer = structured(
                run,
                'fast',
                [{'role': 'user', 'content': json.dumps(payload, ensure_ascii=False)}],
                CheckVerdict,
                tag=tag,
            )
        return {**answer.model_dump(), 'method': 'fast_model'}
    except (RuntimeError, ValueError, OSError, KeyError) as error:
        raise_configuration(error)
        if isinstance(error, ModelStopped):
            raise
        result = {**fallback, 'method': 'deterministic_fallback', 'error': type(error).__name__ + ': ' + str(error)}
        run.event('pretrain', '快模型检查使用程序降级', check=tag, **result)
        return result


def description(run, route, task):
    from mars.step1 import _similarity

    def words(change):
        return {
            'title': '',
            'mechanism_hypothesis': change.get('implementation_spec', ''),
            'one_sentence': change.get('summary', ''),
        }

    for record in route['history']:
        old = record.get('task', {})
        score = _similarity(words(task), words(old))
        if score <= 0.55:
            continue
        left, right = task.get('config_change'), old.get('config_change')
        if left and right and left != right:
            continue
        return {
            **fast_check(
                run,
                'step2.pretrain.description',
                {'question': '两项改动是否实质不同？passed=true 表示有实质区别。', 'previous': old, 'change': task},
                {'passed': False, 'reason': '相似度超过 0.55，快模型不可用，退回重提'},
            ),
            'similarity': score,
        }
    return {'passed': True, 'method': 'word_overlap'}


def measured_mismatches(claims, checks):
    """Compare only the project's actual check outputs to the handoff's declared fields."""
    mismatches = []
    for check, expected in claims.items():
        for name, wanted in expected.items():
            values = field(checks.get(check, {}), name)
            if not values or any(value != wanted for value in values):
                mismatches.append({'check': check, 'field': name, 'declared': wanted, 'measured': values})
    return mismatches


def consistency(run, workdir, task, implementation, checks):
    if any(result.get('ok') is False for result in checks.values()):
        return {'passed': False, 'method': 'project_checks', 'checks': checks}
    claims = task.get('implementation_claims') or {}
    mismatches = measured_mismatches(claims, checks)
    if mismatches:
        return {'passed': False, 'method': 'measured_claims', 'mismatches': mismatches}
    if implementation.get('method') == 'config_direct':
        return {'passed': True, 'method': 'verified_assignments', 'claims': claims}
    change = task.get('config_change') or {}
    if change.get('requires_code') is True and (
        problems := unmet_assignments(run.kernel, workdir, change.get('assignments') or [])
    ):
        return {
            'passed': False,
            'method': 'config_assignments',
            'mismatches': problems,
            'reason': '请核对实际评测入口。如果通过代码默认值或运行参数启用，修正文件赋值声明并验证实际启用的路径。',
        }
    return fast_check(
        run,
        'step2.pretrain.consistency',
        {
            'question': CONSISTENCY_QUESTION,
            'change': task,
            'checks': checks,
            'diff': git(workdir, 'diff', 'mars/base', 'HEAD'),
        },
        {
            'passed': bool(claims) and all(result.get('ok', True) for result in checks.values()),
            'reason': '仅按声明的可测规格和项目检查判定；未声明可测规格时退回修改',
        },
    )


def code_signature(run, workdir, task):
    # Match the original JSON signature byte for byte, without accumulating the entire checkout in RAM.
    hasher = hashlib.sha256()

    def encoded(value):
        return json.dumps(value, ensure_ascii=False, sort_keys=True).encode()

    prefix = [run.kernel.context.binding['id'], protocol(run), task.get('training_overrides', {})]
    hasher.update(encoded(prefix)[:-1] + b', [')
    for index, name in enumerate(filter(None, git(workdir, 'ls-files', '-z').split('\0'))):
        path = io_path(workdir / name)
        hasher.update((b', [' if index else b'[') + encoded(name) + b', ')
        value = None
        if path.is_symlink():
            value = path.readlink().as_posix()
        elif path.is_dir():
            # A gitlink in an index is a directory, not a file to open (Win32 reports EACCES).
            entry = git(workdir, 'ls-files', '--stage', '-z', '--', name).partition('\t')[0]
            if not entry.startswith('160000 '):
                raise ValueError(f'候选版本中的文件被目录替换：{name}')
            value = {'gitlink': entry.split()[1]}
        elif path.suffix == '.py' or path.suffix.lower() in ('.yaml', '.yml', '.json'):
            try:
                text = retry_sharing(path.read_bytes).decode('utf-8')
                if path.suffix == '.py':
                    value = ast.dump(ast.parse(text), include_attributes=False)
                else:
                    data = yaml.load(text, Loader=getattr(yaml, 'CSafeLoader', yaml.SafeLoader))
                    value = json.dumps(data, sort_keys=True, default=str)
            except (ValueError, TypeError, UnicodeError, SyntaxError, yaml.YAMLError):
                pass
        if value is None:
            hasher.update(b'"')
            with retry_sharing(path.open, 'rb') as source:
                while chunk := source.read(1024 * 1024):
                    hasher.update(chunk.hex().encode('ascii'))
            hasher.update(b'"')
        else:
            hasher.update(encoded(value))
        hasher.update(b']')
    hasher.update(b']]')
    return hasher.hexdigest()


def duplicate(run, signature, own_path, candidate=None):
    paths = [
        *(run.run_dir / 'step2').glob('*/i*/record.json'),
        *(run.run_dir / 'step1').glob('r*/pretests/*/record.json'),
    ]
    for path in sorted(paths):
        relative = str(path.relative_to(run.run_dir))
        if relative == own_path:
            continue
        record = run.load(relative)
        if candidate and record.get('branch') == 'cand/' + candidate:
            continue
        if (
            record.get('code_signature') == signature
            and not record.get('duplicate_of')
            and any(record.get('evidence', {}).get(stage) for stage in ('prequick', 'screen', 'verify'))
        ):
            return {
                'record': relative,
                'candidate': record['branch'],
                'evidence': record['evidence'],
                'result_level': record.get('result_level', 'not_reached'),
            }
    return None


def measure(evolver, prepared, call, record_path):
    """Publish measured evidence under a per-signature lock shared by concurrent candidate slots."""
    from mars import jobs
    from pathlib import Path

    run = evolver.run
    signature = prepared.get('code_signature')
    if not signature:
        return call(), None
    folder = run.path(f'novelty/{signature}/evidence.json').parent
    with jobs.control(folder):
        path = str((folder / 'evidence.json').relative_to(run.run_dir))
        owner = Path(prepared['workdir']).name
        saved = run.load(path) if run.has(path) else None
        repeated = prepared.get('duplicate_of')
        if not repeated and saved and saved['candidate'] != 'cand/' + owner:
            repeated = {**saved, 'record': saved['record'] if run.has(saved['record']) else path}
        if not repeated:
            repeated = duplicate(run, signature, record_path, owner)
        if repeated:
            evidence = {
                'duplicate': True,
                'reused_from': repeated['record'],
                'screen': repeated['evidence'].get('screen', {}),
                'reused_evidence': repeated['evidence'],
            }
            return evidence, repeated
        evidence = call()
        run.save(
            path,
            {'candidate': 'cand/' + owner, 'record': record_path, 'evidence': evidence, 'code_signature': signature},
        )
        return evidence, None


def initialization(run, checks):
    selected = [
        gate
        for gate in gates(run.contract.get('targets', {}), run.kernel.metrics['primary'])
        if 'check' in gate and 'acceptable' not in gate
    ]
    result = check_gates(selected, checks)
    stopped = [gate for gate in result['gates'] if not gate['ok'] and gate.get('stop')]
    return {'passed': not stopped, **result}
