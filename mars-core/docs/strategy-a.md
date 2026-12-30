# 配置搜索与分级评测

本页适用于新启动的研究。`prepare_run` 将 `task_type` 和完整的 `strategy.version=1` 写入冻结的 `contract.yaml`，与执行绑定一起校验。缺少 `strategy` 的已有运行采用原来的提案、从头评测、种子与确认流程。恢复读取冻结约定，项目当前设置与新缺省值均不回填旧约定。

## 研究约定

```yaml
task_type: structural   # 缺省；configuration 为配置组合型
strategy:
  version: 1
  pretest: false
  pretrain_checks: true
  resume_training: true
  early_stop: true
  adaptive_seeds: true
  noise_floor: 0.0
  hard_tags: [hard]
  check_repairs: 2
  initialization_repairs: 2
budget:
  routes: 2
  configuration_trials: 4
  evaluations: 100
  training_steps: 10000
  prequick: {dataset: set-a, steps: 2, gates: [{metric: loss, max: 2.0}]}
  screen: {steps: 10, seeds: [1, 2, 3], margin_floor: 0.0}
  verify: {steps: 20, seed: 1}
```

`configuration_trials` 是每次配置选点的上限，缺省使用路线数。资源组合数上限由项目声明。两者各自约束枚举与训练。所有评测共用现有评测次数、时长、Token 与评测并发限制。`training_steps` 可省略，也可以通过 `mars.api.set_budget/adjust_budget` 追加。

`strategy.pretest` 控制结构研究在人选前增加的小测阶段，新研究默认 `false`。只有在约定里显式设置 `strategy.pretest: true` 才会在提案审批前调用编码智能体实现和小测；关闭时评审排序后直接等待提案审批，用户方案完善与第二代提案沿用这一开关。配置组合型通过自身的 HPO 选点评测获得预测所需的读数，选点结果始终按实测排序并复用准备好的候选。

约定检查与运行状态的 `review` / `contract_review` 增加 `pretest_enabled` 和 `writes_code_before_approval`。后者直接表示本约定是否会在提案审批前写代码，配置组合型即使关闭 pretest 也会返回 true，因为它会在隔离副本中直接写配置再评测。界面应在确认约定时展示这个字段。

版本保持 1。新运行由 `strategy.freeze` 保存明确的 `pretest: false`；已保存的版本 1 策略完全沿用快照，旧版缺少 pretest 字段仍按原来的 true 回退，无策略的历史运行继续使用版本 0 并关闭各项新增策略。恢复不重写约定、哈希和执行快照。

## Step1 创新探索与择优（实验）

在新研究的约定中启用下列配置。默认关闭探索，已有运行继续读取冻结策略。

```yaml
strategy:
  step1_exploration: true
  program_gate: true
```

提案者分别从失败输入、替代假设或约束出发。程序复用原质询和修订环节传递反例。合批复核最多比较两个有重要争议的候选，各自匿名对照修订前后的差异。查看 `step1/r0/debate.json` 中的 `selection` 可追溯决定，`revisions.json` 保留作者提交的版本。

启用程序检查时，`verification_example` 可写数值等式 `eq (x+x)/2=x`、零起始置换 `perm 8 (i%2)*4+i//2` 或覆盖 `cover 2 3 6 i+2*j`。等式中的 x 取 0.5、1、2、4，索引测试最多枚举 4096 个输入。不适用时留空。程序也会核查实现说明中可独立复算的纯数字等式。

`program_gate/<提案编号>.json` 中的 `verification` 只描述算例。未提供、无法执行和算出反例分别标记为 `not_provided`、`unverified` 和 `failed`。即使算例通过，仍须按项目约定验证完整实现和性能。

## 配置组合型项目声明

以下是领域中立的完整声明。相应来源仓、数据与命令由项目提供。

```yaml
schema_version: 2
name: Configuration example
external_research: false
repo:
  path: source
  ref: HEAD
  editable_files: [configs/settings.yaml]
datasets:
  - {name: set-a, data: data/a.json, tags: [hard]}
  - {name: set-b, data: data/b.json}
evaluate:
  command: ['{python}', '{pack}/evaluate.py', '--config', 'configs/settings.yaml',
            '--data', '{data}', '--steps', '{steps}', '--seed', '{seed}',
            '--output', '{output}', '--overrides', '{overrides}']
  max_parallel: 2
  timeout_seconds: 120
metrics:
  primary: loss
  fields:
    loss: {better: lower}
    size: {better: lower}
checks:
  build: {command: ['{python}', '{pack}/check.py'], when: [implement, measure]}
editable_config_keys: [width, rate]
editable_configs:
  configs/settings.yaml: {keys: [width, rate]}
configuration:
  parameters:
    - {file: configs/settings.yaml, key: width, range: {min: 2, max: 8, step: 2}}
    - {file: configs/settings.yaml, key: rate, values: [0.1, 0.2, 0.4]}
  max_combinations: 4096
  seed: 2026
  resource:
    command: ['{python}', '{pack}/resource.py', '--config', '{overrides}', '--output', '{output}']
    source: stdout
    timeout_seconds: 30
    fields: [size, cost]
    gates:
      - {field: size, max: 32}
      - {field: cost, max: 100}
```

