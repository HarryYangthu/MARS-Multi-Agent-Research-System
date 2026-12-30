# Step 2 技术说明

Step 2 从已批准的 Step 1 交接包和冻结基线开始。每条路线在隔离副本中改码，先核对实现行为，再比较验证指标。实现错误由编码模型返修。启用受限调优后，完整实测未达标时只让模型选择一项已授权实验，程序按选择改码。只有达到目标的版本才导出为入选代码。

本文描述 `evaluate.training_loop.direct_patch` 路径。文中的步数、阈值和模块仅用于说明协议，实际值由项目与研究约定决定。

## 1. 调度与职责

```mermaid
flowchart TD
  H[已批准的 handoff] --> R[路线与父提交]
  R --> T[装入任务、代码与最近反馈]
  T --> A{受限调优且已有完整实测}
  A -->|否| P[配置直写或模型返回补丁]
  A -->|是| M{仍有可用且未试的值}
  M -->|有| S[模型选择一项，程序从参考版本生成补丁]
  M -->|无| Y
  S --> I
  P --> I{补丁、项目检查和声明通过}
  I -->|否| F[记录失败原因和实测]
  I -->|是| D{相同代码和条件已完整评测}
  D -->|是| F
  D -->|否| Q[短程训练与模块观测]
  Q --> B{行为检查通过}
  B -->|否| F
  B -->|是| L[同一候选续训到预算]
  L --> G{全部验证目标达到}
  G -->|否| F
  G -->|是| X[导出入选代码与测量]
  F --> K{还有可用轮次和预算}
  K -->|有| R
  K -->|无| Y[保存结果与停止原因]
  X --> Z[汇总与结论把关]
  Y --> Z
```

图中假设项目启用了短程观测。未指定 `probe_steps` 时直接跑到本轮步数上限。评测执行报错会进入失败分支。基线失败、研究完整性破坏、预算耗尽或强制审批等异常由外层恢复与把关机制处理。

| 阶段 | 谁执行、能调用什么 | 输入怎么装入 | 主要输出 |
|---|---|---|---|
| 交接 | Step 1 提案模型，必要时由 `fast` 补全诊断字段 | 将项目登记的信号目录放入 `config_scope.behavior` | `step1/rN/handoff.json` 中的方案、模块改动、行为条件 |
| 建立路线 | `Evolver.new_route` 与工作区服务 | 按批准的方案与项目绑定建立独立候选，后续沿父提交演进 | 路线状态、候选分支与父提交 |
| 选择上下文 | `coding_task` 和 `assemble`，程序读 Git、源文件、Python AST | 当前任务优先于原提案。读取当前提交中的模块符号、上轮记录与差异 | 结构化请求和来源行号 |
| 产生改动 | 可完整表达的配置由程序直写。其他改动由 `coder.patch` 返回 JSON | 编码模型收到规则、任务、源码与输出模式，无文件、终端和仿真工具 | 补丁、参数覆盖、预期现象或缺失信息 |
| 应用与约束 | 程序核对范围、唯一匹配、语法、项目检查与 Git 版本 | 只在该候选上应用补丁，读取项目登记的检查结果 | `implementation.json`、`prepared.json`、候选提交 |
| 测量与反馈 | 评测器执行项目已配置的训练命令，程序读取检查点、指标与观测 | 同一数据、种子、预算和有效参数。需要相对比较时配对基线 | `measurement.json`、评测目录、`record.json` |
| 决策与收尾 | 程序按目标和预算调度。结论按配置交主控模型或人工 | 汇总已归档记录和报告草稿，主控仅按权限给出结构化决定 | 路线结果、把关记录、`result.json`、`report.md` |

正常的直接改码轮次只有一次业务编码请求。格式修复、服务重试、Step 1 补全与结论把关另计。模型不能自行使用 ZCode CLI、打开其他目录或运行脚本。项目没有启用直接改码时保留既有编码路径，具体后端由项目配置选择。声明了独立留出数据的任务保留原有留出验证协议。

## 2. 项目与交接协议

### 2.1 项目一次性登记

在 `.mars/project.yaml` 中登记文件权限、模块到符号的映射、关联模块及可观测信号。下面是局部配置，需与现有的评测命令、指标、数据和仓库声明合用。评测命令必须支持 `{resume_from}`、`{checkpoint}` 和 `{target_steps}`。

