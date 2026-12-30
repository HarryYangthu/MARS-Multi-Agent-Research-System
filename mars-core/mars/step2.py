"""Measured candidate evolution: implement, check, measure and select parents from the project archive."""

from __future__ import annotations

from mars.model_errors import account_failure, raise_configuration

import asyncio
from contextlib import suppress, nullcontext
import json
import os
import copy
import random
import shlex
import shutil
import statistics
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from collections import Counter
from pathlib import Path
from typing import Any, Literal

from pydantic import ConfigDict, Field, create_model

from mars.context import structured
from mars.gateway import LocalGateway
from mars.workspace import EvalJob, git, running_job, worse_by
from mars.run import Run, render
from mars.schemas import Decision, NextChange, Proposal, Suggestion
from mars.archive import Archive, merge_pair, select
from mars.control import Budget, ResearchStopped, notes, read
from mars.objectives import assess, check_gates, gates as contract_gates, numeric
from mars.objectives import field as field
from mars.codingagent import PermissionPolicy
from mars.coder import open_agent, TurnResult
from mars.recovery import attempt, degraded, optional
from mars.config_edit import (
    InvalidConfigChange,
    apply as apply_config,
    identity as task_identity,
    plan as config_plan,
    verify as verify_config,
)
from mars.strategy import policy, protocol, seed as trajectory_seed, confirmation_seeds, task_type
from mars import gates as review_gates

ALLOWED_COMMANDS = [
    "python ",
    "python3 ",
    "git status",
    "git diff",
    "git log",
    "ls",
    "cat ",
    "head ",
    "tail ",
    "grep ",
    "rg ",
    "sed -n",
    "wc ",
    "find ",
    "pytest",
]


def decision_choice_instruction(options):
    return (
        "本次仅从程序提供的选项中选择一个并写理由。只按 DecisionChoice 输出 option、reason 和必要的可选字段。"
        "前文的完整决策要求仅作判断依据，禁止输出 next_change、conclusion 或其他未列入 Schema 的字段。"
        "不得自主发起寻优。\n" + json.dumps(options, ensure_ascii=False)
    )


