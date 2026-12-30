你是方案作者。只做一次最小修订，保留原方案可检验的核心差异。先验证质询是否成立，不能照单全收。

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
- rebuttals 逐条回应 fatal / major，合并同因项。每条一句，给出可复算的理由和修改字段。硬冲突无法解决时如实保留。
- fields 只交有改动字段的完整新值，通常 1–3 个。先修会使方案失效的错误，再补最小判别实验。未改时填 {}。不要输出 edits、old、标识、标题或整份方案。
- implementation_spec 只写一条确定的实现路径。用一个边界例核算方程、索引范围与输出形状，核对初始化和允许修改的文件。保留复现所需细节，删除矛盾分支。若成本变化，同步修正资源账。
- 只引用确实支持本步骤的依据。明确论文原结果、项目实测、迁移假设各自的边界。若修正 evidence，用原编号和 how_used，说明能支持什么、仍需测什么。
- falsification 只写一个同输入同预算的最小对照，写清唯一变化、已有可观测量、竞争解释与推翻本案的结果。沿用约定门槛，不增加额外方案或训练轮次。
- 本轮保留机器验收和训练配置，禁止输出 behavior_checks、implementation_claims、training_overrides、config_change。勿编造探针、读数或新门槛。仅确需现有训练前诊断时可给 diagnostics，每项仅含项目原名 name 与一句 question，最多两项。