```yaml
repo:
  editable_files: [src/update.py]
  context_files: [src/model.py]
editable_config_keys: [rate]
evaluate:
  resume: {supported: true, full_steps: 160}
  training_loop:
    direct_patch:
      probe_steps: 3
      max_chars: 64000
      override_min_exclusive: {rate: 0}
      modules:
        M1:
          name: 前向结构
          sources: {src/model.py: [Model.forward]}
          signals: {prediction_rms: 预测均方根}
          monitor: prediction_rms
        M4:
          name: 优化器更新
          related: [M1]
          sources: {src/update.py: [Optimizer.step]}
          signals: {update_norm: 参数更新范数, gain: 分层步长倍率}
          monitor: update_norm
          scoped: [gain]
          require_edit_for: [gain]
```

模块数由项目决定。以六模块训练项目为例，下表是建议的观测边界。程序不会凭模块名推导出测量值。

| 模块 | 从哪里采样 | 适合回答的问题 |
|---|---|---|
| M1 前向结构 | 模型输出、各层有效权重 | 预测何时离开零值，哪些层没有有效输出 |
| M2 损失函数 | 误差信号与逐步训练损失 | 目标函数是否产生有效误差，训练是否改善 |
| M3 梯度回传 | 参数梯度进入量化前与返回后 | 梯度整形有没有生效，量化后信号是否消失 |
| M4 优化器更新 | 更新前后参数、优化器状态和计数 | 有梯度时参数是否真的发生变化 |
| M5 训练策略 | 驱动设置值和优化器实际使用值 | 调度是否被训练入口覆盖 |
| M6 数值与算子 | 量化输入输出、误差、饱和检查 | 舍入网格及数值约束是否成立 |

评测器负责产生真实数值。每个短程更新在 `info.observations` 中占一项，`step` 从 1 连续递增。每个模块的 `monitor` 是全局有限数。登记为 `scoped` 的信号按参数名读取。可选 `info.training_summary` 放本段预测、梯度、有效学习率和验证观测。原始逐步数组保留在评测目录。

```json
{"step":1,"M1":{"prediction_rms":0.0},"M4":{"update_norm":0.003,"gain":{"layer.weight":0.5}}}
```

### 2.2 Step 1 声明行为与调优授权

```json
{
  "changes":[{"module":"M4","change":"第一步将指定层的有效更新倍率减半"}],
  "optimization_variables":["late_rate"],
  "implementation_spec":"只在 Optimizer.step 内调整指定层的局部更新倍率，保持矩估计和其他层不变。",
  "behavior_checks":[
    {"module":"M4","signal":"gain","scope":"layer.weight","step":1,"op":"eq","expected":0.5,"atol":0.0001},
    {"module":"M4","signal":"update_norm","step":0,"op":"ge","expected":0.000001}
  ]
}
```

- `behavior_checks` 最多 24 条，`step=0` 表示短程窗口内逐步检查。只接受已登记信号。全局指标的 `scope` 留空。
- `eq` 检查绝对差，`le` 和 `ge` 检查上界和下界。三者都允许非负绝对容差 `atol`。`ratio` 比较同一步候选值除以基线值与期望比值的绝对差。分母为零、非有限值、步号缺失或错序都不能判为通过。
- 提案生成时，缺少行为条件或信号绑定错误可触发一次有界补全。已有错误项只允许等价修正 `signal` 和 `scope`，不得降低门槛。没有对应观测能力时应记录风险并扩展项目适配器。
- `observed` 表示只观测了主信号，`checked` 表示声明条件通过，`failed` 表示缺测或越界。只观测的模块不能据此宣称实现正确。短程行为通过也不能证明后续训练一直遵守同一行为。
- `implementation_claims` 只比较项目检查实际给出的字段。`require_edit_for` 对指定信号校验直接模块所绑定的函数 AST 相对基线确有变化。AST 差异和数值观测分别回答“入口改了没有”和“行为是否符合”。

### 2.3 约束、可调变量与训练状态

下例接在 2.1 的 `direct_patch` 下。假设 `Optimizer.step` 每次真实更新先执行一次 `self.n += 1`，随后两个分支各读取一次 `self.rate`。计数器必须由项目在恢复训练时还原。可在 M4 的 `sources` 旁补充 `read_only_sources: {src/update.py: [Optimizer.__init__]}`，让模型看到初始化定义，同时只授予 `step` 的编辑范围。

