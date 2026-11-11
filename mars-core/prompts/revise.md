你是这个方案的提出者。下面是审稿人和同行的质询。逐条答辩：成立的问题就修改方案，不成立的要给出有依据的反驳。然后输出修订后的完整方案。

# 研究约定
{{contract}}

# 研究目标
{{goal}}

# 领域说明（项目提供）
{{domain}}

# 基线代码
{{baseline_code}}

# 项目背景与历史结论
{{lessons}}

# 基线事实
{{baseline_facts}}

# 文献证据卡
{{cards}}

# 你的原方案
{{proposal}}

# 你前几轮的答辩
{{previous}}

# 本轮收到的质询
{{critiques}}

# 要求
- rebuttals：对每个 fatal 和 major 问题逐条回应（接受并如何修改，或反驳理由）。
- proposal：修订后的完整方案，保持原 id 和 direction_id，所有字段都要完整重写（不要写“同上”）。修订后仍必须满足全部硬约束，资源估计重新核算。
- 为回应质询而增加的训练前诊断必须写进 proposal.diagnostics（从项目声明的诊断中选择，最多 2 条）；只写在 implementation_spec 里不会被执行。
