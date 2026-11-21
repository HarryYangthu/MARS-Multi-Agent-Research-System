# 提案、账户错误与可选资料

## 提案审批前的编码

新结构研究默认 `strategy.pretest: false`。第一代、第二代与用户方案完善都先完成提案和评审，在提案审批节点等待。显式设置以下约定才会在该审批前编码并小测：

```yaml
strategy:
  pretest: true
```

关闭小测时仍执行提案预检、程序门、评审和第二代补充；缺少小测读数不会判为“小测未过”。开启时保留原有实现、训练前检查、实测排序、失败判定和准备结果复用。配置组合型沿用独立的配置直写与 HPO 评测协议。

`mars.api.review_contract` 返回的 `review`（约定检查与审批）及 `contract_review`（运行状态）增加两个布尔字段：

| 字段 | 含义 |
| --- | --- |
| pretest_enabled | 本次有效的审批前小测开关 |
| writes_code_before_approval | 本约定是否会在提案审批前写代码；配置组合型也返回 true |

前端约定确认页应明确展示后一个字段。API_VERSION 保持 16，由集成统一升版。策略版本保持 1：新运行冻结明确的 false；已有版本 1 保存值不变，历史省略值沿用原来的 true；无策略的历史协议继续关闭新增策略。恢复不调用 freeze，不改约定哈希。

## 账户错误

规则唯一来源是 `mars/model_errors.py` 的 `account_failure`。模型 HTTP、SSE、自动传输探测、恢复判断与可选外部检索共用它。

| 依据 | 处理 |
| --- | --- |
| HTTP 402 | 账户错误 |
| 429 / 403 等错误的正文含明确账户信号 | 账户错误；不能只凭 429 / 403 判断 |
| 错误码 1113、Arrearage、isv.OUT_OF_SERVICE、insufficient_quota、billing_hard_limit_reached | 账户错误 |
| insufficient quota/balance/credits/funds/resources、billing、arrearage、quota exceeded/exhausted/depleted、账户 disabled/suspended/deactivated/inactive/closed/blocked/locked | 账户错误 |
| 余额不足、欠费、资源包、额度或配额用完/用尽/耗尽/不足/超限/超过/已满、账户或账号停用/禁用/冻结/暂停/封禁/注销 | 账户错误 |
| rate limit、too many requests、并发限额、每秒或每分钟配额，且无明确欠费或账户错误码 | 保留原来的瞬时故障重试；避免将请求速率中的 quota exceeded 误判为余额问题 |
| 单独的 403 access denied | 仍按配置/权限错误处理，不推断欠费 |

1113 来自本次提供的可复现响应。Arrearage 与 isv.OUT_OF_SERVICE 的依据是[服务商错误码文档](https://help.aliyun.com/zh/model-studio/error-code/)。不收录含义不明确的数字码，也不把单独的 quota 单词判为账户错误。

模型抛出 `ModelAccountError(ModelConfigurationError)`，立即结束本次调用；不换备用模型，不进入退避、格式修复、等待探针或后台自动恢复。所有 degraded 入口拒绝该异常；预测、第二代、训练前检查、小测与准备流水线的独立兜底也继续向外抛出。编码网关返回不可重试的 402，内核保留类型继续中断。

同一 LLM 实例记录首个账户异常，并在锁内只发出一次 `model_account_error` 事件。其他并发调用、排队调用和 HTTP 等待在边界检查中结束。事件 `reason`、`model_account_error.json`、`status.task_error` 与 `recovery.explain()` 保留同一段可读说明，包含角色、模型、服务商返回与恢复建议。配置中所有 API key 在说明中脱敏，原始异常链不进入可见 traceback。

研究任务与已有模型配置错误采用相同的 `interrupted` 语义。已完成分析、提案分项、评测与图检查点保留；修复账户或模型配置后通过既有继续入口恢复。恢复节点清除上次账户状态，重新创建的 LLM 不继承本次错误锁存。没有后台任务的直接图调用也可通过 status 看到 `task_state=interrupted` 和 `error_type=ModelAccountError`。

外部检索使用独立的 `SearchAccountError`：同一请求不退避，同一引擎本轮停止后续查询，日志 `cause=account_error` 并保存账户原因。其他引擎与研究原有可选降级语义继续有效。

## 资料选择与运行快照

自动发现的仓内 `README*` 与 `AGENTS.md` 仍出现在资料列表，默认字段为 `automatic=true, optional=true, enabled=false, indexed=false`。用户显式给出的 `context_sources` 文件或目录保持选中；仓库扫描不会覆盖这种显式来源。

```yaml
materials:
  included: [source/README.md]
  excluded: [source/AGENTS.md]
```

included 与 excluded 使用资料列表返回的 path（项目内相对路径，项目外绝对路径），两者冲突时 excluded 优先。资料 PATCH 的既有 `enabled=true` 会写 included 并移除 excluded；关闭或删除会做相反处理，不删除仓内自动发现的文件。

资料正文、索引、执行绑定、项目接入草稿及主控资料读取统一尊重 enabled。旧项目 `repo.context_files` 中的未选文档也会在创建新绑定时过滤，防止旁路进入基线知识。界面的独立预览接口继续允许用户查看未选资料。

已有项目打开即采用新的选择规则；已保存运行只使用 execution.json 冻结的 documents 与 context_files，保持原上下文与哈希。勾选或取消资料只影响之后创建的绑定和新运行。