```yaml
optimization:
  immutable:
    - 保持数据、评测、预热、全局学习率与矩估计不变。
  training_state:
    updates:
      module: M4
      file: src/update.py
      symbol: Optimizer.step
      counter: self.n
      checkpoint: 恢复优化器时同时恢复 n，自增后读取。
  variables:
    late_rate:
      module: M4
      state: updates
      read: self.rate
      occurrences: 2
      factors: [0.875, 1.125]
      description: 短程验收结束后同步缩放两个分支的局部学习率。
```

Step 1 从 `config_scope.behavior.optimization` 读取登记表。`optimization_variables` 仅填允许调整的变量 ID。变量和状态入口可以分属两个模块，二者都要列在 `changes`，并使用模块 ID。允许值由项目登记，方案只能缩小授权范围。验收目标、模型建议和观测信号都不能自行产生写权限。

| 模型字段 | 装入内容 | 程序如何限制 |
|---|---|---|
| `immutable` | 研究约束、行为判据、实现声明、固定配置、项目规则，调优时附参考提交 | 禁止新增或改变训练覆盖。每轮复测原判据，调优阶段不接收自由代码。文字要求仍需项目检查或观测来验证 |
| `optimizable` | 生效边界 `after_step`、实际可选的 `choices` 与已尝试的 `tried` | 取登记、授权、当前模块、实际源码入口和剩余值的交集。倍率为有限正数，1 表示参考值。无有效选项时停止该路线，不调用模型、不启动训练 |
| `training_state` | 状态所属模块、文件、函数、计数器及检查点说明 | 只支持已登记实例方法内的 `self` 属性。核对唯一顶层自增、读取顺序和读取数，拒绝额外写入和嵌套函数。恢复语义由项目提供，需用真实续训验证 |

1. `implement` 按交接实现。`repair` 用程序异常、短测偏差和父版本差异修复。在获得完整实测之前，这两种请求仍允许在项目授权的函数内提交代码。`choices` 此时仅说明后续授权，不能代替首轮方案。
2. `optimize` 固定首个通过检查并完成本轮预算的候选。模型看当前局部源码、原有验收条件、最近实测和已试值，只能返回 `option / reason / expected`。例如 `{"option":"late_rate=0.875","reason":"依据实测缩小后段步长","expected":"降低验证损失"}`。返回额外的 `edits`、覆盖值或未登记选项会被输出模式拒绝。
3. 程序从参考版本提取已核实的读取位置，生成 `(self.rate if self.n <= 3 else self.rate * 0.875)`，以当前父提交为起点替换对应函数。下一轮始终相对同一参考版本取值，避免累乘。改过的候选从头训练，短测通过后续训，基线沿用同条件测量。
4. 试过一个倍率后，`optimizable.reference_result` 给出参考提交及分数据集指标，`tried` 列出每个已试值及其提交、停止原因和完整实测指标。未完成测量的版本只带停止原因和标识。模型可分辨相对参考方案和相对配对基线的变化，不必从上轮的差异猜测历史效果。

当前支持在已有读数上做分段倍率实验。要开放其他变量，先确认生效位置、计时方式、状态恢复和测量方法。不得把日志条数、节点数或没有进入检查点的局部变量当作训练步数。没有登记 `optimization` 或仅涉及其范围外模块的路线沿用原补丁模式。触及登记变量或其状态模块但未获得授权的路线可以实现和修复，完成测量后不再自由改写。

## 3. 进入编码模型的上下文

`mars.direct_patch.implement` 先核对候选干净、父提交与反馈对应，再构造紧凑 JSON。上下文装配以 `fixed_only` 方式保留必要规则和把关反馈，跳过正常的扩展检索。最终请求以实际调用清单的 `messages` 为准。

| 请求字段 | 来源和范围 |
|---|---|
| `mode / objective / targets` | 当前阶段与研究约定，保留期望门槛与可接受范围的差别 |
| `immutable / optimizable / training_state` | 第 2.3 节的三类输入。原补丁模式下 `optimizable.override_keys` 给出可用覆盖键 |
| `rules / allowed_overrides / behavior` | 实现与修复阶段的项目实现规则、可编辑参数键与观测目录 |
| `proposal / task` | 方案机制、可证伪条件、实现说明、改动模块、关键参数、行为条件与当前有效覆盖 |
| `parent / modules / sources` | 父提交哈希、模块状态、源码路径、符号、起止行及原文 |
| `previous_diff` | 上轮父提交到当前提交的差异，仅取本轮可写文件，保留两行上下文 |
| `task.training_feedback` | 上一轮实际测量或失败原因，详见下一节 |
| `notes` | 尚未处理的研究者补充意见。无人值守验证应同时检查该字段和审批事件 |

