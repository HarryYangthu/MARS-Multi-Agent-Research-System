# 模型连接与协议兼容性

在工作台为研究、快速响应和编码角色分别设置服务地址、模型 ID 和凭据。三个角色在配置中对应 `strong`、`fast`、`coder`。将[配置模板](../templates/models.intranet.yaml)中的占位符替换为实际服务参数。非敏感设置保存在 `local/models.yaml`，凭据从进程环境或本机的 `local/models.env` 读取。请勿将真实配置和凭据打入公开发布包。

凭据文件按请求读取，进程环境变量优先。修改后先点“保存配置”，再分别测试角色。每个角色都会检查流式、非流式的文本、JSON 和工具调用。失败项显示上游原始错误，凭据会脱敏。

## 1. 流式输出

| 情况 | 内核怎么做 | 配置 |
|---|---|---|
| 自动选择 | 流式文本和 JSON 都通过时使用流式，否则选择通过这两项的非流式通道。两种通道都失败时标为不可用 | `stream: auto`，缺省值 |
| 网关支持 `stream: true` | `idle_timeout` 限制输出间隔，`timeout` 限制总时长 | `stream: true` |
| 仅非流式可用的部署 | 每次只发一个非流式请求，总时长受 `timeout` 限制，没有静默检测。所以 `timeout` 要按"排队时间加完整生成时间"来设 | `stream: false` |
| CodingAgent（coder） | CodingAgent 总是用流式请求和原生工具调用。`stream: false` 时，本机网关通过 `LLM.chat()` 调用上游，读取同一份能力档案并共用重试与等待逻辑。回答中的文本、工具调用和用量作为 SSE 回放给 CodingAgent。等待期间发送 SSE 注释心跳。上游凭据只保留在内核，代理使用临时本机令牌 | 同上，coder 也写 `stream: false` |
| 网关仅接受单条消息 | 请求不能包含多条用户或系统消息 | 在对应角色设置 `single_user: true`，由内核合并消息 |
| 关闭流式后仍返回 SSE | 响应体使用 `data:` 事件 | `stream: false` 时，内核会解析 JSON 或按顺序合并事件中的正文、思考内容和工具调用。可通过 `check_models` 的 `raw.sse_body_for_non_stream` 查看探测结果 |

协议解析失败时，同一次调用只尝试一次另一种通道。成功后更新能力档案并记录 `transport_changed` 事件。超时、提前断流和 5xx 沿原通道退避重试。

## 2. 思考（thinking）开关

| 部署 | 打开/关闭思考的方式 | models.yaml 写法 |
|---|---|---|
| 支持 `thinking.type` 的模型 | 请求体 `thinking: {type: enabled/disabled}` | `thinking: true/false` |
| 使用聊天模板控制思考的推理服务 | 聊天模板参数 `chat_template_kwargs.enable_thinking` | `extra_body: {chat_template_kwargs: {enable_thinking: true}}` |
| 需要关闭思考的角色 | 模型和网关均支持聊天模板开关时使用 | `extra_body: {chat_template_kwargs: {enable_thinking: false}}` |
| 统一网关 | 可能过滤或拒绝不支持的字段 | 查看 `check_models` 的 `thinking` 项 |
| 始终思考、不能关闭的模型 | 发送 "disabled" 可能会被拒绝 | 不写 `thinking`，不写 `enable_thinking` |

`thinking` 和 `extra_body` 可以同时写，内核会合并。`reasoning_effort` 只有少数部署认，不确定时不要写。

思考内容有三种返回形式，内核都能处理：放在 `reasoning_content` 字段（vLLM 启动时带了 `--reasoning-parser`）；放在 `reasoning` 字段（新版 vLLM，LiteLLM 会映射回 `reasoning_content`）；以 `<think>…</think>` 夹在正文里（没有 reasoning parser，内核用 `strip_thinking` 去掉）。思考也占输出长度，`max_tokens` 不要设得太小，否则结构化输出会在 JSON 写完之前被截断。截断会报告 `finish_reason=length`；完整回复的 JSON 不合规时，内核最多修复两次。

`check_models` 的 `thinking` 项采用基础检查选定的同一调用方式，以同一道题分别测试“不传、`thinking.type=enabled/disabled`、`enable_thinking=true/false`”五种请求。每次移除其他思考开关，保留无关的服务参数，避免互相冲突。

请求成功只表示该请求被接受，不证明开关有效。只有同一参数格式的开启/关闭两项都完整成功，且开启时有可见思考、关闭时没有，才报告 `observed_disabled` 并提供建议；其他情况为 `inconclusive` 或 `not_checked`。一次观察不证明所有输入的内部推理都能关闭。

## 3. JSON 模式与工具调用

