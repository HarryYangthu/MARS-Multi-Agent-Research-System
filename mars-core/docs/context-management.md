# 上下文装配与摘要

每次实际模型调用在角色提示词和输出 Schema 就绪后收集来源、计算输入预算、按相关性/证据强度/新近性排序、选择精度，再填入本次消息。`runs/<run>/context/<uuid>.json` 保存当时的条目清单与实际 `messages`，凭据按现有模型日志规则脱敏。

## 精度

| 来源 | 全文放不下时 |
| --- | --- |
| `project_material` 项目资料原始块 | `fast` 模型摘要，目标最多 600 字符 |
| `_sections` 提取的当前调用大段证据 | `fast` 模型摘要，目标最多 240 字符 |
| 记忆库卡、候选卡、insight body、文献 mechanism、Skill description | 沿用已有人工或结构化卡片，不重新摘要 |

前两类依次尝试 `full → summary → index → dropped`。必带条目仍不可分割，超出固定上下文预算时中断。全文能装入时不发起摘要；纯 `assemble` 没有摘要回调时只作程序回退。已有卡片继续使用 `card` 精度。模型摘要超过字符上限或为空时也按失败回退，不再偷偷截短模型输出。

摘要通过正常 LLM 调用链执行，角色 `fast`、tag 和 node_id 均为 `context.summary`。它只接收待摘要原文与摘要指令，不递归收集其他上下文。调用保存 activity、context 清单、模型调用和 token 用量，计入研究预算；上游缺 usage 时调用日志标记 `usage_estimated=true`，以本地输入/输出估计记账。瞬时故障最多等待 20 秒，不进入研究的无限服务等待；该时限还受外层剩余时限约束。

摘要缓存位于项目内 `runs/context-summaries/<hash>.json`。键包含完整原文校验值、摘要协议版本、fast 模型/服务身份与字符上限；同一原文的并发填充按原文加锁，不同原文可并行生成。一次上下文装配最多新生成 4 条摘要（`context_summary.MAX_NEW_PER_CALL`，命中缓存不计），其余这次先用标明的程序截取，后续调用再补摘要。命中缓存不再调用模型、不重复收费。修改原文、模型或协议会产生不同缓存。缓存和新清单均不修改旧运行收据或原始实验证据。

模型配置、鉴权、账户、确定性请求拒绝按 [模型错误规则](model-errors.md) 中断运行。摘要输入超过 fast 上下文容量、研究剩余预算不够，或瞬时调用失败时，使用 `program:head` 截取原文开头，保存 `summary_error`，写降级 activity/事件，在送入模型的内容中明确标注“程序截取开头”。装配空间连 32 字符的最短摘要及标签/路径开销都容纳不下时，不花费摘要请求，直接记录预算回退并继续索引/丢弃。用户停止继续传播为中断。

## 条目收据

以下字段在新清单的 `entries` 和 `dropped` 中都有；保留原有 ID、类型、来源、优先级、token、分数、引用与降级原因。

| 字段 | 含义 |
| --- | --- |
| precision | `full / summary / card / index / dropped`，实际选入的精度 |
| summarizer | 模型为 `model:fast/<model>`，程序截取为 `program:head`，其他为空字符串 |
| original_chars | 原文字符数 |
| summary_chars | 生成/选取的摘要或卡片字符数，其他为 0 |
| summary_cached | 是否命中持久摘要缓存 |
| summary_path | 缓存文件相对项目根路径，没有缓存则为空字符串 |
| content | 实际选入的条目正文，包含精度提示；丢弃条目没有此字段 |
| summary_error | 可选，摘要失败或预算不足的原因 |

如果摘要完成但仍装不下，最终精度为 `index` 或 `dropped`，摘要路径等字段保留摘要尝试的出处，不表示摘要已送给父调用。引用可见性继续以最终精度判断。

旧清单不回写。读取 API 为缺失的 `summarizer/summary_path` 补空字符串，`summary_cached` 补 false，未知字符数补 null。旧 `card` 不推断成人工卡、模型摘要或程序截取。
