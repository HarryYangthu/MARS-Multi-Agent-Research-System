"""Real-model director QA against read-only project evidence, with a disposable dialogue workspace."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import time
import re
import statistics
import math
from collections import Counter
from pathlib import Path

import yaml
from pydantic import BaseModel

from mars import api
from mars.director import ask
from mars.inspection import read
from mars.llm import LLM
from mars.presentation import internal_names
from mars.materials import declaration, write
from mars.project import resolve_path


class Grade(BaseModel):
    correct: bool
    reason: str


def deterministic_grade(checks, summary, answer):
    failures = []
    for fact in checks.get('facts', []):
        value = summary
        try:
            for key in fact['path'].split('/'):
                value = value[int(key)] if isinstance(value, list) else value[key]
            if value != fact['equals']:
                failures.append('source mismatch: ' + fact['path'])
        except (KeyError, IndexError, TypeError):
            failures.append('missing source: ' + fact['path'])
    failures += ['missing answer: ' + pattern for pattern in checks.get('required_regex', []) if not re.search(pattern, answer, re.S)]
    failures += ['incorrect answer: ' + pattern for pattern in checks.get('forbidden_regex', []) if re.search(pattern, answer, re.S)]
    return Grade(correct=not failures, reason='; '.join(failures) or '确定性来源字段与标准答案检查全部通过')


def distribution(values):
    ordered = sorted(values)
    return {'min': min(values), 'median': statistics.median(values), 'p90': ordered[max(0, math.ceil(.9 * len(ordered)) - 1)],
            'max': max(values), 'mean': round(statistics.mean(values), 3)} if values else {}


def calls_since(path, offset=0):
    return [row for row in (json.loads(line) for line in path.read_text().splitlines()[offset:])
            if 'role' in row and 'model' in row and 'event' not in row] if path.is_file() else []


def answer_evidence(root: Path, question: str):
    """Include the exact read-only tool results used for this answer, excluding model output."""
    path = root / 'runs/director.jsonl'
    history = [json.loads(line) for line in path.read_text().splitlines()] if path.is_file() else []
    positions = [index for index, row in enumerate(history) if row.get('text') == question]
    if not positions:
        return []
    index = positions[-1]
    start = history[index - 1]['ts'] if index else 0
    end = history[index]['ts']
    result = []
    for file in sorted((root / 'runs/director/activity').glob('activity-*.json')):
        row = json.loads(file.read_text())
        if start <= row['started'] <= end and row.get('status') == 'completed' and row['label'].get('zh') in {
            '查阅研究与项目记录', '核对回答中引用的名称'}:
            result.append({'kind': row['label']['zh'], 'request': row.get('inputs'), 'response': row.get('output')})
    return result


def snapshot(source: Path, destination: Path, run: str):
    destination.mkdir(parents=True)
    shutil.copytree(source / '.mars', destination / '.mars')
    (destination / 'runs').mkdir()
    if run:
        shutil.copytree(source / 'runs' / run, destination / 'runs' / run,
                        ignore=shutil.ignore_patterns('*.sqlite*', '*.png', '*.pdf', 'context', 'activity', 'sources'))
    for filename in ('mars.db', 'history.jsonl'):
        if (source / 'runs' / filename).is_file():
            if filename == 'mars.db':
                import sqlite3
                import tempfile
                with tempfile.TemporaryDirectory(dir=destination) as staging:
                    saved = Path(staging) / 'mars.db'
                    shutil.copy2(source / 'runs/mars.db', saved)
                    wal = source / 'runs/mars.db-wal'
                    if wal.is_file():
                        shutil.copy2(wal, saved.with_name('mars.db-wal'))
                    with sqlite3.connect(saved) as original:
                        with sqlite3.connect(destination / 'runs/mars.db') as copied:
                            original.backup(copied)
            else:
                shutil.copy2(source / 'runs' / filename, destination / 'runs' / filename)
    spec = declaration(destination)
    for field in ('path', 'setup_patch'):
        if spec.get('repo', {}).get(field):
            spec['repo'][field] = str(resolve_path(spec['repo'][field], source))
    for row in spec.get('datasets', []):
        row['data'] = str(resolve_path(row['data'], source))
    spec['context_sources'] = [str(resolve_path(p, source)) for p in spec.get('context_sources', [])]
    spec['prompts'] = {k: str(resolve_path(p, source)) for k, p in spec.get('prompts', {}).items()}
    write(destination, spec)
    if (source / 'runs/jobs').is_dir():
        for file in (source / 'runs/jobs').glob('*/job.json'):
            target = destination / 'runs/jobs' / file.parent.name
            target.mkdir(parents=True, exist_ok=True)
            row = json.loads(file.read_text())
            row.update(project_root=str(destination), pid=None)
            if row['state'] in {'running', 'waiting_model'}:
                row.update(state='interrupted', error='只读快照中的任务状态')
            (target / 'job.json').write_text(json.dumps(row, ensure_ascii=False))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--project', type=Path, required=True)
    parser.add_argument('--run', default='')
    parser.add_argument('--models', type=Path, required=True)
    parser.add_argument('--out', type=Path, required=True)
    parser.add_argument('--questions', type=Path, default=Path(__file__).with_name('director_questions.yaml'))
    parser.add_argument('--limit', type=int)
    parser.add_argument('--ids', nargs='*')
    parser.add_argument('--resume', action='store_true')
    parser.add_argument('--regrade', action='store_true')
    args = parser.parse_args()
    source = args.project.resolve()
    def fingerprint():
        return {str(p.relative_to(source)): hashlib.sha256(p.read_bytes()).hexdigest() for p in source.rglob('*') if p.is_file()}
    before = fingerprint()
    root = args.out.resolve() / 'project'
    os.environ['MARS_MODELS_CONFIG'] = str(args.models.resolve())
    if not args.resume and not args.regrade:
        snapshot(source, root, args.run)
    questions = yaml.safe_load(args.questions.read_text(encoding='utf-8'))
    if args.ids:
        questions = [question for question in questions if question['id'] in args.ids]
    previous = {}
    if args.regrade:
        original = args.out / 'result.json'
        if not (args.out / 'result-initial.json').exists():
            shutil.copy2(original, args.out / 'result-initial.json')
        previous = {q['id']: q for q in json.loads(original.read_text())['questions']}
    result = {'source': str(source), 'run': args.run, 'questions': [], 'grading': 'declared deterministic source and answer checks; real-model judge for other questions; identifier and internal-name checks'}
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / 'process.json').write_text(json.dumps({'pid': os.getpid(), 'started': time.time()}))
    judge = LLM(log_path=root / 'runs/qa-grading/llm_calls.jsonl')
    judge.project_root = None
    for question in questions[:args.limit]:
        started = time.monotonic()
        object_id = question.get('object', args.run) if question['page'] == 'run' else ''
        context = {'page': question['page'], 'object': object_id}
        entry = {'id': question['id'], 'question': question['question']}
        log_path = root / 'runs/director/llm_calls.jsonl'
        log_offset = len(log_path.read_text().splitlines()) if log_path.is_file() else 0
        try:
            gold = {'requested': read(root, question['topic'], object_id=object_id, section=question.get('section', 'progress'), context=context)}
            if args.run and not question.get('object'):
                gold['selected_contract'] = yaml.safe_load((root / 'runs' / args.run / 'contract.yaml').read_text())
                gold['selected_progress'] = read(root, 'research', object_id=args.run, context={'page': 'run', 'object': args.run})
            if question['topic'] in {'project', 'experiments'}:
                gold['experiment_summary'] = read(root, 'experiments')
            answer = previous[question['id']]['answer'] if args.regrade else ask(root, question['question'], context)
            entry['answer_seconds'] = round(time.monotonic() - started, 3)
            entry['model_calls'] = len(calls_since(log_path, log_offset))
            entry['read_rounds'] = sum(row['kind'] == '查阅研究与项目记录' for row in answer_evidence(root, question['question']))
            entry['answer'] = answer
            gold['project_declaration'] = read(root, 'project')
            gold['actual_read_results'] = answer_evidence(root, question['question'])
            if question['topic'] in {'project', 'materials', 'experiments'}:
                gold['search_space'] = api.search_space(project_root=root)
            if question['topic'] == 'materials':
                from mars.materials import documents
                gold['project_documents'] = documents(root)
            text = answer.get('args', {}).get('text', '')
            prompt = ('核对回答是否依据提供的真实记录回答了原问题。无信息时明确说没有记录属于正确。'
                      '不能把项目概况当研究过程答案，不能编造精读、核验、预算或结论。'
                      '标题、年份、链接以及已做与计划的区分按问题要求核对。允许简洁概括。'
                      '只评价问题要求的事实，不能要求无关内容。steps=0 按项目协议表示完整预算。额外但有记录依据的信息也可接受。返回 correct 和简短 reason。\n' +
                      json.dumps({'question': question['question'], 'page_context': context, 'answer': text, 'evidence': gold}, ensure_ascii=False))
            entry['phase'] = 'grading'
            if question.get('deterministic'):
                grade = deterministic_grade(question['deterministic'], read(root, 'research', section='summary', object_id=object_id), text)
            else:
                grade = judge.structured('fast', [{'role': 'user', 'content': prompt}], Grade, tag='bench.director.grade')
            visible = re.sub(r'\]\([^)]*\)|https?://[^\s<>]+', '', text)
            leaked = bool(re.search(r'candidate_id|director:summary|experiments 工具|\b[PS]\d{2,}\b|\b[0-9a-f]{32,64}\b', visible))
            names = internal_names(text)
            entry.update(answer=answer, correct=grade.correct and not leaked and not names and answer['action'] == 'answer',
                         reason=grade.reason, leaked=leaked, internal_names=names)
        except Exception as error:
            entry.update(correct=False, error=str(error))
        entry.setdefault('answer_seconds', round(time.monotonic() - started, 3))
        entry.setdefault('model_calls', len(calls_since(log_path, log_offset)))
        entry['seconds'] = round(time.monotonic() - started, 3)
        result['questions'].append(entry)
        result['accuracy'] = sum(q['correct'] for q in result['questions']) / len(result['questions'])
        result['answer_seconds_distribution'] = distribution([q['answer_seconds'] for q in result['questions'] if 'answer_seconds' in q])
        result['model_calls_distribution'] = dict(Counter(q['model_calls'] for q in result['questions'] if 'model_calls' in q))
        (args.out / 'result.json').write_text(json.dumps(result, ensure_ascii=False, indent=2))
        print(entry['id'], entry['correct'], entry['seconds'], flush=True)
    after = fingerprint()
    result['source_unchanged'] = before == after
    result['source_files_checked'] = len(before)
    (args.out / 'source-sha256.json').write_text(json.dumps(before, ensure_ascii=False, indent=2))
    calls = []
    for path in (root / 'runs/director/llm_calls.jsonl', root / 'runs/qa-grading/llm_calls.jsonl'):
        if not path.is_file():
            continue
        calls.extend(json.loads(line) for line in path.read_text().splitlines() if line.strip())
    measured = [c for c in calls if 'role' in c and 'event' not in c]
    known = all(c.get('input_tokens') is not None and c.get('output_tokens') is not None for c in measured)
    result['tokens'] = sum(c['input_tokens'] + c['output_tokens'] for c in measured) if known else None
    result['model_calls'] = len(measured)
    (args.out / 'result.json').write_text(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
