# 配置直写与恢复

进化循环在候选工作副本中实现改动。可以完全表达为配置赋值的候选由程序直接写入并提交；需要代码的候选继续使用编码代理。两条路径共用后续范围检查、项目检查、提交、筛选、诊断、复验、改动签名、重复否定检查、记忆采集和实验库。

## 项目与改动声明

旧项目无需迁移。`repo.editable_files` 中的 YAML/YML、JSON、TOML 路径或 glob 声明可编辑配置文件，`editable_config_keys` 声明可赋值的键。点号表示嵌套映射，例如 `options.enabled`；不把点号解释为列表下标或字面键名中的点号。列表可以整体赋值。

项目可以使用可选的 `editable_configs` 进一步按文件限制键，并明确允许新增键。该映射出现且非空时，只允许其中列出的配置文件，每个文件仍须在 `repo.editable_files` 范围内。它只影响候选配置直写，不扩大编码代理文件权限，也不改变 `editable_config_keys` 对评测覆盖与寻优的约束。

```yaml
repo:
  editable_files: [src/model.py, configs/settings.yaml]
editable_config_keys: [rate, options.enabled]
editable_configs:
  configs/settings.yaml:
    keys: [rate, options.enabled, options.extra]
    allow_new_keys: false
```

新提案与 `NextChange` 可以增加以下字段。字段缺省为 null，`requires_code` 缺省为 true，旧检查点保持原来的编码路径。

```json
{"config_change": {
  "requires_code": false,
  "assignments": [{"file": "configs/settings.yaml", "key": "rate", "value": 0.25}]
}}
```

`requires_code=false` 只是一项必要声明。程序只有在所有赋值都通过以下检查且能无损生成完整文件时才选择直写；不会根据“仅配置”一类说明文字选择路径。赋值必须表达本轮的全部变更。

1. 赋值非空，且每项均有 file、key、value；文件为仓内规范相对路径、可编辑配置文件，不含链接或越界。配置键必须在对应白名单中。
2. 每个键路径都存在，除非项目为该文件声明 `allow_new_keys: true`。不允许重复赋值或父子键路径重叠。
3. 已知类型相容：数值、布尔、字符串、列表分别处理，允许 int 与 float 互换，布尔不作为数值。新值必须为有限 JSON 值。未知值、复合映射和无法可靠解析的格式转入编码路径。
4. 旧的 `training_overrides` 单独存在时不能证明无需代码。与直写同时存在时，其中每项必须被配置赋值覆盖，否则转入编码路径。合并候选仍走编码路径。
5. 必须产生实际变更。没有直写检查点而工作副本已有未提交改动时，交给原编码流程继续处理。

确定的错误（空赋值、文件或键越界、未允许的缺失键、类型冲突、重复或无效数值）在动文件前拒绝。程序向提改动的模型返回具体原因，最多重提两次；该计数持久化，不消耗候选轮次。两次仍无效则按既有候选处理失败语义跳过该名额、保留父版本与错误记录，不启动编码代理绕过限制。

## 保留格式与回落

不增加第三方依赖。`mars-core/pyproject.toml` 声明的 PyYAML 已由 `mars-deploy/build/build_bundle.py:requirements` 纳入离线依赖解析；项目依赖未声明可供内核稳定使用的 YAML 往返写入库。不能依赖开发机上碰巧安装的其他格式库。

YAML 采用保留原文的往返方式：PyYAML 解析语法节点位置，程序只替换目标值的字符区间，再解析校验整份文件等于预期对象。未修改部分按 UTF-8 原字节保留，因此注释、键顺序、空白、换行类型、末尾是否有换行均保留。已有引号与布尔大小写尽量沿用；字符串需要转义时使用对应引号的合法表示。列表长度相同时逐个替换元素，保留分隔符及元素间注释。允许新增键时，只在可确定缩进的非空 YAML 块映射末尾插入叶子键，保留原有行。

JSON 的已有标量及等长列表使用相同的节点区间方法，最终以 JSON 解析器校验。TOML 使用 Python 自带解析器检查明确的范围与类型错误，然后明确回落编码代理。以下情况也回落：锚点、别名、显式标签、重复键、非字符串映射键、块字符串、列表长度变化、新增中间映射、JSON 新增键、无法确定布局的新增键、非 UTF-8 文件、无法证明无损的其他语法。不在回落前修改任何文件。

直写完成后照常执行 `checks` 中的 implement 检查，之后的 measure 检查与原流程一致。普通检查失败返回 `ok=false`，错误原文进入实现记录、事件与记忆，不再启动编码代理修复；候选提交保存此次失败配置，评测不启动。这与原编码流程修复耗尽后的实现失败结果一致。检查命令若改写额外文件或配置内容，不能作为合格直写产物提交。

## 产物与幂等恢复

实现结果继续使用 `ok` 与 `turns`，新增 `method=config_direct`、`checks`、`violations`、`assignments`（文件、键、旧值、新值）、`error`、`seconds` 和 `seconds_to_commit`。事件显示“配置直写”。`turns` 为空，不创建编码代理、网关或会话日志。编码路径的 method 为 codingagent。

`seconds_to_commit` 从本次执行取得任务起计时，包含候选准备、验证、写入、项目实现检查与提交，不含后续评测；恢复后的计时为恢复尝试的耗时。它是合成项目上的本机测量，不能作为其他项目检查命令的耗时保证。

写入前，`step2/<家族>/i<轮>/config-write.json` 原子保存任务身份、原 HEAD、每个文件的原文和目标内容。各文件通过同目录临时文件及原子替换写入；中断后只接受当前内容等于原文或目标内容的文件，按绝对赋值补齐剩余写入。遇到额外改动停止并保留文件，不覆盖。项目检查结果在提交前落盘，完成后的实现产物仍写入原有 `implementation.json`。

若在 Git 提交成功、implementation.json 写出之前中断，恢复使用已保存的目标内容与检查结果；原有 `Workspace.commit` 在干净工作副本上返回已有提交，不产生第二次提交。已保存的评测继续使用原评测缓存和实验标识，不重复计入实验。原始补丁哈希与条件指纹照常采集；文件和配置键、新值参与配置意图签名。

## 兼容与版本

没有新增或改变 `mars.api` 的公开调用签名，没有破坏已有产物字段，因此按公开门面的版本规则保持 `API_VERSION=13`。项目 schema_version 仍为 2，新增声明与改动字段均可省略。旧 `execution.json`、任务卡和研究检查点不需要迁移；缺少配置声明或完整赋值时继续编码路径。已进入编码路径的未完成工作副本保持原修复与恢复机制。

卡片进度修正将 `DERIVATION_VERSION` 从 3 提高到 4，沿用派生索引按版本自动重算的机制，原始实验和外部导入记录不改写。内部记录增加 completion.steps_done，并保留 completed_steps 供旧读取者使用；卡片只读 completion.steps_done 与 completion.steps_planned。详见 [实验记忆](memory.md) 与 [外部记忆清单](external-memory.md)。
