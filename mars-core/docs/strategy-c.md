# 策略 C：依据、效率与候选准备

内核与应用配套使用 API 15。项目 schema_version 仍为 2，记忆 derivation_version 为 7。旧项目、原始实验、旧研究约定不需要迁移。新字段均可缺省；缺少新开关的冻结研究不会自动开启本轮策略。

## 依据与启发

新研究冻结 `strategy.evidence_tables: true`。每个提案的依据位于 `step1/rN/evidence/<proposal>.json`。`text` 最多 1500 字，质询和评审使用最多 800 字；完整结构和原始修订出处供按需展开。

依据包含五条近邻、部件与改动类型的历史通过率、参数响应、相关否定、所引文献的使用结局。无历史单列。通过率使用加一平滑，按候选生命周期去重，避免一个候选跨多个阶段重复计数。统计包含 0–5 级结局分布，并指出来源修订；不将缺少结局的旧记录补成成功或失败。

`rows[].sources` 含 object、revision 和原始记忆库路径。参数响应的中位数和极值分别保留支持它们的修订。只有确实显示过的近邻卡片授予相应实验的引用精度，聚合统计的出处列表不能冒充已经读过每条实验卡。文献别名只关联当前轮证据卡，往轮来源继续保留稳定文献引用。

提改动与能生成下一步的决策调用接收本路线最佳两张卡、按运行/路线/迭代固定种子的两张档案卡、父子成对材料和停滞时的相关检索。最佳优先使用已观察的结局级别和既有前沿分层；同一候选只出现一次。成对材料只有条件指纹相等时才计算差值，不可比或缺少记录时返回原因。材料不产生额外模型调用。

## 效率统计

`run_efficiency(run_id)` 只读重算；运行结束将同一派生结果保存为 `efficiency.json`。原始实验、模型日志、活动、预算收据和迭代记录保持原样。

| 字段 | 定义 |
| --- | --- |
| first_target_seconds | 运行开始到首个达到全部适用门槛的候选的墙上时间；新记录保存首次验收时间。需要私有留出时，须待最终通过才计入，并使用最终通过时间 |
| target_candidates | 不含重复实现且通过验收的独立候选数；需要留出时排除待完成和失败项 |
| full_trainings | 本运行内实际完成完整预算的物理评测数，含基线、确认与最终评测；按缓存身份与实际执行时间去重；旧缓存不重复计入 |
| full_trainings_per_target | full_trainings / target_candidates；分母为零或原始执行身份不足时为空 |
| round_waste | 已进入正式迭代、停在实现/检查/预筛的次数与全部正式迭代数之比；准备退回另列 preparation_rejections，不冒充研究轮次 |
| duplicates | 独立实现中被判为重复的比例，含有记录的小测，复用同一候选时去重 |
| gpu_idle_ratio | 已声明或明确记录的设备在观察墙上窗口内没有调度评测的时间比例；依据为取得执行槽之后的占用区间。它是调度口径，不是硬件利用率采样 |
| time_composition | 训练、编码、模型、等待各自的区间并集与墙上时间占比；不同类别有重叠，不能相加当作墙上时间 |
| model_calls_per_target | 模型调用收据数 / target_candidates；排除同一日志中的状态事件 |
| tokens_per_target | 已记录的输入与输出词元 / target_candidates；任一调用用量缺失时为空 |

`missing` 标明执行身份、时间区间、达标时间和词元缺失数量。`observed_full_trainings`、`observed_seconds` 仅表示有明确观测的下界；缺失时总量为空，不显示为零。无设备归属或旧记录缺少占用区间时，设备空闲比例为空。恢复追加预算会继续墙上窗口，保留原始起点。

私有评测只提供既有过/不过及运行计数；统计不打开私有原始结果，不输出读数、曲线或日志。

## 流水线

```yaml
strategy:
  pipeline: false
```

方案没有给默认值，因此默认关闭。开启后，当前候选完成实现和便宜检查、开始评测时，可并行准备下一次迭代。投机准备使用已经有实测证据的父版本，不根据尚未完成的评测预测选父代；准备结果暂不参加前沿。

项目的 evaluate.max_parallel 同时约束准备队列的宽度，评测继续使用原有执行槽、跨进程预算预留、代码签名锁与训练轨迹。准备不创建第二种评测入口。所有准备沿用小测共用的 `Evolver.prepare`，并由候选准备锁保护。

队列在 `step2/pipeline/<family>/iN.json`。先持久化父版本、协议与任务归属，再启动准备；任务、实现、修复及 prepared 收据仍在原有候选目录。续跑先消费已保存的选择和提交，不重提、不重写。已保存提交或未提交内容被改动时拒绝复用。准备中断可回到原准备路径，预算不足不会触发额外训练。已经准备但未消费的候选继续保留并在界面列出。需要完成上一候选的最终验证时，先完成该候选再消费下一项。

## 第二代与回流

