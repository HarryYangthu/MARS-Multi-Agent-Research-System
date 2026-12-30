# 外部长期记忆库

| 记忆来源 | 职责 |
| --- | --- |
| 外部长期记忆库 | 人与智能体共同维护的长期规则、已有结论；只读导出，候选须人复核入库 |
| `mars_memory` | 项目内实验投影、否定结论、参数响应、方向摘要、记录卡；随真实记录更新 |
| `insights` | 项目内增量经验及 add/update/refute 操作；`mars_memory` 装配成功时替换旧 insights 注入，失败时仍可回退 |
| 项目资料 | 项目声明中的代码、资料和背景上下文；按原有检索及预算规则供给 |

## 按课题与项目读取 Context

项目可在 `.mars/project.yaml` 中选择目录模式。路径相对项目根解析，`project` 必须指定课题下的单个子目录。

```yaml
memory_library:
  format: context
  path: ../topic/context
  project: study-a
  retrieval_limit: 6
  writeback: false
```

在工作台的背景资料中添加 `topic/context/study-a`，系统保留原目录引用并自动填写配置。选择整个课题或只选 `Common` 会提示改选项目。

公共资料放在 `topic/context/Common/`，与 `study-a/` 并列。没有 `Common/` 时兼容直接把公共文件放在根目录的旧布局。公共层与所选项目各有 `Rules.md` 和 `Background.md`。两级规则必须非空，合计超出 `core_max_chars` 时中断。背景供主控与问题分析按预算装入。两级的 `Knowledge/`、`Memory/`、`References/` 按 Markdown 章节检索，`Code/` 只提供定位。请保留原有基线代码绑定。普通 `context_sources` 会跳过已登记的课题目录。

只读访问所选项目 `Memory/memory.sqlite` 的活跃实验，有配套 `mars.db` 时经成员关系读取已完成的读数，否则读取外部结果表。如果有 `history` 视图，按来源指纹组织历史记录，保留采集、数据段、支路、指标原字段和复核状态。同一来源的多行指标合为一条资料。请使用不含未合并日志的一致副本。单个可选来源失败时查看收据的 `memory_library.errors`。本模式默认不回写，启用候选回写需显式指定课题目录以外的 `inbox`。运行中的评测和工作记忆仍写原项目。

```sh
mars memory preview step1.analyze --topic ../topic/context --subproject study-a --query "baseline" --json
mars --project /path/to/project memory preview step2.decide --query "dataset-A" --budget 12000
```

预览按当前目录和指定预算装配外部资料，不创建运行。检查某个历史调用时应读取当时的运行快照和 [上下文收据](context-management.md)。新运行与预览通过 [context_policy.resolve](../mars/context_policy.py) 解析具体职责。兼容运行使用原有路由。目录模式直接生成条目，不读取阶段包。

### 公共规则与快照

公共层可附加 `Rules.scope.json`。其中 `sha256` 取 `Rules.md` 经 UTF-8 解码、移除开头 BOM 和首尾空白后重新编码的摘要，`paragraphs` 依次对应按双换行切分的全部段落。维护者要把适用于所有节点的边界放在 `always`。数值比较专用条款使用 `comparison`，知识治理职责和存储说明分别使用 `governance` 与 `storage`。立项、主控答疑、把关、分析读取完整公共规则。项目规则总是完整保留。分类文件缺失、字段或段数无效、正文哈希变化时回到全文，不得猜测条款。

同一次运行的读取缓存按路径、文件身份、时间及大小校验，按总哈希复用分类索引。运行声明记录的总哈希与快照不符时停止装配。显式引用可按条目 ID 精确读取，仍受当前子项目与允许的数据集约束。对历史读数组不得用短摘录代替必要数值。

## 旧导出目录配置

在项目 `.mars/project.yaml` 添加可选段，不放到任务约定或模型配置中。

