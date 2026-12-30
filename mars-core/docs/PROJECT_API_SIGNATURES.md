# 项目 API 签名

API_VERSION = 16。服务器数据读取与仅在服务器上的数据集见 [项目接口](项目接口.md)。新增依据、效率、文献与已确认纪要接口，见 [策略 C](strategy-c.md)。应用经 mars.api 调用。策略 B 的约定继承、冲突错误、提案例外、署名评分、分块账本、私有留出与记忆等级见 [策略 B](strategy-b.md)。`memory_check(change_signature, condition_fingerprint, *, condition_difference='', change=None, project_root=None)` 增加可选结构化改动。旧项目与检查点无需迁移，内核和应用须配套升级。

14 新增只读服务器数据接口。数据集可声明 `location: remote`，`data` 为服务器绝对 POSIX 路径；同字段 `data_hashes` 保存远端指纹，本机打开和保护不依赖本机镜像。`metadata_only` 不连接，远程评测前重新核对。本机数据和旧快照保持原行为。目录接口不递归，最多 500 条；SSH 凭据只从本机配置读取。HTTP `POST /api/projects/remote-directory` 请求 `{name, path, limit?}`，返回 `{path, entries: [{name, size, is_dir}], truncated}`。应用支持版本同步为 14。

配置直写只增加内部提案、任务卡及实现产物字段，旧项目与检查点无需迁移。卡片派生版本现为 7，更新规则见 [记忆接口](memory.md) 与 [配置直写与恢复](config-only.md)。以下第 A 期的 API 13 说明保留为历史记录，以本页首段 API 15 为准。
task_type、configuration 项目声明、resource 输出与 resume 命令占位符的完整写法见 [配置搜索与分级评测](strategy-a.md)。新运行冻结 strategy.version=1，旧运行缺字段时保留原协议。13 版已有的 set_budget/adjust_budget 可选 training_steps 项保持兼容，ranking/人选产物增加 pretest、selected_by_default、manual_override，实验记录增加取消原因、实际训练步数和种子证据字段。

配置直写只增加内部提案、任务卡及实现产物字段，原有公开函数签名不变。旧项目与检查点无需迁移。卡片派生版本现为 5，更新规则见 [记忆接口](memory.md) 与 [配置直写与恢复](config-only.md)。

运行保护、读数上下文和决策恢复的新增字段及旧运行恢复规则见 [研究运行恢复](research-recovery.md)。status 保留可选 valid、invalidated、invalidation，原有公开签名不变。

