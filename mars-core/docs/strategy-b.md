# 策略 B：程序门、分块账本与私有留出

API_VERSION 为 14，项目 schema_version 仍为 2。需同时更新内核、应用和前端静态文件。公开产物字段只增不删；旧项目、原始实验、检查点无需迁移。

## 运行缺陷的修复

每轮 `step1/rN/proposal_exceptions.json` 与 `proposals.json` 同级。条目含提案编号、状态、发生时间、原因、原文和阶段。解析失败、输出截断、引用去除、配置项去除、标签降级、修订回退、跳过均留档；没有产生模型输出时原文可为空。成功解析后再降级也保留精确模型回复；拆分调用或重给输出逐条保留，解析对象另存于 parsed。按内容摘要去重，恢复不重复追加相同例外。正常提案仍在原文件，例外不成为可选路线。提案查询、研究面板和四种导出均提供例外原文。当前运行只写新例外，不改写历史活动记录。

排序、应用列表和导出展示修订后的标题与摘要。`debate.json.original`、`debate_rounds[].proposal_before` 保留修订前版本。修订首先输出 `fields` 中实际变动字段的完整新值；仍可读取和验证旧 `edits` 补丁。修订输出额度考虑模型上下文余量、配置/档案中的输出能力、提示词以及传入的完整提案和质询，不再使用调用阶段固定的 4096 上限。`roles.<role>.max_output_tokens` 或能力档案同名字段可设明确的能力上限。格式修复可以在能力范围内增加额度。

`ranking.json` 保留兼容的 `judge_scores` 和带评审身份、各维度原分的 `reviewer_scores`。最大与最小评审均分之差严格大于 `strategy.review_disagreement_threshold` 时，`review_disagreement=true`。缺省阈值为 2.0 分（评分范围 1–10）。分歧只用于展示；新协议的默认排序继续使用小测、预筛、历史成功率和成本。

决策共享总时限内发生的运输层 `TimeoutError` 统一包装为 `ModelUnavailable`，进入现有程序降级。回归用可控单调时钟和真实回环假上游验证重试时限，不对机器调度耗时作断言。

## 重跑、差异与项目硬限制

主控识别重跑请求后，从页面所选研究（无选择时取最近一份运行约定）复制完整约定。模型只能提交 `changes: {字段路径: 新值}`；程序只应用用户点名字段，不采纳模型对其余目标、硬约束、预算或技能的重写。无法确定字段时返回必要错误，保留原约定。

`inheritance` 含来源路径、来源内容哈希、原约定基准和逐项差异。确认卡显示差异；手动编辑会重算差异。确认及新建运行都校验来源未变化、实际约定与已展示差异一致。新运行保存来源记录，不携带旧执行绑定。继承已有约定时不补入新的策略开关，保持原协议语义。

新建运行在提交 worker 前检查硬限制，冲突直接返回字段和修改位置：

```yaml
# .mars/project.yaml 中的可选限制
external_research: false
repo:
  editable_files: [src/*.py, configs/*.yaml]
evaluate:
  max_parallel: 2
research_limits:
  budget: {hours: 4, evaluations: 80, tokens: 200000}
```

约定可以声明 `editable_files` 和 `max_parallel`，只能缩小项目范围/并发。文件范围支持项目原 glob 或落在其内的明确文件；不推断任意两个 glob 的包含关系。配置了预算硬上限时，约定必须明确相应预算且不超限。外部调研显式开启与项目禁止冲突；省略开关继续继承项目缺省。旧运行的只读展示和恢复保留原来冻结的有效设置。

## 程序门与引用

结构提案可提供 `resource_spec`，作为 JSON 输入交给项目资源命令。与配置资源地图共用 `configuration.resource`，没有第二套资源命令声明。结构任务可只声明 resource，配置组合任务仍必须声明非空 parameters。

```yaml
configuration:
  resource:
    command: ['{python}', '{pack}/resource.py', '{overrides}', '{output}']
    source: stdout
    timeout_seconds: 30
    fields: [size, storage]
    gates: [{field: size, max: 12}, {field: storage, max: 8}]
```

命令接口与资源地图一致：最后一行 JSON 或输出文件返回 `ok: true, resources: {size: 10, storage: 4}`。失败、超时、无效或缺失读数均不能通过。存在资源命令而提案未提供 resource_spec 时预检不过。产物在 `step1/rN/program_gate/<id>.json`；输入、命令、stdout/stderr 保留在对应子目录。