- 内核的结构化输出会发 `response_format: {type: json_object}`，然后自己校验，不合格就让模型修复。如果网关拒绝这个参数，在角色里写 `json_mode: false`，校验和修复照常进行。
- coder 必须支持**原生工具调用**。检查会按 index 拼接分片中的函数名和 JSON 参数，允许正文为空；核对 `add(2, 3)` 的参数后真实计算 5，将结果作为 tool 消息回传，并保留上轮实际返回的 `reasoning_content` 和 tool call ID，确认模型返回最终答案 5。`tools.native_tool_call`、`arguments_valid` 和 `round_trip.ok` 分别记录这些阶段。CodingAgent 不能用纯文本的工具协议。
- Step2 传给 CodingAgent 的上下文窗口来自 `LLM.profile("coder")["context_length"]`。角色的 `context_length` 配置优先于探测结果。

## 4. 检查步骤

```bash
python checks/check_models.py              # 双通道六项探针、五次 JSON 和上下文检查，报告保存在 local/checks/models-*.json
python checks/check_models.py --role strong --transport stream --max-tokens 4096  # 明确验证流式强模型
python checks/check_gateway.py             # coder 经本机网关：非流式、流式、流式工具调用、错误令牌
python checks/check_codingagent.py --live        # CodingAgent 在沙箱里经网关完成一次真实编辑
```

前两步失败时，先看报告里的 `error`：401 是 Key 的问题，404 通常是模型 ID 或 `/v1` 路径不对，429 是限流，超时可能是排队太久（调大 `timeout`）。


## 5. 能力档案与角色验收（report_version: 3）

- 网页通过 `mars.api.check_models()` 调内核。部署 CLI 复用同一实现。检查不重试、不降级，也不进入等待状态。
- `probes.stream` 和 `probes.nonstream` 各有 `text`、`json`、`tools`。工具项包含真实执行 `add(2, 3)` 后的结果回传。
- 档案位于 `~/.mars/model_profiles.json`，键由 `[provider, model]` 编码得到。进程间加锁，文件原子替换。
- `context_length` 配置优先。未填时，用填充文本二分测试 8192、32768、131072、200000 档，保存上游报告的输入 Token 数和每次结果。探针使用重复 ASCII 词片，档位表示探针容量分档。
- 在选中的通道上总共执行五次 JSON 请求。档案记录 JSON 成功次数、请求成功率、工具能力、可见思考输出、首字时间和吞吐。非流式首字时间保存为 null。
- JSON 成功至少 4/5 且上下文至少 100000 时为强档，其余为弱档。角色的 `tier: auto | strong | weak` 可在设置页调整。
- 弱档串行提案直到达到数量，大于六个顶层字段的 schema 分成两次输出，决策从程序选项中选择并填写理由，不自主发起寻优。上下文比例为弱档 40%、强档 60%，由 `LLM.context_budget(role)` 提供给后续组装器。
- 可选 `judge` 用于审稿与评分。未配置时保留 strong/fast 评分组合。设置页在缺少 judge 或识别为同厂商时显示“评审与提案为同一厂商”。可通过 provider 的 `vendor` 明确厂商。

## 6. 断流、重试与任务状态接入

- `retry_window_minutes: 30` 是缺省重试时间窗，旧配置缺少该字段时也使用 30 分钟。旧的 `retries` 不再控制模型调用。
- 时间窗耗尽后尝试已配置备用角色。备用成功时记录 `model_fallback`，调用记录带 `status: degraded_completed` 和“降级完成”事件。
- 所有通道都失败时进入等待，每 300 秒发最小探针。探针恢复后重发原始请求，保留其消息、JSON 和工具参数。
- `LLM(..., state_callback=callback)` 的回调签名为 `callback(state: str, details: dict[str, Any]) -> None`，缺省不执行操作。状态为 `waiting_model` 和恢复后的 `running`。`details.waiting_seconds` 为当前 LLM 实例的累计等待秒数，`details.waited_seconds` 为本段等待秒数，并发等待取时间并集。
- worker 中每次创建 LLM（包括重建 Run 和评测子进程）都会重新注入任务状态回调和停止事件。任务状态的 `elapsed_seconds` 只累计运行时间，`waiting_seconds` 单独累计等待区间；多个客户端并发等待取时间并集，恢复和重建不清零。`LLM.waiting_seconds` 提供当前实例的累计值，Step2 编码回合通过此值排除等待时长。
- 编码网关与其他角色共用 `LLM.chat()` 的用量记录，写入项目的 `calls` 表并带任务 ID。重试、等待等事件保留在日志中，不占用量行；旧的 LiteLLM 代理用量回调已删除。
- `LLM.cancel()` 或构造时注入的 `stop_event` 可终止退避和等待。任务层仍负责 worker 进程的停止。
