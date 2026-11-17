# 实验记忆 v1（API 11）

API 10 的逐次评测、候选、经验与项目 schema_version 2 保持原义。API 11 新增实验对象；应用须与 API 11 内核配套升级。无需手工迁移，不改写旧评测或历史文件。新包 `mars_memory` 与 `mars` 同级，由同一个 mars-core wheel 分发，不增加运行依赖；离线安装与 selfcheck 会检查它。

## 存储与版本

原始评测仍在 `runs/mars.db:experiments`，结果与中间产物仍在各评测的 `evaluations/<id>/`。`runs/memory/memory.sqlite` 保存 JSON 实验修订、后继链接、人工更正日志，以及可重算的 head、成员、统计、参数表和摘要。records、links、annotations 有禁止 UPDATE/DELETE 的触发器。

`schema_version=1` 表示记录结构，`derivation_version=1` 表示归纳规则。实验 ID 稳定，修订 ID 为内容哈希。新增评测更新同一实验的 head，并追加不可变修订；问题或结论的人工更正必须有操作者与理由。

实验按来源、任务、候选、代码内容身份和条件指纹分组；同一工作目录后续提交的不同改动不会混为一条。代码身份未知时不把不同候选当成相同改动。预算、协议、已声明种子计划、数据版本、配置文件校验、评价命令、精度、评价窗、门限版本和环境参与指纹。实际观测的数据与种子集合不参与，允许持续增加成员；已知任务计划另记 expected_members，成员尚未到齐时为未跑满。筛选的基线种子池与候选单种子属于同一比较协议，实际计划成员单独记录。单步调用没有声明种子计划时保留观测集合，不推测计划。改动记录父候选、配置旧值与新值、提交号、内容补丁校验和与部件；能获取补丁时签名使用内容校验。配置文件内容校验也进入评测缓存身份与项目条件；修改同一路径的配置不会把旧缓存重新标成新条件的实测。能读取的声明配置会记录旧值与按数据集的旧值；未知旧值为 null 且 old_known=false。实际评测 overrides 优先于提案配置，未执行的请求另存 requested_configuration，避免把计划写成已发生的改动。

历史缺少协议时标为 legacy，保留未知项。仅有历史摘要而无完成证据时显示状态未记录，不推断成崩溃。非文本配置仍计算内容校验，无法解析的旧值保持未知。统计数字附实验或评测 ID。证据记录结果 JSON 和中间文件的 SHA-256，原始数据库行另有规范 JSON 校验值。全局“当前观测最优”按相同条件分别统计，不表示研究约定验收通过。

## 写入、兼容与重算

Store 打开时检查未回填的原始评测；评测落库与候选总结时增量更新。投影使用独立事务和跨进程锁，失败只记日志，不撤销原始评测；上下文有降级保护。查询发现旧记录尚未回填时，在内存里投影，不向项目写文件，也不初始化模型客户端。

`mars.api.rebuild_memory(project_root=...)` 从原始评测、候选元数据与人工更正日志重算派生层，保留历史修订、更正链和人工结论。重算可重复执行，不调用模型。候选明确在评测前失败时也产生零评测实验。

同签名、同指纹的较早实验折叠，仍可查。项目当前条件变化后，旧条件归档；明确的当前条件不会被旧 worker 的迟到结果重新激活。归档和折叠不删除否定记录；方向检查始终考虑历史否定。

## 上限与分页

全局文本上限 1,800 字，方向文本上限 1,800 字，中英文实验卡片各上限 150 字，索引最多 200 行。全局最多 6 个指标与条件组合、12 个方向；方向最多 6 个指标与条件组合、4 类结论代表、12 行参数，每行最多 6 个值。未展示内容通过结构化分页获取；索引超限有方向分页入口。计数、引用、完整证据和保留意见不会因摘要裁剪被删除。不同条件下的参数响应分别统计。numeric_nature 为每个数值路径记录 measured/estimated/unknown、来源性质与证据；历史未知不冒充实测，声明的预算与配置单独注明 declared。

## 公开接口

```python
from mars import api
page = api.memory_query(project_root=root, component="component", dataset="set-a",
                        conclusion_category="refuted", limit=24, offset=0)
index = api.memory_read("index", project_root=root)
summary = api.memory_read("direction", direction="component", project_root=root)
card = api.memory_read("card", id=page["items"][0]["id"], project_root=root)
```

memory_query 支持 change_signature、component、dataset、condition_fingerprint、conclusion_category、candidate_id、task_id、object_id；include_archived 和 include_folded 默认 false。返回 items、total、全量筛选结果的状态与结论计数、按条件与数字性质分组的指标中位数/最差值及证据、limit、offset、next_offset。每页 1–100 条。

memory_read 的层为 index、global、direction、directions、parameters、card、record、evaluations、revisions。id 可用实验 ID 或修订 ID；修订 ID 读取对应版本的证据成员。方向与参数可分页，参数值使用 id=参数名、value_offset=... 翻页。完整记录保留全部证据，列表只返回卡片与简要字段。应用提供 GET `/api/memory/experiments` 和 GET `/api/memory/{layer}`，没有写入 HTTP 路由。

memory_delta(left,right) 接受 evaluate 返回值或 experiments/evaluations 的逐次记录（包括 details 中的协议元数据），要求一致且非空的条件指纹，返回候选减对照的逐指标差值；研究差值入口与相对门限也检查指纹。参数表统一以正值表示变差。两侧都没有指纹的旧纯指标门限输入保留原有兼容，继续研究时会补充缓存评测的协议元数据。

archive_memory_conditions(fingerprints,reason=...) 可显式归档仍属于当前项目条件的个别协议指纹。短预算和全预算允许同时有效，不能互相自动取代。过期登记在重算后保留，没有新增网页写操作。

memory_check(signature,fingerprint,condition_difference=...) 检查已有否定：同条件拒绝，不同条件仍须有差异说明。尚未接入评审流程。

correct_memory(id,{"conclusion":...},actor=...,reason=...) 为显式 Python 写接口；类别为 supported/refuted/inconclusive 或空，正文最多 80 字，可记录适用范围与保留意见。网页只读。

## 后续边界

question.hypothesis_ids、origin、原始与派生版本、稳定实验引用、独立读取接口、prompt_material 和 memory_check 为假设对象、外部来源、模型润色和阶段配额保留接口。本期不实现这些后续流程。现有上下文组装器读取索引与实验卡片，历史候选不再展开逐次评测指标；每阶段的定额与排序留待下一期。既有经验提炼仍使用原有模型路径，本期新增的记忆归纳与所有读取路径没有模型调用。

## 编码沙箱

默认仍使用系统沙箱；MARS_SANDBOX_COMMAND 显式包装器优先。MARS_ALLOW_UNSANDBOXED_AGENT=1 现可在系统 launcher 存在但启动被拒绝时显式选择降级，日志记录 sandbox.enabled=false。不自动降级，严格只读分析不接受此开关。网关临时凭据、PermissionPolicy 与候选范围检查保留，但不能替代系统隔离。

进程退出日志、启动异常与执行失败会包含退出码和 stderr 尾部。自动化使用返回 71 的假 launcher 验证，不证明本机系统沙箱已恢复。既有 CodingAgent 协议与 open_agent 工厂是替换执行器的边界，本期没有新增外部写代码服务。