按 `changes.module` 的模块 ID 或名称定位直接模块，兼容没有歧义的旧文件声明。多模块共用文件时优先写模块 ID。直接模块 `direct` 仅在项目也授权时可写。一级关联模块 `related` 只装入只读源码。其余 `summary` 只给模块摘要与观测目录。相同文件的不同可写性分别装载。空符号列表会读取整份文件，应优先绑定最小函数集。

默认 64,000 字符的限制作用于用户 JSON，模型实际输入还包含系统消息、输出模式和必要上下文。超过预算会报错要求缩小绑定。不会静默丢掉检查条件或把缺失的代码交给模型猜测。

实现与修复时模型返回 `reason / edits / training_overrides / expected / missing`。每条 `edit` 包含 `file / old / new`，最多 24 条。所有原文基于同一版文件，必须唯一匹配、处于允许区间、互不重叠。程序校验配置白名单、数值范围与原文件一致性，编译通过后写入候选。可观测模式还禁止模型覆盖方案已明确指定的训练参数。缺失入口、无有效改动、编译错误或项目检查不通过均阻止该轮进入长训练。

文件及符号范围限制作用于被替换的原文。它不构成任意生成代码的安全沙箱。部署时仍应隔离候选执行环境与数据权限。

## 4. 失败反馈与自动返工

`training_loop.coding_task` 从最新 `record.json` 对应的路线历史构造下一轮任务。父提交包括已经写入但未能通过后续检查的候选，因而下一轮可直接修正失败位置。

| 字段 | 下一轮能看到什么 |
|---|---|
| `reason / error` | 停止类型、实现错误、失败数据集和异常，或包含模块、信号、作用域、步号、预期、实测和容差的检查失败项 |
| `parent_commit / changed_files` | 实测版本和候选相对基线的文件范围。精确上轮增量另见 `previous_diff` |
| `attempts[].steps / overrides` | 评测请求的累计目标步数及实际参数。报错时按评测回执核对已完成步数 |
| `attempts[].datasets` | 分数据集的候选与基线指标、方向归一的 `worse_by`、通过标志、训练损失摘要、行为报告与双方训练摘要 |
| `targets` | 测量阶段采用的性能门槛。实现阶段失败时该列表可能为空，顶层 `targets` 始终提供研究目标 |
| `last_measured` | 当前直接补丁未完成长测时，额外保留最近一次达到步数上限的测量摘要及其原提交。该证据不能归到失败父版本 |

短程观测和后续长测分别保留。同一覆盖参数、同一观测类型只携带最近一项。短程报告保留各模块主信号序列和方案所需的比较。长测传入训练摘要，完整损失序列、逐层张量、预测轨迹、图片和历史对话留在本地。评测器未提供的字段不会自动出现。

损失趋势只读训练损失曲线。少于 80 步且样本完整时记录首尾值。最近 80 步分四组取中位数，首尾下降量需超过组内绝对偏差的中位数与数值下限才记为改善。缺测标记 `unobserved`。下降趋势不能覆盖未达到的验证门槛。

| 停止类型 | 处理 |
|---|---|
| `implementation`、`resource`、`validation` | 带回实现、资源检查或行为偏差，拦截无效长训 |
| `training_error` | 保留评测错误，剩余预算内交编码模型修复。基线失败单独报错 |
| `duplicate` | 同一冻结路线已有完整测量，且代码树、数据集、种子、步数、覆盖、行为条件和目标完全相同，跳过重复仿真。新轮不冒用旧指标 |
| `training_budget`、`flat_loss`、`no_improvement` | 目标未达，携带实测差距、损失、参数和当前代码继续演进 |
| `target` | 目标达到，结束该路线的自动改码并导出入选结果 |

跳过重复时只比较完全相同的 Git 树与评测条件，语义相同但文本不同的实现仍可能进入评测。多数据集遇到失败或无改善可提前结束，需按实际返回的数据集判断覆盖。仅出现 `acceptable` 仍可继续优化。`worse_by` 为正表示较差，负表示改善，比较前由程序核对可比条件。

## 5. 训练、预算与产物

研究任务可采用下面的局部配置。

