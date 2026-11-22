# 实验记忆 v2

原始资料块的模型摘要、程序截取回退与每次调用的精度字段见 [上下文装配](context-management.md)。这里的已有记忆卡保持原有确定性生成规则。

API 15。项目声明与记忆记录的 schema_version 仍为 2，derivation_version 为 7。新增 literature、decision 对象，沿用 prediction、settlement；否定证据等级与同一/同类/同部件签名在派生层计算，原始记录不可变。只有三级同一改动拦截，一级与二级进入上下文提示。字段、结算指标与兼容规则见 [策略 B](strategy-b.md)。应用与内核配套升级后，旧项目和研究检查点可直接读取。本轮文献、确认纪要、历史经验与上下文规则见 [策略 C](strategy-c.md)。

## 实验与方向

原始逐次评测保存在 runs/mars.db 的 experiments 表。记忆库 runs/memory/memory.sqlite 将同一改动、同一协议下的多份数据和多个种子归为实验对象。协议包含预算、步数、种子计划、数据版本、配置校验、评价窗、精度、门限和环境。逐次结果、曲线和日志保留在文件中，记忆对象保存汇总与证据路径、校验值。

方向使用部件或主题标签。一条实验可属于多个方向，成员、摘要、参数响应表均按全部标签索引。提案编号和家族编号继续用于运行编排。归类优先使用提案明确声明的 components，其次匹配项目映射，余项进入“未归类”。

```yaml
memory:
  components:
    - name: encoder
      match: ['config:width*', 'path:src/encoder/*']
    - name: optimizer
      match: ['config:rate*', 'path:src/update.py']
  quotas:
    analysis: 2000
    proposal: 1000
    critique: 300
    review: 300
    coding: 500
    screening: 1000
    validation: 1000
    summary: 4000
```

match 采用区分大小写的通配模式。带 config 前缀匹配配置键，带 path 前缀匹配改动文件，也可直接写配置键或文件模式。项目声明了非空部件表时，新提案的 components 选择已有标签，新增标签同时写入 new_components。程序检查名称格式；标签格式不合法或使用了当前提案编号时带具体错误退回一次，重给沿用该提案编号和当前轮次，再失败只丢弃该提案并记录原因。新增声明不全由程序补齐，见下。

提案使用了既不在部件表、也不在记忆索引里的新标签而没有列入 new_components 时，程序自动补入 new_components；new_components 中未出现在 components 的名称自动并入 components。两种情况都在事件里标明“自动登记”，并随提案写入项目记忆，与项目是否声明部件表无关。提案不会因标签登记不全而被退回或丢弃；只有标签格式不合法或使用了当前提案编号时才退回重给一次。

内容签名 change_signature 保留代码身份、父方案和实际配置。intent_signature 补充按部件、配置键与新值匹配提案意图，配置为空时使用改动摘要与路径。评审检查同时识别两类签名。

## 卡片与结论

中英文卡片各不超过 150 字，确定性生成。卡片显示改动摘要或配置旧值到新值、基线、条件描述、主指标的基线差值中位数与最差值和数据名称，以及结论。缺少同条件对照时显示“无同条件基线”。卡片差值使用候选减基线，响应表正值表示变差。相同当前协议显示“当前条件”，旧协议指出步数、种子、数据或其他协议字段的差别。指纹和签名保留在结构化记录和界面折叠区。

当前条件描述在读取时根据最新协议渲染。原始修订中的条件事实和卡片快照仍可通过 revisions 读取。外部导入不会改变项目当前协议。

未跑满、门槛中止与崩溃卡片仅用 completion.steps_done 和 completion.steps_planned 显示进度：两项齐全显示 a/b步；只有实际步数显示“到a步”，只有计划步数显示“计划b步”，均缺失时仅显示状态词。英文对应 at a steps、planned b steps。不从 conditions.protocol.steps、外部评测预算或 reason 推断计划与实际步数。内部投影从明确的实际执行计数和评测预算填充完成字段，旧 completed_steps 字段保留可读。计划 0 仍表示全预算。派生版本 5 沿用原有按版本重算机制，旧原始实验与导入记录不改写。

验收记录保存 `seed_counts`、`seed_evidence` 和 `outcome_code`，卡片区分单种子验收、边界补至三种子与三颗新种子的独立确认。多个阶段复用同一缓存读数时，保留全部原始行与引用，种子中位数与实测次数按物理评测身份去重。取消项保留在原始实验表与预算账本中，不进入实测证据。小测失败保存一级否定，其范围限定为本次初始化或实现。重复实现只指向被沿用的记录，不增加实验证据。