新研究冻结 `strategy.second_generation: true`。第一代通过当前启用检查的候选不足路线数时，至多补一代；组合尝试始终留档，材料不足也记录原因。可以对明确失败进行改写，并为尚未覆盖的方向新提。每个操作保存输入、来源提案、输出和状态。资源命令、程序门、辩论、独立预测都复用原入口。只有 `strategy.pretest: true` 才运行第一代和第二代小测；关闭时按评审与预检排序，不把未执行小测判为“小测未过”，也不生成空的小测完成收据。

第二代至少有一项可用时按现有结果交接；没有可用项时保存失败原因并结束。`generations-final.json` 固定合并结果，恢复不再生成第三代。预算中断的小测继续从其原收据恢复。上一轮未入选但已通过小测的提案带引用进入新一轮，复用实现和读数。跨轮的局部文献编号改为原文献稳定编号或独立来源卡，后续轮次继续保持，避免同名编号指向另一来源；原卡缺失则不允许通过引用门。原轮记录保持只读。

回到提案阶段时，`restart-feedback.json` 保存各路线结局与停止位置、预测结算、否定等级和分块情况；提示词中的结构化反馈限制在 1500 字内，不截断成无效 JSON。

## 文献与决定

新研究冻结 `strategy.literature_memory: true`。文献和决定使用已有 memory.sqlite 的追加修订对象，不新增平行库。

- `literature`：来源网址或文献标识符的稳定键、获取/阅读时间、证据卡、对应问题、全文与不相关标记、引用方案及实测结局。每个问题先查询，已有至少两张同一问题的已核验卡片时跳过联网；问题文本忽略大小写及空白差异，单纯命中相似词仍需检索。同一张卡保存本轮全部关联问题编号；已有条目包括不相关条目均不重读。来源只获取部分内容时保留该状态。项目 external_research 禁止时不发起外部检索或精读。
- `decision`：discussion、selection、contract、criteria、annotation；含结论、引用、未决问题、确认人与时间、影响。已确认记录只能追加更正。改变约定或判据的确认产生决定，其编号进入新协议的条件指纹；旧约定和旧实验不改写。直接由命令行确认的研究也记录决定，在运行目录的确认收据中关联，冻结的 YAML 保持原样。

可选讨论保存在 `runs/discussions/`。问题在模型调用前持久化；完整对话留档，断流可以按同一请求续答。七部分纪要由主控起草，全部逐项确认后才入记忆，确认后的假设及人机共同方向进入现有提案和评审。直接开始的流程继续可用；从已确认讨论切回直接开始时，只解除当前草稿的讨论关联，已确认纪要继续留档。讨论入口不提交实验任务；执行研究仍须确认约定。

## 上下文与旧经验

上下文使用 must、should、may 三等条目。指令与格式、约定、硬约束、三级否定索引、父代卡、批注及指定技能完整保留，放不下即在本地报错并记录清单。应带材料按全文、卡片、索引降级，提示词带降级标记；可带材料最后填充。`downgraded` 与 `dropped` 记录裁剪。空标题删除，已有上下文的内容使用明确引用。先起草再取材只用于提案。

新策略的记忆配额为分析 3000、提案 2000、质询/评审 800、预测 1500、编码 1500、决策 4000 字；项目或约定的显式配额继续优先。指定技能另计。编码者接收位于现有运行目录内的技能文件路径及配套文件快照，PermissionPolicy 的根、系统沙箱和可编辑文件列表均不扩大。

旧模型经验提炼已经移除。原 hooks 只触发现有记忆派生更新，不调用模型。旧 insights 表只读并入标记为 historical 的对象，保留原始编号、状态、来源、证据和校验值；原表不删除、不改写。条件失效在读取时派生为待复核。重建仍保留原始记录、更正链与历史对象。

## API 与 CLI

新增公开接口：run_efficiency、evidence_table、evidence_pair、literature、discussion、draft_minutes、confirm_minutes；status 增加 efficiency 与 pipeline。应用 HTTP 使用相同项目范围，界面显示标签、数值、状态、原文和出处。

```sh
mars --project /path/to/project efficiency run-id
mars --project /path/to/project memory evidence proposal.json
mars --project /path/to/project memory literature 'mechanism'
mars --project /path/to/project memory objects --kind decision
mars --project /path/to/project discuss 'question'
mars --project /path/to/project discuss --id discussion-id --draft
mars --project /path/to/project confirm-minutes discussion-id minutes.json --sections goals_constraints,hypotheses,directions,refuted_directions,search_space,ablation_plan,open_questions
```

升级应同时替换 core、app 和 web/dist。API 14 的应用不连接 API 15 内核；旧数据无需改写，派生层由现有版本检查重算。真实设备吞吐、真实模型收益及策略对照不由合成回归推断。

### 每次研究的外部论文数量

默认先按调研问题检索历史证据卡，证据不足时外查。约定中的 `external_papers` 可覆盖首轮精读预算。设为 `0` 关闭本研究外查，设为 `model` 强制外查并由模型筛选篇数，正整数指定首轮必须完成的最少篇数。仅计入本轮新读、有全文且引文核验通过的不同论文。补检后仍不足时保存检查点，在调研阶段等待续跑。项目级外部访问权限仍生效。
