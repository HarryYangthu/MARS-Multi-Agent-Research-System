"""MARS 上下文加载图：每一步的提示词由哪些来源拼成、在哪段代码里拼、源文件是什么。

由 mars_prompt_editor.py 挂在 /flow 下，只读；改文件回编辑器。
代码位置记函数全名与锚点文字，行号在请求时按 当前内核检出的源码现算（路径相对 mars-core/）。
"""
import hashlib
import json
import re
from pathlib import Path

import yaml

CORE = Path(__file__).resolve().parents[4] / 'mars-core'
KERNEL_PROMPTS = CORE / 'prompts'
MODELS_FILE = None


def configure(core_root, models_file=None):
    """The workbench tells the view where the kernel checkout and the model settings are."""
    global CORE, KERNEL_PROMPTS, MODELS_FILE
    CORE = Path(core_root)
    KERNEL_PROMPTS = CORE / 'prompts'
    MODELS_FILE = models_file

SOURCES = [
    dict(id='contract', title='研究目标与约束', sub='tasks/*.yaml',
         what='一次研究的目标、约束、门限和预算。开跑时冻结成 runs/<运行>/contract.yaml，之后只认冻结的这份。',
         where='以 [contract] 条目必带进 Step 1、生成改动、决策的资料包。角色说明里的"研究约定"标题下写"见上下文条目 contract"，'
               '"研究目标"一行由目标加门限拼成。编码智能体不带这个条目，只收到其中的门限和约束。'),
    dict(id='project', title='项目设置', sub='.mars/project.yaml',
         what='可改文件（repo.editable_files）、可改配置键、指标定义、基线关键文件、背景资料目录、部件表、检查与评测命令。',
         where='可改文件和配置键进提案（config_scope）、生成改动和编码智能体任务，也决定检查门放行什么；'
               '指标定义进角色说明的"指标定义"；context_sources 和 context_files 决定背景资料收哪些文件。'),
    dict(id='prompts', title='项目提示词', sub='domain / implement / decide',
         what='项目自己写的三段说明：领域说明、写代码说明、决策说明。开跑时读入并冻结进 runs/<运行>/execution.json，改文件只影响之后的新运行。',
         where='domain 进分析、提案、质询、修订、评审、决策的"领域说明（项目提供）"；implement 只进编码任务末尾的 Project rules（修复轮不带）；'
               'decide 只进决策。'),
    dict(id='material', title='背景资料', sub='context/ + 码源 README',
         what='三部分：项目包 context/ 下的文件；码源目录里所有 README* 和 AGENTS.md（自动收录，不分新旧，备份件也收）；'
              'project.yaml 的 context_files（基线代码）。切成不超过 1,800 字的块。',
         where='每块作为 [project_material] 进资料包，按与当前问题的相关度排序。角色说明里另有"知识库检索结果"，只列命中块的编号和标题。'
               '编码智能体不带。'),
    dict(id='baseline', title='基线实测', sub='基线上跑检查的结果',
         what='在基线代码上跑一遍项目检查（resource 等）的结果，加上同一份绑定下已有的基线评测读数'
              '（workspace/bindings/<编号>/evals/baseline-*/d*/mars_result.json）。检查结果缓存在 baseline_checks.json。',
         where='进角色说明的"基线事实（程序实测）"。"基线代码"标题下写"见上下文中的项目关键文件条目"，基线代码走背景资料。'),
    dict(id='memlib', title='记忆库', sub='外部记忆库 · 只读导出',
         what='人和智能体共同维护的长期规则与已有结论，放在项目之外的记忆库里。项目在 .mars/project.yaml 的 memory_library 段指向一份导出目录；'
              '开跑时冻结一份副本到 runs/<运行>/memory_library/snapshot.json，这次运行只认这一份。库里分四层：核心卡、阶段包、按需条目、归档。',
         where='核心卡必带；阶段包按当前环节取一份，其中的否定清单必带；按需条目按相关度检索，最多取几条。和工作记忆重复的条目会被去重降级。'
               '运行收尾时把值得入库的候选写到库的"待收"目录，等人复核，不直接改库。'),
    dict(id='memory', title='实验记忆', sub='前沿 · 父版本卡 · 经验',
         what='候选前沿与实验记录（runs/mars.db）、记录卡与方向摘要（runs/memory/memory.sqlite）、提炼出的经验（mars.db 的 insights 表）。',
         where='[frontier] 必带，最多 3 个；生成改动带父版本卡；记忆按环节拼一段文字作为 memory:<阶段> 必带，'
               '字数上限：分析 2,000、提案 1,000、质询与评审 300、编码 500、决策与提炼 4,000。'),
    dict(id='artifacts', title='各步产物', sub='前面环节的输出',
         what='同一次运行里前面环节写下的结果：问题分析、提案、质询、修订、辩论记录、评审排序，Step 2 每条路线的改动记录与读数。'
              '存在 runs/<运行>/step1/r<轮>/ 和 runs/<运行>/step2/ 下。',
         where='分析结果直接嵌进提案的角色说明；提案、质询、修订作为必带条目进下一环节的资料包（角色说明里只放引用）；'
               'Step 2 的记录进决策的 record 与 readings，跑完后变成记录卡回到记忆。'),
    dict(id='notes', title='路线留言', sub='工作台里给路线写的话',
         what='Step 2 里在工作台给某条路线写的留言（工作台叫"留言"），存在 runs/<运行>/step2/<路线>/notes.jsonl；'
              '另有 runs/<运行>/control.json 的 notes 和 runs/<运行>/notes.jsonl 两处不分路线的。只属于这次运行，新运行不会带上。',
         where='还没被回应的留言以 [user_note] 必带进资料包，同时原样放进编码任务的 operator_notes。'
               '决策要逐条回应（采纳与否和理由），回应后记为已读（notes.seen / control.json 的 notes_seen），之后的调用不再带。'),
    dict(id='userprop', title='用户方案', sub='你直接给的方案',
         what='三种入口：细化模式的 runs/<运行>/step1/r0/user_proposal.md；工作台里给 Step 2 追加的方案（control.json 的 proposals）；'
              '只实现模式的 runs/<运行>/implement/spec.md。',
         where='细化模式进 refine 模板的"用户方案"；追加方案先经一次结构化调用变成路线；spec.md 直接作为编码任务。'),
    dict(id='skills', title='技能', sub='.mars/skills/*/SKILL.md',
         what='项目里登记的技能说明，启用与否记在 .mars/skills.json。研究约定里点名的技能必带全文，其余按描述与问题的相关度最多带 2 个。',
         where='以 [skill] 条目进资料包。这两个项目包目前都没有技能目录。'),
    dict(id='literature', title='外部文献', sub='调研后核验过的证据卡',
         what='外部调研的产物，存三处：① runs/<运行>/step1/r<轮>/ 下的检索结果 sources.json、筛选结果、抓下的原文 sources/*.md、核验过的证据卡 cards.json；'
              '② workspace/bindings/<编号>/cache/literature/*.txt，是论文全文缓存，PDF 下载后用 PyMuPDF 转成文字存档，网页用正文抽取，取不到全文时只存标题和摘要；不保存 PDF 本身。'
              '③ 没有单独可检索的"论文库"：全文缓存只按网址复用，不参与检索；证据卡只在本次运行内使用。项目自己的论文要放进 context/（可放 PDF、Word、PPT），作为背景资料检索。',
         where='是否做外部调研由项目设置和研究约定里的开关决定，不是智能体临时判断；打开时，研究负责人在分析里写出调研问题和检索词，系统据此检索。'
               '核验过的证据卡以 [literature] 进同一次运行之后的每次调用（提案、质询、修订、评审、决策）。项目关闭外部调研时，跳过这一环节。'),
    dict(id='inline', title='代码里写死的提示词', sub='没有模板文件的说明',
         what='一部分说明不在任何 .md 文件里，直接写在内核代码中：生成下一步改动、经验提炼、用户方案结构化、各种格式修复与重试、'
              '诊断工具清单说明、关闭外部调研时追加的一句、编码任务末尾追加的几行等。改它们要改内核代码。',
         where='和模板一样成为角色说明的一部分，或作为追加的一条消息。下面"代码位置"逐条列出，点开看原文。'),
    dict(id='schema', title='产物格式定义', sub='mars/schemas.py',
         what='每个环节要求产物的 JSON 结构（Pydantic 模型）。字段说明（description）会原样出现在提示词里，本身也是一种指令，'
              '例如提案的 implementation_spec 写的是"concrete spec for the editable files"。',
         where='每次结构化调用的最后一条消息："只输出一个 JSON 对象……JSON 必须符合下面的 JSON Schema"，后面接整份 Schema。'),
    dict(id='ctool', title='编码工具提示词', sub='编码工具自带，MARS 不写',
         what='外部编码工具（ZCode）自带的一段系统提示词，规定它怎么读写文件、跑命令、汇报。不在 MARS 仓库里，项目和内核都改不了。',
         where='只出现在编码 Agent 的请求里，是其中的 system 消息；MARS 的网关原样转发，只在它前面插入一条记忆。其他环节没有 system 消息。'),
    dict(id='kernel', title='内核角色模板', sub='mars-core/prompts/*.md',
         what='MARS 内核给每个角色写的说明，所有项目共用。少数环节（生成改动、经验提炼、用户方案结构化）没有模板，说明直接写在代码里。',
         where='把 {{占位符}} 原样替换后，成为每次调用的第二段（角色说明）。项目提示词、指标、基线实测、检索结果都嵌在里面。'),
]