资源命令在固定基线副本中执行。`{overrides}` 与 `{config}` 在该命令中指向组合的 JSON 输入文件，内容如 `{"width": 4, "rate": 0.2}`。`{output}` 指向本组合的输出 JSON 文件。`source=stdout` 读取最后一行 JSON，`source=file` 在进程成功退出后读取输出文件。输出采用以下格式。

```json
{"ok": true, "resources": {"size": 16, "cost": 40}}
```

每个声明的资源字段必须存在且为有限实数，布尔值不作资源读数。所有资源硬门槛同时满足才进入可行域。非零退出码、超时、`ok=false`、无效 JSON、缺字段与非有限值均将该组合标为 `error`，排除后继续枚举其他组合。`infeasible` 表示资源读数有效而未满足硬门槛。恢复复用已保存的成功、失败与不可行条目。修正命令或范围后使用新的研究运行。

参数必须位于配置直写白名单中，配置组合型使用可无损直写的 YAML/YML/JSON。每个参数使用显式 `values` 或闭区间 `range.min/max/step`，步长为正，单项最多 100000 个标量。组合按文件名与键名排序后建立混合进制索引。总组合数不超过 `max_combinations` 时全枚举，否则采用固定种子的 Floyd 无放回采样，按抽中的索引升序执行。缺省上限 4096，可设置 1–100000，采样不构造完整笛卡尔积。

`resource_map/map.json` 保存总组合数、采样版本、种子、输入、实际命令、资源读数、状态与可行索引。每个组合另存 input.json、stdout.md、stderr.md，文件输出模式同时保留 output.json。资源命令及其项目包依赖参与执行绑定和运行保护。

可行域交给 `mars/job_hpo.py` 中共用的 Optuna ask/tell 与 SQLite 持久化机制。配置点以 categorical 参数登记，每次读入已完成的实测值，以各配置项的分组均值拟合加性预测，采用 `预测值 − 不确定度` 选点。不确定度根据各取值的观测次数计算，使用已测值标准差缩放，少于两条读数时尺度为 1。它表示探索排序的启发量。并列按固定种子与组合索引的 SHA-256 排序。每次选点保存 acquisition 字段，完成后更新预测，已试点不再次训练。

候选由程序生成完整 `config_change`，沿用配置直写、范围检查、项目检查与提交机制。选中后复用小测的提交与预筛读数继续筛选。配置组合型不会通过编码代理回落来扩大搜索范围，无法无损赋值的配置记录为失败。进一步的结构研究可使用项目声明的 structural 任务类型。

初始化修复也必须提交完整配置，所有取值同时落在已经核验的同一可行点上。寻优账本同时保存原选点与修复后实际点，预测拟合使用实际点，两者都计入已试集合。

## 检查点接口与归属

支持续跑的项目显式声明以下接口。

```yaml
evaluate:
  resume: {supported: true, full_steps: 20}
  command: ['{python}', '{pack}/evaluate.py', '--data', '{data}', '--seed', '{seed}',
            '--steps', '{steps}', '--target', '{target_steps}', '--from', '{from_steps}',
            '--resume', '{resume_from}', '--checkpoint', '{checkpoint}', '--output', '{output}']
```

`{target_steps}` 是累计目标步数，`steps=0` 解析为 `full_steps`。`{from_steps}` 是输入检查点已完成的累计步数，初次为 0。`{resume_from}` 初次为空字符串，续跑时为已验证检查点的绝对路径。`{checkpoint}` 是本次输出目录下的 checkpoint 路径，可写单个文件或含全部状态的目录，禁止符号链接和空目录。命令自行恢复参数、优化器、随机数与调度器等全部训练状态，训练至累计目标后保存完整检查点。

成功输出同时包含 `completed_steps` 与 `training_steps`。

```json
{"ok": true, "metrics": {"loss": 0.2}, "completed_steps": 20, "training_steps": 10}
```