```python
context_loading_policy() -> dict[str, Any]
remote_data(name: str, path: str, *, action='list', limit=200, project_root=None) -> dict
save_domain(text: str, *, project_root=None) -> dict
compare_verification(job: dict, contract: dict, *, historical: bool = False) -> dict
command(text: 'str', context: 'dict | None' = None, *, project_root=None) -> 'dict'
confirm_command(job_id: 'str', *, contract=None, name=None, environment=None, project_root=None) -> 'dict'
resolve_command(job_id: 'str', selections: 'builtins.list[dict]', *, project_root=None) -> 'dict'
task_plan(kind: 'str', params: 'dict', *, project_root=None) -> 'dict'
adjust_budget(run_id: 'str', limits: 'dict', *, project_root=None) -> 'dict'
reports(*, project_root=None) -> 'builtins.list[dict]'
report(id: 'str', *, project_root=None) -> 'dict'
report_data(spec: 'dict', *, project_root=None) -> 'dict'
save_report(spec: 'dict', id: 'str | None' = None, *, project_root=None) -> 'dict'
report_templates(*, project_root=None) -> 'builtins.list[dict]'
generate_report(spec: 'dict', out_path: 'str', *, project_root=None) -> 'str'
ask(project_root: 'str | Path | None' = None, text: 'str' = '', context: 'dict | None' = None, *, registry=None) -> 'dict[str, Any]'
confirm_contract(name: 'str', contract: 'dict', *, project_root: 'str | Path | None' = None) -> 'dict[str, Any]'
insights(*, project_root: 'str | Path | None' = None) -> 'builtins.list[dict[str, Any]]'
edit_insight(id: 'str', changes: 'dict', *, project_root: 'str | Path | None' = None) -> 'dict[str, Any]'
insight_evidence(id: 'str', *, project_root: 'str | Path | None' = None) -> 'builtins.list[dict[str, Any]]'
call_context(id: 'str', *, project_root: 'str | Path | None' = None) -> 'dict[str, Any]'
run_calls(run_id: str, *, project_root=None) -> list[dict]
run_call_context(run_id: str, id: str, *, project_root=None) -> dict
run_trace(run_id: str, since: int = 0, *, project_root=None) -> dict
model_profiles(config_path: 'str | Path | None' = None, *, save_tiers: 'bool' = False) -> 'dict[str, Any]'
check_models(role: 'str', config_path: 'str | Path | None' = None, *, skip_thinking: 'bool' = False, ping: 'bool' = False) -> 'dict[str, Any]'
inspect_project(project_root: 'str | Path') -> 'dict[str, Any]'
prepare_project(project_root: 'str | Path') -> 'dict'
doctor(*, project_root=None, refresh=True) -> 'dict | None'
tool_catalog(*, project_root: 'str | Path | None' = None) -> 'builtins.list[dict[str, Any]]'
run_tool(name: 'str', args: 'dict[str, Any]', *, project_root: 'str | Path | None' = None) -> 'str'
skills(*, project_root: 'str | Path | None' = None) -> 'builtins.list[dict[str, Any]]'
set_skill_enabled(name: 'str', enabled: 'bool', *, project_root: 'str | Path | None' = None) -> 'builtins.list[dict[str, Any]]'
submit(kind: 'str', params: 'dict[str, Any]', *, project_root: 'str | Path | None' = None) -> 'str'
list(*, project_root: 'str | Path | None' = None) -> 'builtins.list[dict[str, Any]]'
job_detail(job_id: 'str', *, project_root: 'str | Path | None' = None) -> 'dict[str, Any]'
legacy_hpo(path: 'str', spec: 'dict[str, Any]', *, project_root: 'str | Path | None' = None) -> 'dict[str, Any]'
start_run(task_path: 'str | Path', run_id: 'str' = '', auto_approve: 'bool' = False, environment: 'str | None' = None, *, project_root: 'str | Path | None' = None, contract_confirmed: 'bool' = False) -> 'str'
start_refine(task_path: 'str | Path', proposal: 'str | Path', run_id: 'str' = '', auto_approve: 'bool' = False, environment: 'str | None' = None, *, project_root: 'str | Path | None' = None) -> 'str'
implement(task_path: 'str | Path', spec: 'str | Path', run_id: 'str' = '', parent: 'str' = 'mars/base', environment: 'str | None' = None, *, project_root: 'str | Path | None' = None) -> 'str'
implementation(run_id: 'str', *, project_root: 'str | Path | None' = None) -> 'dict[str, Any] | None'
resume(run_id: 'str', approve: 'builtins.list[str] | None' = None, *, project_root: 'str | Path | None' = None) -> 'None'
list_runs(*, project_root: 'str | Path | None' = None) -> 'builtins.list[dict[str, Any]]'
events(run_id: 'str', since: 'int' = 0, *, project_root: 'str | Path | None' = None) -> 'builtins.list[dict[str, Any]]'
status(run_id: 'str', *, project_root: 'str | Path | None' = None) -> 'dict[str, Any]'
research_state(run_id: 'str', *, project_root: 'str | Path | None' = None) -> 'dict'
approve_research(run_id: 'str', answer: 'Any' = None, *, approval_id: 'str | None' = None, project_root: 'str | Path | None' = None) -> 'None'
research_note(run_id: 'str', text: 'str', family: 'str' = '', *, project_root: 'str | Path | None' = None) -> 'None'
pause_family(run_id: 'str', family: 'str', paused: 'bool' = True, *, project_root: 'str | Path | None' = None) -> 'None'
continue_candidate(run_id: 'str', candidate: 'str', *, project_root: 'str | Path | None' = None) -> 'None'
add_proposal(run_id: 'str', proposal: 'str', *, project_root: 'str | Path | None' = None) -> 'None'
set_budget(run_id: 'str', values: 'dict', *, project_root: 'str | Path | None' = None) -> 'None'
set_approval(run_id: 'str', mode: 'str', timeout_hours: 'float | None' = None, *, project_root: 'str | Path | None' = None) -> 'None'
stop_research(run_id: 'str', *, project_root: 'str | Path | None' = None) -> 'None'
interrupt_research(run_id: 'str', *, project_root: 'str | Path | None' = None, initiator: str = 'user') -> 'None'
stop(run_id: 'str', wait_seconds: 'float' = 30, *, project_root: 'str | Path | None' = None, initiator: str = 'user') -> 'bool'
stop_route(run_id: 'str', route_id: 'str', reason: 'str' = '', *, project_root: 'str | Path | None' = None) -> 'None'
add_route_note(run_id: 'str', route: 'str', text: 'str', *, project_root: 'str | Path | None' = None) -> 'None'
route_summaries(run_id: 'str', *, project_root: 'str | Path | None' = None) -> 'builtins.list[dict[str, Any]]'
evaluate(candidate_dir: 'str | Path', dataset: 'str', steps: 'int', seed: 'int' = 2026, baseline: 'bool' = False, overrides: 'dict[str, Any] | None' = None, details: 'bool' = False, environment: 'str | None' = None, *, project_root: 'str | Path | None' = None, source: 'str' = 'verify', task_id: 'str' = '', stage: 'str' = '') -> 'dict[str, Any]'
experiments(*, project_root: 'str | Path | None' = None, limit: 'int' = 500, offset: 'int' = 0, **filters) -> 'builtins.list[dict]'
experiment(id: 'str', *, project_root: 'str | Path | None' = None) -> 'dict | None'
experiment_data(id: 'str', name: 'str' = 'manifest.json', *, project_root: 'str | Path | None' = None) -> 'str | None'
archive(table: 'str', *, project_root: 'str | Path | None' = None, limit: 'int' = 500, offset: 'int' = 0, **filters) -> 'builtins.list[dict]'
record_experiment(result: 'dict', *, source: 'str' = 'verify', task_id: 'str' = '', candidate_id: 'str' = '', stage: 'str' = '', project_root: 'str | Path | None' = None) -> 'str'
import_results(path: 'str | Path', mapping: 'dict[str, str] | None' = None, *, project_root: 'str | Path | None' = None) -> 'builtins.list[str]'
version() -> 'str'
figures(*, project_root: 'str | Path | None' = None) -> 'builtins.list[dict]'
figure(id: 'str', *, project_root: 'str | Path | None' = None) -> 'dict'
save_figure(spec: 'dict', id: 'str | None' = None, *, project_root: 'str | Path | None' = None) -> 'dict'
figure_data(spec: 'dict', *, project_root: 'str | Path | None' = None) -> 'dict'
figure_export(id: 'str', format: 'str', *, project_root: 'str | Path | None' = None) -> 'str'
figure_preset(kind: 'str', experiments: 'builtins.list[str]', x: 'str | None' = None, y: 'str | None' = None, *, project_root: 'str | Path | None' = None) -> 'dict'
correlate(columns: 'builtins.list[str] | None' = None, sources: 'builtins.list[dict] | None' = None, filters: 'dict | None' = None, *, project_root: 'str | Path | None' = None) -> 'dict'
resolve_figure(name: 'str', *, project_root: 'str | Path | None' = None) -> 'builtins.list[dict]'
save_derived(name: 'str', values: 'dict', provenance: 'dict', *, project_root: 'str | Path | None' = None) -> 'None'
execution_environments(*, project_root: 'str | Path | None' = None) -> 'dict[str, Any]'
baseline_dir(*, project_root: 'str | Path | None' = None) -> 'str'
search_space(*, project_root: 'str | Path | None' = None) -> 'dict[str, Any]'
steps_per_epoch(candidate_dir: 'str | Path | None' = None, overrides: 'dict[str, Any] | None' = None, *, project_root: 'str | Path | None' = None) -> 'dict[str, Any]'
iteration_diff(run_id: 'str', route: 'str', iteration: 'int', max_patch_bytes: 'int' = 200000, *, project_root: 'str | Path | None' = None) -> 'dict[str, Any]'
active_jobs(run_id: 'str | None' = None, remote_progress: 'bool' = False, *, project_root: 'str | Path | None' = None) -> 'builtins.list[dict[str, Any]]'
codingagent_summary(run_id: 'str', route: 'str', iteration: 'int', *, project_root: 'str | Path | None' = None) -> 'dict[str, Any]'
```