STEP1 = [
    dict(id='analyze', title='问题分析', sub='研究负责人', tags=['step1.analyze'], tpl=['analyze.md']),
    dict(id='research', title='外部调研', sub='筛选 · 读文献做卡', tags=['step1.screen', 'step1.card'], tpl=['screen.md', 'card.md']),
    dict(id='refine', title='方案细化', sub='用户给方案时代替提案', tags=['step1.refine'], tpl=['refine.md']),
    dict(id='propose', title='独立提案', sub='多个提案人', tags=['step1.propose'], tpl=['propose.md']),
    dict(id='critique', title='质询', sub='审稿人 + 同行', tags=['step1.critique'], tpl=['critique.md']),
    dict(id='revise', title='修订', sub='含格式修复', tags=['step1.revise'], tpl=['revise.md']),
    dict(id='judge', title='评判', sub='强模型 + 快模型', tags=['step1.judge'], tpl=['judge.md']),
    dict(id='pretest', title='小测', sub='审批前逐个方案实现并预筛', tags=['step1.pretest'], tpl=[]),
]
STEP2 = [
    dict(id='coder', title='编码智能体', sub='改文件、跑检查', tags=['coder.'], tpl=['implement.md', 'repair.md']),
    dict(id='checks', title='检查门', sub='scope · resource', tags=['step2.checks'], tpl=[]),
    dict(id='pretrain', title='预训练检查', sub='描述 · 一致性', tags=['step2.pretrain'], tpl=[]),
    dict(id='evaluate', title='评测', sub='按研究约定执行评测', tags=[], tpl=[]),
    dict(id='decide', title='决策', sub='继续 · 换路 · 停止', tags=['step2.decide'], tpl=['decide.md']),
    dict(id='change', title='生成下一步改动', sub='决策没给出时', tags=['step2.change'], tpl=[]),
    dict(id='distill', title='记忆整理', sub='每 5 轮与运行结束', tags=['insights.distill'], tpl=[]),
]

