# 系统视图观测接口

应用通过 `mars.api` 调用；观测接口为读取接口，产物把关控制见 [把关与退回](gates.md)。`API_VERSION` 暂保持 16，统一集成时登记升版。项目 `schema_version=2` 不变。

| 接口 | 返回与用途 |
| --- | --- |
| `run_trace(run_id, since=0, *, project_root=None)` | `{run_id, events, next_cursor, calls, current_node, active_nodes, interruption}`；从首条真实事件回放，`since` 为下次读取的事件行游标 |
| `run_calls(run_id, *, project_root=None)` | 本次运行的实际模型调用列表，包含尚未返回的调用 |
| `run_call_context(run_id, id, *, project_root=None)` | 某次调用的清单、实际 `messages` 和 `call` 元信息；ID 可用调用列表的 `id/call_id/activity_id` |
| `call_context(call_id, *, project_root=None)` | 原有调用收据接口，补齐旧记录读取默认值 |
| `status(run_id, *, project_root=None)` | 原状态外增加 `current_node / active_nodes / interruption` |
| `activity(run_id, id=None, *, project_root=None)` | 原有完整 activity 读取，单条详情含输入、输出/流式进度与来源 |

`run_calls` 每项包含 `id`、`call_id`、`activity_id`、`node_id`、`tag`、`role`、`model`、`status`、`started`、`finished`、`error`、`context_manifest`、`family`、`iteration`、`usage`。调用尚未返回时 `call_id` 可为空，`id` 使用持久 activity ID；前端应以 `activity_id` 关联调用前后，已完成后也可继续用它读取详情。旧日志缺少 activity 时相应字段为空。没有保存的历史消息不补造。

清单的 `messages` 就是传给模型访问层的装配结果（已脱敏），包括角色提示词、Schema、工具消息和各精度的上下文。每个条目的新字段见 [上下文装配](context-management.md)。运行中先保存清单和 Action，再发请求，因此首个输出 token 到来前就可读取实际输入。

## 节点与层次

节点编号集中由 `mars.observability.node_id` 生成，activity、清单、事件投影和中断位置共用。

| node_id | 说明 |
| --- | --- |
| `context.summary` | 上下文管理层的模型摘要；事件 layer=`context_management` |
| `director` | 主控调用 |
| `gate.analysis / evidence / proposal / ranking / code / evaluation / reverify / conclusion` | 产物把关；程序/模型检查、人工与主控决定写 gate 事件。`director.gate.<id>` 调用及其清单也共用 `gate.<id>` |
| `gate.return` | 已接受的退回定位事件，含目标步骤、路线和原决定记录 id |
| `step1.analyze / research / screen / card / propose / critique / revise / judge / predict` | 相应实际调用，以 `step1.` 为前缀 |
| `step2.change / decide / implement / verify / screen / checks` | 相应模型或工具动作，以 `step2.` 为前缀 |
| `orchestrator.<phase>` | 图节点正在执行但没有更具体活动时的状态 |
| `orchestrator.approval` | 正在等待人工审批 |
| `orchestrator.rework / recode` | 从检查点定位退回 / 只重新编码指定路线 |
| `orchestrator.evaluation` | 评测后独立审核检查点，与复验前确认分别保存答案 |
| `orchestrator.unknown` | 旧记录无法判定节点 |

除特殊映射外，调用 tag 的前两段是节点 ID；角色变体、对象编号及 repair 等后缀保留在 tag。编码网关、编码会话及其工具统一为 `step2.implement`。其他事件的 layer 为 `orchestration`。来源层通过清单的 kind/source/references 与缓存路径展示，不合成未发生的来源动作；全文装得下时也不合成摘要事件。

产物待审使用 `pending_node.node_id=gate.<id>`；约定确认等原审批仍使用 `orchestrator.approval`。把关配置、记录字段与退回 API 见 [产物把关](gates.md)。

`active_nodes` 表示并行活动集合，`current_node` 取最新活动；中断另存当时完整集合。trace 游标仅针对事件，不是调用列表偏移。新活动/输出仍通过既有事件文件增量读取，旧记录缺字段时按已有 tag/role 做只读投影。

所有上下文路径限制在当前项目的 runs 目录，调用详情校验运行归属。API 不调用模型，不更改旧收据与原始实验记录。