```yaml
memory_library:
  path: ../knowledge/export
  writeback: true
  # inbox: ../knowledge/_待收
  # library_root: ../knowledge
  # task: sample
  analysis_only_prefixes: [paper-, search-]
  dedup_threshold: 0.88
  retrieval_limit: 6
  core_max_chars: 2500
  pinned_section_keywords: [否定]
```

| 字段 | 含义 |
| --- | --- |
| `path` | 必填：选定导出目录，绝对路径或相对项目根 |
| `writeback` | 默认 true；是否收尾写候选 |
| `inbox` | 默认 `<库根>/_待收`；绝对路径或相对项目根 |
| `library_root` | 默认最近的 `export` 目录的父目录；自定义导出目录名时可指定 |
| `task` | 可选标识；默认所选 cards 的唯一非公共任务，否则用导出子目录名。它不额外过滤条目，任务隔离由 `path` 决定 |
| `analysis_only_prefixes` | 默认如示例；对应 id 的阶段及按需条目仅在 analysis 参与；`[]` 关闭限制 |
| `dedup_threshold` | 默认 0.88，范围 0.5–1；提高会减少去重降级 |
| `retrieval_limit` | 按需检索最多条数，默认 6，范围 0–100 |
| `core_max_chars` | 核心卡字符上限，默认 2500；超过时运行拒绝启动，不截断 |
| `pinned_section_keywords` | 阶段包里不带条目 id、标题含这些词的节为必带、不降级，默认 `[否定]`（否定清单） |

不配置时保留原注入行为。配置错误、缺文件、坏 JSONL 行、源码缺失或头部错误进入可读 errors；坏行跳过，缺源码时使用导出卡片。源码 path 必须是库根内的相对 Markdown 路径，拒绝越界及越界链接。

## 旧导出目录的注入规则

- 论文筛选、论文制卡、训练前检查、诊断修复跳过外部导出和常规工作记忆。摘要子调用只处理待摘要原文。其他调用保留非空核心卡，包括 director、编码和草稿。固定内容放不下时按预算错误处理。
- 阶段包按 `## ` 条目和单独卡片行切分，保留文字、空白和包内顺序；proposal 否定清单是独立第一节，必带且不降级。阶段包优先于一般可选材料，仍受模型总预算限制。
- cards 用于 BM25 检索。仅 `tier: ondemand` 的活跃条目参与，取冻结源码正文并去掉 YAML 头部；archive、过时、已合并不注入。
- 子任务只读自己的导出，不继承其他任务条目或核心卡，可以没有核心卡。
- 标签为“记忆库”；保留待复核、推断、估算标记，必要时补到标签。条目不由模型改写。
- `full/card/index/dropped` 记录本次精度。full 指可用的导出正文；导出已截短的正文仍标 full，同时在 export_losses 标 partial。导出仅卡片时直接标 card。调用预算降级另列原因。
- 字数为 `len(' '.join(text.split()))`。导出方控制阶段字符预算，内核继续控制整次调用的模型上下文预算。

| 内核阶段 | 外部包 |
| --- | --- |
| director | 无阶段包，核心卡与相关单行卡 |
| analysis | analysis |
| proposal、prediction | proposal |
| critique | critique |
| review、screening、validation | review |
| coding | coding |
| summary、decision、insight 整理 | summary |

映射复用调用 tag/role，也支持显式 review、screening、validation 标签；coder 角色使用 coding。

## 去重

集中判定函数为 `mars.memory_library.same_topic`。工作条目的方向或部件名，必须与库源码头部 tags 中一项或完整标题同名：忽略大小写、标点及状态标记，至少两字符。正文至少有 20 个归一化字符，并与库 summary、卡片摘要或正文的 `SequenceMatcher(..., autojunk=False).ratio()` 达到阈值。仅有相似文字、没有同名主题，不降级；拿不准保留两边。

只有库条目 `status ∈ {有效, 已否定}` 且 `confidence ∈ {用户确认, 实测}` 时，同题工作条目降为卡片，标“工作记忆·未入库”，保留对应库 id 和原记录。其他情况两边都带并标来源。父候选、前沿、机器可读否定引用索引保留原规则。

