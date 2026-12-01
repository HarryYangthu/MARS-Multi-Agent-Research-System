"""Cheap candidate checks shared by proposal pretests and evolution."""

from __future__ import annotations

from mars.model_errors import raise_configuration

import ast
import json
import time
from contextlib import nullcontext

import yaml
from pydantic import BaseModel, Field

from mars.context import structured
from mars.llm import ModelStopped
from mars.objectives import check_gates, field, gates
from mars.project import digest
from mars.strategy import protocol
from mars.workspace import git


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


def consistency(run, workdir, task, implementation, checks):
    mismatches = []
    if any(result.get('ok') is False for result in checks.values()):
        return {'passed': False, 'method': 'project_checks', 'checks': checks}
    claims = task.get('implementation_claims') or {}
    for check, expected in claims.items():
        for name, wanted in expected.items():
            values = field(checks.get(check, {}), name)
            if not values or any(value != wanted for value in values):
                mismatches.append({'check': check, 'field': name, 'declared': wanted, 'measured': values})
    if mismatches:
        return {'passed': False, 'method': 'measured_claims', 'mismatches': mismatches}
    if implementation.get('method') == 'config_direct':
        return {'passed': True, 'method': 'verified_assignments', 'claims': claims}
    return fast_check(
        run,
        'step2.pretrain.consistency',
        {
            'question': '检查代码是否实现所述结构、形状、参数与资源规格。对研究员在 researcher_updates 中明确修订的实现细节，以修订为准，同时核验代码和项目检查。',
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
    rows = []
    for name in git(workdir, 'ls-files', '-z').split('\0'):
        if not name:
            continue
        path = workdir / name
        if path.is_symlink():
            rows.append([name, path.readlink().as_posix()])
            continue
        raw = path.read_bytes()
        try:
            text = raw.decode('utf-8')
            if path.suffix == '.py':
                value = ast.dump(ast.parse(text), include_attributes=False)
            elif path.suffix.lower() in ('.yaml', '.yml', '.json'):
                value = json.dumps(yaml.safe_load(text), sort_keys=True, default=str)
            else:
                value = raw.hex()
        except (ValueError, TypeError, UnicodeError, SyntaxError, yaml.YAMLError):
            value = raw.hex()
        rows.append([name, value])
    return digest([run.kernel.context.binding['id'], protocol(run), task.get('training_overrides', {}), rows])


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
