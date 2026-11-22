# 中断与继续

`api.interrupt_research(run_id, *, project_root=None, initiator='user')` 立即中断关联后台任务（保留检查点、可续跑、不收尾）；`api.stop_research` 仍是“提前收尾”：不再开新步骤，带报告结束，不写中断记录。`api.stop(..., initiator='user')` 和 `jobs.stop(..., initiator='user')` 复用同一停止记录。停止等待审批的任务只中断，不再自动唤醒研究进入收尾。

| 位置 | 停止机制 |
| --- | --- |
| 模型连接、流式内容、心跳或无输出等待 | HTTP 接收循环最多每 0.25 秒检查停止/预算/账户信号；关闭当前响应 |
| 编码 RPC 与工具执行 | RPC/事件循环最多每 0.2 秒检查；中断会话和工具 activity；后台停止清理整棵进程树 |
| 本机检查与评测脚本 | 命令轮询最多每 0.2 秒检查；finally 终止命令进程组并回收；后台任务额外清理登记的评测和命令组 |
| 等待审批 | 保存 pending 与图检查点，任务变为 interrupted；无需完成或自动批准该审批 |

后台任务停止给 worker 最多默认 5 秒退出，然后强制清理其进程组。轮询周期是检查间隔，文件系统/操作系统清理时间另计。回归使用假 HTTP、假编码协议与本机真实长进程验证四个边界，单次 stop 用时断言小于 8 秒；没有调用真实模型。

`runs/<run>/interruption.json` 与 `status(...).interruption`：

| 字段 | 含义 |
| --- | --- |
| state | `stopping / interrupted / resumed` |
| node_id | 停止发起时节点，与观测接口相同；旧运行无法定位时可为空 |
| active_nodes | 停止时全部并行节点 |
| requested_by | 发起方，调用者可传如 `human:<id>`，默认 user |
| requested_at | 发起时间，Unix 秒 |
| stopped_at | 已中断时间，Unix 秒；停止尚未完成为 null |
| resumed_at | 显式继续后的时间，Unix 秒，可选 |

停止确认后 `task_state/state=interrupted`，`current_node` 保留停止位置。`phase` 继续表达原研究阶段，可能仍是 awaiting_approval，不用它判断是否已停止。关联 job 状态也有相同 interruption。旧状态缺字段时照常读取。

继续调用原有 `api.resume(run_id, ...)` / `mars jobs resume` / 审批接口。启动新的执行尝试时清除 stop 标志，保留上次停止记录并标记 resumed；下一次停止更新该记录。公共图执行路径遇到用户停止会退出未完成节点，保留 LangGraph SQLite 检查点；不会为了停止而把研究写成已完成。已保存阶段、成功评测和现有候选继续复用。未完成的当前节点/评测按既有恢复规则重新执行。审批中断后仍需原有审批答案。

作废运行仍不能继续；模型配置错误修正后才可显式继续，见 [研究恢复](research-recovery.md) 与 [模型错误](model-errors.md)。远程 SSH 端的后台脱离进程清理依赖项目命令/远端平台，本轮替身测试只核验本机进程树与 SSH 客户端停止，没有远端实机验证。