工作面板按引用段落分别处理，不因一段重复而降级整个面板。只有本次实际以正文或卡片送入模型的库条目能引起降级；库条目被预算丢弃或仅剩索引时恢复工作条目。无可靠主题信息时不猜测。先因导出或去重成为 card、再因预算成为 index 时，downgraded 分别记录两步原因。

## 冻结和写回

创建运行时保存 `memory_library/snapshot.json`：所选导出、活跃源码正文、配置、导出日志、读取问题和 manifest。首次写入加锁并原子保存；恢复时核对哈希，坏快照报错，不改读当前库。库后来变化不影响旧运行。旧运行首次接入时冻结当时内容。没有 Run 的项目级调用（包括独立 director）仍在 `runs/director/context/` 记清单，但在 `runs/director/calls/<uuid>/` 各自冻结，让新配置对下一次项目级调用生效；清单中的 snapshot_path 和 manifest 指明该次版本。

manifest 包含 total_hash、exported_at、task、path、层级数量、状态分布、核心卡字数和 errors。导出没有时间字段，exported_at 优先取 export.log 首行"导出时间：<ISO 8601>"，没有时用 export.log 的 UTC mtime，exported_at_basis 标明来源。子任务缺日志时读父导出日志，仅匹配本任务包名。

启动另存写回基线；insights 操作逐条记录 operations.jsonl。收尾顺序为记忆整理、报告、候选写回。基线差分补充当前运行有实验依据的直接 insights 改动，以及关联本运行的新否定对象；无法判断归属的其他运行条目不输出。

每条操作或新否定写独立 Markdown 候选至 `<inbox>/<run>/`。头部固定待复核、ondemand、空 stages、`agent:<run>`，sources 至少指向本运行已存在的结果文件。根据同名主题列相关条目，在正文写新旧结论、范围和差异；提示相关性，不宣称已判定事实冲突。唯一相关目标时 update/refute 带 target；无目标或多个目标时用 add，正文和清单保留原工作操作。

候选 id 由运行和来源内容确定，排他创建，重试不覆盖，不修改已有库条目。正文按 1,400 字分节，每节不超 1,800 字。头部按外部待收规则本地校验，不执行外部脚本。无结果来源、inbox 不可写、文件已存在等均记原因，不使研究失败。`memory_library/writeback.json` 保存路径、工作来源、操作、相关 id、状态及错误。

## API 与运行视图

应用通过 `mars.api` 读取，API_VERSION 保留给统一集成升版。

- `memory_library_status(project_root=...)`：项目当前配置和导出统计，不刷新运行快照。
- `run_memory_library(run_id, project_root=...)`：冻结 manifest、按上下文 UUID 分组的实际使用条目、导出损失 id、写回清单和错误。不返回未使用的 cards 目录。
- 原 `call_context(call_id, project_root=...)`：完整单次清单，包含因预算 dropped 的条目。

`context/<uuid>.json` 库条目增加 `entry_id/title/status/confidence/tier/path/precision/deduplicated/dedup_matches/dedup_working_entries`，path 为库内相对路径。工作条目也有去重标记和对应库 id。顶层 memory_library 提供 `total_hash/exported_at/task/pack/truncated_ids/export_losses/core_truncated_ids/errors/snapshot_path/manifest`；导出损失含包名、id、精度及原因。director 聚合目录没有单一冻结版本，运行汇总的 manifest 可为空，按 calls 中各自的 manifest 读取。

视图区分导出截断、调用预算降级、去重降级；显示状态和可信度标记、工作记忆“未入库”标记，按调用查对应条目与候选路径。run 视图只列实际送入模型的条目；导出丢失 id 与失败调用单独展示，不能算已使用记忆。候选显示“待复核”，不能显示为已入库。

库条目 kind 为 `memory_library_core / memory_library_stage / memory_library_card`。tier 是库分层，priority 是原上下文装配优先级 must/should/may。