class Evolver:
    def __init__(self, run: Run) -> None:
        self.run, self.kernel, self.budget = run, run.kernel, run.contract["budget"]
        self.targets = run.contract.get("targets") or {}
        from mars.datasets import select

        rows = [{'name': name, **row} for name, row in self.kernel.cfg['datasets'].items()]
        self.datasets = select(
            rows, self.targets.get('datasets', self.kernel.cfg.get('default_datasets', [row['name'] for row in rows]))
        )
        self.stage_datasets = {
            stage: select(rows, (self.budget.get(stage) or {}).get('datasets', self.datasets))
            for stage in ('screen', 'verify')
        }
        from mars.holdout import datasets as holdout_datasets

        private = set(holdout_datasets(run))
        self.stage_datasets = {
            stage: [name for name in names if name not in private] for stage, names in self.stage_datasets.items()
        }
        self.datasets = list(dict.fromkeys([*self.stage_datasets['screen'], *self.stage_datasets['verify']]))
        if not self.datasets:
            raise ValueError('先导入数据并选择任务数据集')
        self.kernel.validate(self.datasets)
        self.metrics = self.kernel.metrics
        self.primary = self.metrics["primary"]
        self._baseline_lock = threading.Lock()
        self.ledger = Budget(run)
        self.archive = Archive(run)
        self.policy = policy(run)
        # A contract with reserved holdout data keeps its independent final-verification protocol.
        self.direct_training = 'training_loop' in self.kernel.cfg['evaluate'] and not private
        self.patch_spec = (
            self.kernel.cfg['evaluate']['training_loop'].get('direct_patch') if self.direct_training else None
        )
        self.training_protocol = protocol(run)
        from mars.pipeline import preparation_slots

        preparation_slots(run)

    def _evaluation(self, workdir, dataset, steps, seed, **kwargs):
        selected = getattr(self, 'policy', {})
        job = EvalJob(
            workdir,
            dataset,
            steps,
            seed,
            resume_training=getattr(self, 'direct_training', False) or selected.get('resume_training', False),
            protocol=getattr(self, 'training_protocol', None),
            **kwargs,
        )
        if job.baseline and job.resume_training and job.protocol:
            from mars.training import trajectory_path

            # Baseline inputs are fixed by the binding, dataset, seed and evaluator.
            # Resume an older study-owned checkpoint if it has already been measured.
            commit = self.kernel.baseline_commit('HEAD', workdir)
            overrides = self.kernel.validate_overrides(job.overrides, True)
            old = trajectory_path(self.kernel, job, commit, overrides)
            if not (old / 'state.json').is_file():
                job.protocol = None
        return job

    def _worse(self, name: str, candidate: float, baseline: float) -> float:
        return worse_by(self.metrics["fields"][name], candidate, baseline)

    def baseline(self, stage: str) -> dict[str, Any]:
        with self._baseline_lock:
            return self._baseline(stage)

    def _baseline(self, stage: str) -> dict[str, Any]:
        self.run.check_integrity('stage:step2.baseline')
        cache = f"step2/baseline_{stage}.json"
        if self.run.has(cache) and all(r.get("condition_fingerprint") for r in self.run.load(cache).values()):
            return self.run.load(cache)
        base = self.kernel.base
        summary = {}
        if stage == "screen":
            s = self.budget["screen"]
            results = self.ledger.evaluate_many(
                [
                    self._evaluation(
                        base, d, s["steps"], seed, baseline=True, label=self._label("baseline", None, stage)
                    )
                    for d in self.stage_datasets["screen"]
                    for seed in s["seeds"]
                ]
            )
            for d in self.stage_datasets["screen"]:
                runs = [r for r in results if r["dataset"] == d]
                for seed in s["seeds"]:
                    result = next((r for r in runs if r.get("seed") == seed), None)
                    if (
                        result is None
                        or not result.get("ok")
                        or not numeric(result.get("metrics", {}).get(self.primary))
                    ):
                        reason = result.get("error") or "主指标无效" if result else "缺少评测结果"
                        raise RuntimeError(f"基线在数据集 {d} 种子 {seed} 上评测失败：{reason}")
                values = [r["metrics"][self.primary] for r in runs]
                # Robust statistics: one unconverged seed must not inflate the noise margin (median and 1.4826*MAD).
                median = statistics.median(values)
                spread = 1.4826 * statistics.median(abs(v - median) for v in values)
                from mars_memory.capture import baseline_summary

                summary[d] = baseline_summary(
                    runs,
                    {
                        "metrics": {
                            name: statistics.median(r["metrics"][name] for r in runs if numeric(r["metrics"].get(name)))
                            for name in self.metrics["fields"]
                            if all(numeric(r["metrics"].get(name)) for r in runs)
                        },
                        "metric_margins": {
                            name: max(
                                float(s.get("margin_floor", 0)),
                                2
                                * 1.4826
                                * statistics.median(
                                    abs(r["metrics"][name] - statistics.median(x["metrics"][name] for x in runs))
                                    for r in runs
                                ),
                            )
                            for name in self.metrics["fields"]
                            if all(numeric(r["metrics"].get(name)) for r in runs)
                        },
                        "primary_seeds": values,
                        "spread": spread,
                        "statistic": "median/MAD",
                        "outlier_seeds": [v for v in values if abs(v - median) > max(3 * spread, 1e-12) and spread > 0],
                        "margin": max(float(s.get("margin_floor", 0.0)), 2 * spread),
                        "run_dir": runs[0]["run_dir"],
                        "plots": runs[0].get("plots", []),
                    },
                )
        else:
            from mars.validation import margin
            from mars_memory.capture import baseline_summary

            v = self.budget["verify"]
            seeds = v.get('baseline_seeds', [v['seed']]) if self.policy['adaptive_seeds'] else [v['seed']]
            results = self.ledger.evaluate_many(
                [
                    self._evaluation(
                        base, d, v['steps'], seed, baseline=True, label=self._label('baseline', None, stage)
                    )
                    for d in self.stage_datasets['verify']
                    for seed in seeds
                ]
            )
            for dataset in self.stage_datasets['verify']:
                runs = [result for result in results if result['dataset'] == dataset]
                if any(not result['ok'] for result in runs):
                    raise RuntimeError(f"完整基线在数据集 {dataset} 上评测失败")
                summary[dataset] = baseline_summary(
                    runs,
                    {
                        'metrics': {
                            name: statistics.median(r['metrics'][name] for r in runs)
                            for name in self.metrics['fields']
                            if all(numeric(r['metrics'].get(name)) for r in runs)
                        },
                        'metric_margins': {
                            name: margin([r['metrics'][name] for r in runs], self.policy['noise_floor'])
                            for name in self.metrics['fields']
                            if all(numeric(r['metrics'].get(name)) for r in runs)
                        },
                        'noise_source': 'baseline_mad' if len(runs) > 1 else 'strategy.noise_floor',
                        'seeds': seeds,
                        'run_dir': runs[0]['run_dir'],
                        'plots': runs[0].get('plots', []),
                    },
                )
        self.run.save(cache, summary)
        self.run.event("step2", f"基线 {stage} 就绪", summary={k: v["metrics"] for k, v in summary.items()})
        return summary

    def _label(self, route_id: str, tag: str | None, stage: str) -> dict[str, Any]:
        from mars.jobs import current_directory

        job_dir = current_directory()
        return {
            "source": "research",
            "task_id": job_dir.name if job_dir else self.run.run_dir.name,
            "run_id": self.run.run_dir.name,
            "route": route_id,
            "iteration": int(tag[1:]) if tag else None,
            "stage": stage,
        }

    def _implement(
        self, route: dict[str, Any], workdir: Path, task: dict[str, Any], tag: str, runtime: Path | None = None
    ) -> dict[str, Any]:
        self.run.check_integrity('stage:step2.implement')
        if self.patch_spec and runtime is None:
            from mars.direct_patch import implement

            return implement(self, route, workdir, task, tag, self.patch_spec)
        runtime = runtime or self.run.path(f"step2/{route['id']}/{tag}/codingagent")
        from mars.skills import coding_entries

        skill_entries = coding_entries(self.kernel.scope.root, self.run.contract.get('skills', []), runtime)
        cfg = self.kernel.cfg
        python = cfg["python"]
        quote = subprocess.list2cmdline if os.name == "nt" else shlex.join
        corrections = self._pending_notes(route)['pending']
        notes_for_coder = [
            note['text']
            for note in [*(task.get('operator_notes') or []), *(task.get('researcher_updates') or []), *corrections]
            if note.get('text')
        ]
        brief = {
            key: task[key]
            for key in (
                'modules',
                'summary',
                'implementation_spec',
                'primary_block',
                'blocks',
                'key_parameters',
                'config_change',
                'training_overrides',
                'training_feedback',
                'implementation_claims',
            )
            if task.get(key)
        }
        if task.get('kind') == 'initial' and 'modules' not in brief and route['proposal'].get('changes'):
            brief['modules'] = route['proposal']['changes']
        if notes_for_coder:
            brief['researcher_notes'] = list(dict.fromkeys(notes_for_coder))
        prompt = render(
            "implement",
            task=brief,
            constraints=self.run.contract.get("constraints", []),
            targets=self.targets,
            editable=cfg["editable_files"],
            config_keys=cfg["editable_config_keys"],
            domain_rules=cfg["prompts"].get("implement") or "（项目未提供编码规则）",
        )
        from mars_memory.workflow import options as memory_options, transfer

        task_ref, _ = transfer(self.run, 'coding_task', task)
        prompt += '\n' + json.dumps(task_ref, ensure_ascii=False)
        if skill_entries:
            prompt += '\n# 指定技能\n' + '\n'.join(entry.full for entry in skill_entries)
        if self.run.llm.profile("strong")["tier"] == "weak":
            prompt += "\n当前使用弱档模型。只执行给定改动、诊断和评测，不得自主发起寻优任务。"
        data_roots = [
            Path(spec["data"]) if Path(spec["data"]).is_dir() else Path(spec["data"]).parent
            for spec in cfg["datasets"].values()
            if spec.get('location') != 'remote'
        ]
        policy = PermissionPolicy(
            [workdir, runtime, self.kernel.pack, Path(python).parents[1], *data_roots],
            ALLOWED_COMMANDS + [python + " ", quote([python]) + " "],
        )  # the project's python
        turns: list[dict[str, Any]] = []

        async def session_loop() -> dict | None:
            from mars.jobs import atomic_json
            from mars.llm import ModelStopped

            receipt = runtime / 'recovery.json'
            recovery = json.loads(receipt.read_text(encoding='utf-8')) if receipt.is_file() else {}
            turns.extend(recovery.get('turns', []))
            last = turns[-1] if turns else {}
            checked_on_resume = last.get('status') == 'timeout' and last.get('error') == 'active time exhausted'
            # An account outage can arrive after the agent wrote its files. On an explicit resume,
            # recheck those edits locally before spending another coding turn.
            saved_account_edit = (
                last.get('changed_files') and not last.get('violations') and account_failure(last.get('error'))
            )
            if checked_on_resume or saved_account_edit:
                changed = self.kernel.changed_files(workdir, against='HEAD')
                if changed and not self.kernel.check_scope(workdir):
                    checks = self.kernel.checks(workdir, 'implement')
                    if checks and all(check.get('ok') for check in checks.values()):
                        recheck = {'changed_files': changed, 'checks': checks, 'status': 'passed'}
                        checkpoint = runtime / 'resume-checks.json'
                        atomic_json(checkpoint, recheck)
                        review_gates.automatic(
                            self.run,
                            'code',
                            'program',
                            'pass',
                            json.dumps(recheck, ensure_ascii=False),
                            artifacts=[str(checkpoint.relative_to(self.run.run_dir))],
                            family=route['id'].split('-repair')[0],
                            iteration=int(tag[1:]),
                            check='resume_checks',
                        )
                        self.run.event('implement', '续跑时已验证上次编码改动，进入训练前检查', files=changed)
                        return recheck
            progress = recovery.get('progress', '')
            message = prompt + (
                '\n继续已有工作区，先检查现有改动。已完成到：\n' + recovery['summary'] if recovery else ''
            )
            previous_failures = {k: v for k, v in last.get('checks', {}).items() if not v.get('ok')}
            if previous_failures:
                message += '\n上次未通过的项目检查：' + json.dumps(previous_failures, ensure_ascii=False)
            failures, continuations, turn, waiting = 0, 0, 0, False
            deadline = getattr(self.run.llm._local, 'recovery_deadline', float('inf'))
            initial_notes = {note.get('text') for note in corrections}

            def operator_updates():
                return [
                    note['text']
                    for note in self._pending_notes(route)['pending']
                    if note.get('text') and note['text'] not in initial_notes
                ]

            from mars.artifact_storage import coding_storage

            with coding_storage(self.run, runtime), LocalGateway(self.run.llm, "coder", runtime / "gateway") as gateway:
                gateway.operator_updates = operator_updates
                gateway.context_request = {
                    'tool_output_dir': str((runtime / 'tool-output').resolve()),
                    'parent': route.get('parent', ''),
                    'family': route['id'].split('-repair')[0],
                    'iteration': int(tag[1:]),
                    'coding_gate_feedback': True,
                    'library_query': str(task.get('summary') or route['proposal'].get('title') or ''),
                    'memory_options': memory_options(route.get('proposal', {})),
                    'skill_entries': skill_entries,
                }
                try:
                    while turn <= int(self.budget['repair_turns']):
                        self.run.llm._sleep(0)
                        session = open_agent(
                            self.run.llm.roles['coder'].get('agent', 'zcode'),
                            worktree=workdir,
                            runtime=runtime,
                            gateway=gateway,
                            policy=policy,
                            context_window=self.run.llm.context_budget('coder'),
                            paused_seconds=lambda: self.run.llm.waiting_seconds,
                        )
                        before, files, started = (
                            git(workdir, 'diff', 'HEAD'),
                            set(self.kernel.changed_files(workdir)),
                            asyncio.get_running_loop().time(),
                        )
                        try:
                            await session.start()
                            result = await session.run_turn(
                                workdir,
                                message,
                                cfg['editable_files'],
                                timeout=60 * float(self.budget['codingagent_minutes']),
                            )
                        except (ConnectionError, TimeoutError, OSError) as error:
                            if isinstance(error, ModelStopped):
                                raise
                            result = TurnResult(
                                'error', [], '', {}, '', asyncio.get_running_loop().time() - started, str(error)
                            )
                        finally:
                            await session.close()
                        reverted = self._revert_out_of_scope(workdir)
                        violations = self.kernel.check_scope(workdir)
                        changed = [
                            p
                            for p in self.kernel.changed_files(workdir, against='HEAD')
                            if self.kernel.editable(p, workdir)
                        ]
                        worked = bool(
                            result.tool_events
                            or result.summary.strip()
                            or git(workdir, 'diff', 'HEAD') != before
                            or set(changed) - files
                        )
                        infrastructure = (
                            not worked or result.seconds < 30 and result.status in ('failed', 'error', 'stopped')
                        )
                        error = result.error or f'编码代理 {result.status}：' + (
                            '已保留未完成的改动' if changed else '未产生有效改动'
                        )
                        timed_out_with_diff = (
                            result.status == 'timeout'
                            and result.error == 'active time exhausted'
                            and changed
                            and not violations
                        )
                        checks = (
                            self.kernel.checks(workdir, 'implement')
                            if (result.status == 'completed' and changed) or timed_out_with_diff
                            else {}
                        )
                        checked_timeout = bool(
                            timed_out_with_diff and checks and all(c.get('ok') for c in checks.values())
                        )
                        repairable_timeout = timed_out_with_diff and checks and turn < int(self.budget['repair_turns'])
                        failed = result.status != 'completed' and not (checked_timeout or repairable_timeout)
                        if not failed and not changed:
                            error = '本轮相对父提交没有可修改文件的差异。请落实原任务中的改动，或指出具体阻塞。'
                        accepted = (
                            bool(changed)
                            and not failed
                            and not violations
                            and all(c.get('ok') for c in checks.values())
                        )
                        turns.append(
                            {
                                "turn": turn,
                                "status": result.status,
                                "accepted": accepted,
                                "seconds": round(result.seconds, 1),
                                "final_text": result.summary[-1500:],
                                "reverted": reverted,
                                'changed_files': changed,
                                'usage': result.usage,
                                'log_path': result.log_path,
                                'error': error if result.status != 'completed' or not changed else '',
                                'worked': worked,
                                "violations": violations,
                                "checks": checks,
                                "denials": list(session.denials),
                            }
                        )
                        progress = result.summary[-1500:] or progress
                        summary = f'保留文件：{changed}；最近进展：{progress}；工具：{result.tool_events[-8:]}；中断原因：{error}'
                        atomic_json(receipt, {'summary': summary, 'progress': progress, 'turns': turns})
                        review_gates.automatic(
                            self.run,
                            'code',
                            'program',
                            'pass' if accepted else 'return',
                            json.dumps(turns[-1], ensure_ascii=False),
                            artifacts=[str(receipt.relative_to(self.run.run_dir))],
                            tags=('coder.', 'step2.implement'),
                            check='implementation_turn',
                            family=route['id'].split('-repair')[0],
                            iteration=int(tag[1:]),
                        )
                        if hasattr(self.run.llm, 'raise_if_account_error'):
                            self.run.llm.raise_if_account_error()
                        if checked_timeout:
                            self.run.event('implement', '编码到时，已有改动通过项目检查，继续验证', files=changed)
                        if failed:
                            # Agent RPC may return a string instead of raising the gateway exception.
                            self.run.llm._fail_configuration('coder', RuntimeError(error))
                            self.run.event(
                                'implement',
                                '编码服务中断，保留工作区',
                                reason=error,
                                worked=worked,
                                seconds=result.seconds,
                            )
                            if result.status == 'timeout' and result.error == 'active time exhausted':
                                raise RuntimeError(error)
                            if not infrastructure and (result.status in ('timeout', 'completed') or continuations >= 2):
                                raise RuntimeError(error)
                            continuations += int(not infrastructure)
                            failures = failures + 1 if infrastructure else 0
                            if failures >= 3 and not waiting:
                                self.run.llm._waiting_state(True, 'coder', 'coding_service')
                                waiting = True
                                self.run.llm._local.recovery_deadline = float('inf')
                            delay = self.run.llm.wait_probe_seconds if waiting else min(60, 2 ** min(failures, 6))
                            self.run.event(
                                'recovery',
                                '等待模型/编码服务恢复' if waiting else '编码服务暂不可用，退避后续做',
                                delay_seconds=delay,
                                reason=error,
                            )
                            self.run.llm._sleep(delay)
                            message = prompt + '\n继续已有工作区，先检查现有改动。已完成到：\n' + summary
                            continue
                        if waiting:
                            self.run.llm._waiting_state(False, 'coder', 'coding_service')
                            waiting = False
                        if accepted:
                            return
                        message = (
                            prompt
                            + '\n'
                            + render(
                                "repair",
                                violations=violations,
                                checks={name: check for name, check in checks.items() if not check.get('ok')},
                                reverted=reverted,
                                status=result.status,
                                error=turns[-1]['error'],
                            )
                        )
                        turn += 1
                finally:
                    if waiting:
                        self.run.llm._waiting_state(
                            False,
                            'coder',
                            'coding_service',
                            resumed=not self.run.llm.stop_event.is_set() and self.run.llm._configuration_error is None,
                        )
                    self.run.llm._local.recovery_deadline = deadline

        from mars.activity import action

        with (
            running_job(
                {"kind": "codingagent", **self._label(route["id"], tag, "implement"), "target": "local"},
                self.kernel.jobs,
            ),
            action(
                self.run.run_dir,
                {'zh': '实现并检查候选代码', 'en': 'Implementing and checking candidate code'},
                inputs=task,
            ) as activity,
        ):
            recheck = asyncio.run(session_loop())
            result = {
                'ok': bool(recheck) or bool(turns and turns[-1].get('accepted')),
                **({'resume_checks': recheck} if recheck else {}),
                'turns': turns,
                'method': 'codingagent',
            }
            activity.finish(result, error='候选代码未通过检查' if not result['ok'] else None)
            return result

    def _configuration_plan(self, route, workdir, task, tag):
        """Reject provably invalid assignments before writing, with two durable correction attempts."""
        prefix = f"step2/{route['id']}/{tag}"
        journal = prefix + '/config-write.json'
        if self.run.has(journal):
            receipt = self.run.load(journal)
            if receipt['task'] != task_identity(task):
                raise ValueError('配置直写检查点与任务不一致，已保留工作区')
            return task, receipt, ''
        if self.direct_training:
            try:
                receipt, reason = config_plan(self.kernel, workdir, task)
            except InvalidConfigChange as error:
                return task, None, str(error)
            if receipt and self.kernel.changed_files(workdir, against='HEAD'):
                return task, None, '已有未提交改动，交由编码代理继续'
            return task, receipt, reason
        if task_type(self.run) == 'configuration':
            receipt, reason = config_plan(self.kernel, workdir, task)
            if not receipt:
                raise InvalidConfigChange('配置组合型候选无法直写：' + reason)
            from mars.resource_map import feasible_assignment

            receipt['configuration_index'] = feasible_assignment(self.run, task)
            return task, receipt, ''
        validation_path = prefix + '/config-validation.json'
        validation = (
            self.run.load(validation_path) if self.run.has(validation_path) else {'repairs': 0, 'rejections': []}
        )
        while True:
            try:
                receipt, reason = config_plan(self.kernel, workdir, task)
                if receipt and self.kernel.changed_files(workdir, against='HEAD'):
                    return task, None, '已有未提交改动，交由编码代理继续'
                return task, receipt, reason
            except InvalidConfigChange as error:
                validation['rejections'].append({'task': task, 'error': str(error)})
                self.run.save(validation_path, validation)
                self.run.event(
                    'step2',
                    '配置赋值无效，重新提出本轮改动',
                    route=route['id'],
                    iteration=route['iteration'] + 1,
                    reason=str(error),
                )
                if validation['repairs'] >= 2:
                    raise InvalidConfigChange('配置赋值重提两次仍无效：' + str(error)) from error
                validation['repairs'] += 1
                self.run.save(validation_path, validation)
                corrected = structured(
                    self.run,
                    'strong',
                    [
                        {
                            'role': 'user',
                            'content': '程序拒绝了本轮配置赋值。修正后重新给出完整改动；本次不计候选轮次。\n'
                            + json.dumps(
                                {
                                    'change': task,
                                    'error': str(error),
                                    'editable_files': self.kernel.cfg['editable_files'],
                                    'editable_config_keys': self.kernel.cfg['editable_config_keys'],
                                    'editable_configs': self.kernel.cfg.get('editable_configs', {}),
                                },
                                ensure_ascii=False,
                            ),
                        }
                    ],
                    NextChange,
                    tag='step2.change.repair',
                    family=route['id'],
                    parent=route['parent'],
                    iteration=route['iteration'] + 1,
                )
                task = {**task, **corrected.model_dump()}
                self.run.save(prefix + '/task.json', task)

    def _write_configuration(self, route, workdir, tag, receipt):
        from mars.activity import action

        journal = f"step2/{route['id']}/{tag}/config-write.json"
        self.run.save(journal, receipt)  # durable before the first file is touched
        with action(
            self.run.run_dir, {'zh': '配置直写', 'en': 'Writing configuration'}, inputs=receipt['assignments']
        ) as activity:
            started = time.monotonic()
            apply_config(workdir, receipt)
            if 'result' not in receipt:
                violations = self.kernel.check_scope(workdir)
                checks = self.kernel.checks(workdir, 'implement')
                # Checks may execute arbitrary project commands. Check their writes as well.
                violations = list(dict.fromkeys([*violations, *self.kernel.check_scope(workdir)]))
                verify_config(self.kernel, workdir, receipt)
                ok = not violations and all(check.get('ok') for check in checks.values())
                error = (
                    ''
                    if ok
                    else '配置直写未通过项目检查：'
                    + '；'.join(
                        [
                            *violations,
                            *(
                                f"{name}: {check.get('error') or check}"
                                for name, check in checks.items()
                                if not check.get('ok')
                            ),
                        ]
                    )
                )
                receipt['result'] = {
                    'ok': ok,
                    'method': 'config_direct',
                    'turns': [],
                    'checks': checks,
                    'violations': violations,
                    'assignments': receipt['assignments'],
                    'error': error,
                    'seconds': round(time.monotonic() - started, 6),
                    **(
                        {'configuration_index': receipt['configuration_index']}
                        if 'configuration_index' in receipt
                        else {}
                    ),
                }
                self.run.save(journal, receipt)
                self.run.event(
                    'step2',
                    '配置直写完成' if ok else '配置直写实现失败',
                    route=route['id'],
                    iteration=int(tag[1:]),
                    **receipt['result'],
                )
            result = receipt['result']
            verify_config(self.kernel, workdir, receipt)
            activity.finish(result, error=result['error'] or None)
            return result

    def implement_once(self, spec: str, parent: str = "mars/base") -> dict[str, Any]:
        """Implement and check once; api.evaluate measures the committed checkout."""
        self.run.begin_model_attempt()
        self.run.check_integrity('stage:step2.implement_once')
        from mars.jobs import atomic_json

        if self.run.has("implement/result.json") and self.run.load("implement/result.json").get('ok'):
            return self.run.load("implement/result.json")
        name = f"{self.run.run_dir.name}-impl"
        title = spec.strip().splitlines()[0][:120] if spec.strip() else "user design"
        if self.run.has("implement/code.json") and self.run.load("implement/code.json").get('ok'):
            result = self.run.load("implement/code.json")
            workdir = Path(result["candidate_dir"])
        else:
            workdir = self.kernel.create_candidate(name, parent)
            route = {"id": "IMPL", "proposal": {"title": title, "implementation_spec": spec}, "history": []}
            task = {"summary": title, "implementation_spec": spec, "kind": "initial"}
            self.run.event("implement", "开始实现", parent=parent)
            implementation = self._implement(route, workdir, task, "i1", runtime=self.run.path("implement/codingagent"))
            final = implementation["turns"][-1] if implementation["turns"] else {}
            result = {
                "ok": implementation["ok"],
                "candidate_dir": str(workdir),
                "branch": f"cand/{name}",
                "changed_files": self.kernel.changed_files(workdir),
                "violations": final.get("violations"),
                "checks": final.get("checks"),
                "turns": [{k: v for k, v in t.items() if k != "final_text"} for t in implementation["turns"]],
                "summary": final.get("final_text", ""),
            }
            atomic_json(self.run.path("implement/code.json"), result)
        commit = self.kernel.commit(workdir, f"MARS implement: {title[:60]}")
        result["commit"] = commit
        if result["ok"]:
            measured = self.kernel.checks(workdir, "measure")
            result["measure_checks"], result["gates"] = (
                measured,
                check_gates(self.targets.get("checks") or [], measured),
            )
        self._archive_candidate(name, parent, commit, title, 'IMPL')
        atomic_json(self.run.path("implement/result.json"), result)
        self.run.event(
            "implement", f"实现{'完成' if result['ok'] else '失败'}", candidate_dir=str(workdir), commit=commit[:10]
        )
        return result

    def _archive_candidate(
        self, name: str, parent: str, commit: str, summary: str, family: str = '', stage: str = 'screen'
    ) -> None:
        from mars.store import Store

        parent_id = (
            parent.removeprefix('cand/')
            if parent.startswith('cand/')
            else 'baseline:' + git(self.kernel.base, 'rev-parse', parent)
        )
        Store(self.kernel.scope.root).record_candidate(
            name, parents=[parent_id], commit_hash=commit, summary=summary, family=family, stage=stage
        )

    def _revert_out_of_scope(self, workdir: Path) -> list[str]:
        import uuid
        from mars.osutil import io_path, retry_sharing

        reverted = []
        for path in self.kernel.changed_files(workdir):
            if not self.kernel.editable(path, workdir):
                if git(workdir, "ls-files", "--", path):
                    git(workdir, "checkout", "HEAD", "--", path)
                else:
                    stray = io_path(workdir / path)
                    if stray.is_dir() and not stray.is_symlink():
                        # Git reports an untracked nested checkout as one directory. Keep its contents.
                        saved = io_path(self.run.path(f'recovered-files/{uuid.uuid4().hex}/{stray.name}'))
                        saved.parent.mkdir(parents=True, exist_ok=True)
                        retry_sharing(stray.rename, saved)
                    else:
                        retry_sharing(stray.unlink, missing_ok=True)
                reverted.append(path)
        if reverted:
            self.run.event('implement', '已撤销未允许的改动或同步冲突副本', files=reverted)
        return reverted

    def _diagnose(self, workdir: Path, spec: dict[str, Any], output: str | None = None) -> dict[str, Any]:
        """A diagnostic declared by the project, run by the system (on the baseline's or the candidate's screen output)."""
        declared = self.kernel.cfg["diagnostics"].get(spec.get("name", ""))
        if declared is None:
            from mars import tools

            if spec.get("name") == "hpo" and self.run.llm.profile("strong")["tier"] == "weak":
                return {**spec, "error": "弱档不自主发起寻优"}
            try:
                with tools.Registry(
                    self.kernel.scope.root, contract=self.run.contract, run_dir=self.run.run_dir
                ) as registry:
                    catalog = {item["name"]: item for item in registry.catalog()}
                    if catalog.get(spec["name"], {}).get("consumes_compute"):
                        result = attempt(self.run, 'step2.tool.' + spec['name'], lambda: self._tool_task(workdir, spec))
                    else:
                        self.ledger.check()
                        result = attempt(
                            self.run,
                            'step2.tool.' + spec['name'],
                            lambda: registry.run(spec["name"], spec.get("args", {})),
                        )
                    return {**spec, "result": result}
            except ResearchStopped:
                raise
            except (ValueError, RuntimeError, OSError) as error:
                from mars.llm import ModelStopped

                raise_configuration(error)
                if isinstance(error, ModelStopped):
                    raise
                self.ledger.check(include_evaluations=False)
                return {**spec, "error": str(error)}
        if declared.get("source") == "baseline":
            workdir, output = self.kernel.base, next(iter(self.baseline("screen").values()))["run_dir"]
        extra = {"output": output} if output else {}
        if spec.get("args"):  # passed like evaluation overrides: a JSON file
            from mars.workspace import digest

            args = self.run.path(f"step2/diagnostic-args/{digest(spec['args'])}.json")
            args.write_text(json.dumps(spec["args"], ensure_ascii=False), encoding="utf-8")
            extra["overrides"] = str(args)
        return {**spec, "result": self.kernel.command("diagnostics", spec["name"], workdir, **extra)}

    def _tool_task(self, workdir: Path, spec: dict) -> Any:
        from mars import jobs
        from mars.project import digest

        root = self.kernel.scope.root
        receipt = f"step2/diagnostic-tools/{digest([str(workdir), spec])}.json"
        if not self.run.has(receipt):
            self.ledger.check()
        with jobs.control(self.run.run_dir):
            if self.run.has(receipt):
                identity = self.run.load(receipt)["job_id"]
            else:
                identity = jobs.submit(
                    "tool",
                    {"name": spec["name"], "args": spec.get("args", {}), "research_run": self.run.run_dir.name},
                    project_root=root,
                    launch=False,
                )
                self.run.save(receipt, {"job_id": identity})
            state = jobs.status(identity, project_root=root)
            if state["state"] in {"interrupted", "awaiting_approval"} and not state["running"]:
                if state.get('error_type') in ('ModelAccountError', 'ModelConfigurationError', 'ContextBudgetExceeded'):
                    from mars.llm import ModelAccountError, ModelConfigurationError

                    cls = ModelAccountError if state['error_type'] == 'ModelAccountError' else ModelConfigurationError
                    self.run.llm._fail_configuration('strong', cls(state['error']))
                jobs.resume(identity, project_root=root)
        token, model_waiting = object(), False
        try:
            while True:
                state = jobs.status(identity, project_root=root)
                if state["state"] == "completed":
                    if state.get("error"):
                        raise RuntimeError(f"{identity}: {state['error']}")
                    return state["result"]
                if state["state"] == "interrupted":
                    if state.get('error_type') in (
                        'ModelAccountError',
                        'ModelConfigurationError',
                        'ContextBudgetExceeded',
                    ):
                        from mars.llm import ModelAccountError, ModelConfigurationError

                        cls = (
                            ModelAccountError if state['error_type'] == 'ModelAccountError' else ModelConfigurationError
                        )
                        error = cls(state['error'])
                        if hasattr(self.run.llm, '_fail_configuration'):
                            self.run.llm._fail_configuration('strong', error)
                        raise error
                    raise RuntimeError(f"工具任务已中断，可继续 {identity}")
                waiting = state["state"] == "waiting_model"
                if waiting != model_waiting:
                    jobs._model_state(token, state["state"])
                    model_waiting = waiting
                self.ledger.check(include_evaluations=False)
                jobs.cancelled.wait(0.1)
        finally:
            jobs._model_state(token, "running")
            if jobs.status(identity, project_root=root)["state"] != "completed":
                jobs.stop(identity, project_root=root)

    def _metric_rows(self, result: dict[str, Any], reference: dict[str, Any]) -> dict[str, Any]:
        from mars_memory.model import require_comparable

        require_comparable(result, reference)
        return {
            name: self._worse(name, result["metrics"][name], reference["metrics"][name])
            for name in self.metrics["fields"]
            if numeric(result["metrics"].get(name)) and numeric(reference["metrics"].get(name))
        }

    def _measure(
        self,
        route: dict[str, Any],
        workdir: Path,
        tag: str,
        task: dict[str, Any] | None = None,
        *,
        defer_verify: bool = False,
        pretest_only: bool = False,
        prepared_checks: dict | None = None,
    ) -> dict[str, Any]:
        self.run.check_integrity('stage:step2.measure')
        task = task or {}
        evidence: dict[str, Any] = {}
        checks = self.kernel.checks(workdir, "measure") if prepared_checks is None else prepared_checks
        gates = check_gates(
            [g for g in contract_gates(self.targets, self.primary) if "check" in g and "acceptable" not in g], checks
        )
        evidence["checks"], evidence["check_gates"] = checks, gates
        checkpoint = f"step2/{route['id']}/{tag}/measurement.json"
        self.run.save(checkpoint, evidence)
        if gates["stop"]:
            evidence["stopped_at"] = "checks"
            return evidence
        if task.get("diagnostics"):
            evidence["diagnostics"] = []
            for spec in task["diagnostics"]:
                evidence["diagnostics"].append(self._diagnose(workdir, spec))
                self.run.save(checkpoint, evidence)
        pq = self.budget.get("prequick")
        if pretest_only and not pq:
            pq = {
                'datasets': [self.stage_datasets['screen'][0]],
                'steps': min(50, self.budget['screen']['steps']),
                'gates': [],
            }
        if pq:
            from mars.datasets import select

            rows = [{'name': name, **row} for name, row in self.kernel.cfg['datasets'].items()]
            datasets = select(rows, pq.get('datasets') or [pq['dataset']])
            preliminary = {}
            for dataset in datasets:
                pre = self.ledger.evaluate(
                    self._evaluation(
                        workdir,
                        dataset,
                        pq['steps'],
                        trajectory_seed(self.run)
                        if self.policy['resume_training'] or self.policy['adaptive_seeds']
                        else 2026,
                        label=self._label(route['id'], tag, 'prequick'),
                        checks=checks,
                    )
                )
                pre_gates = [
                    {**gate, 'value': (pre.get('metrics') or {}).get(gate['metric'])} for gate in pq.get('gates') or []
                ]
                for gate in pre_gates:
                    gate['ok'] = (
                        numeric(gate['value'])
                        and ('max' not in gate or gate['value'] <= gate['max'])
                        and ('min' not in gate or gate['value'] >= gate['min'])
                    )
                preliminary[dataset] = {
                    **pre,
                    'gates': pre_gates,
                    'passed': bool(pre['ok'] and all(g['ok'] for g in pre_gates)),
                }
            first = next(iter(preliminary.values()))
            evidence['prequick'] = {
                **first,
                'datasets': preliminary,
                'passed': all(r['passed'] for r in preliminary.values()),
            }
            self.run.save(checkpoint, evidence)
            if not evidence['prequick']['passed']:
                evidence['stopped_at'] = 'prequick'
                return evidence
        if pretest_only:
            return evidence
        s = self.budget["screen"]
        screen_base = self.baseline("screen")
        from mars_memory.integration import stage_material
        from mars_memory.workflow import options as memory_options

        evidence['memory_screening'] = stage_material(
            self.kernel.scope.root,
            'screening',
            settings=self.run.contract.get('memory', {}),
            condition_fingerprint=next(iter(screen_base.values()), {}).get('condition_fingerprint', ''),
            **memory_options(route.get('proposal', {})),
        )
        results = self.ledger.evaluate_many(
            [
                self._evaluation(
                    workdir,
                    d,
                    s["steps"],
                    trajectory_seed(self.run) if self.policy['adaptive_seeds'] else s["seeds"][0],
                    label=self._label(route["id"], tag, "screen"),
                    checks=checks,
                )
                for d in self.stage_datasets["screen"]
            ]
        )
        screen, passed = {}, True
        for r in results:
            b = screen_base[r["dataset"]]
            if not r["ok"]:
                screen[r["dataset"]] = {"ok": False, "error": r.get("error")}
                passed = False
                continue
            worse = self._metric_rows(r, b)
            ok = worse[self.primary] <= b["margin"]
            screen[r["dataset"]] = {
                "condition_fingerprint": r["condition_fingerprint"],
                "metrics": r["metrics"],
                "baseline_metrics": b["metrics"],
                "worse_by": worse,
                "primary": self.primary,
                "margin": b["margin"],
                "passed": ok,
                "curve_tail": r.get("curve", [])[-5:],
                "info": r.get("info"),
                "run_dir": r["run_dir"],
                "plots": r.get("plots", []),
            }
            passed &= ok
        evidence["screen"], evidence["screen_passed"] = screen, passed
        self.run.save(checkpoint, evidence)
        first = next((x for x in screen.values() if x.get("run_dir")), None)
        auto = [
            {"name": name, "question": spec.get("description", "")}
            for name, spec in self.kernel.cfg["diagnostics"].items()
            if spec.get("auto")
        ]
        if first and auto:
            evidence["auto_diagnostics"] = []
            for spec in auto:
                evidence["auto_diagnostics"].append(self._diagnose(workdir, spec, first["run_dir"]))
                self.run.save(checkpoint, evidence)
        # The screen is a short-budget proxy whose ranking can flip at full budget, so near-misses also get the full verify.
        near = bool(screen) and all(
            "worse_by" in x and x["worse_by"][self.primary] <= self._verify_window(x) for x in screen.values()
        )
        if (passed or near) and gates["all"]:
            evidence["needs_verify"] = True
            if not defer_verify:
                label = self._label(route["id"], tag, "verify")
                label['memory_components'] = route.get('proposal', {}).get('components', [])
                evidence["verify"] = self._verify(workdir, label, checks)
        evidence["plots"] = optional(
            self.run,
            f'step2.plots.{route["id"]}.{tag}',
            lambda: self._keep_plots(route["id"], tag, evidence),
            lambda: {},
            '图片归档未完成，保留实测结果继续',
        )
        return evidence

    def _verify_window(self, screen: dict) -> float:
        bounds = [float(screen["margin"]), float(self.budget["verify"].get("window", 0.0))]
        for gate in self.targets.get("gates", []):
            if gate.get("metric") != self.primary:
                continue
            if "max_worse" in gate or not any(name in gate for name in ("min", "max")):
                scale = abs(screen['baseline_metrics'][self.primary]) if gate.get('relative') else 1
                bounds.append(float(gate.get("acceptable", gate.get("max_worse", 0.0))) * scale)
            else:
                for name in ("min", "max"):
                    if name in gate:
                        bounds.append(
                            self._worse(
                                self.primary,
                                gate.get("acceptable", gate[name]),
                                screen["baseline_metrics"][self.primary],
                            )
                        )
        return max(bounds)

    def _verify(self, workdir: Path, label: dict[str, Any] | None = None, checks: dict | None = None) -> dict[str, Any]:
        self.run.check_integrity('stage:step2.verify')
        label = label or self._label("standalone", None, "verify")
        checks = self.kernel.checks(workdir, "measure") if checks is None else checks
        v = self.budget["verify"]
        base = self.baseline("verify")
        from mars_memory.integration import stage_material

        historical = stage_material(
            self.kernel.scope.root,
            'validation',
            settings=self.run.contract.get('memory', {}),
            condition_fingerprint=next(iter(base.values()), {}).get('condition_fingerprint', ''),
            components=(label or {}).get('memory_components', []),
        )
        self.run.save(
            f"step2/{label.get('route', 'standalone')}/{label.get('iteration', 'verify')}/memory-validation.json",
            historical,
        )
        if self.policy['early_stop'] or self.policy['adaptive_seeds']:
            from mars.validation import verify

            return verify(self, workdir, label, checks, base)
        results = self.ledger.evaluate_many(
            [
                self._evaluation(workdir, d, v["steps"], v["seed"], label=label, checks=checks)
                for d in self.stage_datasets["verify"]
            ]
        )
        report = {r["dataset"]: r for r in results}
        assessment = assess(self.targets, self.metrics, report, checks or {}, base)
        for d, item in report.items():
            if item["ok"]:
                item.update(
                    baseline_metrics=base[d]["metrics"],
                    worse_by=self._metric_rows(item, base[d]),
                    gates={g["metric"]: g["expected"] for g in assessment["gates"] if "metric" in g},
                    passed=assessment["level"] == "expected",
                )
        return {**report, "passed": all(r["ok"] for r in results) and assessment["level"] == "expected"}

    def _confirm(self, workdir: Path, route: dict, record: dict) -> dict:
        self.run.check_integrity('stage:step2.confirm')
        config = self.budget["verify"]
        seeds = confirmation_seeds(self.run)
        base_results = self.ledger.evaluate_many(
            [
                self._evaluation(
                    self.kernel.base,
                    d,
                    config["steps"],
                    s,
                    baseline=True,
                    label=self._label("baseline", None, "confirm"),
                )
                for d in self.stage_datasets["verify"]
                for s in seeds
            ]
        )
        results = self.ledger.evaluate_many(
            [
                self._evaluation(
                    workdir,
                    d,
                    config["steps"],
                    s,
                    label=self._label(route["id"], f"i{record['iteration']}", "confirm"),
                    checks=record["evidence"].get("checks"),
                )
                for d in self.stage_datasets["verify"]
                for s in seeds
            ]
        )

        def median(items):
            from mars_memory.capture import median_results

            return median_results(items, self.stage_datasets["verify"], self.metrics["fields"])

        if not all(r["ok"] for r in [*base_results, *results]):
            return {"passed": False, "seeds": seeds, "results": results, "baseline": base_results}
        assessment = assess(
            self.targets, self.metrics, median(results), record["evidence"].get("checks", {}), median(base_results)
        )
        return {
            "passed": assessment["level"] == "expected",
            "seeds": seeds,
            "results": results,
            "median": median(results),
            "baseline": median(base_results),
            "assessment": assessment,
        }

    def _keep_plots(self, route_id: str, tag: str, evidence: dict[str, Any]) -> dict[str, str]:
        kept = {}
        for stage in ("screen", "verify"):
            cache = f'step2/baseline_{stage}.json'
            references = (
                evidence.get('training_baseline', {})
                if self.direct_training
                else (self.run.load(cache) if self.run.has(cache) else {})
            )
            for baseline, rows in (
                (False, evidence.get(stage) or {}),
                (True, references),
            ):
                for dataset, item in rows.items():
                    for name in item.get('plots', []) if isinstance(item, dict) else []:
                        source = Path(item['run_dir']) / name
                        if not source.exists():
                            continue
                        if not source.resolve().is_relative_to(Path(item['run_dir']).resolve()):
                            raise ValueError('图片越过评测目录')
                        key = f'{stage}/{dataset}/{name}'
                        prefix = f'{route_id}/{tag}/plots'
                        if baseline:
                            prefix = prefix + '/baseline' if self.direct_training else 'plots/baseline'
                        target = self.run.path(f'step2/{prefix}/{key}')
                        if not baseline or not target.exists():
                            shutil.copyfile(source, target)
                        if not baseline:
                            kept[key] = f'plots/{key}'
        return kept

    def _remaining(self, iteration: int) -> int:
        limits = self.ledger.snapshot()["limits"]
        completed = len(list((self.run.run_dir / "step2/rounds").glob("r*.json"))) or iteration
        return int(limits.get("max_rounds", limits.get("max_iterations_per_route", 1000000))) - completed

    def new_route(self, package: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": package["id"],
            "proposal": package["proposal"],
            "proposal_ref": package.get("proposal_ref"),
            "score": package.get("score"),
            "iteration": 0,
            "parent": "mars/base",
            "best": None,
            "history": [],
            "status": "active",
            "refuted_streak": 0,
            **({'pretested': package['pretested']} if package.get('pretested') else {}),
        }

    def _pending_notes(self, route: dict) -> dict:
        family = route["id"].split("-repair")[0]
        directory = self.run.path(f"step2/{family}/notes.jsonl").parent
        notes_file, seen_file = directory / "notes.jsonl", directory / "notes.seen"
        route_notes = (
            [json.loads(line) for line in notes_file.read_text(encoding="utf-8").splitlines()]
            if notes_file.exists()
            else []
        )
        seen = int(seen_file.read_text(encoding="utf-8")) if seen_file.exists() else 0
        through = read(self.run.run_dir).get("notes_seen", {}).get(family, 0)
        current = [n for n in notes(self.run.run_dir, family) if n["created"] > through]
        return {
            "pending": [*route_notes[seen:], *current],
            "through": max((n["created"] for n in current), default=through),
            "route_note_count": len(route_notes),
        }

    def _task(self, route: dict) -> dict:
        if self.direct_training and 'gate_rework_task' not in route:
            from mars.training_loop import coding_task

            return coding_task(route)
        from mars.blocks import declarations, guidance, choose
        from mars.schemas import ChangeOptions

        if 'gate_rework_task' in route:
            task = structured(
                self.run,
                'strong',
                [
                    {
                        'role': 'user',
                        'content': '依据必带的 gate_feedback 退回意见修改此编码任务，保持研究约定。\n'
                        + json.dumps(
                            {'proposal': route.get('proposal', {}), 'returned_task': route['gate_rework_task']},
                            ensure_ascii=False,
                        ),
                    }
                ],
                NextChange,
                tag='step2.change.gate_rework',
                family=route['id'],
                parent=route['parent'],
                iteration=route['iteration'] + 1,
            )
            return {**task.model_dump(), 'kind': 'gate_rework'}
        if route.get("merge"):
            pair = route["merge"]
            return {
                "summary": "Merge " + " + ".join(c["id"] for c in pair),
                "kind": "merge",
                "operator_notes": notes(self.run.run_dir, route["id"]),
                "implementation_spec": "在当前父版本上重做另一个候选的改动。保持全部约束。\n"
                + json.dumps(
                    [
                        {
                            "id": c["id"],
                            "card": c["card"],
                            "diff": git(self.kernel.base, "diff", c["details"]["parent_commit"], c["commit_hash"]),
                        }
                        for c in pair
                    ],
                    ensure_ascii=False,
                ),
            }
        p = route["proposal"]
        if not route["history"] and route.get("selected_parent", {}).get("id", "baseline:").startswith("baseline:"):
            return {
                "summary": p["one_sentence"],
                "components": p.get("components", []),
                "hypothesis_ids": p.get("hypothesis_ids", []),
                "implementation_spec": p["implementation_spec"],
                "operator_notes": notes(self.run.run_dir, route["id"]),
                "training_overrides": p.get("training_overrides", {}),
                "config_change": p.get("config_change"),
                "diagnostics": p.get("diagnostics", []),
                'implementation_claims': p.get('implementation_claims', {}),
                **{key: p.get(key) for key in ('primary_block', 'blocks', 'change_type', 'key_parameters')},
                "kind": "initial",
            }
        last = route["history"][-1] if route["history"] else {}
        fresh_notes = self._pending_notes(route)["pending"]
        if (
            not fresh_notes
            and last.get("branch") == "cand/" + route.get("selected_parent", {}).get("id", "")
            and last.get("decision", {}).get("next_change")
            and not declarations(self.run)
        ):
            return {**last["decision"]["next_change"], "kind": "evolve"}
        from mars_memory.workflow import transfer, options as memory_options

        proposal_ref, proposal_entry = transfer(self.run, "proposal", p)
        inspiration_entries = []
        if self.policy['evidence_tables']:
            from mars_memory.evidence import inspiration
            from mars.context import Entry

            material = inspiration(
                self.kernel.scope.root, route=route, task=self.run.run_dir.name, iteration=route['iteration'] + 1
            )
            path = f"step2/{route['id']}/i{route['iteration'] + 1}/inspiration.json"
            self.run.save(path, material)
            inspiration_entries.append(
                Entry(
                    'inspiration:' + route['id'],
                    'current_evidence',
                    json.dumps(material, ensure_ascii=False),
                    card=json.dumps(material, ensure_ascii=False),
                    source=path,
                )
            )
        prompt = (
            "根据上下文中的父版本记录卡、家族历史和当前方案提出一项改动。不得改评测、数据、硬约束或追加预算。\n"
            + '仅修改配置时，config_change.requires_code=false，并用 assignments 的 file/key/value 表达全部改动；还需代码或无法确定时 requires_code=true。\n'
            + json.dumps(
                {
                    'editable_files': self.kernel.cfg['editable_files'],
                    'editable_config_keys': self.kernel.cfg['editable_config_keys'],
                    'editable_configs': self.kernel.cfg.get('editable_configs', {}),
                },
                ensure_ascii=False,
            )
            + '\n'
            + json.dumps(proposal_ref, ensure_ascii=False)
        )
        if last.get('evidence'):
            prompt += '\n# 父版本读数要求（完整字段）\n' + json.dumps(self._readings(last), ensure_ascii=False)
        block_mode = bool(declarations(self.run))
        if block_mode:
            prompt += (
                '\n给出最多三个候选改动；各带主块、预期观测、可区分的解释。首选偏离建议时填写 block_override_reason。\n'
                + json.dumps(guidance(self.run, route), ensure_ascii=False)
            )
        from mars.materials import declaration

        signature_settings = declaration(self.kernel.scope.root).get('memory', {})
        if signature_settings.get('change_types'):
            prompt += '\n改动类型与关键参数档位：' + json.dumps(
                {key: signature_settings.get(key, {}) for key in ('change_types', 'parameter_bins')}, ensure_ascii=False
            )
        change = structured(
            self.run,
            "strong",
            [{"role": "user", "content": prompt}],
            ChangeOptions if block_mode else NextChange,
            tag="step2.change",
            entries=[proposal_entry, *inspiration_entries],
            memory_options=memory_options(p),
            family=route["id"],
            parent=route.get("parent", ""),
            iteration=route["iteration"] + 1,
            query=p.get("mechanism_hypothesis", ""),
            draft=True,
        )
        return {**(choose(self.run, route, change) if block_mode else change.model_dump()), "kind": "evolve"}

    def prepare(self, route, tag, name):
        from mars.pipeline import preparation_slots
        from mars.jobs import control

        directory = self.run.path(f"step2/{route['id']}/{tag}/prepare.lock").parent
        with control(directory), preparation_slots(self.run):
            return self._prepare(route, tag, name)

    def _prepare(self, route, tag, name):
        """Persist repairs before training. Rejected preparations never advance the route iteration."""
        from mars import pretrain

        prefix = f"step2/{route['id']}/{tag}"
        ready = prefix + '/prepared.json'
        if self.run.has(ready):
            saved = self.run.load(ready)
            workdir = Path(saved['workdir'])
            if git(workdir, 'rev-parse', 'HEAD') != saved['commit'] or git(workdir, 'status', '--porcelain'):
                raise ValueError('候选提交与训练前检查点不一致')
            return saved
        if route.get('pretested') and not route['history']:
            saved = copy.deepcopy(route['pretested'])
            if git(Path(saved['workdir']), 'rev-parse', 'HEAD') != saved['commit']:
                raise ValueError('小测候选提交已改变')
            self.run.save(ready, saved)
            return saved
        task_path = prefix + '/task.json'
        task = self.run.load(task_path) if self.run.has(task_path) else self._task(route)
        from mars.blocks import normalize as normalize_blocks

        task = normalize_blocks(self.run, task)
        if task.get('diagnostics') and not self.direct_training:
            from mars.diagnostics import validate_task

            task = validate_task(self.run, task)
        self.run.save(task_path, task)
        journal_path = prefix + '/pretrain.json'
        journal = (
            self.run.load(journal_path)
            if self.run.has(journal_path)
            else {'attempts': [], 'repairs': 0, 'initialization_repairs': 0}
        )
        while True:
            pending = journal.get('pending_repair')
            if pending:
                if 'result' not in pending:
                    corrected = structured(
                        self.run,
                        'strong',
                        [
                            {
                                'role': 'user',
                                'content': '修复训练前检查失败。保留研究约定，本次不计轮次。\n'
                                + json.dumps(
                                    {
                                        **pending,
                                        'registered_checks': list(self.kernel.cfg['checks']),
                                        'researcher_updates': self._pending_notes(route)['pending'],
                                    },
                                    ensure_ascii=False,
                                ),
                            }
                        ],
                        NextChange,
                        tag='step2.pretrain.repair',
                        family=route['id'],
                        draft=True,
                    )
                    pending['result'] = corrected.model_dump()
                    self.run.save(journal_path, journal)
                task = {**pending['change'], **pending['result']}
                self.run.save(task_path, task)
                journal.pop('pending_repair')
                self.run.save(journal_path, journal)
            task = normalize_blocks(self.run, task)
            guide = task.get('block_guidance') or {}
            if guide.get('scope_conflict') and task.get('primary_block') in (*guide.get('order', []), '未归类'):
                guide['scope_conflict'] = False
            index = len(journal['attempts'])
            trial_route = {**route, 'id': route['id'] + (f'-repair{index}' if index else '')}
            attempt_prefix = f"step2/{trial_route['id']}/{tag}"
            current_name = name + (f'-repair{index}' if index else '')
            novelty = (
                pretrain.description(self.run, route, task)
                if self.policy['pretrain_checks'] and not self.direct_training
                else {'passed': True}
            )
            if not self.direct_training and (task.get('block_guidance') or {}).get('scope_conflict'):
                novelty = {'passed': False, 'reason': '候选未覆盖证据限定范围，需重给范围内改动或明确偏离理由'}
            from mars.materials import declaration

            types = declaration(self.kernel.scope.root).get('memory', {}).get('change_types', [])
            if (
                not self.direct_training
                and self.policy['program_gate']
                and types
                and task.get('change_type') not in types
            ):
                novelty = {'passed': False, 'reason': 'change_type 不在项目声明的枚举中'}
            if not novelty['passed']:
                report = {'description': novelty}
                prepared = None
            else:
                started = time.monotonic()
                parent = route['parent']
                prior = journal['attempts'][-1] if index else {}
                if prior.get('repair_from'):
                    parent = 'cand/' + prior['candidate']
                    if git(self.kernel.base, 'rev-parse', parent) != prior['repair_from']:
                        raise ValueError('待返工的候选提交与检查记录不一致')
                workdir = self.kernel.create_candidate(current_name, parent)
                done = attempt_prefix + '/implementation.json'
                saved = self.run.load(done) if self.run.has(done) else None
                if saved and git(workdir, 'rev-parse', 'HEAD') == saved['commit']:
                    implementation, commit = saved['implementation'], saved['commit']
                else:
                    self.ledger.check()
                    self.run.event(
                        'step2', '正在实现候选', route=route['id'], iteration=route['iteration'] + 1, repair=index
                    )
                    task, receipt, reason = self._configuration_plan(trial_route, workdir, task, tag)
                    if receipt:
                        implementation = self._write_configuration(trial_route, workdir, tag, receipt)
                    else:
                        if task.get('config_change'):
                            self.run.event(
                                'step2',
                                '配置改动使用编码路径',
                                route=route['id'],
                                iteration=route['iteration'] + 1,
                                reason=reason,
                            )
                        implementation = self._implement(trial_route, workdir, task, tag)
                        implementation.setdefault('method', 'codingagent')
                    commit = self.kernel.commit(workdir, f"MARS {route['id']} {tag}: {task.get('summary', '')[:60]}")
                    if implementation.get('method') == 'config_direct':
                        implementation['seconds_to_commit'] = round(time.monotonic() - started, 6)
                    self.run.save(done, {'commit': commit, 'implementation': implementation})
                if implementation.get('method') == 'direct_patch':
                    task = {**task, 'training_overrides': implementation['training_overrides']}
                checks = {}
                if implementation['ok']:
                    if self.direct_training:
                        receipt = (
                            implementation.get('resume_checks') or (implementation.get('turns') or [implementation])[-1]
                        )
                        checks = self.kernel.checks(workdir, 'measure', previous=receipt.get('checks', {}))
                    else:
                        checks = self.kernel.checks(workdir, 'measure')
                report = {'description': novelty}
                prepared = {
                    'workdir': str(workdir),
                    'commit': commit,
                    'task': task,
                    'implementation': implementation,
                    'checks': checks,
                }
                if self.direct_training:
                    self.run.save(ready, prepared)
                    return prepared
                if implementation['ok'] and self.policy['pretrain_checks']:
                    updates = self._pending_notes(route)['pending']
                    if updates:
                        task = {**task, 'researcher_updates': updates}
                        prepared['task'] = task
                    report['consistency'] = pretrain.consistency(self.run, workdir, task, implementation, checks)
                    if report['consistency']['passed']:
                        signature = pretrain.code_signature(self.run, workdir, task)
                        prepared['code_signature'] = signature
                        repeated = pretrain.duplicate(self.run, signature, prefix + '/record.json')
                        if repeated:
                            prepared['duplicate_of'] = repeated
                            report['code'] = {'passed': True, 'status': 'duplicate', 'record': repeated['record']}
                        else:
                            report['code'] = {'passed': True, 'status': 'novel'}
                        report['initialization'] = pretrain.initialization(self.run, checks)
                from mars.blocks import scope_check

                report['block_scope'] = scope_check(
                    self.run, task, git(workdir, 'diff', '--name-only', route['parent'], commit).splitlines()
                )
                failed = next(
                    (
                        key
                        for key in ('block_scope', 'consistency', 'initialization')
                        if not report.get(key, {'passed': True})['passed']
                    ),
                    None,
                )
                if not implementation['ok'] or not failed:
                    prepared['pretrain'] = {**report, 'repairs': index, 'passed': bool(implementation['ok'])}
                    self.run.save(ready, prepared)
                    review_gates.automatic(
                        self.run,
                        'code',
                        'program',
                        'pass' if prepared['pretrain']['passed'] else 'return',
                        json.dumps(
                            {'implementation': implementation, 'checks': checks, 'pretrain': report}, ensure_ascii=False
                        ),
                        artifacts=[ready, done],
                        family=route['id'],
                        iteration=int(tag[1:]),
                    )
                    return prepared
            failed = 'description' if prepared is None else failed
            attempt = {'task': task, 'report': report, 'candidate': current_name, 'failed': failed}
            if failed in ('consistency', 'initialization') and implementation.get('method') == 'codingagent':
                attempt['repair_from'] = commit
            journal['attempts'].append(attempt)
            key = 'initialization_repairs' if failed == 'initialization' else 'repairs'
            limit = (
                self.policy['initialization_repairs'] if failed == 'initialization' else self.policy['check_repairs']
            )
            self.run.save(journal_path, journal)
            review_gates.automatic(
                self.run,
                'code',
                'program',
                'return',
                json.dumps(report, ensure_ascii=False),
                artifacts=[journal_path],
                family=route['id'],
                iteration=int(tag[1:]),
            )
            self.run.event(
                'pretrain',
                '训练前检查未通过，退回修改',
                route=route['id'],
                check=failed,
                repairs=journal[key],
                details=report,
            )
            if journal[key] >= limit:
                if prepared:
                    prepared['pretrain'] = {**report, 'passed': False, 'repairs': index}
                    self.run.save(ready, prepared)
                    return prepared
                raise ValueError('改动说明重提次数已用完；此候选未训练')
            journal[key] += 1
            journal['pending_repair'] = {'change': task, 'failed': failed, 'checks': report}
            self.run.save(journal_path, journal)

    def step(self, route: dict[str, Any], *, defer_verify: bool = False, on_prepared=None) -> dict[str, Any]:
        self.run.check_integrity('stage:step2.step')
        if route["status"] != "active":
            return route
        k = route["iteration"] + 1
        if route.get('pretested') and not route['history']:
            base = git(self.kernel.base, 'rev-parse', 'mars/base')
            route.update(parent='mars/base', selected_parent={'id': 'baseline:' + base}, merge=[])
        tag, name = f"i{k}", f"{self.run.run_dir.name}-{route['id']}-i{k}"
        record_path = f"step2/{route['id']}/{tag}/record.json"
        if self.run.has(record_path):
            record = self.run.load(record_path)
        else:
            selection = f'step2/{route["id"]}/{tag}/selection.json'
            if self.run.has(selection):
                route.update(self.run.load(selection))
            else:
                self.run.save(
                    selection, {key: route[key] for key in ('parent', 'selected_parent', 'merge') if key in route}
                )
            base_commit = git(self.kernel.base, "rev-parse", route["parent"])
            prepared = self.prepare(route, tag, name)
            answer = (
                {}
                if self.direct_training
                else review_gates.review(
                    self.run,
                    'code',
                    f"code-{route['id']}-{k}",
                    {
                        'prepared': prepared,
                        'family': route['id'],
                        'families': [route['id']],
                        'iteration': k,
                        'artifacts': [f"step2/{route['id']}/{tag}/prepared.json"],
                        'call_ids': review_gates.calls(
                            self.run.run_dir, ('coder.', 'step2.implement', 'step2.pretrain'), route['id'], k
                        ),
                    },
                )
            )
            if route['id'] in answer.get('drop_routes', []):
                route.update(status='refuted', gate_dropped=True)
                return route
            if answer.get('decision') in ('return', 'stop'):
                route['_gate_action'] = {**answer, 'family': route['id'], 'iteration': k}
                return route
            task, implementation, commit = prepared['task'], prepared['implementation'], prepared['commit']
            workdir = Path(prepared['workdir'])
            name = workdir.name
            self.run.save(f"step2/{route['id']}/{tag}/task.json", task)
            self.run.save(
                f"step2/{route['id']}/{tag}/implementation.json", {'commit': commit, 'implementation': implementation}
            )
            if prepared.get('pretrain', {}).get('passed') is False and implementation['ok']:
                rejected = {**prepared, 'status': 'rejected', 'stopped_at': 'checks'}
                self.run.save(f"step2/{route['id']}/{tag}/rejected.json", rejected)
                route.setdefault('failures', []).append({'status': 'rejected', 'reason': prepared['pretrain']})
                route['status'] = 'refuted'
                return route
            self._archive_candidate(name, route["parent"], commit, task.get("summary", ""), route["id"])
            if on_prepared is not None and implementation.get('ok'):
                on_prepared(route, prepared)
            if implementation.get('method') == 'config_direct':
                self.archive.store.record_candidate(
                    name,
                    details={'implementation_method': 'config_direct', 'configuration': implementation['assignments']},
                )
            try:
                from mars.pretrain import measure

                if implementation['ok'] and self.direct_training:
                    from mars.training_loop import measure as train

                    evidence = train(self, route, tag, prepared)
                elif implementation['ok']:
                    evidence, repeated = measure(
                        self,
                        prepared,
                        lambda: self._measure(
                            route, workdir, tag, task, defer_verify=defer_verify, prepared_checks=prepared.get('checks')
                        ),
                        record_path,
                    )
                    if repeated:
                        prepared['duplicate_of'] = repeated
                else:
                    evidence = {'stopped_at': 'implementation'}
            except ResearchStopped as error:
                partial = f"step2/{route['id']}/{tag}/measurement.json"
                evidence = {
                    **(self.run.load(partial) if self.run.has(partial) else {}),
                    "stopped_at": "budget",
                    "stop_reason": str(error),
                }
            parents = [c["id"] for c in route.get("merge", [])] or [
                route.get("selected_parent", {}).get("id")
                or (
                    route["parent"].removeprefix("cand/")
                    if route["parent"].startswith("cand/")
                    else "baseline:" + base_commit
                )
            ]
            record = {
                "iteration": k,
                "task": task,
                "branch": f"cand/{name}",
                "commit": commit,
                "parents": parents,
                "parent_branch": route["parent"],
                "base_commit": base_commit,
                "diff_files": self.kernel.changed_files(workdir),
                "implementation": implementation,
                "evidence": evidence,
                'pretrain': prepared.get('pretrain', {}),
                'code_signature': prepared.get('code_signature', ''),
                **(
                    {
                        'status': 'duplicate',
                        'duplicate_of': prepared['duplicate_of']['record'],
                        'reused_candidate': prepared['duplicate_of']['candidate'],
                    }
                    if prepared.get('duplicate_of')
                    else {}
                ),
            }
            self.run.save(record_path, record)
        route["history"].append(record)
        route["iteration"] = k
        if not defer_verify:
            self.finish_candidate(route, record)
        elif record.get("finalized"):
            self._update_route(route, record)
        self.archive_record(route, record)
        return route

    def finish_candidate(self, route: dict, record: dict, *, validation: dict | None = None) -> None:
        self.run.check_integrity('stage:step2.finish_candidate')
        was_disabled = route["status"] == "refuted"
        tag = f"i{record['iteration']}"
        evidence, workdir = record["evidence"], self.kernel.candidates / record["branch"].removeprefix("cand/")
        if self.direct_training:
            if validation is not None:
                if validation.get('commit') != record['commit'] or type(validation.get('ok')) is not bool:
                    raise ValueError('行为检查必须绑定本轮提交和明确通过状态')
                evidence['validation'] = validation
                if not validation['ok']:
                    evidence['performance_passed'] = evidence.get('screen_passed', False)
                    evidence.update(screen_passed=False, stopped_at='validation', error=validation)
            reached = evidence.get('screen_passed', False)
            training = evidence.get('training', {})
            if reached or training.get('steps') and training['steps'] == training['limit']:
                evidence['verify'] = {**evidence['screen'], 'passed': reached, 'steps': training['steps']}
            record.update(
                finalized=True,
                decision={
                    'verdict': 'stop' if reached else 'continue',
                    'programmatic': True,
                    'card': f"验证性能达到研究目标（{training['steps']} / {training['limit']} 步）"
                    if reached
                    else '将实测结果、loss 和已试参数交给编码代理',
                },
            )
            self._update_route(route, record)
            # The evaluator already owns the images. The direct route exports only changed files and readings.
            if not self.patch_spec:
                evidence['plots'] = self._keep_plots(route['id'], tag, evidence)
            self.archive_record(route, record)
            if self.patch_spec and route['status'] != 'active':
                from mars.direct_patch import export_result

                destination = self.run.path(f"step2/{route['id']}/{tag}/result")
                if not destination.exists():
                    export_result(self, route, destination)
            self.run.event('step2', f"{route['id']} 第 {record['iteration']} 轮完成", reason=evidence.get('stopped_at'))
            return
        if record.get('duplicate_of'):
            record.update(
                finalized=True, decision={'verdict': 'stop', 'card': '重复', 'reused_from': record['duplicate_of']}
            )
            self.archive_record(route, record)
            return
        try:
            if evidence.get("needs_verify") and "verify" not in evidence:
                label = self._label(route["id"], tag, "verify")
                label['memory_components'] = route.get('proposal', {}).get('components', [])
                evidence["verify"] = self._verify(workdir, label, evidence.get("checks"))
                self.run.save(f"step2/{route['id']}/{tag}/record.json", record)
            if evidence.get("verify", {}).get("passed") and "confirm" not in evidence:
                record.setdefault('qualified_at', time.time())
                evidence["confirm"] = self._confirm(workdir, route, record)
                self.run.save(f"step2/{route['id']}/{tag}/record.json", record)
            from mars.holdout import evaluate as final_holdout

            if 'holdout' not in evidence:
                held = final_holdout(self, route, record)
                if held is not None:
                    evidence['holdout'] = held
                    self.run.save(f"step2/{route['id']}/{tag}/record.json", record)
            if "decision" not in record:
                self.ledger.check()
                try:
                    if task_type(self.run) == 'configuration':
                        record['decision'] = {
                            'verdict': 'stop',
                            'card': '配置评测完成',
                            'mechanism_assessment': '按冻结的配置与项目门槛判定',
                        }
                    else:
                        with (
                            self.run.llm.decision_scope() if hasattr(self.run.llm, 'decision_scope') else nullcontext()
                        ):
                            record['decision'] = self._decide(route, record)
                except (RuntimeError, ValueError, OSError) as error:
                    from mars.llm import ModelStopped

                    raise_configuration(error)
                    if isinstance(error, ModelStopped):
                        raise
                    record['decision'] = self._conservative_decision(record, error)
                    degraded(self.run, f'step2.decide.{route["id"]}', error, '程序降级判断', subject=route['id'])
        except ResearchStopped as error:
            evidence["stop_reason"] = str(error)
        if "decision" not in record:
            record["decision"] = {
                "verdict": "stop",
                'programmatic': True,
                "card": json.dumps(
                    {
                        "change": record["task"].get("summary"),
                        "metrics": {d: x.get("metrics") for d, x in evidence.get("screen", {}).items()},
                        "reason": evidence.get("stop_reason"),
                    },
                    ensure_ascii=False,
                )[:300],
            }
        evidence["plots"] = optional(
            self.run,
            f'step2.plots.{route["id"]}.{tag}',
            lambda: self._keep_plots(route["id"], tag, evidence),
            lambda: {},
            '图片归档未完成，保留实测结果继续',
        )
        from mars.holdout import datasets as private_datasets

        holdout_pending = bool(
            private_datasets(self.run)
            and evidence.get('confirm', {}).get('passed')
            and not evidence.get('holdout', {}).get('complete')
        )
        record['finalized'] = not holdout_pending
        if evidence.get('verify', {}).get('passed'):
            record.setdefault('qualified_at', time.time())
        if not holdout_pending and evidence.get('holdout', {}).get('passed'):
            record.setdefault('holdout_qualified_at', time.time())
            evidence.pop('stop_reason', None)
        self.run.save(f"step2/{route['id']}/{tag}/record.json", record)
        if any(evidence.get(key) for key in ('check_gates', 'prequick', 'screen', 'verify', 'confirm')):
            review_gates.automatic(
                self.run,
                'evaluation',
                'program',
                'pass' if evidence.get('screen_passed') or evidence.get('verify', {}).get('passed') else 'return',
                json.dumps(evidence, ensure_ascii=False),
                artifacts=[f"step2/{route['id']}/{tag}/record.json"],
                family=route['id'],
                iteration=record['iteration'],
                check='thresholds',
            )
        review_gates.automatic(
            self.run,
            'evaluation',
            'program' if record['decision'].get('programmatic') or task_type(self.run) == 'configuration' else 'model',
            'stop' if record['decision'].get('verdict') in ('stop', 'refuted') else 'pass',
            json.dumps(record['decision'], ensure_ascii=False),
            artifacts=[f"step2/{route['id']}/{tag}/record.json"],
            tags=('step2.decide',),
            family=route['id'],
            iteration=record['iteration'],
            check='decision',
        )
        self.archive_record(route, record)
        self._update_route(route, record)
        from mars.blocks import save as save_blocks
        from mars.predictions import settle

        save_blocks(self.run)
        if self.policy['literature_memory']:
            from mars_memory.library import settle as settle_literature

            settle_literature(self.run, route['proposal'].get('id', route['id']), record.get('outcome_code', 0))
        if route['status'] != 'active':
            settle(self.run, route, record)
        if not was_disabled and route["status"] == "refuted":
            self.run.distill("family_disabled", family=route["id"])
        from mars import api

        for snapshot in (api.iteration_diff, api.codingagent_summary):
            with suppress(Exception):
                snapshot(self.run.run_dir.name, route["id"], record["iteration"], project_root=self.kernel.scope.root)
        self.run.event(
            "step2",
            f"{route['id']} 第 {record['iteration']} 轮完成",
            route=route["id"],
            iteration=record["iteration"],
            status=route["status"],
            decision=record["decision"].get("verdict"),
            verify=evidence.get("verify", {}).get("passed"),
        )

    def archive_record(self, route: dict, record: dict) -> None:
        if record.get('duplicate_of'):
            record['result_level'] = 'not_reached'
            self.archive.store.record_candidate(
                record['branch'].removeprefix('cand/'),
                family=route['id'],
                stage='screen',
                details={
                    'duplicate_of': record['duplicate_of'],
                    'reused_candidate': record.get('reused_candidate'),
                    'feasible': False,
                    'vector': [],
                },
                card='重复',
            )
            self.run.save(f"step2/{route['id']}/i{record['iteration']}/record.json", record)
            return
        e = record["evidence"]
        stage = "confirm" if "confirm" in e else "verify" if "verify" in e else "screen"
        data = e.get(stage, {})
        baseline = self.run.load("step2/baseline_screen.json") if self.run.has("step2/baseline_screen.json") else {}
        measured = e.get("screen", {})
        if e.get("verify") and not self.direct_training:
            baseline = self.run.load("step2/baseline_verify.json")
            measured = {d: e["verify"][d] for d in self.datasets if d in e["verify"]}
        if self.direct_training:
            baseline = e.get('training_baseline', {})
        confirmed = data.get("assessment") if stage == "confirm" else None
        assessment = confirmed or assess(self.targets, self.metrics, measured, e.get("checks", {}), baseline)
        from mars.holdout import datasets as private_datasets

        if (
            private_datasets(self.run)
            and e.get('confirm', {}).get('passed')
            and e.get('holdout', {}).get('passed') is not True
        ):
            assessment = {**assessment, 'feasible': False, 'level': 'not_reached'}
        if not e.get("screen") or not record["implementation"]["ok"]:
            assessment = {**assessment, "feasible": False, "vector": []}
        if self.direct_training and e.get('stopped_at') == 'validation':
            assessment = {**assessment, 'feasible': False, 'vector': [], 'level': 'not_reached'}
        if (
            assessment.get("level") == "expected"
            and not e.get("confirm", {}).get("passed")
            and not (self.direct_training and record.get('finalized') and e.get('screen_passed'))
        ):
            assessment = {
                **assessment,
                "level": "acceptable"
                if any("acceptable" in g for g in contract_gates(self.targets, self.primary))
                else "not_reached",
            }
        record["result_level"] = assessment["level"]
        from mars.strategy import outcome

        record['outcome_code'] = outcome(record['implementation'], e)
        record['seed_evidence'] = {
            d: {
                'count': row.get('seed_count', 1),
                'seeds': row.get('seeds', [self.budget['verify']['seed']]),
                'conclusion': row.get('seed_conclusion', 'single_seed'),
            }
            for d, row in e.get('verify', {}).items()
            if isinstance(row, dict) and row.get('metrics')
        }
        screen = e.get("verify") or e.get("screen", {})
        improvements = [
            -x["worse_by"][self.primary]
            for x in screen.values()
            if isinstance(x, dict) and numeric(x.get("worse_by", {}).get(self.primary))
        ]
        from mars_memory.integration import candidate_metadata

        self.archive.store.record_candidate(
            record["branch"].removeprefix("cand/"),
            parents=record.get("parents", []),
            family=route["id"],
            summary=record["task"].get("summary", ""),
            commit_hash=record["commit"],
            stage=stage,
            card=record.get("decision", {}).get("card", ""),
            details={
                "run": self.run.run_dir.name,
                **assessment,
                "iteration": record["iteration"],
                "decision": record.get("decision", {}).get("verdict"),
                "stopped_at": e.get("stopped_at"),
                "primary_improvement": statistics.mean(improvements) if improvements else None,
                'comparison_noise': max(
                    [
                        self.policy['noise_floor'],
                        *[
                            value
                            for item in baseline.values()
                            if isinstance(item, dict)
                            for value in [item.get('metric_margins', {}).get(self.primary, 0)]
                            if numeric(value)
                        ],
                    ]
                ),
                "parent_commit": record["base_commit"],
                "record": f"step2/{route['id']}/i{record['iteration']}/record.json",
                "implementation_method": record['implementation'].get('method', 'codingagent'),
                "configuration": record['implementation'].get('assignments', []),
                'outcome_code': record['outcome_code'],
                'seed_evidence': record['seed_evidence'],
                "memory": candidate_metadata(self, route, record),
            },
        )
        self.run.save(f"step2/{route['id']}/i{record['iteration']}/record.json", record)

    def _decide(self, route: dict[str, Any], record: dict[str, Any]) -> dict[str, Any]:
        self.run.check_integrity('stage:step2.decide')
        context = self._pending_notes(route)
        pending_notes = context["pending"]
        remaining = self._remaining(record["iteration"])
        cfg = self.kernel.cfg
        from mars.diagnostics import catalog

        diagnostics = catalog(self.run)
        readings = self._readings(record)
        record_ref = {key: record[key] for key in ('iteration', 'branch', 'parents', 'diff_files') if key in record}
        context_datasets = sorted({row['dataset'] for row in readings if row.get('dataset')})
        record_ref['task'] = record.get('task', {})
        record_ref['evidence'] = {
            key: value
            for key, value in record['evidence'].items()
            if key in ('stopped_at', 'stop_reason', 'screen_passed', 'needs_verify')
        }
        record_ref['source'] = f"step2/{route['id']}/i{record['iteration']}/record.json"
        from mars_memory.workflow import transfer

        diagnostic_values = {
            key: record['evidence'][key] for key in ('diagnostics', 'auto_diagnostics') if key in record['evidence']
        }
        diagnostic_entries = []
        if self.policy['evidence_tables']:
            from mars_memory.evidence import inspiration
            from mars.context import Entry

            material = inspiration(
                self.kernel.scope.root, route=route, task=self.run.run_dir.name, iteration=record['iteration']
            )
            path = f"step2/{route['id']}/i{record['iteration']}/decision_inspiration.json"
            self.run.save(path, material)
            text = json.dumps(material, ensure_ascii=False)
            diagnostic_entries.append(
                Entry('decision-inspiration:' + route['id'], 'current_evidence', text, card=text, source=path)
            )
        if diagnostic_values:
            from mars.readings import check_facts

            record_ref['diagnostics'], entry = transfer(
                self.run, 'diagnostics', check_facts(self.run, diagnostic_values, baseline=False)
            )
            diagnostic_entries.append(entry)
        prompt = render(
            "decide",
            proposal=route["proposal"],
            targets=self.targets,
            constraints=self.run.contract.get("constraints", []),
            metrics=self.metrics,
            diagnostics=diagnostics,
            domain=cfg["prompts"].get("domain") or "（项目未提供领域说明）",
            domain_decide=cfg["prompts"].get("decide") or "（项目未提供证据说明）",
            record=record_ref,
            readings=readings,
            implementation={
                key: record['implementation'][key]
                for key in ('ok', 'method', 'error')
                if key in record['implementation']
            },
            remaining=remaining,
        )
        messages = [{"role": "user", "content": prompt}]
        weak = "strong" in self.run.llm.roles and self.run.llm.profile("strong")["tier"] == "weak"
        for refinement in range(3):
            if weak:
                decision = self._weak_decision(
                    messages,
                    route,
                    record,
                    remaining=remaining > 0,
                    entries=diagnostic_entries,
                    context_datasets=context_datasets,
                )
            else:
                decision = structured(
                    self.run,
                    "strong",
                    messages,
                    Decision,
                    tag="step2.decide",
                    context_datasets=context_datasets,
                    iteration=record["iteration"],
                    family=route["id"],
                    parent=record.get("parents", []),
                    query=route["proposal"].get("mechanism_hypothesis", ""),
                    entries=diagnostic_entries,
                ).model_dump()
            # Families remain available through three refutations and must retain a testable next change.
            first_refutation = (
                decision.get("verdict") == "refuted"
                and not decision.get("next_change")
                and route["refuted_streak"] < 3
                and remaining > 0
            )
            if not first_refutation or refinement == 2:
                from mars.control import suggest

                if not decision.get("card", "").strip():
                    measured = record["evidence"].get("verify") or record["evidence"].get("screen", {})
                    numbers = {
                        d: item.get("metrics")
                        for d, item in measured.items()
                        if isinstance(item, dict) and "metrics" in item
                    }
                    change = str(record.get("task", {}).get("summary") or "")[:60]
                    assessment = decision.get("mechanism_assessment", "")[:70]
                    next_step = (decision.get("next_change") or {}).get("summary", decision.get("verdict", ""))[:40]
                    decision["card"] = (
                        f"改动 {change}。实测 {json.dumps(numbers, ensure_ascii=False)[:100]}。判断 {assessment}。建议 {next_step}"[
                            :300
                        ]
                    )
                conclusion_stage = 'verify' if record['evidence'].get('verify') else 'screen'
                conclusion_steps = self.budget[conclusion_stage]['steps']
                conclusion_budget = '全预算' if conclusion_steps == 0 else f'{conclusion_steps}步'
                conclusion_scope = conclusion_budget + '，' + '/'.join(self.stage_datasets[conclusion_stage])
                if not decision.get('conclusion'):
                    decision['conclusion'] = {
                        'category': {'promote': 'supported', 'refuted': 'refuted'}.get(
                            decision.get('verdict'), 'inconclusive'
                        ),
                        'text': str(decision.get('mechanism_assessment') or decision.get('rationale') or '')[:80],
                        'scope': conclusion_scope,
                        'caveats': decision.get('alternative_explanations') or [],
                    }
                if decision['conclusion']['category'] == 'refuted' and not decision['conclusion']['scope'].strip():
                    decision['conclusion']['scope'] = conclusion_scope
                from mars_memory.workflow import transfer

                decision['reference'] = transfer(self.run, 'decision', decision)[0]['reference']
                for suggestion in decision.get("suggestions", []):
                    suggest(self.run.run_dir, suggestion["kind"], suggestion["text"])
                for answer, note in zip(decision.get("operator_notes") or [], pending_notes):
                    answer["note"] = note["text"]  # verbatim, so callers can match replies to notes
                self.run.path(f"step2/{route['id']}/notes.seen").write_text(
                    str(context["route_note_count"]), encoding="utf-8"
                )
                from mars.control import edit

                with edit(self.run.run_dir) as controls:
                    controls.setdefault("notes_seen", {})[route["id"]] = context["through"]
                return decision
            correction = (
                "该家族连续四次否定才停用，两次否定后权重减半。请保留 refuted 判断，并给出一个最能确认或推翻"
                "核心机制的判别性改动（next_change），写清哪种实测结果会最终否定它。"
            )
            messages = messages[:1] + [
                {"role": "assistant", "content": json.dumps(decision, ensure_ascii=False)},
                {"role": "user", "content": correction + "请重新给出完整决策。"},
            ]
        raise AssertionError("unreachable")

    def _readings(self, record):
        from mars.readings import rows

        evidence, output = record['evidence'], []
        for stage in ('prequick', 'screen', 'verify', 'confirm'):
            value = evidence.get(stage)
            if not value:
                continue
            cache = f'step2/baseline_{stage}.json'
            baseline = self.run.load(cache) if self.run.has(cache) else {}
            measured = value
            targets = self.targets
            if stage == 'prequick':
                measured = value.get('datasets') or {value.get('dataset', ''): value}
                targets = {'gates': (self.budget.get('prequick') or {}).get('gates') or []}
            if stage == 'confirm':
                measured, baseline = value.get('median', {}), value.get('baseline', {})
                if not isinstance(baseline, dict):
                    baseline = {}
            output.extend(rows(targets, self.metrics, measured, baseline, stage=stage))
        output.extend(
            rows(
                self.targets,
                self.metrics,
                {},
                {},
                checks=evidence.get('checks') or {},
                baseline_checks=self.kernel.baseline_facts(),
                stage='checks',
            )
        )
        return output

    def _conservative_decision(self, record, error):
        from mars.recovery import detail

        raise_configuration(error)
        readings = self._readings(record)
        evidence = record['evidence']
        stage = 'verify' if evidence.get('verify') else 'screen'
        measured = evidence.get(stage) or {}
        complete = all(
            isinstance(measured.get(dataset), dict)
            and measured[dataset].get('metrics')
            and measured[dataset].get('ok') is not False
            for dataset in self.stage_datasets[stage]
        )
        cache = f'step2/baseline_{stage}.json'
        baseline = (
            self.run.load(cache)
            if self.run.has(cache)
            else {
                dataset: {'metrics': item.get('baseline_metrics') or {}}
                for dataset, item in measured.items()
                if isinstance(item, dict) and 'metrics' in item
            }
        )
        comparison_error = ''
        try:
            assessment = assess(
                self.targets,
                self.metrics,
                {dataset: measured.get(dataset) or {} for dataset in self.stage_datasets[stage]},
                evidence.get('checks') or {},
                baseline,
            )
        except ValueError as comparison_failure:
            comparison_error = str(comparison_failure)
            assessment = {'level': 'not_reached'}
        relevant = [row for row in readings if row['stage'] in (stage, 'checks') and row['thresholds']]
        passed = bool(
            record['implementation'].get('ok')
            and complete
            and assessment['level'] == 'expected'
            and relevant
            and all(row['passed'] for row in relevant)
        )
        if 'confirm' in evidence:
            passed = passed and evidence['confirm'].get('passed') is True
        reason = detail(self.run, error)
        return {
            'verdict': 'promote' if passed else 'stop',
            'programmatic': True,
            'passed': passed,
            'rationale': '程序降级判断：' + ('通过' if passed else '不通过'),
            'fallback_reason': reason,
            'comparison_error': comparison_error,
            'mechanism_assessment': '仅按实测读数与门槛判定',
            'readings': readings,
            'conclusion': {
                'category': 'inconclusive',
                'text': '程序降级判断，仅确认门槛结果',
                'scope': stage,
                'caveats': [reason],
            },
            'card': ('程序降级判断：' + ('通过' if passed else '不通过') + '；' + reason)[:300],
            'next_change': None,
            'operator_notes': [],
            'suggestions': [],
        }

    def _weak_decision(
        self,
        messages: list[dict[str, str]],
        route: dict[str, Any],
        record: dict[str, Any],
        *,
        remaining: bool | None = None,
        entries=(),
        context_datasets=(),
    ) -> dict[str, Any]:
        remaining = self._remaining(record["iteration"]) > 0 if remaining is None else remaining
        options = {"refuted": "机制被实测否定", "stop": "结束本路线"}
        if remaining:
            options["continue"] = "提出一项判别性改动"
        if record["evidence"].get("screen_passed"):
            options["promote"] = "建议完整复验"
        choice_schema = create_model(
            "DecisionChoice",
            __config__=ConfigDict(extra="forbid"),
            option=(Literal[tuple(options)], ...),
            reason=(str, ...),
            operator_notes=(list[dict[str, Any]], []),
            card=(str, Field(default="", max_length=300)),
            suggestions=(list[Suggestion], []),
        )
        selection = structured(
            self.run,
            "strong",
            [
                *messages,
                {
                    "role": "user",
                    "content": decision_choice_instruction(options),
                },
            ],
            choice_schema,
            tag="step2.decide.choice",
            context_datasets=context_datasets,
            iteration=record["iteration"],
            family=route.get("id", ""),
            parent=route.get("parent", ""),
            entries=entries,
        )
        change = None
        if remaining and (
            selection.option in ("continue", "promote")
            or (selection.option == "refuted" and route["refuted_streak"] < 3)
        ):
            change = structured(
                self.run,
                "strong",
                [
                    *messages,
                    {
                        "role": "user",
                        "content": f"已选择 {selection.option}，理由 {selection.reason}。给出一项判别性改动，禁止自主发起寻优。仅配置时用 config_change 完整赋值并声明 requires_code=false；还需代码或不确定时声明 true。",
                    },
                ],
                NextChange,
                tag="step2.decide.change",
                context_datasets=context_datasets,
                iteration=record["iteration"],
                family=route.get("id", ""),
                parent=route.get("parent", ""),
                draft=True,
                query=selection.reason,
                entries=entries,
            )
        return Decision(
            verdict=selection.option,
            mechanism_assessment=selection.reason,
            rationale=selection.reason,
            evidence_for=[],
            evidence_against=[],
            alternative_explanations=[],
            next_change=change,
            operator_notes=selection.operator_notes,
            card=selection.card,
            suggestions=selection.suggestions,
        ).model_dump()

    def _update_route(self, route: dict[str, Any], record: dict[str, Any]) -> None:
        from mars.holdout import datasets as private_datasets

        if self.direct_training:
            if record['decision'].get('verdict') == 'stop':
                route.update(status='success', success=record)
            elif self.patch_spec:
                limits = self.ledger.snapshot()['limits']
                rounds = int(limits.get('max_rounds', limits.get('max_iterations_per_route', 2)))
                cap = min(rounds, int(limits.get('max_iterations_per_route', rounds)))
                if record['iteration'] >= cap or record.get('implementation', {}).get('exhausted'):
                    route['status'] = 'stopped'
            return
        if (
            private_datasets(self.run)
            and record['evidence'].get('confirm', {}).get('passed')
            and record['evidence'].get('holdout', {}).get('passed') is not True
        ):
            route['status'] = (
                'budget_exhausted' if record['evidence'].get('stop_reason', '').startswith('budget:') else 'stopped'
            )
            return
        if task_type(self.run) == 'configuration':
            route['status'] = 'refuted'
        if record["evidence"].get("confirm", {}).get("passed"):
            route["status"], route["success"] = "success", record
        self._apply_decision(route, record.get("decision", {}))

    def _apply_decision(self, route: dict[str, Any], decision: dict[str, Any]) -> None:
        if decision.get("failed"):
            return
        route["refuted_streak"] = route["refuted_streak"] + 1 if decision.get("verdict") == "refuted" else 0
        if route["refuted_streak"] >= 4:
            route["status"] = "refuted"

    def margins(self) -> list[float]:
        baseline = self.baseline("screen")
        objectives = [g for g in contract_gates(self.targets, self.primary) if "acceptable" in g] or [
            {"metric": self.primary}
        ]

        def margin(gate, row):
            value = row.get('metric_margins', {}).get(gate.get('metric'), 0)
            if gate.get('relative'):
                value /= max(abs(row['metrics'].get(gate['metric'], 0)), 1e-12)
            return value

        return [max((margin(gate, row) for row in baseline.values()), default=0) for gate in objectives]

    def round(self, routes: list[dict[str, Any]], number: int = 1) -> list[dict[str, Any]]:
        routes = copy.deepcopy(routes)
        gated = review_gates.code_review_enabled(self.run)

        def restore(route, saved):
            current = {(r['iteration'], r.get('commit')): r for r in route['history']}
            route.update(saved)
            for record in route['history']:
                record.update(current.get((record['iteration'], record.get('commit')), {}))

        if task_type(self.run) == 'configuration' and not self.direct_training:
            for route in routes:
                saved = f"step2/gate-rounds/r{number}/{route['id']}.json"
                if gated and self.run.has(saved):
                    restore(route, self.run.load(saved))
            for route in routes:
                saved = f"step2/gate-rounds/r{number}/{route['id']}.json"
                if gated and self.run.has(saved):
                    continue
                if route['status'] == 'active':
                    self.step(route, defer_verify=True)
                if gated:
                    self.run.save(saved, route)
                    self.round_complete = all(
                        self.run.has(f"step2/gate-rounds/r{number}/{r['id']}.json") for r in routes
                    )
                    return routes
            self.run.save(f'step2/rounds/r{number}.json', [{'family': r['id']} for r in routes if r['history']])
            return routes
        controls = read(self.run.run_dir)
        requests = controls.get("proposals", [])
        for request in requests:
            identity = "U" + request["request"]
            if identity in {f["id"] for f in routes} or len(routes) >= int(self.budget.get("max_families", 8)):
                continue
            target = f"step2/user-proposals/{identity}.json"
            if self.run.has(target):
                proposal = self.run.load(target)
            else:
                proposal = optional(
                    self.run,
                    f'step2.user_proposal.{identity}',
                    lambda: structured(
                        self.run,
                        "strong",
                        [{"role": "user", "content": "将用户方案结构化，保持研究约定。\n" + request["text"]}],
                        Proposal,
                        tag="step2.user_proposal",
                        family=identity,
                        query=request["text"],
                        draft=True,
                    ).model_dump(),
                    lambda: None,
                    '补充方案未完成，保留现有家族继续研究',
                )
                self.run.save(target, proposal)
            if proposal is None:
                continue
            routes.append(self.new_route({"id": identity, "proposal": proposal}))
        for route in routes:
            paused = controls.get("families", {}).get(route["id"], self.run.has(f"step2/{route['id']}/STOP"))
            if route["status"] == "refuted" and controls.get("families", {}).get(route["id"]) is False:
                route.update(status="active", refuted_streak=0)
            if route["status"] in ("active", "paused"):
                if route["status"] == "active" and paused:
                    self.run.distill("family_disabled", family=route["id"])
                route["status"] = "paused" if paused else "active"
        active = [r for r in routes if r["status"] == "active"]
        if not active:
            return routes
        schedule_path = f"step2/rounds/r{number}.json"
        if self.direct_training:
            scheduled = []
            for route in sorted(active, key=lambda family: family['iteration']):
                if route['history']:
                    route['parent'] = route['history'][-1]['branch']
                    route['selected_parent'] = {'id': route['parent'].removeprefix('cand/')}
                self.step(route, defer_verify=True)
                scheduled.append({'family': route['id'], 'parent': route['parent']})
                if route['history'] and route['history'][-1]['evidence'].get('screen_passed'):
                    break
            self.run.save(schedule_path, scheduled)
            return routes
        if self.run.has(schedule_path):
            schedule = self.run.load(schedule_path)
        else:
            self.ledger.check()
            candidates = self.archive.candidates()
            baseline_id = "baseline:" + git(self.kernel.base, "rev-parse", "mars/base")
            base_metrics = self.baseline("screen")
            base_assessment = assess(
                self.targets, self.metrics, base_metrics, self.kernel.checks(self.kernel.base, "measure"), base_metrics
            )
            baseline = {
                "id": baseline_id,
                "family": "",
                "card": "baseline",
                "commit_hash": "mars/base",
                "details": {**base_assessment, "feasible": True},
            }
            count = int(self.budget["routes"])
            parents = select(candidates, baseline, active, count, random.Random(f"{self.run.run_dir.name}:{number}"))
            pair = merge_pair([{**baseline, "details": base_assessment}, *candidates], self.margins())
            forced = controls.get("continue", [])
            consumed = set(controls.get("continued", []))
            forced = [c for c in forced if c["request"] not in consumed]
            if forced:
                chosen = next(c for c in candidates if c["id"] == forced[0]["candidate"])
                parents = [
                    chosen,
                    *select(
                        [c for c in candidates if c["id"] != chosen["id"]],
                        baseline,
                        active,
                        count - 1,
                        random.Random(f"{self.run.run_dir.name}:{number}:forced"),
                    ),
                ]
            elif pair:
                merge_ids = {c["id"] for c in pair}
                parents = [
                    pair[0],
                    *select(
                        [c for c in candidates if c["id"] not in merge_ids],
                        baseline,
                        active,
                        count - 1,
                        random.Random(f"{self.run.run_dir.name}:{number}:merge"),
                    ),
                ]
            schedule = []
            counts = Counter(c["family"] for c in candidates)
            family_rng = random.Random(f"{self.run.run_dir.name}:{number}:family")
            for i, parent in enumerate(parents):
                family = next((f for f in active if f["id"] == parent["family"]), None)
                if family is None:
                    unstarted = [f for f in active if not counts[f["id"]]]
                    choices = unstarted or active
                    weights = [(0.5 if f["refuted_streak"] >= 2 else 1) / (1 + counts[f["id"]]) for f in choices]
                    family = family_rng.choices(choices, weights=weights, k=1)[0]
                counts[family["id"]] += 1
                schedule.append(
                    {"family": family["id"], "parent": parent, "merge": pair if i == 0 and pair and not forced else []}
                )
                if i == 0 and forced:
                    schedule[-1]["continue_request"] = forced[0]["request"]
            self.run.save(schedule_path, schedule)

        # A family may occupy several slots. Distinct rounds within that family stay sequential.
        from mars.pipeline import Pipeline

        pipeline = Pipeline(self, number) if self.policy['pipeline'] and not gated else None

        def advance(family, slots=None):
            for slot in slots if slots is not None else [s for s in schedule if s["family"] == family["id"]]:
                if read(self.run.run_dir).get("families", {}).get(family["id"], False):
                    self.run.distill("family_disabled", family=family["id"])
                    family["status"] = "paused"
                    return
                parent = slot["merge"][0] if slot["merge"] else slot["parent"]
                family.update(
                    parent="mars/base" if parent["id"].startswith("baseline:") else "cand/" + parent["id"],
                    selected_parent=parent,
                    merge=slot["merge"],
                )
                try:
                    if pipeline:
                        pipeline.consume(family)
                    self.step(family, defer_verify=True, **({'on_prepared': pipeline.launch} if pipeline else {}))
                    if pipeline:
                        pipeline.completed(family)
                except ResearchStopped:
                    return
                except (RuntimeError, ValueError, OSError) as error:
                    if isinstance(error, InterruptedError):
                        raise
                    degraded(
                        self.run,
                        f'step2.slot.{number}.{family["id"]}',
                        error,
                        '此候选处理失败，保留父版本并继续其他候选',
                    )
                    failure = {'round': number, 'reason': str(error), 'status': 'skipped'}
                    family.setdefault('failures', []).append(failure)
                    self.run.save(f'step2/{family["id"]}/failure-r{number}.json', failure)
                    break
                if slot.get("continue_request"):
                    from mars.control import edit

                    with edit(self.run.run_dir) as updated:
                        if slot["continue_request"] not in updated.setdefault("continued", []):
                            updated["continued"].append(slot["continue_request"])

        from contextvars import copy_context

        if gated:
            # One optional code gate per graph task keeps interrupt/resume indices stable. Durable slot
            # receipts reuse completed families when a later family waits for review or is returned.
            for index, slot in enumerate(schedule):
                saved = f'step2/gate-rounds/r{number}/slot-{index}.json'
                if self.run.has(saved):
                    restore(next(r for r in routes if r['id'] == slot['family']), self.run.load(saved))
            for index, slot in enumerate(schedule):
                saved = f'step2/gate-rounds/r{number}/slot-{index}.json'
                if self.run.has(saved):
                    continue
                family = next(r for r in routes if r['id'] == slot['family'])
                advance(family, [slot])
                self.run.save(saved, family)
                self.round_complete = index == len(schedule) - 1
                break
            return routes
        try:
            with ThreadPoolExecutor(max_workers=len(active)) as pool:
                futures = [pool.submit(copy_context().run, advance, family) for family in active]
                for future in futures:
                    future.result()
        finally:
            if pipeline:
                pipeline.close()
        return routes
