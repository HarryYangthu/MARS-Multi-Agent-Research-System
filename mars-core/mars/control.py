"""Research controls shared by workers, CLI and the application facade."""

from __future__ import annotations

import json
import subprocess
import time
from contextlib import contextmanager, nullcontext
from dataclasses import asdict

from langgraph.types import interrupt

from mars import jobs
from mars.objectives import numeric
from mars.project import digest, rebase
from mars.llm import ModelStopped

MODES = {"key": "key", "step": "step", "ai": "ai", "key_nodes": "key", "stepwise": "step", "ai_takeover": "ai"}
HUMAN_CHOICE = {"contract", "paused", "training_target"}


class ResearchStopped(ModelStopped):
    """A research stop or exhausted budget ends at a saved evaluation boundary."""


class StageBudgetExhausted(ModelStopped):
    """A local phase must finalize its usable outputs, rather than interrupt the job."""


class EvaluationFailure(RuntimeError):
    def __init__(self, result):
        super().__init__(result.get('error', 'Evaluation failed'))
        self.result = result


def read(run_dir, name="control.json") -> dict:
    path = run_dir / name
    if not path.resolve().is_relative_to(run_dir.resolve()):
        raise ValueError("研究控制文件越过运行目录")
    data = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    snapshot = run_dir / 'execution.json'
    old = json.loads(snapshot.read_text(encoding='utf-8')).get('project_root') if snapshot.is_file() else None
    return rebase(data, old, str(run_dir.resolve().parents[1])) if old else data


@contextmanager
def edit(run_dir, name="control.json"):
    with jobs.control(run_dir):
        data = read(run_dir, name)
        yield data
        jobs.atomic_json(run_dir / name, data)


def request_stop(run_dir, initiator='user'):
    from mars.observability import state

    position = state(run_dir)
    with edit(run_dir) as controls:
        controls['stop'] = True
        previous = read(run_dir, 'interruption.json')
        if previous and previous.get('state') in ('stopping', 'interrupted'):
            return previous
        request = {
            'state': 'stopping',
            'node_id': position['current_node'],
            'active_nodes': position['active_nodes'],
            'requested_by': initiator,
            'requested_at': time.time(),
            'stopped_at': None,
        }
        jobs.atomic_json(run_dir / 'interruption.json', request)
        return request


def interrupting(run_dir) -> bool:
    """A hard interruption (api.interrupt_research / api.stop) as opposed to finishing early."""
    return (read(run_dir, 'interruption.json') or {}).get('state') in ('stopping', 'interrupted')


def mark_interrupted(run_dir):
    with edit(run_dir, 'interruption.json') as request:
        if request and request.get('state') != 'resumed':
            request.update(state='interrupted', stopped_at=request.get('stopped_at') or time.time())


def clear_stop(run_dir, *, locked=False):
    # Job launch already holds its state/control lock; avoid re-entering the same file lock.
    with nullcontext() if locked else jobs.control(run_dir):
        request = read(run_dir, 'interruption.json')
        # Only a hard interruption is cleared on resume; a finish-early stop flag must survive the wake-up
        # that lets the research close out with its report.
        if not request or request.get('state') not in ('stopping', 'interrupted'):
            return
        controls = read(run_dir)
        controls['stop'] = False
        jobs.atomic_json(run_dir / 'control.json', controls)
        request.update(state='resumed', resumed_at=time.time())
        jobs.atomic_json(run_dir / 'interruption.json', request)


def check_stop(run_dir=None):
    """Cheap polling for long I/O/tool operations, without charging or refreshing the whole budget."""
    if run_dir and read(run_dir).get('stop'):
        mark_interrupted(run_dir)
        raise ResearchStopped('user')
    if jobs.cancelled.is_set():
        raise jobs.Stopped()


def mode(contract: dict, controls: dict | None = None, auto: bool = False) -> str:
    selected = (
        (controls or {}).get("approval_mode")
        or ("ai" if auto else contract.get("approval_mode"))
        or ("ai" if not contract.get("human_approval", True) else "key")
    )
    return MODES[selected]