新项目接口包括 `project_readiness`、`onboard`、`confirm_onboarding`、`repair_onboarding`、`materials`、`datasets`、`summarize_datasets`、`activity`、`activity_events`、`read_information`。它们均接受 `project_root`，应用通过 `core.Scoped` 绑定项目。

## 记忆管理第二期

```python
assemble_memory(stage: str, *, project_root=None, **options)
memory_objects(*, project_root=None, **options)
memory_object(id: str, *, project_root=None)
write_memory_object(kind: str, payload: dict, *, id='', actor: str, reason: str, project_root=None)
import_memory(manifest, *, dry_run=False, actor='human', reason='External import', project_root=None)
read_memory_artifact(reference: str, *, offset=0, max_chars=20000, project_root=None)
memory_settings(changes: dict | None = None, *, project_root=None)
```

升级规则与派生层迁移见 memory.md，外部清单见 external-memory.md。


## API 15 additions

Core and app must be upgraded together; project schema_version remains 2. Missing new strategy flags on saved runs are false. Raw evaluations are unchanged. See [Strategy C](strategy-c.md).

```python
run_efficiency(run_id: str, *, project_root=None) -> dict
evidence_table(proposal: dict, *, project_root=None) -> dict
evidence_pair(left: str, right: str, *, project_root=None) -> dict
literature(query: str, *, mechanism='', project_root=None) -> dict
discussion(text: str = '', *, id='', request_id='', project_root=None) -> dict
draft_minutes(id: str, *, project_root=None) -> dict
confirm_minutes(id: str, minutes: dict, sections: list[str], *, actor='human', project_root=None) -> dict
```

`status` adds optional `efficiency` and `pipeline`. `write_memory_object` accepts `literature` and `decision` with mandatory provenance/confirmation fields. Read APIs do not call a model or modify raw records. The explicit discussion/draft operations call the configured controller; confirmation only records the approved minutes and hypotheses, and does not start experiments.
