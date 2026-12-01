# 产物把关与退回

研究约定可选 `gates`、`gates_limits`、`director_authority`。程序检查和已有模型检查保留原判定逻辑；配置只添加审核者，或在原人工审批点用主控替换人工。

| id | 默认把关者 | 可添加者 | 可退回目标 |
| --- | --- | --- | --- |
| analysis | program | director、human | analysis |
| evidence | program | 无 | 无（引文核对沿用原规则） |
| proposal | program、model | 无 | 无（质询与自动修订沿用原规则） |
| ranking | model、human | director；可替换 human | proposal |
| code | program、model | director、human | code |
| evaluation | program、model | director、human | code |
| reverify | human，仅 step 模式 | director；可替换 human | 无 |
| conclusion | human | director；可替换 human | code、analysis |

`code` 的 model 指原有启用时执行的预训练检查；程序降级会记为 program，不补造模型判断。外部调研关闭、没有证据卡、没有复验需求时也不补造相应检查。

上表列主要把关者；各模型响应的基础 Schema 校验、引用可见性校验等也会另记 program 子检查，不能通过配置关闭。记录的 check/source 用于区分这些子检查与产物后的审批。

```yaml
gates:
  analysis: [program, director, human]
  ranking: [model, director]
  code: [program, model, human]
  evaluation: [program, model, director]
  reverify: [director]
  conclusion: [director, human]
gates_limits:
  code: 2
  conclusion: 1
director_authority:
  can_return: true
  can_select: true
  can_modify_constraints: false
  can_drop_routes: false
```

配置是各点的完整列表。不能移除原 program/model 检查；三个原人工审批点须保留 human 或 director。未知 id、重复角色、无支持的角色、负数或非整数上限会报可读错误。原先受策略开关控制的检查继续受原开关控制。

缺省沿用 key/step 的审批位置。显式配置 reverify 可在 key 模式启用复验前把关。ai 模式将 human 替换为 director，并执行有理由的决定，记录 `director_for_human=true`（主控代人）；复验有需求时也由主控确认。若同点同时配置 director/human，在 ai 下只调用一次主控。可选审核顺序为主控、人工；前者退回或停止时不再询问后者。

结论把关审阅的是 `conclusion-drafts/<id>/` 下的报告草稿；`report.md` 只在结论通过（或提前收尾）后生成。

启动时保存 `gates_config.json`，包含配置、初始模式、上限、权限。旧运行缺文件时只读解析默认值，不回写。原 `set_approval` 仍可改变运行模式，其余把关选择沿用冻结快照。`review_contract(...).gate_config` 与 `research_state(...).contract_review.gate_config` 为约定确认摘要；运行摘要另有顶层 `gate_config`。

## API

所有接口支持 `project_root=`，`API_VERSION` 保持 16，等待集成统一升版。

| 接口 | 返回/约定 |
| --- | --- |
| `gate_rules()` | 每个把关点的默认把关者、可选把关者和允许的退回目标，供系统视图读取 |
| `gate_config(run_id)` | `version, frozen, approval_mode, gates, effective_gates, director_for_human, configured_gates, gates_limits, director_authority` |
| `gate_records(run_id, since=0)` | 记录列表；since 为已消费的行数，下一游标取最后 `index + 1` |
| `gate_decide(run_id, gate, decision, comment='', target=None, family=None)` | 当前待审点的答案及 `_gate_record_id`；决定为 pass/return/select/stop |

`return` 的 target 使用上表目标 id，意见不能为空。退回 code 必须唯一定位路线；多个路线时填 family。`select` 的 target 使用当前方案 id 列表，例如 `target=['P00', 'P01']`。`pass` 在 ranking 接受原程序的默认选择；`stop` 提前结束整次研究，保留现有结果并生成报告。它不等于立即中断；中断继续使用 `interrupt_research`。