def validate(contract: dict) -> None:
    from mars.gates import validate as validate_gates

    validate_gates(contract)
    if contract.get("approval_mode", "key") not in MODES:
        raise ValueError("approval_mode 必须是 key、step 或 ai")
    timeout = contract.get("approval_timeout_hours")
    if timeout is not None and (not numeric(timeout) or timeout <= 0):
        raise ValueError("approval_timeout_hours 必须为正数")
    for key in (
        "hours",
        "step1_minutes",
        "evaluations",
        "training_steps",
        "tokens",
        "max_families",
        "max_rounds",
        "configuration_trials",
    ):
        value = contract.get("budget", {}).get(key)
        if value is not None and (
            not numeric(value) or value <= 0 or key not in ("hours", "step1_minutes") and int(value) != value
        ):
            raise ValueError(f"budget.{key} 必须为正数，次数必须为整数")
    from mars.recovery import RETRY_DEFAULTS

    for key in RETRY_DEFAULTS:
        value = contract.get('budget', {}).get(key, RETRY_DEFAULTS[key])
        if (
            not numeric(value)
            or value < 0
            or key in ('step_retries', 'format_repairs', 'auto_resume_attempts')
            and int(value) != value
        ):
            raise ValueError(f'budget.{key} 必须为非负数，次数必须为整数')


def approval(run, kind: str, identity: str, payload: dict, *, auto: bool = False, confirmed: bool = False):
    from mars.gates import LEGACY, approval as gate_approval

    if kind in LEGACY:
        return gate_approval(run, kind, identity, payload, auto=auto)
    previous = read(run.run_dir, "approvals.json").get(identity)
    if previous and kind != "paused":
        jobs.atomic_json(run.run_dir / "pending.json", {})
        return previous["answer"]
    if confirmed:
        with edit(run.run_dir, "approvals.json") as data:
            data[identity] = {
                "id": identity,
                "kind": kind,
                "payload": payload,
                "answer": {"approve": True},
                "answered": time.time(),
            }
        jobs.atomic_json(run.run_dir / "pending.json", {})
        return {"approve": True}
    controls = read(run.run_dir)
    selected = mode(run.contract, controls, auto)
    human_choice = kind in HUMAN_CHOICE
    required = human_choice or selected != "ai" and (kind != "verify" or selected == "step")
    if kind == "paused" and not all(controls.get("families", {}).values()):
        required = False
    if kind == "paused" and controls.get("proposals"):
        families = run.load("step2/families.json") if run.has("step2/families.json") else []
        known = {family["id"] for family in families}
        if len(families) < int(run.contract.get("budget", {}).get("max_families", 8)) and any(
            "U" + proposal["request"] not in known for proposal in controls["proposals"]
        ):
            required = False
    if controls.get("stop"):
        required = False
    timeout = (
        controls.get("approval_timeout_hours", run.contract.get("approval_timeout_hours"))
        if selected == "key"
        else None
    )
    pending = read(run.run_dir, "pending.json")
    if not pending or pending.get("id") != identity:
        pending = {"id": identity, "kind": kind, "created": time.time(), "payload": payload}
    timed_out = not human_choice and timeout is not None and time.time() >= pending["created"] + timeout * 3600
    if not required or timed_out:
        jobs.atomic_json(run.run_dir / "pending.json", {})
        return None
    jobs.atomic_json(run.run_dir / "pending.json", pending)
    answer = interrupt({**pending, "question": kind, "ranking": payload.get("ranking", "")})
    with edit(run.run_dir, "approvals.json") as data:
        data[identity] = {**pending, "answer": answer, "answered": time.time()}
    jobs.atomic_json(run.run_dir / "pending.json", {})
    return answer


def notes(run_dir, family: str = "") -> list[dict]:
    controls = read(run_dir)
    return [n for n in controls.get("notes", []) if n.get("family", "") in ("", family)]