配置直写候选的原补丁签名、条件指纹和配置旧值、新值一并保存，仍进入原有重复检查与记忆流程。可编辑配置的判定及兼容规则见 [配置直写与恢复](config-only.md)。

决策的 conclusion 包含 text、category、scope、caveats。正文最多 80 字，类别为 supported、refuted、inconclusive。新决策可直接返回这个字段。旧决策及未返回该字段的新决策使用下表的确定性映射。

| 既有 verdict | 结论类别 | 正文来源 |
| --- | --- | --- |
| promote | supported | mechanism_assessment，其次 rationale |
| refuted | refuted | mechanism_assessment，其次 rationale |
| continue、stop、其他或缺失 | 历史保持待结论 | 不从停止状态推测科学结论 |

运行中新决策明确完成评估且使用 continue 或 stop 时，兼容输出映射为 inconclusive。历史已有 memory.conclusion 时保留该结论。历史否定缺少文字范围时，范围只描述已保存的协议参数，条件指纹来自原始评测。保留意见来自 alternative_explanations。人工更正只追加修订，需 actor 与 reason。

## 不可变记忆对象

records、links 和 annotations 共同保存实验、假设、否定结论、候选方向、经验及环节产物的修订。数据库触发器禁止更新或删除记录、更正链和批量导入源。heads、entity_heads、成员、统计和摘要属于派生索引。更正产生新记录，保留 previous、操作者与理由。

| kind | 主要字段 |
| --- | --- |
| hypothesis | content、basis、status、status_override、derived_status、experiment_ids、source |
| refutation | content、conclusion、condition_fingerprint、change_signature、components、experiment_ids |
| direction | content、priority、expected_benefit、validation_cost、risk、components、hypothesis_ids |
| insight | content、basis、components、experiment_ids、source |

来源支持 proposal、manual、external、discussion。新提案自动登记假设与候选方向，实验通过 question.hypothesis_ids 回填状态。实验引用归一为稳定对象 ID。关联实验全部支持时为 supported，全部否定时为 refuted，全未结论时为 pending，其余组合为 inconclusive。status_override 优先，清空后恢复确定性推导。人工覆盖也追加修订。

新否定结论必须同时带条件指纹和非空的人话适用范围，否则写入失败。实验否定会生成可独立查询的 refutation 对象。实验更正为其他类别时，旧否定留在修订链，当前对象标记为无定论，停止推送。

metadata、hypothesis_ids、components、多父方案、来源 discussion 与通用环节产物引用可承接后续讨论、组合、消融和整理。当前版本没有这些流程。

## 定额装配

assemble_memory 返回 text、chars、quota、references、nearest、index。references 的每项给出段落字符区间、对应对象与采用精度。字符数按 Python len 计数，读取、检索、统计与装配均不初始化模型。

段落的引用编号与正文共同计入配额，保持编号完整。提案可使用已保存的记忆对象、修订和摘要编号作为 evidence.id，程序核对引用存在。

| 环节 | 默认正文配额 | 顺序 |
| --- | --- | --- |
| 主控 | 仅方向目录，上限 2000 | 按需查询正文 |
| 分析 | 2000 | 全局摘要、各方向摘要与其参数汇总 |
| 提案 | 1000 | 相关否定、参数响应、最近 3 张卡片、上层摘要 |
| 质询 | 每提案 300 | 按配置、部件、路径与签名检索最近 3 条 |
| 评审 | 每提案 300 | 同上 |
| 写代码 | 500 | 父方案改动与配置、同类失败原因 |
| 筛选 | 1000 | 同指纹基线、同类曲线证据指针 |
| 验证 | 1000 | 同指纹基线、同类曲线证据指针 |
| 总结 | 4000 | 本轮全部实验引用、相关历史卡片、方向摘要 |

项目 memory.quotas 提供默认覆盖，研究约定 memory.quotas 再覆盖项目。单次 API 的 quota 优先级最高。筛选、验证和总结在清单中没有数值配额，这里提供有限默认值，并允许调节。

装配使用已保存的摘要、卡片和索引。空间不足时降到上层摘要，最后使用保留引用的摘要片段。目录正文不含实验计数及结论，长度随方向数变化。完整索引仍保留各方向说明与条数，通过 memory_read 获取。质询和评审的共享目录单独加载，每个提案的正文使用独立配额。写代码没有性能历史。