```yaml
budget:
  routes: 1
  max_rounds: 3
  max_iterations_per_route: 3
  verify: {steps: 160, seed: 2026}
targets:
  datasets: [example]
  gates:
    - {metric: validation_loss, direction: lower, max_worse: -0.01, acceptable: 0.1}
approval_mode: ai
gates_limits: {conclusion: 0}
```

1. 同一候选从短程检查点继续，例中先完成 3 步，再新增 157 步。续训要求检查点路径与摘要有效，轨迹由候选、代码、数据、参数、协议等共同确定。不同候选不继承上个候选的优化器状态。相同条件下可复用基线。
2. 直接路径使用本轮有效覆盖，不额外枚举 `retry_overrides`。相对目标和短程比值条件会请求同条件基线。若希望只改变候选的学习率调度，必须区分写入候选代码的局部策略和同时作用于对照组的评测覆盖。
3. 路线受 `max_rounds` 与 `max_iterations_per_route` 中较小值限制，同时服从全局预算。成功、路线用尽、研究预算结束与人工停止有不同记录。建议显式设置两个上限。
4. `approval_mode: ai` 让主控代行适用的审批。结论无退回额度时输出模式只允许 `pass` 或 `stop`。主控可同意如实归档未达标的结果，不能把性能判定改成达标。把关失败仍可能转人工。运行中断后先查看待处理节点和审批记录，避免重复提交或重跑。

### 文件定位

| 路径，相对于运行目录 | 用途 |
|---|---|
| `contract.yaml`、`step1/rN/handoff.json` | 实际任务目标与交接版本 |
| `llm_calls.jsonl`、`context/<id>.json` | 成功调用、输入摘要、模型耗时与原始消息。清单路径按项目根目录解析 |
| `step2/<route>/iN/{task,implementation,prepared}.json` | 请求依据、改动理由、绑定符号、可写性、候选目录与提交 |
| `step2/<route>/iN/{measurement,record}.json` | 观测、条件指纹、训练尝试、终止原因、父子提交和决策 |
| `step2/<route>/iN/result/results.json` | 直改路线终止时的汇总。`attempts[].implementation.context` 保留三类输入和源码行号，`selection` 记录已应用的变量与倍率。仅入选时额外产生 `result/code/` 中相对基线变化的文件 |
| `step2/families.json`、`step2/routes_final.json`、`result.json`、`report.md` | 路线历史、最终状态、研究结论和人读报告 |

日常交付取 `results.json` 和入选代码即可。检查点、候选工作区与原始评测仍服务于恢复和追溯。直接改码不生成 CLI 编码会话，也不再次复制评测图片。归档模型原文时按源码的保密等级管理。

## 6. 排障与复核

从项目根目录运行下列代码，使用已安装 MARS 的 Python 环境。将运行名替换为实际值。读取成功回执可以分清模型实际收到的消息和程序保留在本地的完整证据。

```python
import json
from pathlib import Path
from mars.project import digest

root = Path.cwd()
run = root / "runs" / "example"
for line in (run / "llm_calls.jsonl").read_text(encoding="utf-8").splitlines():
    call = json.loads(line)
    if call.get("ok") and call["tag"] == "coder.patch":
        manifest = json.loads((root / call["context_manifest"]).read_bytes())
        messages = manifest["messages"]
        assert digest(messages) == call["input_sha256"]
        print(call["iteration"], call["model"], call["seconds"])
        print(json.dumps(messages, ensure_ascii=False, indent=2))
```

复核补丁时从 `prepared.json` 取 `workdir`，从 `record.json` 取 `base_commit` 和 `commit`。对照模型返回、实际增量及最终导入代码指纹。增量差异与累计差异按下列命令分别读取。

```sh
git -C "$workdir" diff --no-ext-diff --no-textconv -U2 "$base_commit" "$commit"
git -C "$workdir" diff --no-ext-diff --no-textconv -U2 mars/base "$commit"
```

在 `mars-core` 下运行回归测试。

```sh
python -m pytest -q tests/test_tuning.py tests/test_behavior.py tests/test_direct_patch.py tests/test_training_loop.py tests/test_flow_gates.py
```

实现入口见 [调度图](../mars/graph.py)、[候选管理](../mars/step2.py)、[直接改码](../mars/direct_patch.py)、[调优授权与补丁生成](../mars/tuning.py)、[诊断与比较](../mars/behavior.py)、[训练反馈](../mars/training_loop.py)、[检查点](../mars/training.py) 和 [把关](../mars/gates.py)。另见 [配置直写](config-only.md) 和 [上下文管理](context-management.md)。