def suggest(run_dir, kind: str, text: str) -> None:
    if kind not in {"evaluation", "constraints", "budget"} or not text.strip():
        raise ValueError("无效的建议类型或正文")
    with edit(run_dir) as data:
        items = data.setdefault("suggestions", [])
        item = {"kind": kind, "text": text.strip()}
        if item not in items:
            items.append(item)


class Budget:
    def __init__(self, run):
        self.run = run
        self.started = time.monotonic()
        self.waited = run.llm.waiting_seconds
        self._usage = None

    def _token_usage(self):
        """Keep only totals across budget polls. Re-read changed logs, including replaced files."""
        from mars.store import records

        path = self.run.run_dir / 'llm_calls.jsonl'
        if not path.is_file():
            self._usage = None
            return 0, 0
        stat = path.stat()
        key = (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)
        cached = self._usage
        if cached and cached[0] == key:
            return cached[1]
        tokens = unknown = 0
        for _, row in records(path):
            tokens += (row.get('input_tokens') or 0) + (row.get('output_tokens') or 0)
            if (
                row.get('ok') is True
                and row.get('role')
                and (row.get('input_tokens') is None or row.get('output_tokens') is None)
            ):
                unknown += 1
        self._usage = key, (tokens, unknown)
        return tokens, unknown

    def snapshot(self) -> dict:
        controls = read(self.run.run_dir)
        limits = {"hours": 24, "step1_minutes": 45, **self.run.contract.get("budget", {}), **controls.get("budget", {})}
        limits = {key: value for key, value in limits.items() if value is not None}
        ledger = read(self.run.run_dir, "budget.json")
        used = dict(ledger.get("used", {}))
        path = jobs.current_directory()
        link = self.run.run_dir / "job_id"
        if link.is_file():
            path = jobs.directory(link.read_text(encoding="utf-8"), self.run.kernel.scope.root)
        if path:
            data = jobs.status(path.name, project_root=self.run.kernel.scope.root)
            seconds = data.get("elapsed_seconds", 0)
        else:
            seconds = used.get("hours", 0) * 3600 + max(
                0, time.monotonic() - self.started - (self.run.llm.waiting_seconds - self.waited)
            )
        stages = data.get("stage_seconds", {}) if path else {}
        active = max(0, time.monotonic() - self.started - (self.run.llm.waiting_seconds - self.waited))
        used["step1_minutes"] = (
            stages.get("step1", 0) / 60
            if path
            else used.get('step1_minutes', 0) + (active / 60 if getattr(self, 'phase', '') == 'step1' else 0)
        )
        used["hours"] = seconds / 3600
        evaluations = list(ledger.get('evaluations', {}).values())
        used["evaluations"] = sum(item.get('status') != 'cancelled' for item in evaluations)
        used['cancelled_evaluations'] = sum(item.get('status') == 'cancelled' for item in evaluations)
        used['training_steps'] = sum(item.get('charged_training_steps', 0) or 0 for item in evaluations)
        used['reserved_training_steps'] = sum(
            item.get('planned_training_steps', 0) or 0
            for item in evaluations
            if not item.get('result') and item.get('status') != 'cancelled'
        )
        used['unknown_training_steps'] = sum(bool(item.get('training_steps_unknown')) for item in evaluations)
        used["tokens"], unknown = self._token_usage()
        exhausted = [
            key
            for key in ("hours", "evaluations", "training_steps", "tokens")
            if key in limits and used.get(key, 0) >= limits[key]
        ]
        warning = [
            key
            for key in ("hours", "evaluations", "training_steps", "tokens")
            if key in limits and used.get(key, 0) >= limits[key] * 0.9
        ]
        if unknown:
            used["tokens"] = None
            if "tokens" in limits:
                exhausted.append("tokens_unknown")
        if used['unknown_training_steps'] and 'training_steps' in limits:
            exhausted.append('training_steps_unknown')
        return {
            "limits": limits,
            "used": used,
            "stage_seconds": stages,
            "unknown_token_calls": unknown,
            "exhausted": exhausted,
            "warning": warning,
            "stop": controls.get("stop", False),
        }

    def check(self, *, include_evaluations: bool = True) -> None:
        status = self.snapshot()
        self.run.save("budget_status.json", status)
        with edit(self.run.run_dir, "budget.json") as ledger:
            fresh = [k for k in status["warning"] if k not in ledger.get("notified", [])]
            ledger["notified"] = sorted(set(ledger.get("notified", []) + fresh))
        if fresh:
            suggest(self.run.run_dir, "budget", "预算剩余不足 10%")
            self.run.event("budget", "预算剩余不足 10%", items=fresh)
            try:
                subprocess.run(
                    jobs.notification_command(self.run.contract.get("title", "MARS"), "预算剩余不足 10%"),
                    capture_output=True,
                    timeout=5,
                )
            except (OSError, subprocess.SubprocessError):
                pass
        finalizing = not include_evaluations or getattr(self.run.llm._local, "research_finalizing", False)
        exhausted = [
            key for key in status["exhausted"] if not finalizing or key not in ('evaluations', 'training_steps')
        ]
        if status["stop"] or exhausted:
            if status['stop']:
                mark_interrupted(self.run.run_dir)
            raise ResearchStopped("user" if status["stop"] else "budget:" + ",".join(exhausted))
        if getattr(self, 'phase', '') == 'step1' and self.step1_exhausted(status):
            raise StageBudgetExhausted("提案调研时长已用完（step1_minutes）；将用已有提案提前收尾")

    def step1_exhausted(self, status=None) -> bool:
        status = status or self.snapshot()
        return status['used']['step1_minutes'] >= status['limits']['step1_minutes']

    def evaluation_key(self, job):
        from mars.strategy import policy

        if policy(self.run)['version'] == 1:
            from mars.workspace import git

            kernel = self.run.kernel
            commit = (
                kernel.baseline_commit('HEAD', job.workdir) if job.baseline else git(job.workdir, 'rev-parse', 'HEAD')
            )
            return digest(
                [
                    kernel.evaluation_identity(job, commit, kernel.validate_overrides(job.overrides, job.baseline)),
                    str(job.workdir),
                    job.label,
                ]
            )
        return digest([str(job.workdir), job.dataset, job.steps, job.seed, job.baseline, job.label])

    def cancel(self, job, reason):
        key = self.evaluation_key(job)
        with edit(self.run.run_dir, 'budget.json') as ledger:
            saved = ledger.get('evaluations', {}).get(key)
            if saved and saved.get('result'):
                return saved['result']
            result = {
                'ok': False,
                'status': 'cancelled',
                'reason': reason,
                'error': reason,
                'dataset': job.dataset,
                'seed': job.seed,
                'steps': job.steps,
                'training_steps': 0,
                'charged_training_steps': 0,
            }
            ledger.setdefault('evaluations', {})[key] = {
                'status': 'cancelled',
                'result': result,
                'charged_training_steps': 0,
            }
        from mars.store import Store

        Store(self.run.kernel.scope.root).record_experiment(
            result,
            source='research',
            task_id=self.run.run_dir.name,
            candidate_id=job.workdir.name,
            stage=(job.label or {}).get('stage', ''),
            id=digest([self.run.run_dir.name, 'cancelled', key])[:32],
        )
        self.run.event('evaluation', '评测已取消', dataset=job.dataset, seed=job.seed, reason=reason)
        return result

    def evaluate(self, job):
        self.run.check_integrity('before_evaluation')
        key = self.evaluation_key(job)
        saved = read(self.run.run_dir, "budget.json").get("evaluations", {}).get(key)
        if saved and (saved.get("result") or {}).get('ok'):
            if (job.label or {}).get('stage') == 'holdout':
                return saved['result']
            if not saved["result"].get("condition_fingerprint"):
                from mars_memory.integration import enrich

                return enrich(self.run.kernel, job, dict(saved["result"]))
            return saved["result"]
        self.check(include_evaluations=False)
        from mars.training import cost

        planned = cost(self.run.kernel, job)
        # Reserve under the cross-process lock, before any evaluation starts.
        with jobs.control(self.run.run_dir):
            ledger = read(self.run.run_dir, "budget.json")
            if key not in ledger.get("evaluations", {}):
                status = self.snapshot()
                if status["stop"] or status["exhausted"]:
                    raise ResearchStopped("user" if status["stop"] else "budget:" + ",".join(status["exhausted"]))
                limit = status['limits'].get('training_steps')
                if limit is not None and (
                    planned is None
                    or status['used']['training_steps'] + status['used']['reserved_training_steps'] + planned > limit
                ):
                    raise ResearchStopped(
                        'budget:training_steps' if planned is not None else 'budget:training_steps_unknown'
                    )
                ledger.setdefault("evaluations", {})[key] = {
                    'status': 'queued',
                    'planned_training_steps': planned,
                    'label': job.label,
                    'reserved_at': time.time(),
                }
                jobs.atomic_json(self.run.run_dir / "budget.json", ledger)
        from mars.osutil import disk_full
        from mars.recovery import attempt, detail, transient

        def measure():
            self.run.check_integrity('before_evaluation_submit')
            try:
                if jobs.current_directory():
                    kernel = self.run.kernel
                    value = jobs.evaluate_step(
                        "research-evaluate/" + key,
                        {},
                        str(kernel.scope.root),
                        workspace={
                            "binding": str(kernel.workspace / "binding.json"),
                            "environment": kernel.environment,
                            "research_run": self.run.run_dir.name,
                            "job": {**asdict(job), "workdir": str(job.workdir)},
                        },
                    )
                else:
                    value = self.run.kernel.evaluate(job)
            finally:
                self.run.check_integrity('after_evaluation')
            with edit(self.run.run_dir, 'budget.json') as ledger:
                entry = ledger['evaluations'][key]
                charged = value.get('charged_training_steps', value.get('training_steps'))
                identity = (
                    digest([value.get('cache_identity'), value.get('executed_at')])
                    if value.get('cache_identity')
                    else digest([value.get('experiment_id'), value.get('attempt_id'), value.get('error')])
                )
                accounted = entry.setdefault('accounted_evaluations', [])
                if value.get('cache_hit') and value.get('executed_at', 0) >= entry.get('reserved_at', float('inf')):
                    charged = value.get('training_steps')
                if identity not in accounted:
                    entry['charged_training_steps'] = entry.get('charged_training_steps', 0) + (charged or 0)
                    entry['training_steps_unknown'] = entry.get('training_steps_unknown', False) or charged is None
                    accounted.append(identity)
            if not value.get('ok'):
                error = EvaluationFailure(value)
                if disk_full(error) or transient(error):
                    raise error
            return value

        try:
            result = attempt(self.run, 'evaluation:' + key[:12], measure)
        except (RuntimeError, ValueError, OSError) as error:
            if isinstance(error, ModelStopped) or disk_full(error):
                raise
            result = getattr(
                error,
                'result',
                {'ok': False, 'dataset': job.dataset, 'error': detail(self.run, error), 'run_dir': str(job.workdir)},
            )
            self.run.event('evaluation', '此项评测失败，继续处理其他评测', dataset=job.dataset, details=result['error'])
        with edit(self.run.run_dir, "budget.json") as ledger:
            ledger['evaluations'][key].update(result=result, status='completed' if result.get('ok') else 'failed')
        return result

    def evaluate_many(self, requests):
        # Candidate slots run concurrently. Individual requests reserve their own budget.
        return [self.evaluate(job) for job in requests]

    def account(self) -> None:
        elapsed = max(0, time.monotonic() - self.started - (self.run.llm.waiting_seconds - self.waited))
        with edit(self.run.run_dir, "budget.json") as ledger:
            ledger.setdefault("used", {})["hours"] = ledger.get("used", {}).get("hours", 0) + elapsed / 3600
            if getattr(self, 'phase', '') == 'step1':
                ledger['used']['step1_minutes'] = ledger['used'].get('step1_minutes', 0) + elapsed / 60
        self.started, self.waited = time.monotonic(), self.run.llm.waiting_seconds