可选 `proposal_restrictions` 是提案字段到禁用值列表的映射，例如 `{change_type: [disabled_operation]}`；按结构化字段匹配，不猜测自然语言约束。

引用存在检查保留。引用见过检查读取本次调用实际落盘的上下文清单：全文或卡片有效，索引、标题及被截断的摘要不算。记忆面板里的嵌套引用还要检查面板自身精度。失败时重给，缺省最多两次，由 `strategy.reference_repairs` 调整（0–10）；不增加研究轮次。仍失败时去掉该引用，保存完整原输出及原因，保留提案。知识片段的卡片使用正文摘录，不能把标题伪装成卡片。

## 预测与结算

`strategy.predictions` 对新运行缺省开启；每方案独立一次预测任务，其他方案不可作为本次预测输入。按当前方案检索相关实验卡片，缺省 1500 字记忆配额。内部 JSON 格式修复属于同一任务。单方案缺省 15 秒共享窗口，`strategy.prediction_seconds` 可调；强角色未配置时可使用快角色，模型/格式/上下文不可用时记 `unavailable`，不影响其他方案。

预测字段：`start_probability`、`screen_probability`、`target_probability`、最差数据相对基线差值的 10/50/90% 分位 `delta_quantiles`、危险数据、失败方式、近邻实验与条件差异。差值统一为越大越差。失败方式取 implementation、initialization、resource、short_budget、generalization、numerical、none、unknown。概率与历史平滑成功率相差超过 0.3 且无已见过的出处时拉回到边界。

`predictions.json`、`settlements.json`、`prediction_metrics.json` 位于每轮目录。现有记忆库新增 `prediction` 与 `settlement` 对象，可经 memory_objects/memory_object 查询。原记录不可改；重新结算产生带链接的新修订，派生汇总可重算。预测、结算和校准结果均不参与默认排序，也不自动获得排序资格。

结局使用既有编码：0 未过实现/检查；1 未过预筛；2 未过筛选或止于筛选；3 验收未达标；4 验收达标；5 独立新种子确认达标。小测失败也结算；路线终止及研究结束结算最佳已观察结局。留出只附最终过/不过，不改变 0–5 编码，也不产生公开差值。

结算定义：

| 指标 | 定义 |
|---|---|
| 起步事件 | 结局 ≥2，即通过起步检查 |
| 过筛事件 | 结局 ≥3，即进入完整验收 |
| 达标事件 | 结局 ≥4 |
| 概率误差 brier | 每个概率与对应 0/1 事件之差的平方，再对已结算方案平均；越小越好 |
| 历史对照误差 | 对预测当时冻结的平滑历史概率计算同一指标 |
| 区间覆盖率 | 有公开实测最差差值的已结算方案中，落在闭区间 [q10,q90] 的比例；单列分母 |
| 排序相关 | 达标概率与结局编码的 Spearman 相关；并列使用平均秩，常量序列返回空 |
| 首选命中 | 预测概率最高者是否属于实测最佳结局；预测并列按提案编号选首项，实测并列均算命中 |

未实测或没有公开差值的条目不虚构差值；未预测条目不计模型校准。数据不足时指标为空，不据此升级评审权限。预测数字是估计，不能当成实测结果。

## 分块账本（第一期）

主块与部件是两层：`memory.components` 是可自动扩展的部件主题；`blocks` 是项目声明的结构/成本分块枚举。二者可同名，互不替代。未声明 blocks 的项目不启用分块流程。主块/块列表错误一律归入“未归类”并保留原标签，不退回、不丢提案。错误类型在结构化解析边界处理，强模型和弱模型拆分输出采用同一规则。部件标签的自动登记热修保持；非法部件标签同样归入未归类。

```yaml
blocks:
  - name: encoder
    paths: [src/encoder.py]
    together: [scaling]
    signals: [initialization, 'check:shape']
    resources: {size: 12}
    remaining: 6
    resource_field: size
    resource_floor: 4
    change_cost: 2
    requires_code: true
    requires_training: true
  - name: scaling
    paths: [configs/*.yaml]
    remaining: 2
    change_cost: 1
```