WHAT = {
    'refine': ('细化模式下不做独立提案，把你写的方案整理成标准方案，再按细化流程交给审批。',
               '角色说明与分析相同的部分之外，多了"用户方案"全文。'),
    'analyze': ('读问题、基线和历史，写出基线理解、瓶颈、调研问题和方向。',
                '角色说明依次是：研究约定（指向条目）、研究目标、领域说明、指标定义、基线代码（指向条目）、项目背景、基线事实、'
                '知识库检索结果（18 条编号）、上一轮进化反馈、要求。'),
    'research': ('按分析给出的检索词查文献，先筛选，再读原文做证据卡并核验引用。不开外部调研时整段跳过。',
                 '筛选只看到标题列表，摘要作为资料包条目；做卡时原文作为资料包条目。核验过的卡之后作为 [literature] 进每次调用。'),
    'propose': ('几个提案人各自独立提方案，互相看不到。',
                '比分析多了：问题分析结果、方向、可改范围（可改文件与配置键）、知识库检索结果（10 条）。'),
    'critique': ('每个方案分别由审稿人和同行质询，轮数由研究预算和质询结果决定。',
                 '待质询的方案全文作为必带条目进资料包，角色说明里只放引用；另有前几轮质询与答辩、同轮其他方案概览、审查清单。'),
    'revise': ('提案人按质询修订；补丁对不上就整字段替换，产物格式不对就把原输出和报错接在后面重试。',
               '原方案和收到的质询作为必带条目进资料包。'),
    'judge': ('先预测：对每个修订后的方案单独调一次模型，预测它相对基线的指标变化（10/50/90% 分位），预测写进记忆，事后和实测对照。再评判：强、快两个模型独立给每个方案打分，排序后交接；人工审批模式下停下来等你选，AI 接管模式下直接按排序交接。',
              '每个方案连同辩论记录打成一个必带条目；不带基线代码。'),
    'coder': ('编码工具在隔离的代码副本里改文件、跑检查。',
              '编码工具自带一段系统提示词（项目改不了）。MARS 给它的任务由 implement 模板渲染：本轮任务（含路线留言）、'
              '可改文件、可改配置键、门限、约束、检查命令，最后接项目写代码说明。它不带研究约定和背景资料，'
              '每次请求前只插入记忆索引和编码阶段记忆（500 字）。越界改动会被自动还原；失败时用 repair 模板开新会话重试，修复轮不再带写代码说明。'),
    'checks': ('不调用模型。scope 检查改动有没有越界，resource 算资源并和门限比。',
               '编码时的结果进修复说明；候选的结果进决策的读数；基线上的结果进 Step 1 的"基线事实"。'),
    'evaluate': ('不调用模型。跑训练评测，取回各采集的读数。',
                 '读数进决策的 readings，也写进候选记录卡，之后以记忆和父版本卡的形式回到上下文。'),
    'decide': ('看实测读数，决定继续改、换路线还是停，并写出下一项改动。',
               '角色说明含当前方案全文、门限与约束、本轮记录与读数、可用诊断、剩余轮数、领域说明和项目决策说明；'
               '每条路线留言都要回应。'),
    'change': ('决策没有给出下一项改动时，由这一步单独生成。',
               '说明是代码里写死的一句话，加上可改文件、可改配置键、当前方案引用和父版本读数；资料包里有父版本卡和路线留言。'),
    'distill': ('不调用模型。每 5 轮、路线停用、运行结束时由程序整理记忆（记录卡、方向摘要、索引），原来的模型提炼已并入记忆模块。',
                '整理结果以记忆文字和父版本卡的形式进之后的调用。'),
    'pretest': ('审批前对每个方案做一次小测：用编码智能体实现、跑检查和预筛评测，结果写进 step1/r<轮>/pretest.json。项目未开小测时跳过。',
                '小测结果进审批页的候选表；小测失败的方案会被标出。'),
    'pretrain': ('训练前的两项快模型检查。描述检查：本轮改动与这条路线以前的改动用词相似度超过 0.55 时，问快模型两者是否实质不同。'
                 '一致性检查：检查结果与声明的实测值先由程序比对，过了再问快模型代码改动是否实现了说明里的规格。快模型不可用时按程序规则判定。',
                 '一致性不过时，带着原因让编码智能体修复（标签 step2.pretrain.repair）；描述检查不过时退回重提改动。'),
}
for _n in STEP1 + STEP2:
    _n['what'], _n['where'] = WHAT.get(_n['id'], ('', ''))

PACKER = dict(id='packer', title='上下文打包', sub='必带 → 按相关度 → 全文/卡片/索引',
              what='每次调用前把来源整理成条目：先放必带的（研究约定、前沿、父版本卡、路线留言、本步点名的条目、记忆文字），'
                   '其余按与当前问题的相关度排序依次放入；预算不够时从全文降为卡片、再降为一行索引，仍放不下就丢弃。'
                   '放了什么、丢了什么写进 runs/<运行>/context/<编号>.json。',
              where='预算 = 模型上下文长度 × 0.6（弱模型 × 0.4）。每次调用的预算和条目选择见该次上下文清单。'
                    '最终每次调用 = ① 资料包（第一条消息）+ ② 角色说明 + ③ 产物格式（JSON Schema），全部是 user 消息，MARS 不写 system 消息。')

APPROVAL = dict(id='approval', title='路线审批', sub='选路线进 Step 2',
                what='按当前运行的把关配置选择路线或退回提案。',
                where='把关记录保存决定、意见与选中路线。退回意见随返工任务提供给对应环节。')

