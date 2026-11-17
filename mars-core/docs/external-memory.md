# 外部记忆清单

API 13。使用 version 为 1 的 JSON 或 YAML 对象，experiments 与 memories 可分别省略。每个外部实验必须提供 external_id。同一标识和相同内容重复导入会跳过，不同内容报告冲突。一次清单内重复标识直接拒绝。所有条目先验证，再在一个事务内写入。

```yaml
version: 1
experiments:
  - external_id: sample-baseline
    conditions: &protocol
      epoch: external-v1
      protocol:
        steps: 50
        seeds: [1]
        datasets: [set-a]
    change:
      summary: Baseline
      components: [encoder]
      configuration: []
    evaluations:
      - dataset: set-a
        seed: 1
        metrics: {quality: 10}
    number_nature: measured
    completion: {status: completed}
  - external_id: sample-width
    conditions: *protocol
    question:
      text: Does a wider representation improve the result?
      hypothesis: Additional features reduce error under this protocol
      hypothesis_ids: []
    change:
      components: [encoder]
      configuration:
        - {key: width, old: 2, new: 4}
    control:
      baseline_external_id: sample-baseline
    evaluations:
      - dataset: set-a
        seed: 1
        metrics: {quality: 8}
    number_nature: measured
    completion: {status: completed}
    conclusion:
      category: supported
      text: The wider representation improves this result
      scope: 50 steps on set-a
      caveats: [One seed only]
    evidence: []
memories:
  - external_id: sample-note
    kind: insight
    source: external
    content: The configuration was only tested on one dataset
    components: [encoder]
  - external_id: sample-hypothesis
    kind: hypothesis
    source: manual
    content: A smaller update may improve stability
    basis: A local numerical observation
    status: pending
    components: [optimizer]
```

只导数字时可用 metrics 映射及可选 dataset、seed。缺失字段记录为 unknown 或空的未知集合，完成状态和数字性质默认 unknown。禁止把未声明的数字当作实测。也可用实验对象的 results.metrics 汇总，每个指标包含 median、worst，worst_dataset 可缺省为 unknown。

completion.status 支持 completed、incomplete、gate_stopped、crashed、unknown。可选 steps_done 表示实际已执行步数，steps_planned 表示计划步数，均为非负整数，省略或 null 表示未知。steps_planned 为 0 表示全预算。reason 可填写完成原因文字。例如 `completion: {status: incomplete, steps_done: 300, steps_planned: 15200, reason: Budget exhausted}`。

卡片从 completion 的结构化步数字段、conditions.protocol.steps 及 evaluations 中的 budget.steps 读取进度。旧记录中的 completed_steps 继续可读。incomplete、gate_stopped、crashed 分别显示未跑满、门槛中止、崩溃，并显示已知进度。unknown 省略状态标记。缺失步数按未知处理，进度数值仅取结构化字段。

条件指纹由 conditions 确定性计算。显式提供 condition_fingerprint 时程序核对一致性。否定实验必须声明 conditions，并提供 conclusion.scope。独立 refutation 必须提供 condition_fingerprint 和 conclusion.scope，正文最多 80 字。经验正文最多 200 字。来源保留 manual 或 external。

相对差值只通过 control.baseline_external_id 声明的对照计算，程序检查双方条件指纹和逐数据、逐种子成员。差值按正值表示变差。缺少对照时保留原始指标，参数响应表的差值为空。已有标识冲突时使用库内原始对照。

证据使用 evidence 中的 path 与可选 sha256。可读文件会流式计算 SHA-256，已有校验值不一致时拒绝导入。路径和校验值进入记录，文件继续留在原位置。此版本只实现路径引用。大文件不复制，未读取的原始内容不进入报告和仓库。

```bash
mars --project /path/to/project --json memory import /path/to/manifest.yaml --dry-run
mars --project /path/to/project --json memory import /path/to/manifest.yaml
mars --project /path/to/project --json memory query --component encoder
mars --project /path/to/project --json memory assemble proposal
```

Python 接口为 mars.api.import_memory(manifest, dry_run=True, project_root=...)。dry-run 返回 added、skipped、conflicts 与逐项动作。HTTP 使用 POST /api/memory/import。界面入口为“资料 → 记忆 → 导入记忆”，支持上传或填写清单文本、文件路径，先预览后导入。

人工条目使用 write_memory_object(kind,payload,actor,reason)，传 id 时生成更正。讨论来源、metadata、hypothesis_ids 和多部件字段可供后续环节引用。当前没有信任等级字段。
