"""Per-run context: artifacts, journal, event log and shared services."""

from __future__ import annotations

from mars.model_errors import raise_configuration

import json
import re
import sqlite3
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel

from mars.knowledge import KnowledgeBase
from mars.llm import LLM
from mars.project import ExecutionContext, Scope, digest, prepare_run, rebase
from mars.workspace import Workspace

PROMPTS = Path(__file__).resolve().parents[1] / 'prompts'


def render(name: str, **values: Any) -> str:
    text = (PROMPTS / f"{name}.md").read_text(encoding="utf-8")
    for key, value in values.items():
        rendered = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, indent=1, default=str)
        text = text.replace("{{" + key + "}}", rendered)
    return re.sub(r'(?m)^#{1,6} [^\n]+\n\s*(?:\[\]|\{\}|null)?\s*(?=^#{1,6} |\Z)', '', text)


@dataclass
class Run:
    run_dir: Path
    contract: dict[str, Any]
    llm: LLM
    kernel: Workspace
    kb: KnowledgeBase = field(init=False)

    def __post_init__(self) -> None:
        from mars.api import review_contract

        review_contract(self.contract, project_root=self.kernel.scope.root)
        self.run_dir.mkdir(parents=True, exist_ok=True)
        self.llm.event_callback = lambda event, details: self.event("llm", event, **details)
        self.llm.context_run = self
        self.kernel.context_run = self
        from mars.integrity import ProtectedFiles

        self.protection = ProtectedFiles(self)
        self.kernel.integrity_check = self.check_integrity
        if self.contract.get('editable_files'):
            self.kernel.cfg['editable_files'] = self.contract['editable_files']
        if self.contract.get('max_parallel'):
            import threading

            self.kernel.cfg['evaluate']['max_parallel'] = self.contract['max_parallel']
            self.kernel._slots = threading.Semaphore(self.contract['max_parallel'])
            self.kernel._remote_slots = threading.Semaphore(
                min(self.contract['max_parallel'], self.kernel.cfg['remote'].get('max_parallel', 1))
            )
        self.kernel.ensure_base()
        self.refresh_kb()
        from mars.memory_library import for_call
        from mars.memory_library_writeback import start_tracking

        from mars.context_policy import VERSION
        from mars.context_draft import VERSION as DRAFT_VERSION

        execution_path = self.run_dir / 'execution.json'
        execution = (
            json.loads(execution_path.read_text(encoding='utf-8'))
            if execution_path.is_file()
            else {'context_policy': VERSION, 'context_draft': DRAFT_VERSION}
        )
        self.context_draft = execution.get('context_draft')
        if self.context_draft not in (None, DRAFT_VERSION):
            raise ValueError('无法恢复未知装配草稿版本')
        self.context_policy = execution.get('context_policy', 'legacy')
        if self.context_policy not in ('legacy', VERSION):
            raise ValueError('不能使用不同版本的装配策略恢复运行')
        self.context_format = execution.get('context_format')
        self.context_snapshot_hash = execution.get('context_snapshot_hash')
        if self.context_format == 'context' and not (self.run_dir / 'memory_library/snapshot.json').is_file():
            raise ValueError('运行的 Context 快照丢失，不能切换到当前目录')
        self._context_snapshot = {}
        library = for_call(self.kernel.scope.root, self.run_dir, cache=self._context_snapshot)
        if self.context_format == 'context' and not library.get('context_project'):
            raise ValueError('运行的 Context 快照损坏或项目类型已改变')
        if self.context_snapshot_hash and library.get('manifest', {}).get('total_hash') != self.context_snapshot_hash:
            raise ValueError('运行的 Context 快照已被替换')
        self.context_ids = frozenset(library['cards']) if library.get('context_project') else frozenset()
        if self.context_draft:
            from mars.context_cache import ContextCache, prefetch_library

            self.draft_cache = ContextCache(self.kernel.scope.root, (library.get('manifest') or {}).get('total_hash'))
            self.draft_cache.warm(c['text'] for c in self.kb.chunks if c['kind'] != 'mars_history')
            prefetch_library(library, self._context_snapshot)
        start_tracking(self.kernel.scope.root, self.run_dir)
        from mars.control import Budget

        self.budget = Budget(self)
        self._next_model_check = 0.0
        self.llm.before_call = self.before_call
        self.llm.cancel_check = self.check_during_call

    def check_integrity(self, stage='stage', datasets=None):
        self.protection.check(stage)
        binding = self.kernel.context.binding
        for name in datasets or []:
            if binding['config']['datasets'][name].get('location') == 'remote':
                continue
            path = Path(binding['config']['datasets'][name]['data'])
            if binding['data_hashes'].get(name) is None or not path.exists():
                raise ValueError(f'数据集 {name} 缺失或内容与启动快照不一致：{path}')

    def before_call(self):
        self.check_integrity('before_model')
        self.budget.check()
        self._next_model_check = time.monotonic() + 5

    def check_during_call(self):
        from mars.control import check_stop

        check_stop(self.run_dir)
        if time.monotonic() >= self._next_model_check:
            self._next_model_check = time.monotonic() + 5
            self.before_call()

    def begin_model_attempt(self):
        """Clear durable failure notices only when a new execution attempt actually starts."""
        if hasattr(self.llm, 'raise_if_account_error'):
            self.llm.raise_if_account_error()
        for name in ('model_account_error.json', 'model_configuration_error.json'):
            if self.has(name) and self.load(name):
                self.save(name, {})

    @classmethod
    def open(
        cls,
        run_dir: Path,
        task_path: Path | None = None,
        *,
        project_root: str | Path | None = None,
        environment: str | None = None,
    ) -> "Run":
        run_dir = run_dir.resolve()  # child processes (CodingAgent) run in other directories
        from mars.integrity import refuse_invalidated

        refuse_invalidated(run_dir)
        scope = Scope(Path(project_root) if project_root is not None else None)
        if run_dir != scope.run(run_dir.name).resolve():
            raise ValueError("运行目录与项目归属不一致")
        if not (run_dir / "contract.yaml").exists():
            if task_path is None:
                raise ValueError(f"项目运行 {run_dir.name} 不存在")
            prepare_run(run_dir, task_path, scope.root, environment)
            from mars.jobs import atomic_json

            atomic_json(run_dir / 'timing.json', {'started_at': time.time()})
        snapshot = run_dir / "execution.json"
        if not snapshot.is_file():
            raise ValueError("项目运行缺少 execution.json，无法安全恢复原始绑定")
        context = ExecutionContext.restore(scope, snapshot)
        if environment and environment != context.environment:
            raise ValueError("此运行已固定执行环境；更换环境请使用新的 run-id")
        contract = yaml.safe_load((run_dir / "contract.yaml").read_text(encoding="utf-8"))
        if digest(contract) != json.loads(snapshot.read_text(encoding="utf-8")).get("contract_hash"):
            raise ValueError("运行的研究约定与启动快照不一致，请使用新的 run_id")
        if contract.get("execution", {}).get("binding_id") != context.binding["id"]:
            raise ValueError("研究约定与执行快照的 binding_id 不一致")
        # A stopped run can correct its first failed baseline without rewriting the signed-off contract.
        from mars.control import read

        overrides = read(run_dir).get('budget', {})
        for stage in ('screen', 'verify'):
            if stage in overrides:
                contract['budget'][stage] = overrides[stage]
        contract = rebase(contract, context.moved_from or str(scope.root), str(scope.root))
        return cls(
            run_dir,
            contract,
            LLM(config_path=Path(context.binding["models_config"]), log_path=run_dir / "llm_calls.jsonl"),
            Workspace(context),
        )

    def refresh_kb(self) -> None:
        from mars.insights import refresh_conditions

        refresh_conditions(self.kernel.context)
        self.kb = KnowledgeBase(self.kernel.knowledge_files())
        sources = {
            str(self.kernel.workspace / 'knowledge' / (digest(doc)[:12] + '.md')): doc['source']
            for doc in self.kernel.context.binding['documents']
        }
        for chunk in self.kb.chunks:
            chunk['source'] = sources.get(chunk['source'], chunk['source'])
        if getattr(self, 'draft_cache', None):
            self.draft_cache.warm(c['text'] for c in self.kb.chunks if c['kind'] != 'mars_history')

    def distill(self, trigger: str, *, family: str = "", round_: int | None = None) -> dict:
        from mars.insights import distill

        previous = getattr(self.llm._local, "research_finalizing", False)
        self.llm._local.research_finalizing = True
        try:
            return distill(self, trigger, family=family, round_=round_)
        except (RuntimeError, ValueError, KeyError, OSError, sqlite3.Error) as error:
            from mars.integrity import RunInvalidated

            raise_configuration(error)
            if isinstance(error, RunInvalidated):
                raise
            self.event("insights", "经验提炼未完成，已跳过", trigger=trigger, error=str(error), status='skipped')
            return {"error": str(error)}
        finally:
            self.llm._local.research_finalizing = previous

    def path(self, relative: str) -> Path:
        target = self.run_dir / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        return target

    def has(self, relative: str) -> bool:
        return (self.run_dir / relative).exists()

    def save(self, relative: str, value: Any) -> Path:
        target = self.path(relative)
        if isinstance(value, BaseModel):
            value = value.model_dump()
        if isinstance(value, list):
            value = [v.model_dump() if isinstance(v, BaseModel) else v for v in value]
        from mars.jobs import atomic_text

        if relative.endswith(".md"):
            atomic_text(target, str(value))
        else:
            style = {'separators': (',', ':')} if relative.startswith('step1/') else {'indent': 1}
            atomic_text(target, json.dumps(value, ensure_ascii=False, default=str, **style))
        names = {
            'analysis': ('问题分析', 'Problem analysis'),
            'sources': ('检索来源', 'Search sources'),
            'cards': ('证据卡', 'Evidence cards'),
            'proposals': ('研究提案', 'Research proposals'),
            'critiques': ('方案质询', 'Proposal reviews'),
            'debate': ('答辩与修订', 'Rebuttals and revisions'),
            'ranking': ('方案排序', 'Proposal ranking'),
            'handoff': ('实施交接包', 'Implementation handoff'),
        }
        if target.stem in names and relative.startswith('step1/'):
            from mars.activity import Action

            zh, en = names[target.stem]
            activity = Action(
                self.run_dir, {'zh': zh, 'en': en}, artifact=str(target.relative_to(self.run_dir.parent.parent))
            )
            activity.finish({'artifact': str(target.relative_to(self.run_dir.parent.parent))})
        return target

    def load(self, relative: str) -> Any:
        text = (self.run_dir / relative).read_text(encoding="utf-8")
        value = text if relative.endswith('.md') else json.loads(text)
        return (
            rebase(value, self.kernel.context.moved_from, str(self.kernel.scope.root))
            if getattr(self, 'kernel', None) and self.kernel.context.moved_from
            else value
        )

    def event(self, stage: str, message: str, **data: Any) -> None:
        if stage == 'llm' and message == 'model_account_error':
            self.save('model_account_error.json', {'state': 'interrupted', **data})
        if stage == 'llm' and message == 'model_configuration_error':
            self.save('model_configuration_error.json', {'state': 'interrupted', **data})
        if stage == 'llm' and message == 'model_profile_unchecked':
            warnings = self.load('model_profile_warnings.json') if self.has('model_profile_warnings.json') else {}
            warnings[data['role']] = data
            self.save('model_profile_warnings.json', warnings)
        record = {"ts": time.strftime("%Y-%m-%d %H:%M:%S"), "stage": stage, "message": message, **data}
        with self.path("events.jsonl").open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")
        print(f"[{record['ts']}] {stage}: {message}", flush=True)