# 节点 -> [(说明, 文件, 函数全名, 锚点文字)]：行号在请求时按当前源码算，内核改动后不会漂移
HOW = {
    'contract': [('开跑时冻结研究约定', 'mars/project.py', 'prepare_run', ''), ('作为必带条目进资料包', 'mars/context.py', 'collect', 'entries = ['), ('研究目标一行的拼法', 'mars/step1.py', 'goal', ''), ('角色说明里的研究约定指向条目', 'mars/step1.py', '_common_context', '"contract":'), ('门限与约束进编码任务', 'mars/step2.py', 'Evolver._implement', 'prompt = render(')],
    'project': [('可改文件取 repo.editable_files', 'mars/project.py', 'inspect', 'patterns = repo.get("editable_files")'), ('读入三份项目提示词', 'mars/project.py', 'inspect', 'prompts = {}'), ('进编码任务', 'mars/step2.py', 'Evolver._implement', 'prompt = render(')],
    'prompts': [('读入（只认这三个键）', 'mars/project.py', 'inspect', 'prompts = {}'), ('冻结进运行', 'mars/project.py', 'inspect', '"prompts": prompts,'), ('domain 进 Step 1 角色说明', 'mars/step1.py', '_common_context', '"domain": cfg["prompts"].get("domain") or "（项目未提供领域说明，请依据基线代码、背景资料与研究约定理解问题）",'), ('implement 进编码任务', 'mars/step2.py', 'Evolver._implement', 'domain_rules=cfg["prompts"].get("implement") or "（项目未提供编码规则）",'), ('decide 进决策', 'mars/step2.py', 'Evolver._decide', 'prompt = render(')],
    'material': [('收录码源里的 README* 与 AGENTS.md', 'mars/materials.py', 'listing', ''), ('背景资料文件清单', 'mars/workspace.py', 'Workspace.knowledge_files', ''), ('开跑时建知识库', 'mars/run.py', 'Run.refresh_kb', ''), ('作为条目进资料包', 'mars/context.py', 'collect', 'if run:'), ('角色说明里的检索结果只列编号', 'mars/step1.py', '_kb_excerpts', '')],
    'baseline': [('基线事实', 'mars/step1.py', 'baseline_facts', ''), ('拼入基线读数', 'mars/readings.py', 'baseline_facts', ''), ('在基线上跑检查并缓存', 'mars/workspace.py', 'Workspace.baseline_facts', ''), ('基线代码指向关键文件条目', 'mars/step1.py', '_common_context', '"baseline_code":')],
    'memory': [('候选与实验条目', 'mars/context.py', 'collect', 'candidates = ['), ('前沿', 'mars/context.py', 'collect', 'entries.append('), ('经验', 'mars/context.py', 'collect', 'for insight in store.rows("insights", limit=10000):'), ('按环节拼记忆文字', 'mars/context.py', 'prepare_call', "if not tag.startswith('director.') and not request.get('fixed_only'):"), ('各环节字数上限', 'mars_memory/assembly.py', '', 'DEFAULT_QUOTAS = {'), ('各环节记忆内容', 'mars_memory/assembly.py', 'assemble', '')],
    'notes': [('写入研究级备注', 'mars/api.py', 'research_note', ''), ('写入路线级备注', 'mars/api.py', 'add_route_note', ''), ('作为必带条目进资料包', 'mars/context.py', 'collect', 'if run:'), ('放进编码任务', 'mars/step2.py', 'Evolver._task', ''), ('标记已读', 'mars/step2.py', 'Evolver._decide', 'self.run.path(f"step2/{route[\'id\']}/notes.seen").write_text(')],
    'skills': [('读取技能', 'mars/skills.py', 'Skills.discover', ''), ('作为条目进资料包', 'mars/context.py', 'collect', 'from mars.skills import context_items')],
    'literature': [('检索', 'mars/research.py', 'Library.search', ''), ('核验引用', 'mars/research.py', 'quote_found', ''), ('作为条目进资料包', 'mars/context.py', 'collect', 'from mars.api import review_contract')],
    'kernel': [('读模板并替换占位符', 'mars/run.py', 'render', '')],
    'inline': [('生成下一步改动', 'mars/step2.py', 'Evolver._task', 'from mars_memory.workflow import transfer, options as memory_options'), ('记忆整理（原经验提炼）', 'mars/insights.py', 'distill', ''), ('用户方案结构化', 'mars/step2.py', 'Evolver.round', 'requests = controls.get("proposals", [])'), ('修订补丁失败后改整字段替换', 'mars/step1.py', 'debate.revise_tracked', '局部补丁无法应用'), ('记忆核对后的修订', 'mars/step1.py', 'judge', 'replacement = optional('), ('改动格式修复', 'mars/step2.py', 'Evolver._configuration_plan', 'corrected = structured('), ('训练前修复', 'mars/step2.py', 'Evolver._prepare', 'corrected = structured('), ('训练前描述与一致性检查', 'mars/pretrain.py', 'fast_check', ''), ('诊断修复', 'mars/diagnostics.py', 'validate_task', "tag='step2.diagnostics.repair',"), ('诊断工具清单说明', 'mars/diagnostics.py', 'instruction', ''), ('弱模型决策拆成两步', 'mars/step2.py', 'Evolver._weak_decision', ''), ('产物格式说明', 'mars/llm.py', 'LLM._structured', 'instruction = ('), ('格式不对时的重试说明', 'mars/llm.py', 'LLM._structured', 'context = ""'), ('弱模型拆成两次调用', 'mars/llm.py', 'LLM.structured', 'if self.profile(role)["tier"] == "weak" and len(fields) > 6:'), ('先写草稿再展开', 'mars/context.py', 'structured', 'draft_then_expand'), ('分析的"上一轮反馈"', 'mars/graph.py', 'node_restart', ''), ('关闭外部调研时追加的一句', 'mars/step1.py', 'analyze', 'if not external:'), ('编码任务末尾追加的引用与提醒', 'mars/step2.py', 'Evolver._implement', "task_ref, _ = transfer(self.run, 'coding_task', task)"), ('编码任务末尾的可改文件', 'mars/coder.py', 'ZCode.run_turn', "result = await self.session.send(message + '\\nEditable files: ' + json.dumps(editable_files), timeout=timeout)")],
    'schema': [('全部输出结构', 'mars/schemas.py', '', ''), ('把 Schema 接在最后一条消息', 'mars/llm.py', 'LLM._structured', 'instruction = (')],
    'artifacts': [('前一环节产物转成必带条目', 'mars_memory/artifacts.py', 'store', ''), ('条目的拼法', 'mars_memory/workflow.py', 'transfer', ''), ('决策读数', 'mars/step2.py', 'Evolver._readings', '')],
    'userprop': [('细化模式读 user_proposal.md', 'mars/graph.py', 'node_refine', 'revised = step1.structure_user_proposal(run, run.path("step1/r0/user_proposal.md").read_text(encoding="utf-8"))'), ('refine 调用', 'mars/step1.py', 'structure_user_proposal', ''), ('追加方案结构化', 'mars/step2.py', 'Evolver.round', 'requests = controls.get("proposals", [])'), ('只实现模式读 spec.md', 'mars/worker.py', '_implementation', 'target = run.path("implement/spec.md")')],
    'refine': [('调用', 'mars/step1.py', 'structure_user_proposal', '')],
    'packer': [('每次调用前打包', 'mars/context.py', 'prepare_call', ''), ('排序、降级、丢弃', 'mars/context.py', 'assemble', ''), ('预算比例', 'mars/model_profiles.py', 'effective_profile', '"context_budget_ratio": 0.6 if tier == "strong" else 0.4,'), ('超预算时把长段落移进条目', 'mars/context.py', '_sections', ''), ('写清单', 'mars/context.py', 'prepare_call', 'result["entries"].insert('), ('末尾追加产物格式', 'mars/llm.py', 'LLM._structured', 'instruction = ('), ('格式不对时重试', 'mars/llm.py', 'LLM._structured', 'context = ""')],
    'analyze': [('调用', 'mars/step1.py', 'analyze', '')],
    'research': [('筛选', 'mars/step1.py', 'research', 'screening = Screening.model_validate('), ('读文献做卡', 'mars/step1.py', 'research.read', 'card = structured(')],
    'propose': [('调用', 'mars/step1.py', 'propose.one', '')],
    'critique': [('调用', 'mars/step1.py', 'debate.critique', '')],
    'revise': [('调用', 'mars/step1.py', 'debate.revise', '')],
    'judge': [('评判前逐个方案预测结果', 'mars/predictions.py', '', "tag='step1.predict'"), ('调用', 'mars/step1.py', 'judge', 'proposals = [r["proposal"] for r in revised]')],
    'coder': [('渲染编码任务', 'mars/step2.py', 'Evolver._implement', 'prompt = render('), ('任务内容', 'mars/step2.py', 'Evolver._task', ''), ('修复轮', 'mars/step2.py', 'Evolver._implement.session_loop', 'message = render('), ('编码工具每次请求的上下文', 'mars/gateway.py', 'LocalGateway.start.Handler.do_POST.call', ''), ('发送给编码工具', 'mars/codingagent.py', 'CodingAgentSession.send', 'await self.call('), ('权限与可读路径', 'mars/codingagent.py', 'PermissionPolicy', '')],
    'checks': [('编码后跑检查', 'mars/step2.py', 'Evolver._implement.session_loop', 'reverted = self._revert_out_of_scope(workdir)'), ('基线检查', 'mars/workspace.py', 'Workspace.baseline_facts', '')],
    'decide': [('调用', 'mars/step2.py', 'Evolver._decide', ''), ('读数', 'mars/step2.py', 'Evolver._readings', ''), ('可用诊断清单', 'mars/diagnostics.py', 'catalog', '')],
    'change': [('写死的说明与调用', 'mars/step2.py', 'Evolver._task', 'from mars_memory.workflow import transfer, options as memory_options')],
    'distill': [('调用', 'mars/insights.py', 'distill', ''), ('记忆整理（不调模型）', 'mars/insights.py', 'distill', '')],
}

