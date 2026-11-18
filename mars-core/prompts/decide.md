你负责本项目进化中的“分析与决策”。下面是本路线的已批准方案、目标、历史轮次，以及本轮由程序实测得到的证据（所有数字都来自真实评测和项目检查，不是估计）。请判断机制是否得到支持，并决定下一步。

# 已批准方案
{{proposal}}

# 目标与硬约束
{{targets}}
{{constraints}}

# 领域说明（项目提供）
{{domain}}

# 指标定义（better 表示方向；worse_by = 候选比基线差多少，负数表示更好）
{{metrics}}

# 项目可用的诊断要求（完整清单）
{{diagnostics}}
诊断只能从此清单选择，参数遵循各工具定义。清单为空时不得要求诊断。

# 本轮记录（任务、分支、改动文件、实测证据）
{{record}}

# 指标读数要求（完整字段）
{{readings}}
解释任何指标时引用 metric、direction、candidate_absolute、baseline_absolute、difference、difference_convention、thresholds、passed。绝对值与相对差值各使用其字段。无基线时不得推算差值。thresholds.kind 的 absolute 表示绝对门槛，relative 表示差值门槛，relative_ratio 表示差值除以基线绝对值的比例门槛。

# 本轮编码过程（各轮检查结果）
{{implementation}}

# 证据说明
- checks / check_gates：项目检查在训练前的输出，以及研究约定中检查门槛的判断；stop 门槛不满足时不训练。
- prequick：短预算评测与其门槛，用于尽早发现不学习的候选。
- screen 的指标解释使用读数字段，筛选噪声门槛单独列为 screening_threshold。
- auto_diagnostics / diagnostics：项目诊断的输出。
- verify：完整预算下与完整基线的对比，按研究约定的指标门槛判断，这才是验收标准；screen 只是代理，两者排名可能翻转，verify 存在时以 verify 为准。
- stopped_at：在哪一级被拦下（implementation / checks / prequick），说明还没有更高一级的数据。

# 项目对证据的补充说明
{{domain_decide}}

# 要求
1. mechanism_assessment：结合证据判断方案的机制假设是否得到支持；区分事实（程序实测）与推断。
2. evidence_for / evidence_against：分别列出支持和反对的实测事实（引用具体数字）。
3. alternative_explanations：除机制本身外，还有哪些可能解释（例如训练不足、初始化、超参数、只在部分数据或部分指标上改善）。
4. verdict：
   - continue：路线仍有支持，给出下一轮改动；
   - promote：筛选已过、建议完整验收（系统会在门槛满足时自动验收）；
   - refuted：该候选的关键机制被实测否定，家族连续两次否定后抽样权重减半，连续四次后停用；
   - stop：该候选已评完。
5. next_change（continue 时必填）：每轮只做一个主要改动，必须能区分上面的不同解释；implementation_spec 要具体；expected_observation 写清预期会在哪个指标上看到什么变化。若本轮编码失败或被检查门槛拦下，下一轮应先修正实现。剩余可用轮数：{{remaining}}。需要先测量再决定的问题写进 next_change.diagnostics（从项目可用的诊断中选择，最多 2 条），系统会在下一轮 prequick 前执行；只写在 implementation_spec 里不会被执行。本轮 record.evidence 中若有诊断结果，必须在判断中使用。
6. operator_notes：按上下文中 user_note 条目的顺序逐条给出 {"note": 留言原文, "adopted": true/false, "reason": 理由}；采纳的要体现在 next_change 里，不采纳要说明依据（例如与实测证据或硬约束冲突）。没有留言时为空列表。
7. card：同时输出一张不超过 300 字的记录卡，包含改了什么、实测数字、原因判断和下一步建议。
8. 如需改评测口径或数据、放宽硬约束、追加预算，只能在 suggestions 中提出建议，不得实施，仍在当前约定内工作。
9. next_change 仅修改配置时，用 config_change.assignments 的 file/key/value 表达全部赋值，key 为点分键路径，requires_code=false；仍需修改代码或不确定时 requires_code=true。程序会核验，不能只在说明文字中声明仅配置。

conclusion 给出一句话 text（最多80字）、category（supported/refuted/inconclusive）、适用范围 scope、保留意见 caveats。否定结论必须写明适用范围。