原 `approve_research`、`resume(..., approve=...)` 及 CLI 审批继续接受旧答案，在相同日志落记录；复验 `{approve:false}` 保持“拒绝此次复验”语义。

`pending_node` 增加 `gate, node_id, reason`；迁移中的旧审批可有 `legacy_id`，原审批 ID 仍可提交。payload 包含 `family, families, iteration, artifacts, call_ids, allowed_decisions, return_counts, limit_reached`；按适用情况填写。主控失败转人工时 reason 说明原因，ai 也停在此处，不自动通过。

## 记录

`runs/<run>/gates.jsonl` 追加写入，重放检查点复用决定收据，不重复执行已完成的审批。

| 字段 | 含义 |
| --- | --- |
| id / index | 不变的记录 id / 从 0 开始的行号 |
| gate / node_id | 把关点 / `gate.<id>`，与 trace 相同 |
| actor / director_for_human | program/model/director/human / 主控代人标记 |
| artifacts / call_ids | 所看产物路径 / 相关真实调用 id；没有模型调用时为空 |
| decision / comment / timestamp | pass/return/select/stop / 意见原文 / Unix 秒 |
| family / iteration / target / selected | 路线、迭代、退回目标、选择项 |
| accepted / rejection | 是否可执行；越权、超限等拒绝原因 |
| drop_routes | 显式淘汰的路线，需要主控相应权限 |
| source / check | existing_check 为原有程序或模型检查；check 区分格式、引文、质询、门限等 |

模型结构化意见保留为完整 JSON 文本，人工意见保持原文。所有记录投影为真实 gate 事件；退回定位另记 `gate.return` 事件。

产物路径通常相对运行目录；上下文清单沿用调用收据的项目相对路径（以 `runs/` 开头）。事件的 `gate_record_index` 指把关行号，`run_trace.events[].index` 始终是事件游标，两者不可互换。

## 退回与恢复

每点、每路线默认允许 2 次人工/主控退回，上限可为 0。自动格式修复、检查返工等沿用原预算，不占这项次数。拒绝的决定不执行、不消耗次数；达到上限时再次退回被拒，须人工或主控选择 pass/stop。

退回经图中的 rework 节点定位工作：重新分析使用新 Step1 轮次；重提案复制原分析与证据至新轮次；编码返工只推进指定路线，使用新的迭代、候选和评测路径。旧产物和实验记录保留。复验前确认与评测后审核使用独立检查点，分别保存答案。可选代码审核按检查点逐槽调度，已完成路线的准备和筛选不重做；此时关闭跨候选的推测准备，避免先执行尚未获准的工作。

评测/结论退回时也会跳过流水线已准备的未来迭代，确保新编码实际接收到新意见。接续的父版本取被退回的候选；同路线中较晚已完成的候选保留，不替换该父版本。

意见存为 `gate_feedback` 条目，`priority=must`、全文不可降级，source 指向 `gates.jsonl#<index>`，并出现在调用清单里。按目标步骤、新轮次或指定路线的新迭代筛选，不传给其他路线和后续无关决策。研究预算不会因退回自动增加。

## 主控权限与故障

运行中的主控调用 tag 为 `director.gate.<id>`。优先使用 director 角色，未配置时使用现有 strong 角色；产物、研究目标和约束经正常上下文装配、预算、activity、调用日志和错误规则执行。

默认可退回、可从给定候选选择，不可修改约束、不可直接淘汰路线。`can_drop_routes:true` 才允许输出 `drop_routes:[路线id]`，且须给理由；超出给定候选、修改约束或未知动作一律拒绝。当前不支持启用 can_modify_constraints，须新建约定。

瞬时失败按现有有限重试规则处理；最终失败或越权会保存拒绝记录并转人工，恢复该待审点不会重复失败的主控调用。模型配置、鉴权、账户等确定性错误继续按 model_errors 中断，修复后显式继续。用户立即中断继续保留检查点；提前收尾由程序记录用户的停止决定并生成报告。