# 节点之外的代码位置：上下文流水线各环节、图上没有说明条目的节点（页面从 /api/flow 的 extra 读）
EXTRA = {
    'discuss': [('一轮讨论（Director 回答）', 'mars/discussions.py', 'turn', ''), ('总结会话需求', 'mars/discussions.py', 'draft', ''),
                ('确认会话需求', 'mars/discussions.py', 'confirm', ''), ('研究启动后分析', 'mars/step1.py', 'analyze', ''),
                ('Director 问答与起草约定', 'mars/director.py', 'ask', ''), ('确认后写成任务文件', 'mars/director.py', 'confirm', '')],
    'collect': [('收集', 'mars/context.py', 'collect', '')],
    'memory': [('拼记忆', 'mars/context.py', 'prepare_call', "if not tag.startswith('director.') and not request.get('fixed_only'):"),
               ('各阶段内容', 'mars_memory/assembly.py', 'assemble', ''), ('字数上限', 'mars_memory/assembly.py', '', 'DEFAULT_QUOTAS = {')],
    'own': [('加入', 'mars/context.py', 'prepare_call', 'if not coding and not request.get("fixed_only"):'),
            ('前一环节产物转条目', 'mars_memory/artifacts.py', 'store', '')],
    'budget': [('预算比例', 'mars/model_profiles.py', 'effective_profile', '"context_budget_ratio"'),
               ('预留', 'mars/context.py', 'prepare_call', 'budget = llm.context_budget(role)')],
    'rank': [('排序与降级', 'mars/context.py', 'assemble', ''), ('写清单', 'mars/context.py', 'prepare_call', 'result["entries"].insert('),
             ('超预算时移段', 'mars/context.py', '_sections', '')],
    'render': [('渲染', 'mars/run.py', 'render', ''), ('Step 1 占位符取值', 'mars/step1.py', '_common_context', '')],
    'assemble': [('插入资料包', 'mars/context.py', 'prepare_call', 'packed = list(messages)'),
                 ('追加产物格式', 'mars/llm.py', 'LLM._structured', 'instruction = (')],
    'model': [('发送', 'mars/llm.py', 'LLM.chat', ''), ('记录', 'mars/llm.py', 'LLM.chat', 'self._log(')],
    'check': [('校验与重试', 'mars/llm.py', 'LLM._structured', 'context = ""')],
    'start': [('确认研究约定', 'mars/api.py', '_validate_approval', ''), ('研究约定节点', 'mars/graph.py', 'node_contract', '')],
    'rtools': [('检索', 'mars/research.py', 'Library.search', ''), ('核验引用', 'mars/research.py', 'quote_found', '')],
    'ctools': [('权限与命令白名单', 'mars/codingagent.py', 'PermissionPolicy', ''), ('越界改动还原', 'mars/step2.py', '', 'if not self.kernel.editable(path, workdir)')],
    'finish': [('结束审批', 'mars/graph.py', 'node_finish', '')],
    'pretest': [('小测入口', 'mars/graph.py', 'node_step1', 'from mars import pretest'), ('逐个方案小测', 'mars/pretest.py', 'one', ''),
                ('全部方案', 'mars/pretest.py', 'run_all', '')],
    'pretrain': [('快模型检查', 'mars/pretrain.py', 'fast_check', ''), ('描述检查', 'mars/pretrain.py', '', "'step2.pretrain.description'"),
                 ('一致性检查', 'mars/pretrain.py', '', "'step2.pretrain.consistency'"), ('训练前修复', 'mars/step2.py', 'Evolver._prepare', 'corrected = structured(')],
    'orchestrator': [('状态机', 'mars/graph.py', 'build', '')],
    'director': [('Director', 'mars/director.py', '', 'def ask'),
                 ('会话上下文：轮数、字数、新对话', 'mars/director.py', '', 'def dialogue_settings'),
                 ('按问题带记忆库卡片', 'mars/memory_library.py', '', 'def _dialogue_cards'),
                 ('按名称打开记忆库条目正文', 'mars/memory_library.py', '', 'def read_entry')],
}

_SRC = {}