Proposal 与 NextChange 新增 `primary_block, blocks`。Step1 可同时改多块；默认人选在候选足够时避免主块全同。Step2 增量改动限制为一个主块及其声明耦合块，按实际提交的文件路径检查；整体初始方案与合并不受这个增量限制。未归类记录继续执行，用于发现划分不足。

`block_ledger.json` 跨运行聚合当前候选档案，记录成本、尝试、超过噪声的胜出、既有消融贡献、否定、改动成本、未归类及偏离建议的理由。项目检查可返回 `blocks: {encoder: {size: 8}}`，作为实测成本；声明提供的是起始账目。定义 resource_field/resource_floor 时按最佳已知候选重算还能省的量，否则使用声明的 remaining。不自行估计缺失贡献，未得到消融时保留空列表。

每轮依据父代证据与项目 signals 限定建议范围；顺序为 `remaining × (wins+1)/(attempts+2) ÷ change_cost`。模型给最多三个候选，缺省取符合建议顺序的；偏离须给 `block_override_reason` 并入账。没有范围内候选且没有理由时进入现有训练前修复，不计研究轮次。这里只做账本、范围与建议，不做强制轮换或新的消融编排。

## 泛化与私有留出

项目用 `holdout` 标签定义留出数据，也可在 `budget.holdout.datasets` 中选择名字或标签。新运行自动从默认研究集合中排除留出，显式 screen/verify/prequick 不能包含留出。复验继续复用上一轮的三颗独立新种子规则，不另造种子机制。边界补种子和逐数据判定沿用既有 validation。

仅在独立新种子确认通过后执行 holdout，每份数据评一次（同条件基线加候选），完整预算，使用后续新种子。完成收据供恢复复用，不因重复打开而重测。留出失败会使最终候选不可行并结束该路线，不能再根据该数据调参。

原始读数与脚本产物只在 `workspace/bindings/<binding>/.private/holdout/`，不进入 runs、实验公开表、记忆卡片、提示词、推送、导出或活动日志。命令活动不推送 stdout/stderr/curve；公开评测结果只有 private、passed 与预算记账等运行字段。查询/资料入口拒绝 `.private`（含链接解析后的路径）；分析沙箱仍只能读公开 runs。留出不复用或发布普通训练轨迹。普通接口不能把已声明留出数据当成公开评测使用。

## 否定证据等级与三级签名

项目可声明：

```yaml
memory:
  change_types: [resize, schedule]
  parameter_bins: {width: [2, 4, 8]}
```

提案与实验都使用 `mars_memory.signatures.signatures`。`change_type` 与 `key_parameters` 经任务、候选元信息保留；配置新值也进入参数分档。分界值等于边界时落在较低档：上述档位为 ≤2、(2,4]、(4,8]、>8。同一改动是部件、类型、参数档相同；同类是部件、类型相同而参数档不同；同部件只要求部件重合。没有语义类型的旧记录保留保守的精确匹配，并按部件提供提示，不猜测缺失事实。

等级自动判定：未实现、检查/初始化或起步失败为一级；短预算、部分数据、缺回放证明为二级；完整预算、完整集合、回放核验明确通过且完整验收未达标才为三级。小测失败保持原一级范围。外部/人工记录可明确声明 evidence_level；未声明的旧否定按已有事实保守派生，不默认为三级。

项目评测可在 `info.replay_verified: true` 中声明本次已完成实际回放核验；全部验收数据都具有该证明才采纳。内核不会将缺少证明、被取消或未完成的评测推断为回放通过，也不在本期额外编排项目专属回放命令。留出前预算停止保持未完成与未达标，追加预算后复用已完成确认并对同一候选续做留出。

只有三级同一改动会拦截：条件相同时不能由模型评审豁免；条件改变时须提供条件差异。一级、二级以及同类/同部件匹配进入上下文提示。原始评测与记忆修订不更新、不删除；派生版本升为 6，查询/重建重新计算签名与等级。

## 兼容规则

新增开关 program_gate、predictions、holdout、block_ledger 仅在新研究冻结。旧的 strategy.version=1 但缺少这些键时视为关闭；没有 strategy 的旧研究继续旧协议。继承重跑保留原约定的开关，不自动补开。旧界面读取缺字段时使用空列表/关闭状态。严格否定规则及 memory_check 的可选 change 参数属于 API 14 的行为变更，应用只接收 14；不要单独更新其中一个包。