`completed_steps` 必须等于目标，`training_steps` 必须等于目标减输入步数。失败输出也可报告已执行的 training_steps，便于计入实际消耗。旧命令可以在顶层或 info 中报告 completed_steps，程序据此统计从头训练的实际步数。缺少实际步数时记录 unknown，已知训练量与未知条目分开展示，配置了训练步数预算时未知消耗会使后续训练停止。

检查点属于执行绑定、候选最终提交、候选身份、数据内容、种子、配置覆盖与冻结协议。清单位于 `workspace/bindings/<binding>/trajectories/<identity>/state.json`，清单中的检查点包含项目相对路径和 SHA-256。进程锁覆盖同一轨迹，评测锁与现有独立评测子进程机制继续生效。本地与远程评测均传递相同的续跑参数，远程执行前传送已校验的输入检查点，完成后取回整个输出目录。

候选提交、协议或项目包指纹改变时，轨迹身份改变。受保护的项目包或数据在运行中改变时，`integrity.py` 将原运行作废并拒绝继续。检查点内容校验失败时不作续跑输入。只有步数低于本次目标的有效检查点可作为起点，同步数结果优先复用既有评测缓存。预筛、筛选与验收在同一数据上缺省使用 verify.seed，按累计步数推进。新种子建立独立轨迹。

项目不声明 supported，或研究关闭 resume_training 时，保留从头执行的评测方式。既有运行缺少 strategy 时也沿用原方式。

训练步数预算按命令报告的本次实际训练步数累计，缓存复用计 0。训练前按目标与已有检查点之差预留上限，并在进程间锁内检查剩余预算。评测次数保留既有的逻辑请求口径，同阶段同请求恢复复用账本，不同候选或阶段的请求各计一次。取消的请求训练步数计 0，也不占评测次数。预算、取消数与未知消耗进入 budget_status.json，网页研究状态展示相应数值。

## 早停与种子

验收按 `strategy.hard_tags` 将难例排在前面，同组保持约定的数据集顺序。缺省 hard_tags 为 `[hard]`。候选在某份数据确定未通过时，early_stop 开关使其余尚未启动的请求写入预算账本和不可变实验表，状态为 cancelled，保存触发数据与原因。已经完成的请求仍可复用。

每份数据初次运行 verify.seed。指标相对基线的差值采用项目声明的 higher/lower 方向，百分比门槛同时缩放噪声。噪声使用同预算基线读数的 `2 × 1.4826 × MAD`，下限为 strategy.noise_floor，缺省 0。单种子基线无法估计 MAD 时使用下限。可通过 budget.verify.baseline_seeds 显式增加同预算基线种子，该字段为非空且不重复的整数列表。screen.margin_floor 继续只用于短预算筛选。

差值超过门槛加噪声时判为不过，低于门槛减噪声时判为通过，落在边界带内补 verify.seed+1 和 verify.seed+2，三种子中位数再按原门槛判定。绝对 min/max 门槛同样处理。声明 acceptable 时，确定失败按可接受边界判断，同时在期望边界附近补种子，以保留可接受结果。数据集必须逐份满足要求。

verify 中每份数据保存 seeds、seed_count、seed_conclusion、seed_trigger 和全部 seed_results。单种子结论为 single_seed，补种子后为 three_seed。只有独立 confirm 的三颗新种子通过才终止为达到期望。新协议的确认种子从验收、筛选及基线种子集合的最大值之后连续选三颗，关闭 adaptive_seeds 时也保留独立确认。旧协议继续使用原确认种子。

结局编码沿用策略的六级定义。

| outcome_code | 条件 |
|---|---|
| 0 | 实现或训练前检查未通过 |
| 1 | 预筛未通过 |
| 2 | 停在筛选阶段 |
| 3 | 全预算验收未达标 |
| 4 | 全预算验收达标，记录单种子或补种子的证据类型 |
| 5 | 三颗独立新种子确认达标 |

三种子边界补跑仍属于验收级 4。只有确认阶段通过属于级 5。已有的 expected/acceptable/not_reached 结果字段保持原语义，expected 要求确认通过。记录与记忆卡片分别保存 outcome_code、seed_evidence、observed_seeds 与 seed_counts。

## 训练前检查

新行为由 strategy.pretrain_checks 控制。顺序为说明新颖度、实现一致性、代码新颖度、初始化闸门。

说明新颖度复用 Step1 的分词 Jaccard 相似度，与同路线已试说明比较。超过 0.55 时快模型判断是否有实质差别。结构化配置赋值明确不同时可以由程序确认差别。快模型不可用时，将未能证明差异的相似说明退回重提。