实际模型调用的最终上下文入口使用本装配器，清单保存于原有 calls.context_manifest，包含采用段落及引用。筛选与验证把装配的数据保存在当轮证据和 memory-validation.json 中，原有判定代码继续负责门限、差值和停止。

编码网关携带父方案与部件检索参数，在最终调用处装配一次记忆，任务卡中保存产物引用。验证沿候选部件标签检索同类曲线。

编码网关携带父方案与部件检索参数，在最终调用处装配一次记忆，任务卡中保存产物引用。验证沿候选部件标签检索同类曲线。

当前任务的父方案卡片、最多三条前沿条目和当前环节产物继续作为当前输入提供，单独记录在上下文清单。历史信息配额统计装配器提供的历史段落。读取记忆库与原始实验库均使用只读事务，查询期间保持各库内部快照一致。

评审前执行 memory_check。同条件重复否定或不同条件缺少差异说明时，给提案者一次补写机会。再次不通过时标记预检问题，评审必须返回 memory_verdict 和非空 memory_rationale 才能明确接受，否则自动交接排除该提案。不同条件的数值相减仍由 memory_delta 拒绝。

## 环节引用

提案、质询、评审、任务卡和决策以内容寻址方式写入记忆库。下游提示词传 reference、summary、stage，消费当前产物时由上下文装配展开。后续读取工具 memory_artifact 按引用分页取原文，每次最多 50000 字。

已有 proposals、debate、handoff 和运行检查点的字段保留用于旧记录与恢复。新交接包增加 proposal_ref、critique_ref、review_ref。旧交接包仍可直接恢复。索引或存储暂不可用时，原始评测和当前产物继续保留，既有流程可降级运行。

## 读写接口

```python
from mars import api

page = api.memory_query(project_root=root, component='encoder', limit=24, offset=0)
record = api.memory_read('record', id=page['items'][0]['object_id'], project_root=root)
summary = api.memory_read('direction', direction='encoder', project_root=root)
response = api.memory_read('parameters', direction='encoder', project_root=root)
context = api.assemble_memory('proposal', components=['encoder'], project_root=root)
hypotheses = api.memory_objects(kind='hypothesis', limit=24, project_root=root)
```

memory_query 支持 change_signature、component、dataset、condition_fingerprint、conclusion_category、candidate_id、task_id、object_id、hypothesis_id、text。返回有界卡片页、总数、状态和结论汇总、同协议指标统计、next_offset。默认排除归档与折叠项。文本检索补充结构化过滤。

memory_read 支持 index、global、direction、directions、parameters、card、record、evaluations、revisions、object。响应表分别记录中位数与最差数的实验引用。没有同条件基线的配置值仍列出，差值留空。外部数字与内部数字共用追溯机制，保留外部标记。

memory_objects 提供对象类型、来源、状态、部件、实验和文本筛选。write_memory_object 支持新增与按稳定 ID 更正。correct_memory 支持实验问题与结论更正。memory_settings 读写项目映射及配额。import_memory 接受清单对象、JSON/YAML 文件或清单文本，详见 external-memory.md。

HTTP 提供 GET /api/memory/experiments、各只读层、objects、settings、artifacts，以及 PUT experiments/{id}、POST objects、POST import、PUT settings、POST assemble/{stage}。主控的 read 动作支持 memory_query、memory_objects、memory_artifact，注册工具表也提供同名只读工具。

## 兼容与重算

API 12 升至 13，应用只接受配套的 API 13。升级增加 entity_heads 和 external_inputs，沿用不可变 records 和 links。旧 schema_version 2 项目声明无须修改。旧派生版本在首次读取时可于内存重新投影，写入或 rebuild_memory 会持久化新派生层。只读查询不写项目。

rebuild_memory 重算成员、方向、统计与摘要，保留原始评测、外部导入源、修订、更正日志和人工状态覆盖。memory.components 变化自动使旧归类失效。外部源重算会重新核验证据文件校验值。证据缺失保留 unknown，校验不匹配报错，原有功能保留原始产物。

旧版本自动生成且等于家族编号的部件标签，以及旧 general 标签，在重算时重新按项目映射归类。新采集记录带标签版本，显式主题标签保留。实施阶段失败而未产生评测的实验也保存结论，人工更正与重算沿用同一条更正链。

条件归档与同签名折叠继续可查询。已有独立任务与在运行研究检查点无需手工迁移。派生失败记录错误，并通过集成入口降级，原始评测事务不受影响。
