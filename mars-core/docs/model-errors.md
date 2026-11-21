# 模型配置错误、思考开关与恢复

错误分类统一在 `mars/model_errors.py`，恢复策略使用同一判定。

| 分类 | 判定 | 运行行为 |
| --- | --- | --- |
| 确定性配置错误 | HTTP 400 参数或模型拒绝、401/403 凭据或权限、404 模型不存在，以及其他非瞬时 4xx（含 413/422）；`ContextBudgetExceeded`、`ModelConfigurationError` | 中断运行，保存已经完成的步骤、候选工作区和进度；修正后从检查点继续。禁止步骤重试、自动恢复、服务等待和 `degraded()` 吞错；不切换角色掩盖配置问题。 |
| 账户错误 | `ModelAccountError`；HTTP 402；已确认账户码或账户关键词（余额、账户停用、额度耗尽等） | 同上；保留 `model_account_error` 事件和旧状态字段兼容。429 只有账户语义才属于此类。 |
| 瞬时错误 | 超时、5xx、普通限流 429、408/409/425、连接断开与不完整流 | 保留现有时间窗退避、配置的角色回退与研究检查点恢复；普通研究调用仍可等待服务恢复。 |

普通格式错误仍走有界格式修复。取消和预算耗尽的原有控制语义保留；不把所有 `ValueError` 都认作模型配置错误。自动选择传输时，明确的鉴权、模型或参数拒绝立即中断；明确的 stream 协议拒绝仍允许一次传输兼容切换。

## 始终思考模型

兼容识别集中在 `ALWAYS_THINKING_CODES`、`ALWAYS_THINKING_TEXT` 与 `always_thinking_rejection()`：

- 已知业务码 `1210` 是通用参数错误码，必须同时出现思考相关拒绝语义；单独出现不会触发兼容。
- HTTP 400/422 下，“始终思考”“不支持/不能/无法/不允许关闭或禁用思考”，以及英文 `thinking/reasoning ... always on/enabled`、`cannot be disabled`、`must be enabled`、`not support disabling thinking` 等语义可以触发。
- HTTP 和 SSE 错误使用相同识别，支持 JSON 中文转义。错误码不能被误当 HTTP 状态。

仅当**当前请求实际包含关闭开关**且得到上述明确拒绝，移除关闭开关，同次调用立即重发一次；仍失败则按统一错误分类处理。保留无关参数及输出格式，不做传输或角色降级。关闭开关包括 `thinking: false` / `thinking: {type: disabled}`、`enable_thinking: false` 和 `chat_template_kwargs.enable_thinking: false`，也检查 `extra_body` 内对应开关。后续请求依据能力档案和进程缓存省略关闭开关。兼容重发沿用本次剩余超时。

档案增加 `thinking_policy`：`switchable`（关思考请求被接受）、`always`（明确拒绝关闭）、`unknown`（探测未能确定）。`switchable` 只说明参数被接受，不声称模型内部推理已消失。`thinking_policy_source` 区分 `probe` 和 `rejection`，`thinking_disable_probe` 保存体检探针结果。完整体检使用原有的两类关闭开关对照探针来判定，无需再次重复同一探针；`--skip-thinking` 不运行这组探针，也不伪造结论。轻量 ping 不是完整体检。

正常调用发现拒绝时写入档案并缓存，发出 `thinking_compatibility_retry` 事件。该观察不会把未做完整体检的模型标记为已体检。

## 档案复用与预算预检

档案仍以 `[provider 名, model]` 为键以兼容旧文件，写入时补充规范化 `api_base`。scheme、主机名大小写与末尾 `/` 不影响匹配，路径大小写和不同路径、端口、模型名均严格区分。凭据不写入能力档案。

没有本角色完整体检档案时，可从**相同规范化 api_base + 完全相同模型名**的档案复制能力，provider 别名和凭据变量名不同不要求重复体检。副本的 `reused_from` 记录原 `profile_key`、provider、model、api_base、checked_at；多个来源选择最近体检者。角色显式配置的上下文长度、档位仍优先，不把来源角色的配置值误当实测值。服务端若按账户授予不同模型能力，应使用可区分的端点或重新体检覆盖副本。

旧档案没有端点信息时只在原 provider 下兼容读取，不跨别名推断；端点改变时不沿用已有能力。首次体检或观察写入后带端点，后续可复用。

启动前 `LLM.preflight()` 不请求真实模型。对每个未完整体检的角色生成提示并发出 `model_profile_unchecked`，包括模型名、上下文来源、长度、预算比例和最终 token 预算。运行日志输出可读提示，纯配置/API 预检通过 `preflight_warnings` 和 readiness 的结构化字段提供提示，保持 JSON CLI 输出干净。缺省为 `32768 × 0.4 = 13107`，不据此宣称模型实际只有 32768 上下文。固定内容超预算时给出角色、模型、预算和固定内容 token 估计，建议体检或配置更大上下文；不进入 300 秒等待。token 数遵循现有本地估算规则。

## director 角色回退

`director.ask`、`director.minutes`、`director.plot` 统一交由 `LLM.chat()` 使用 `fallbacks` 中配置的角色回退。删除 ask 隐式切换 fast 和 plot 额外手写的服务重试。成功使用备用角色会发出 `model_fallback`，记录请求角色、实际备用角色、tag、原因与后果；没有配置或备用也不可用时向调用方报错，不以记录摘要冒充本次模型结果。确定性配置错误始终直接中断。

director 属于交互请求，共用有界交互时钟（默认最多 60 秒，外层可进一步缩短），不会进入研究的长时间服务等待。格式校验、可执行参数纠错和事实引用检查仍保留。

## 状态与前端字段

- 并行调用在一个 LLM/运行实例内共用首个确定性错误，锁内只发一次中断事件，后续/在途请求观察同一错误；不重复发降级或重试提示。
- 配置错误事件为 `model_configuration_error`，字段为 `role`、`model`、`reason`、`error`、`error_type`。运行写入 `model_configuration_error.json`；`status` 返回 `task_state=interrupted`、`task_error`、`error_type`，健康信息的 `last_failure.kind=model_configuration`。账户旧事件及 `model_quota` 保留。
- `status.model_profile_warnings` 和项目 readiness 的同名字段列出预检提示。运行的提示保存于 `model_profile_warnings.json`。前端应展示 `reason`，不要把未体检提示渲染成服务等待；详情可显示预算字段。
- 网关错误带 `status`、`message`、`type`、`code`、`retryable`。配置错误（包括本地预算 413）必须 `retryable=false`；编码循环中保存已有工作区与恢复记录后直接抛错。
- 显式恢复会创建新的运行服务实例，重新读取配置/档案并清除旧中断状态。子任务的配置错误类型回传父运行，不当作可跳过的诊断失败。

这些字段均为可选新增项，API_VERSION 保持 16，交由应用集成统一升版；旧运行与旧档案仍可读取。