方案和 NextChange 可以在 implementation_claims 中声明项目可测规格。

```yaml
implementation_claims:
  build:
    params: 12
    layers.first.shape: [3, 4]
    resources.size: 24
```

字段与项目 measure 检查的输出逐项精确比较，支持嵌套路径与 `*`。不一致直接退回，模型判断无法覆盖程序拒绝。编码实现另由快模型阅读实际 diff 与实现说明。配置直写已经逐项验证赋值、改动范围和完整文件，程序验证可完成一致性判定。快模型调用共用 15 秒上限，失败时仅在显式可测规格匹配且项目检查通过的情况下按程序结果放行，其他情况退回。降级结果、原始错误和理由落盘。

代码新颖度以最终受版本管理的文件内容、执行绑定、协议与配置覆盖建立签名。Python 使用去除位置字段的 AST，YAML/JSON 使用解析结果，其他文件保留内容。它覆盖注释、空白、键顺序不同而程序等价的重复实现。无法由该确定性规则证明等价的代码继续评测。重复项记录 status=duplicate、duplicate_of 和 reused_candidate，读数放在 reused_evidence，沿用原记录编号。它不生成新的评测，也不进入新证据或前沿。

初始化门槛使用现有研究约定表达，无需新增检查 schema。

```yaml
checks:
  initial: {command: ['{python}', '{pack}/initial.py'], when: measure}
```

```yaml
targets:
  checks:
    - {check: initial, field: initial_error, max: 0.01, stop: true}
    - {check: initial, field: inactive_fraction, max: 0.1, stop: true}
```

检查通过后才创建训练任务。失败反馈进入修复说明，初始化最多修复两次，其余训练前检查最多退回两次。小测初始化最多修一次。尝试、反馈、计数与修复后的任务保存在 pretrain.json 和各修复目录中，修复期间不增加候选 iteration。调度次数与有候选记录的研究轮次分别保存。次数用完时保留失败准备产物，当前名额跳过，父版本不变。

## 小测与人选

显式开启 `strategy.pretest: true` 时，所有通过程序门的方案先实现并通过训练前检查，再执行预筛。缺省采用 budget.prequick，缺省预筛时使用筛选组首份数据和不超过 50 步的短预算。并发数不超过项目 evaluate.max_parallel，每个请求由研究预算统一预留。结果写入 step1/rN/pretest.json，单项保存到 pretests 子目录，准备与实测记录保存为 step1/rN/pretests/方案ID/record.json。一个方案失败只影响该方案，模型账户错误会中断整轮。小测未过时记录一级否定并限定于本次实现或初始化，全部未过时完成为 pretest_failed。预算中断的单项可在追加预算后恢复，已完成的小测与读数继续复用。

`step1_minutes` 继续限定调研和提案，小测单独使用 `pretest` 阶段时钟。已完成的提案在调研时长耗尽后仍可进入小测，小测继续受总时长、Token、评测次数和实际训练步数预算限制。

排序依次使用通过、修复后通过、失败，随后比较主指标相对同预算基线的改善量、同部件历史实测成功率、预计成本。成功率使用 `(达到期望的次数 + 1) / (有读数的尝试次数 + 2)`，无历史时为 0.5，无法读取的改善量与成本放在对应项末尾。validation_cost 可填数值字符串表示预期秒数。四项相同时按方案 ID 升序，结果与线程完成顺序、输入列表顺序和模型评分无关。模型评分与各评委评分继续保留，ranking_status 保留评委状态，selection_order 记录实测排序状态。

单路线默认交接排名最高的可选方案。多路线保留首选，前 K−1 个名额按排序优先选与已选部件 Jaccard 重合度不超过 0.7 的方案。末位优先考虑 new_components 非空或覆盖其他主模块的备选，余缺按排序补齐。预检失败、已判重复或小测失败的方案不进入默认交接。关闭小测时按评审顺序执行同一选择规则。ranking.json 的 selected_by_default 标明默认项，缺分保护和人工审批继续生效。

人工仍可显式选择当前轮次已知的失败项，沿用已有人工覆盖确认语义。handoff 保存 manual_override，事件记录人工选择及覆盖项。实现、范围、初始化与评测门槛继续由程序执行。通过小测的提交和检查点直接供所选路线复用。

## 版本与迁移

schema_version 继续为 2，公开函数签名保持不变，API_VERSION 继续为 13。增加的可选声明、产物字段和 set_budget 的 training_steps 预算项均为向后兼容扩展。应用读取缺失 pretest、strategy、seed_evidence 等字段时显示原有内容。旧 runs、实验库与执行绑定无需迁移。