def _defs(path):
    """文件里每个函数与类的全名 -> (起始行, 结束行)，按文件修改时间缓存。"""
    import ast
    st = path.stat().st_mtime
    if _SRC.get(path, (None,))[0] != st:
        text = path.read_text(encoding='utf-8')
        out = {}

        def walk(node, prefix):
            for c in ast.iter_child_nodes(node):
                if isinstance(c, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    name = prefix + c.name
                    out.setdefault(name, (c.lineno, c.end_lineno))
                    walk(c, name + '.')
                else:
                    walk(c, prefix)
        walk(ast.parse(text), '')
        _SRC[path] = (st, text.splitlines(), out)
    return _SRC[path][1], _SRC[path][2]


def locate(file, symbol, anchor=''):
    """按当前内核源码定位：函数全名内找锚点文字，没有锚点就取函数定义行。找不到返回 None。"""
    path = CORE / file
    try:
        lines, defs = _defs(path)
    except (OSError, SyntaxError):
        return None
    if symbol:
        if symbol not in defs:
            return None
        a, b = defs[symbol]
    else:
        a, b = 1, len(lines)
    if not anchor:
        return a
    return next((i + 1 for i in range(a - 1, b) if anchor in lines[i]), None)


def resolved(items):
    return [(t, str(CORE / f), locate(f, s, a), s) for t, f, s, a in items]


RESTRICT = re.compile(r'只写|只用|只改|只能|只准|只有|不写新代码|不得|不准|不要|不可|禁止|不允许|不增加|'
                      r'configuration-only|exactly one file|Only these paths|Do not touch')
TOPIC = re.compile(r'代码|配置|键|文件|结构|架构|组件|部件|components|级数|位宽|可改|改动|范围|config|code|file|scope|key|paths')


def flags(text):
    """限制改动范围的语句：既有限制词，又说的是文件、键、结构这类改动范围（与编辑器同一标准）。"""
    return [dict(line=i, text=line.strip()[:200]) for i, line in enumerate(text.split('\n'), 1)
            if RESTRICT.search(line) and TOPIC.search(line)]


def _read(p):
    try:
        return Path(p).read_text(encoding='utf-8')
    except (OSError, UnicodeDecodeError):
        return None


def _calls(run):
    from mars_app.sysview import trace

    return [row for _, row in trace._calls(run)]


def has_input(row):
    return bool(row.get('prompt') or row.get('input_sha256'))


def receipt(project, row, run=None):
    """Load one requested receipt. Keep the run-wide line index free of hydrated prompts."""
    if not row.get('context_manifest'):
        return {}
    try:
        path = (project / row['context_manifest']).resolve()
        if path.suffix != '.json' or not path.is_relative_to(project.resolve()) or '.private' in path.parts:
            return {}
        if run is not None and path.parent != run.resolve() / 'context':
            return {}
        data = json.loads(path.read_text(encoding='utf-8'))
        if not isinstance(data, dict):
            return {}
        if row.get('input_sha256'):
            encoded = json.dumps(data['messages'], ensure_ascii=False, sort_keys=True).encode()
            if hashlib.sha256(encoded).hexdigest() != row['input_sha256']:
                return {}
        return data
    except (OSError, ValueError, KeyError, TypeError):
        return {}


def _material(project, run):
    """运行实际收进背景资料的文档：开跑时冻结在 runs/<运行>/execution.json 的 binding.documents。"""
    ex = run / 'execution.json'
    if ex.exists():
        try:
            return [d['source'] for d in json.load(open(ex, encoding='utf-8'))['binding'].get('documents', [])]
        except (ValueError, KeyError):
            pass
    return []


def _listing(project):
    """用内核自己的收录逻辑列出下一次运行会收进背景资料的文件。"""
    return None      # the workbench reaches the kernel only through mars.api


def files_of(node_id, project, run, writable):
    declaration = project / '.mars/project.yaml'
    cfg = (yaml.safe_load(declaration.read_text(encoding='utf-8')) or {}) if declaration.is_file() else {}
    binding = cfg.get('repo') or {}
    repo = project / binding['path'] if binding.get('path') else None
    prompts = cfg.get('prompts') or {}
    out = []

    def add(p, note=''):
        p = Path(p)
        body = _read(p) if p.suffix in ('.md', '.yaml', '.yml') else None
        out.append(dict(path=str(p), note=note, exists=p.exists(), editable=str(p) in writable,
                        flags=len(flags(body)) if body else 0))
    if node_id == 'contract':
        for t in sorted((project / 'tasks').glob('*.yaml')):
            add(t, '任务文件')
        if (run / 'contract.yaml').is_file():
            add(run / 'contract.yaml', f'运行 {run.name} 冻结的那份')
    elif node_id == 'project':
        add(project / '.mars/project.yaml')
    elif node_id == 'prompts':
        for k, v in prompts.items():
            add(project / v, {'domain': '领域说明', 'implement': '写代码说明', 'decide': '决策说明'}.get(k, k))
    elif node_id == 'material':
        listed = _listing(project)
        if listed is None:          # 内核取不到时退回运行冻结的那份
            listed = [dict(path=p, automatic='/context/' not in p, enabled=True) for p in _material(project, run)]
        for m in listed:
            p = m['path'] if m['path'].startswith('/') else str(project / m['path'])
            note = '码源里自动收录' if m['automatic'] else '项目包背景资料'
            add(p, note if m['enabled'] else note + '，已停用')
        for f in (binding.get('context_files') or []) if repo else ():
            add(repo / f, '基线代码（context_files）')
    elif node_id == 'baseline':
        add(project / '.mars/pack/checks.py', '检查脚本，基线实测由它算出')
        for b in sorted((project / 'workspace/bindings').glob('*/baseline_checks.json')):
            add(b, '基线检查结果缓存')
        for b in sorted((project / 'workspace/bindings').glob('*/evals/baseline-*/d*/mars_result.json')):
            add(b, '基线评测读数')
    elif node_id == 'memory':
        add(project / 'runs/mars.db', '候选、实验、经验（数据库）')
        add(project / 'runs/memory/memory.sqlite', '记录卡与方向摘要（数据库）')
    elif node_id == 'notes':
        add(run / 'control.json', '研究级备注（notes）')
        for n in [run / 'notes.jsonl'] + sorted(run.glob('step2/*/notes.jsonl')):
            if n.exists():
                add(n, '备注')
    elif node_id == 'skills':
        add(project / '.mars/skills.json', '启用清单')
        for sk in sorted((project / '.mars/skills').glob('*/SKILL.md')):
            add(sk)
    elif node_id == 'literature':
        for r in sorted(run.glob('step1/r*')):
            for name, note in (('sources.json', '检索结果'), ('screening.json', '筛选结果'), ('cards.json', '核验过的证据卡')):
                if (r / name).exists():
                    add(r / name, f'{r.name} {note}')
            for src in sorted((r / 'sources').glob('*.md')):
                add(src, f'{r.name} 抓取的原文')
        for t in sorted((project / 'workspace/bindings').glob('*/cache/literature/*.txt'))[:40]:
            add(t, '全文缓存（PDF 已转文字）')
    elif node_id == 'artifacts':
        for r in sorted(run.glob('step1/r*')):
            for a in sorted(r.glob('*.json')) + sorted(r.glob('*.md')):
                add(a, f'Step 1 {r.name}')
        for a in sorted(run.glob('step2/*.json')):
            add(a, 'Step 2')
        for a in sorted(run.glob('step2/*/*.json')):
            add(a, f'Step 2 路线 {a.parent.name}')
    elif node_id == 'userprop':
        add(run / 'step1/r0/user_proposal.md', '细化模式')
        add(run / 'control.json', '追加方案（proposals）')
        add(run / 'implement/spec.md', '只实现模式')
    elif node_id == 'schema':
        add(CORE / 'mars/schemas.py', '全部输出结构')
    elif node_id == 'kernel':
        for k in sorted(KERNEL_PROMPTS.glob('*.md')):
            add(k)
    elif node_id == 'checks':
        add(project / '.mars/pack/checks.py')
    elif node_id == 'evaluate':
        add(project / '.mars/pack/evaluate.py')
    else:
        step = next((s for s in STEP1 + STEP2 if s['id'] == node_id), None)
        if step:
            for t in step['tpl']:
                add(KERNEL_PROMPTS / t, '内核角色模板')
            if node_id == 'coder':
                if prompts.get('implement'):
                    add(project / prompts['implement'], '项目写代码说明')
                for e in (binding.get('editable_files') or []) if repo else ():
                    add(repo / e, '可改文件（编码工具在代码副本里自己读）')
                if repo and (repo / 'AGENTS.md').exists():
                    add(repo / 'AGENTS.md', '代码副本里的 AGENTS.md')
            if node_id == 'decide' and prompts.get('decide'):
                add(project / prompts['decide'], '项目决策说明')
            if node_id == 'decide':
                add(project / '.mars/project.yaml', 'diagnostics 段：可用诊断')
            if node_id in ('analyze', 'refine', 'propose', 'critique', 'revise', 'judge', 'decide') and prompts.get('domain'):
                add(project / prompts['domain'], '项目领域说明')
    return out


def flow(project, run, writable, *, archived=False):
    stats = {}
    for c in _calls(run):
        if not c.get('tag') or not ('prompt' in c or 'ok' in c):
            continue
        s = stats.setdefault(c['tag'], dict(n=0, logged=0, tokens=0, model=c.get('model')))
        s['n'] += 1
        s['logged'] += int(has_input(c))
        s['tokens'] = max(s['tokens'], c.get('input_tokens') or 0)
    order = ['contract', 'project', 'prompts', 'kernel', 'inline', 'schema', 'ctool', 'memlib',
             'material', 'baseline', 'memory', 'artifacts', 'notes', 'userprop', 'skills', 'literature']
    cat = {k: ('说明' if i < 7 else '资料') for i, k in enumerate(order)}
    nodes = []
    for group, items in (('source', sorted(SOURCES, key=lambda x: order.index(x['id']))), ('step1', STEP1), ('step2', STEP2), ('packer', [PACKER]), ('approval', [APPROVAL])):
        for it in items:
            present = sorted(t for t in stats if any(t.startswith(p) for p in it.get('tags', [])))
            nodes.append(dict(it, group=group, cat=cat.get(it['id'], ''), how=resolved(HOW.get(it['id'], [])),
                              files=[] if archived else files_of(it['id'], project, run, writable), tags=present,
                              calls=sum(stats[t]['n'] for t in present)))
    return dict(run=run.name, core=str(CORE) + '/', nodes=nodes, stats=stats, extra={k: resolved(v) for k, v in EXTRA.items()})


def discussion_of(run):
    """这次运行开跑前的研究前讨论：按冻结约定里的 discussion_id 找 runs/discussions/<id>。"""
    try:
        ident = (yaml.safe_load((run / 'contract.yaml').read_text(encoding='utf-8')) or {}).get('discussion_id')
    except Exception:
        ident = None
    if not ident or '/' in str(ident) or '..' in str(ident):
        return dict(run=run.name, id=None)
    folder = run.parent / 'discussions' / str(ident)
    if not (folder / 'state.json').is_file():
        return dict(run=run.name, id=ident, missing=True)
    state = json.load(open(folder / 'state.json', encoding='utf-8'))
    turns = []
    if (folder / 'turns.jsonl').is_file():
        for line in open(folder / 'turns.jsonl', encoding='utf-8'):
            try:
                turns.append(json.loads(line))
            except ValueError:
                pass
    return dict(run=run.name, id=ident, folder=str(folder), status=state.get('status'), created=state.get('created'),
                minutes=state.get('minutes'), turns=turns[-60:], total=len(turns))


def memory_library_of(run):
    """这次运行冻结的记忆库版本和实际送进模型的条目（读 runs/<运行>/memory_library/snapshot.json 与 context/*.json）。"""
    snap_path = run / 'memory_library' / 'snapshot.json'
    try:
        snap = json.load(open(snap_path, encoding='utf-8'))
    except (OSError, ValueError):
        snap = None
        # 主控对话没有整次运行的冻结记录，每次调用的上下文文件里各带一份：取最近一次的。
        for f in sorted((run / 'context').glob('*.json'), key=lambda p: p.stat().st_mtime, reverse=True):
            try:
                snap = json.load(open(f, encoding='utf-8')).get('memory_library')
            except (OSError, ValueError):
                continue
            if isinstance(snap, dict):
                snap_path = f
                break
        if not isinstance(snap, dict):
            return dict(run=run.name, configured=False, snapshot=None)
    man = snap.get('manifest') if isinstance(snap.get('manifest'), dict) else snap
    used = {}
    for f in (run / 'context').glob('*.json'):
        try:
            doc = json.load(open(f, encoding='utf-8'))
        except (OSError, ValueError):
            continue
        for e in doc.get('entries', []):
            if not str(e.get('kind', '')).startswith('memory_library') or e.get('precision') == 'dropped':
                continue
            key = e.get('entry_id') or e.get('id')
            row = used.setdefault(key, dict(id=key, title=e.get('title') or '', status=e.get('status'), confidence=e.get('confidence'),
                                            tier=e.get('tier'), kind=e.get('kind'), path=e.get('path') or '', calls=0, precisions={}))
            row['calls'] += 1
            row['precisions'][e.get('precision') or ''] = row['precisions'].get(e.get('precision') or '', 0) + 1
    wb = None
    try:
        wb = json.load(open(run / 'memory_library' / 'writeback.json', encoding='utf-8'))
    except (OSError, ValueError):
        pass
    return dict(run=run.name, configured=bool(snap.get('configured')), snapshot=str(snap_path), counts=man.get('counts'), task=man.get('task'),
                total_hash=man.get('total_hash'), exported_at=man.get('exported_at'), errors=snap.get('errors') or [],
                used=sorted(used.values(), key=lambda r: -r['calls']),
                writeback=len((wb or {}).get('candidates', [])) if wb else None)


PRODUCT_FILES = {
    'analysis': ['step1/r*/analysis.json'], 'cards': ['step1/r*/cards.json'], 'proposals': ['step1/r*/proposals.json'],
    'critiques': ['step1/r*/critiques*.json'], 'revisions': ['step1/r*/revisions*.json'],
    'ranking': ['step1/r*/predictions.json', 'step1/r*/judgements.json', 'step1/r*/ranking.json'],
    'pretestres': ['step1/r*/pretest.json', 'step1/r*/pretests/*.json'], 'handoff': ['step1/r*/handoff.json', 'step1/r*/handoff.md'],
    'diff': ['step2/*/i*/implementation.json', 'step2/*/i*/diff.json'], 'pretrainres': ['step2/*/i*/pretrain.json'],
    'readings': ['step2/*/i*/measurement.json'], 'decision': ['step2/*/i*/record.json'],
    'insights': ['insights/*.json'], 'nextchange': ['step2/*/i*/task.json'], 'report': ['report.md', 'result.json'],
}


def product_files(run, pid):
    """某个产物在这次运行里实际写下的文件（只列存在的）。"""
    files = []
    for pattern in PRODUCT_FILES.get(pid, []):
        for f in sorted(run.glob(pattern)):
            if f.is_file():
                files.append(dict(path=str(f), size=f.stat().st_size, saved=f.stat().st_mtime))
    return dict(files=files, known=pid in PRODUCT_FILES)


def research_questions_of(run):
    """分析产出的调研问题，以及外部调研对每个问题实际做了什么（只读运行记录）。"""
    rounds = sorted((run / 'step1').glob('r*/analysis.json'))
    if not rounds:
        return dict(found=False, questions=[])
    d = rounds[-1].parent

    def load(name, default):
        try:
            return json.loads((d / name).read_text(encoding='utf-8'))
        except Exception:
            return default

    analysis, cards = load('analysis.json', {}), load('cards.json', [])
    log, search = load('research_log.json', []), load('search_log.json', [])
    status = load('research_status.json', {})
    by_q = {}
    for c in cards if isinstance(cards, list) else []:
        for qid in c.get('question_ids') or [c.get('question_id')]:
            by_q.setdefault(qid, []).append(dict(id=c.get('id'), title=c.get('title'), url=c.get('url'),
                                                 reused=bool(c.get('reused')), verified=c.get('verified')))
    qs = []
    for q in analysis.get('research_questions') or []:
        qs.append(dict(id=q.get('id'), question=q.get('question'), why=q.get('why'),
                       paper_queries=q.get('paper_queries') or [], web_queries=q.get('web_queries') or [],
                       cards=by_q.get(q.get('id'), [])))
    first = log[0] if isinstance(log, list) and log and isinstance(log[0], dict) else {}
    return dict(found=True, round=d.name, file=str(d / 'analysis.json'), questions=qs, cards=len(cards) if isinstance(cards, list) else 0,
                reused=first.get('reused'), external_queries=first.get('external_queries'),
                searched=len(search) if isinstance(search, list) else 0, local_only=bool(status.get('local_only')),
                reason=status.get('reason') or '')


def used_files(run, source):
    """这次运行里，某个来源实际进过提示词的文件：按上下文清单（context/*.json）和调用标签统计。"""
    from mars_app.sysview import trace as mars_trace
    project, files = run.parent.parent, {}
    if source == 'kernel':
        for _, c in mars_trace._calls(run):
            tpl = mars_trace.node_of(c.get('tag'))[1] if has_input(c) else None
            if tpl:
                row = files.setdefault(str(KERNEL_PROMPTS / tpl), dict(entries=0, calls=0))
                row['calls'] += 1
    else:
        for f in (run / 'context').glob('*.json'):
            try:
                man = json.load(open(f, encoding='utf-8'))
            except (OSError, ValueError):
                continue
            seen = set()
            for e in man.get('entries', []):
                path = (e.get('source') or '').split('#')[0]
                if e.get('id') == 'current_call' or not path or mars_trace.source_of(e) != source:
                    continue
                full = path if path.startswith(('/', 'http://', 'https://')) else str(project / path)
                row = files.setdefault(full, dict(entries=0, calls=0))
                row['entries'] += 1
                if full not in seen:
                    seen.add(full)
                    row['calls'] += 1
    def state(p):          # 网址和没有扩展名的记录编号不是文件，不判"在不在"
        if p.startswith('http') or (not Path(p).suffix and not Path(p).exists()):
            return None
        return Path(p).exists()
    rows = [dict(path=p, exists=state(p), **v) for p, v in files.items()]
    return dict(run=run.name, source=source, files=sorted(rows, key=lambda r: (-r['calls'], r['path'])))


def call_detail(run, tag):
    """某类调用的一次实际输入：每段消息、资料包清单。"""
    if tag.startswith('src:'):     # 某次运行实际用的来源文件：src:<运行名>:contract
        _, name, what = tag.split(':', 2)
        chosen = run.parent / name
        if not name or '/' in name or '..' in name or not chosen.is_dir():
            return None
        if what == 'discuss':
            return discussion_of(chosen)
        if what == 'memlib':
            return memory_library_of(chosen)
        if what == 'rq':
            return research_questions_of(chosen)
        if what.startswith('prod-'):
            return product_files(chosen, what[5:])
        if what != 'contract':
            return used_files(chosen, what)
        frozen = chosen / 'contract.yaml'
        body = _read(frozen) or ''
        try:
            ident = (yaml.safe_load(body) or {}).get('id')
        except Exception:
            ident = None
        task, others = None, []
        for t in sorted((run.parent.parent / 'tasks').glob('*.yaml')):
            try:
                same = ident and (yaml.safe_load(t.read_text(encoding='utf-8')) or {}).get('id') == ident
            except Exception:
                same = False
            if same and task is None:
                task = str(t)
            else:
                others.append(str(t))
        added, changed, saved = [], [], None
        if task:
            try:
                mine, got = yaml.safe_load(Path(task).read_text(encoding='utf-8')) or {}, yaml.safe_load(body) or {}
                added = [k for k in got if k not in mine]
                changed = [k for k in mine if k in got and mine[k] != got[k]]
                saved = Path(task).stat().st_mtime
            except Exception:
                pass
        return dict(run=name, frozen=str(frozen), content=body, task=task, others=others, added=added, changed=changed,
                    task_saved=saved, frozen_at=frozen.stat().st_mtime if frozen.exists() else None)
    if tag.startswith('act:'):     # 程序动作：act:<运行名>:<activity id 或 pretest:方案>（借这个路由，8799 不用重启）
        from mars_app.sysview import trace as mars_trace
        _, name, act = tag.split(':', 2)
        if not name or '/' in name or '..' in name or not (run.parent / name).is_dir():
            return None
        return mars_trace.activity(run.parent / name, act)
    project = run.parent.parent
    c = next((c for c in _calls(run) if c.get('tag') == tag and has_input(c)), None)   # 失败的调用不记输入
    if not c:
        return None
    msgs = []
    man = receipt(project, c, run)
    for m in c.get('prompt', man.get('messages', [])):
        t = m.get('content') or ''
        if isinstance(t, list):
            t = '\n'.join(x.get('text', '') for x in t if isinstance(x, dict))
        msgs.append(dict(role=m['role'], text=t))
    entries = []
    if man.get('entries'):
        entries = [dict(kind=e['kind'], id=e['id'], precision=e.get('precision'), source=e.get('source', ''), tokens=e.get('tokens'))
                   for e in man['entries']]
        entries += [dict(kind=e.get('kind'), id=e.get('id'), precision='丢弃', source=e.get('source', ''), tokens=e.get('tokens'))
                    for e in man.get('dropped', [])]
    return dict(tag=tag, model=c.get('model'), input_tokens=c.get('input_tokens'), messages=msgs, entries=entries,
                manifest=c.get('context_manifest'))


def db_text(path, limit=40):
    """只读打开数据库，列出每张表的行数和最近若干行，供查看。"""
    import sqlite3
    con = sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True)
    try:
        out = []
        tables = [r[0] for r in con.execute("select name from sqlite_master where type='table' order by name")]
        for t in tables:
            n = con.execute(f'select count(*) from "{t}"').fetchone()[0]
            out.append(f'## 表 {t}（{n} 行）')
            if not n:
                continue
            cur = con.execute(f'select * from "{t}" order by rowid desc limit {limit}')
            cols = [d[0] for d in cur.description]
            for row in cur.fetchall():
                out.append(json.dumps(dict(zip(cols, [str(v)[:600] if v is not None else None for v in row])), ensure_ascii=False))
            out.append('')
        return '\n'.join(out)
    finally:
        con.close()
