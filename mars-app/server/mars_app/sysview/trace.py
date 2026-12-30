"""运行轨迹：把一次运行里的每次模型调用、工具与评测动作排成时间线，
并给出每次调用"从来源到最终提示词"的逐步加工数据。只读。"""
import json
import re
import time
from functools import lru_cache
from pathlib import Path

from mars_app.sysview import context_flow as _cf

# 调用标签 -> (环节节点, 模板)
NODE = [
    ('step1.analyze', 'analyze', 'analyze.md'), ('step1.screen', 'research', 'screen.md'), ('step1.card', 'research', 'card.md'),
    ('step1.refine', 'refine', 'refine.md'), ('step1.propose', 'propose', 'propose.md'),
    ('step1.critique', 'critique', 'critique.md'), ('step1.memory', 'revise', None),
    ('step1.revise', 'revise', 'revise.md'), ('step1.judge', 'judge', 'judge.md'), ('step1.predict', 'judge', None),
    ('coder.', 'coder', 'implement.md'), ('step2.implement', 'coder', None), ('step2.checks', 'checks', None),
    ('step2.screen', 'evaluate', None), ('step2.verify', 'evaluate', None), ('step2.confirm', 'evaluate', None),
    ('evaluation.queue', 'evaluate', None),
    ('step2.prequick', 'evaluate', None), ('step2.decide', 'decide', 'decide.md'), ('step2.change', 'change', None),
    ('step2.user_proposal', 'change', None), ('step2.pretrain', 'pretrain', None), ('step2.diagnostics', 'decide', None),
    ('step1.pretest', 'pretest', None),
    ('insights.distill', 'distill', None),
    ('context.summary', 'ctxsum', None),
    # 主控：运行中的把关调用归主控横栏；研究前的对话、纪要、画图归研究前讨论
    ('director.gate.', 'director', None), ('director.', 'discuss', None),
    # 纪要里的联合提案、实测后的第二代提案，都是提案环节交出的方案
    ('step1.joint_proposal', 'propose', None), ('step1.generation', 'propose', None),
    # 外部调研里程序做的检索、抓取，以及只用本地已有证据的那一步
    ('step1.sources', 'rtools', None), ('step1.fetch', 'rtools', None), ('step1.research', 'research', None),
]


def node_of(tag, role=''):
    """The chart card of a call. Mirrors mars.observability.node_id: a coder-role call is coding whatever its tag."""
    tag = tag or ''
    for prefix, node, tpl in NODE:
        if tag.startswith(prefix):
            return node, tpl
    return ('coder', None) if role == 'coder' else ('other', None)


def source_of(e, context_files=()):
    k, i = e.get('kind', ''), e.get('id', '')
    if k == 'contract':
        return 'contract'
    if k.startswith('memory_library'):
        return 'memlib'
    if k in ('frontier', 'parent_card', 'family_history', 'failed_attempt', 'insight', 'pending_insight'):
        return 'memory'
    if k == 'user_note':
        return 'notes'
    if k == 'skill':
        return 'skills'
    if k == 'literature':
        return 'literature'
    if i.startswith('director:project'):
        return 'project'
    if i.startswith(('director:tool:', 'director:task:')):
        return 'tools'
    if k == 'project_material':
        return 'material'
    if i == 'current_call':
        return None
    if i.startswith('memory'):
        return 'memory'
    if i.startswith(('source:', 'reading:')):
        return 'literature'
    return 'artifacts'


HEAD = re.compile(r'(?m)^\[([a-z_]+|记忆库[^\s\]]*) ([^\]\n]+)\]$')  # 记忆库条目的标题是中文，后面可带状态标记


def _cat(kind, ident):
    if kind == 'contract':
        return '研究目标与约束'
    if kind.startswith(('memory_library', '记忆库')):
        return '记忆库'
    if ident.startswith('director:project'):
        return '项目设置与说明'
    if ident.startswith(('director:tool:', 'director:task:')):
        return '工具与任务说明'
    if kind in ('frontier', 'parent_card', 'family_history', 'failed_attempt', 'insight', 'pending_insight') or ident.startswith('memory:'):
        return '实验记忆'
    if kind == 'user_note':
        return '备注'
    if kind == 'gate_feedback':
        return '把关意见'
    if kind == 'skill':
        return '技能'
    if kind == 'literature':
        return '证据卡'
    if kind == 'project_material':
        return '背景资料'
    if ident.startswith(('source:', 'reading:')):
        return '文献原文'
    if ident == 'current_call':
        return '其他'
    return '收到的产物'


def composition(texts, roles, node):
    """按字数拆分一次调用的提示词：上下文包里每类条目、角色说明、产物格式、修复与重试。"""
    comp, received = {}, []

    def add(k, n):
        if n:
            comp[k] = comp.get(k, 0) + n
    if node == 'coder':
        for i, (t, r) in enumerate(zip(texts, roles)):
            add('实验记忆' if i == 0 else '编码工具系统提示' if r == 'system' else '编码任务' if i == 3 else '日期提醒' if i == 2 else '工具往返', len(t))
        return comp, received
    first = texts[0] if texts else ''
    if HEAD.search(first):
        marks = list(HEAD.finditer(first))
        for k, m in enumerate(marks):
            end = marks[k + 1].start() if k + 1 < len(marks) else len(first)
            cat = _cat(m.group(1), m.group(2))
            add(cat, end - m.start())
            if cat == '收到的产物':
                received.append(dict(id=m.group(2), chars=end - m.start(), text=first[m.end():end].strip()[:4000]))
        rest = texts[1:]
    else:
        rest = texts
    for i, t in enumerate(rest):
        if t.startswith('只输出一个 JSON'):
            add('产物格式', len(t))
        elif i == 0:
            add('角色说明', len(t))
        else:
            add('修复与重试', len(t))
    return comp, received


PID = re.compile(r'"(?:id|proposal_id)":\s*"(P\d\d)"')


def instance(tag, node, texts, output, family):
    """这次调用由哪个实例完成、作用在哪个方案上。"""
    tag = tag or ''
    role = texts[1] if len(texts) > 1 else ''
    out_ids = PID.findall(output or '')
    role_ids = PID.findall(role)
    if family:
        return dict(inst=family, target=family, ikind='route')
    if tag.startswith('step1.propose') and out_ids:
        return dict(inst=out_ids[0], target=out_ids[0], ikind='proposer')
    if tag.startswith('step1.revise') and role_ids:
        return dict(inst=role_ids[0], target=role_ids[0], ikind='proposer')
    if tag.startswith('step1.critique'):
        target = out_ids[0] if out_ids else (role_ids[0] if role_ids else '')
        if tag.endswith('peer') or '.peer' in tag:
            i = role.find('peer 的方案')
            mine = PID.findall(role[i:i + 4000]) if i >= 0 else []
            return dict(inst=mine[0] if mine else '', target=target, ikind='peer')
        return dict(inst='Reviewer', target=target, ikind='reviewer')
    if tag.startswith('step1.judge'):
        return dict(inst='', target='、'.join(sorted(set(out_ids))), ikind='judge')
    return dict(inst='', target='', ikind='')


def _text(m):
    t = m.get('content') or ''
    return '\n'.join(x.get('text', '') for x in t if isinstance(x, dict)) if isinstance(t, list) else t


def _ts(v):
    if isinstance(v, (int, float)):
        return float(v)
    try:
        return time.mktime(time.strptime(str(v)[:19], '%Y-%m-%d %H:%M:%S'))
    except ValueError:
        return 0.0


def runs(project):
    out = []
    for r in sorted((project / 'runs').iterdir() if (project / 'runs').exists() else []):
        f = r / 'llm_calls.jsonl'
        if r.is_dir() and (f.exists() or (r / 'contract.yaml').exists()):     # 刚启动、还没调过模型的研究也列出来
            st = (f if f.exists() else r / 'contract.yaml').stat()
            out.append(dict(name=r.name, size=st.st_size if f.exists() else 0, mtime=st.st_mtime))
    out.sort(key=lambda x: -x['mtime'])
    return out


def _calls(run):
    f = run / 'llm_calls.jsonl'
    try:
        info = f.stat()
    except FileNotFoundError:
        return []
    return _read_calls(f, info.st_size, info.st_mtime_ns, info.st_ino)


@lru_cache(maxsize=2)
def _read_calls(path, size, modified, inode):
    """Share one log between diagram reads without retaining every visited study's prompts."""
    rows = []
    with path.open('rb') as stream:
        for n, line in enumerate(stream):
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if not isinstance(row, dict):
                continue
            if isinstance(row.get('prompt'), str) and not row.get('input_sha256'):
                row['prompt'] = [{'content': row['prompt']}] if row['prompt'] else []
            rows.append((n, row))
    return rows


def is_coder(tag):
    return (tag or '').startswith(('coder.', 'step2.implement'))


def pretest_windows(run, calls):
    """审批前小测的时间段：从该轮评审排序结束到 step1/r*/pretest.json 不再是 running。"""
    wins = []
    judged = sorted(_ts(c.get('ts')) for _, c in calls if (c.get('tag') or '').startswith('step1.judge'))
    for f in sorted((run / 'step1').glob('r*/pretest.json')):
        try:
            status = json.load(open(f, encoding='utf-8')).get('status')
        except (OSError, ValueError):
            continue
        end = f.stat().st_mtime if status != 'running' else float('inf')
        start = max([t for t in judged if t < end] or [0])
        wins.append((start, end))
    return wins


def in_pretest(wins, ts):
    return any(a <= ts <= b for a, b in wins)


def _summary(project, n, c, nxt, wins=(), run=None):
    man = _cf.receipt(project, c, run)
    if c.get('input_sha256') and 'prompt' not in c:
        c = {**c, 'prompt': man.get('messages')}
    node, tpl = node_of(c.get('tag'), c.get('role'))
    coder = is_coder(c.get('tag'))
    if coder and in_pretest(wins, _ts(c.get('ts'))):
        node = 'pretest'
    msgs = [dict(role=m.get('role'), chars=len(_text(m))) for m in c.get('prompt') or []]
    texts = [_text(m) for m in c.get('prompt') or []]
    item = dict(i=n, kind='llm', ts=_ts(c.get('ts')), tag=c.get('tag'), node=node, family=c.get('family') or '',
                iteration=c.get('iteration'), model=c.get('model'), role=c.get('role'), tin=c.get('input_tokens'),
                tout=c.get('output_tokens'), secs=c.get('seconds'), requested=c.get('requested_role'), first=c.get('first_token_s'), ok=bool(c.get('ok', True)),
                out_chars=len(c.get('output') or ''), msgs=msgs, tpl=tpl, coder=coder)
    if not c.get('prompt'):
        item.update(kind='fail', ok=False)
        return item
    pack = dict(collect_skipped=coder)   # 编码智能体不走收集
    if man:
        ents, drop = man.get('entries', []), man.get('dropped', [])
        srcs, kinds, prec, step_own = {}, {}, {'full': 0, 'summary': 0, 'card': 0, 'index': 0}, 0
        for e in ents + drop:
            s = source_of(e)
            if e.get('id') == 'current_call':
                continue
            kind = s if s in ('project', 'tools') and str(e.get('id', '')).startswith('director:') else e['kind']
            kinds[kind] = kinds.get(kind, 0) + 1
        for e in ents:
            s = source_of(e)
            if s:
                srcs[s] = srcs.get(s, 0) + 1
            if e.get('kind') == 'current_evidence' and not str(e.get('id', '')).startswith('memory'):
                step_own += 1
            if e.get('id') != 'current_call' and e.get('precision') in prec:
                prec[e['precision']] += 1
        mem = man.get('memory') or {}
        pack.update(budget=man.get('budget'), used=man.get('tokens'), reserved=man.get('reserved_tokens'),
                    collected=sum(kinds.values()), kinds=kinds, srcs=srcs, prec=prec, dropped=len(drop), step_own=step_own,
                    summ=dict(model=sum(str(e.get('summarizer', '')).startswith('model:') for e in ents + drop),
                              program=sum(e.get('summarizer') == 'program:head' for e in ents + drop),
                              cached=sum(bool(e.get('summary_cached')) for e in ents + drop)),
                    mem=dict(stage=mem.get('stage'), chars=mem.get('chars'), quota=mem.get('quota'),
                             nearest=len(mem.get('nearest') or []), calls=mem.get('model_calls')) if mem else None)
    item['pack'] = pack
    # 渲染与拼消息
    role = role_parts(tpl, texts[1] if len(texts) > 1 else '')
    matched = [k['src'] for k in role['keys'] if k['found'] and k['chars']]
    rsrc = list(dict.fromkeys(['kernel', *matched])) if matched else []
    schema = any(t.startswith('只输出一个 JSON') for t in texts)
    if schema:
        rsrc.append('schema')
    item['render'] = dict(tpl=tpl, keys=[k['key'] for k in role['keys']], sources=rsrc)
    comp, received = composition(texts, [m['role'] for m in msgs], 'coder' if coder else node)
    item.update(instance(c.get('tag'), node, texts, c.get('output'), c.get('family') or ''))
    item['comp'] = comp
    item['received'] = [dict(id=r['id'], chars=r['chars']) for r in received]
    item['schema'] = schema
    item['repair'] = bool(nxt and nxt.get('tag', '').startswith((c.get('tag') or '') + ':repair'))
    item['is_repair'] = ':repair' in (c.get('tag') or '')
    item['system'] = any(m['role'] == 'system' for m in msgs)
    return item


def trace(project, run, since=0):
    calls = _calls(run)
    wins = pretest_windows(run, calls)
    items = []
    for k, (n, c) in enumerate(calls):
        if n < since or 'tag' not in c or not ('prompt' in c or 'ok' in c):
            continue
        nxt = next((x for _, x in calls[k + 1:k + 4] if x.get('tag')), None)
        items.append(_summary(project, n, c, nxt, wins, run))
    # 非模型动作与阶段标记（来自 events.jsonl）
    markers, acts, step2_started = [], [], False
    for f in sorted((run / 'step1').glob('r*/research_log.json')):     # 调研问题在文献记忆里已有答案时不联网，直接复用证据卡
        try:
            rows = json.load(open(f, encoding='utf-8'))
        except (OSError, ValueError):
            continue
        for row in rows if isinstance(rows, list) else []:
            if isinstance(row, dict) and 'reused' in row:
                acts.append(dict(kind='skip', ts=f.stat().st_mtime, node='research', tag='step1.research.reuse', secs=0, ok=True, family='',
                                 label=f"复用文献记忆里的 {row['reused']} 张证据卡，联网检索 {row.get('external_queries', 0)} 次"))
    ev = run / 'events.jsonl'
    if ev.exists():
        for line in open(ev, encoding='utf-8'):
            try:
                e = json.loads(line)
            except ValueError:
                continue
            st = e.get('stage')
            if st == 'step2':
                step2_started = True
            if st in ('graph', 'step1', 'step2'):
                markers.append(dict(ts=_ts(e.get('ts')), text=e.get('message', ''), stage=st))
                if st == 'step2' and e.get('message') == '已导入 Step 1 交接' and isinstance(e.get('proposals'), list):
                    markers[-1]['imported'] = e['proposals']
            elif st == 'activity' and e.get('tag') == 'step1.research.local' and e.get('status') == 'completed':
                acts.append(dict(kind='skip', ts=_ts(e.get('finished') or e.get('ts')), node='research', tag='step1.research.local',
                                 label=e.get('message', '外部调研已关闭，仅使用项目资料'), secs=0, ok=True, family=''))
            elif st == 'pretest':
                ok = bool(e.get('passed'))
                acts.append(dict(kind='pretest', ts=_ts(e.get('ts')), node='pretest', tag='step1.pretest', secs=0, ok=ok,
                                 family=e.get('proposal') or '', act='pretest:' + (e.get('proposal') or ''),
                                 label=f"{e.get('proposal') or ''} {e.get('message', '方案小测完成')}：{'通过' if ok else '未通过'}"))
            elif st == 'activity' and e.get('status') in ('completed', 'failed'):
                tag = e.get('tag') or ''
                msg = e.get('message', '')
                if not tag:     # 当前内核的检查与评测动作不带标签，按消息开头归类
                    if msg.startswith(('检查 ', '构建检查')):
                        tag = 'step2.checks'
                    elif msg.startswith(('预筛', '筛选评测', '多种子确认', '全预算复验', '复验')):
                        tag = 'step2.' + ('prequick' if msg.startswith('预筛') else 'confirm' if msg.startswith('多种子')
                                          else 'verify' if '复验' in msg[:6] else 'screen')
                node, _ = node_of(tag)
                research_tool = tag.startswith(('step1.sources', 'step1.fetch')) or (tag.startswith('tool.') and not step2_started)
                if tag.startswith('tool.') and step2_started:      # Step 2 里模型点名用的只读诊断工具，记在预训练检查名下
                    acts.append(dict(kind='tool', ts=_ts(e.get('finished') or e.get('ts')), node='pretrain', tag=tag, label=msg[:120],
                                     secs=e.get('seconds'), ok=e.get('status') == 'completed', family=e.get('family') or '',
                                     act=e.get('activity_id') or '', err=(e.get('error') or '')[:300]))
                    continue
                coder_tool = not tag and msg.startswith(('读取文件', '写入文件', '修改文件', '执行命令'))
                if node in ('checks', 'evaluate') or research_tool or coder_tool:
                    kind = 'tool' if (research_tool or coder_tool) else ('check' if node == 'checks' else 'eval')
                    acts.append(dict(kind=kind, ts=_ts(e.get('finished') or e.get('ts')),
                                     node='rtools' if research_tool else 'ctools' if coder_tool else node,
                                     tag=tag or 'tool', label=msg[:120], secs=e.get('seconds'), ok=e.get('status') == 'completed',
                                     family=e.get('family') or '', act=e.get('activity_id') or '', err=(e.get('error') or '')[:300]))
    if since == 0:
        items += acts + human(run)
    for x in items:
        x['start'] = x['ts'] - float(x.get('secs') or 0)
    items.sort(key=lambda x: x['ts'])
    used = {}                       # 这次运行里各角色实际用的模型（按调用记录，不看现在的配置）
    for _, c in calls:
        if c.get('role') and c.get('model'):
            used.setdefault(c['role'], {}).setdefault(c['model'], 0)
            used[c['role']][c['model']] += 1
    return dict(run=run.name, total=len(calls), items=items, markers=markers if since == 0 else [],
                last=calls[-1][0] + 1 if calls else 0, models={r: max(m, key=m.get) for r, m in used.items()})


SUMMARY_KEYS = ('summarizer', 'original_chars', 'summary_chars', 'summary_cached', 'summary_error')


def _entry(e, dropped=False):
    out = dict(kind=e.get('kind'), id=e.get('id'), precision='丢弃' if dropped else e.get('precision'), tokens=e.get('tokens'),
               source=e.get('source', ''), src=source_of(e), score=e.get('score'), priority=e.get('priority'))
    out.update({k: e[k] for k in SUMMARY_KEYS if e.get(k) not in (None, '', False)})
    return out


def call_view(project, n, c, man=None):
    """一次调用的完整内容：消息原文、上下文条目清单（来源、精度、谁做的摘要）、预算、输出。c 是调用记录。"""
    m = c.get('context_manifest')
    if man is None:
        man = _cf.receipt(project, c)
    if c.get('input_sha256') and 'prompt' not in c:
        c = {**c, 'prompt': man.get('messages')}
    entries = [_entry(e) for e in man.get('entries', [])] + [_entry(e, True) for e in man.get('dropped', [])]
    texts = [_text(x) for x in c.get('prompt') or []]
    node, tpl = node_of(c.get('tag'), c.get('role'))
    if is_coder(c.get('tag')):
        node = 'coder'
    _, received = composition(texts, [x.get('role') for x in c.get('prompt') or []], node)
    return dict(i=n, tag=c.get('tag'), received=received, messages=[dict(role=x.get('role'), text=_text(x)) for x in c.get('prompt') or []],
                output=(c.get('output') or '')[:20000], entries=entries, manifest=m,
                segments=segments(texts[0] if texts else '', entries) if node != 'coder' else [],
                role=role_parts(tpl, texts[1] if len(texts) > 1 else '') if node != 'coder' else None,
                meta=dict(budget=man.get('budget'), reserved=man.get('reserved_tokens'), used=man.get('tokens'),
                          memory=man.get('memory'), model=c.get('model'), role=c.get('role'), ts=c.get('ts'),
                          tin=c.get('input_tokens'), tout=c.get('output_tokens'), secs=c.get('seconds'),
                          family=c.get('family'), iteration=c.get('iteration')))


def call_messages(run, n):
    for k, c in _calls(run):
        if k == n:
            manifest = _cf.receipt(run.parent.parent, c, run)
            if c.get('input_sha256') and not manifest:
                return None
            return call_view(run.parent.parent, n, c, manifest)
    return None


def live_item(project, n, c):
    """还没返回的一次调用：输入已经存好，按同样的办法算出它的加工数据。"""
    item = _summary(project, n, c, None)
    item.update(kind='llm', live=True, act=c.get('activity_id') or '', ok=True)
    return item


def models():
    """各角色用哪个模型（只取角色与模型名，不读密钥）。"""
    import yaml
    f = _cf.MODELS_FILE
    try:
        if f is None:
            raise OSError
        f = Path(f)
        roles = (yaml.safe_load(f.read_text(encoding='utf-8')) or {}).get('roles', {})
    except (OSError, ValueError):
        roles = {}
    return {k: v.get('model', '') for k, v in roles.items() if isinstance(v, dict)}


def human(run):
    """人的介入点：确认研究约定并启动、选路线进 Step 2、确认结论（来自 approvals.json）。"""
    f = run / 'approvals.json'
    if not f.exists():
        return []
    try:
        data = json.load(open(f, encoding='utf-8'))
    except ValueError:
        return []
    out = []
    for key, a in data.items():
        kind, ans = a.get('kind', key), a.get('answer') if 'answer' in a else a.get('response')
        ts = _ts(a.get('answered') or a.get('created'))
        wait = (ts - _ts(a['created'])) if a.get('created') and a.get('answered') else None
        if ans is None:
            continue
        if kind == 'contract':
            approved = isinstance(ans, dict) and ans.get('approve') is True or ans is True
            c = (a.get('payload') or {}).get('contract') or {}
            out.append(dict(kind='human', node='start', tag='human.start', ts=ts, secs=wait, ok=approved, family='',
                            label=('研究约定已确认：' if approved else '研究约定未获确认：') + (c.get('title') or c.get('id') or ''),
                            detail=dict(objective=c.get('objective', ''), constraints=c.get('constraints', []))))
        elif kind == 'proposals':
            if isinstance(ans, dict):
                decision = ans.get('decision')
                chosen = ans.get('selected', ans.get('approve'))
                if not isinstance(chosen, list):
                    chosen = []
                if decision in ('return', 'stop'):
                    chosen = []
                action = {'pass': '通过', 'stop': '停止', 'return': '退回', 'select': '选定'}.get(decision, '已答复')
            else:
                chosen = ans if isinstance(ans, list) else []
                action = '选定' if chosen else '已答复'
            label = '选定进入 Step 2 的路线：' + '、'.join(chosen) if chosen else '路线审批：' + action
            out.append(dict(kind='human', node='approval', tag='human.approve', ts=ts, secs=wait, ok=True, family='',
                            label=label, selected=chosen))
        elif kind == 'conclusion':
            out.append(dict(kind='human', node='finish', tag='human.conclude', ts=ts, secs=wait, ok=True, family='',
                            label=('结论已退回' if isinstance(ans, dict) and ans.get('decision') == 'return' else
                                   '结论审批已停止' if isinstance(ans, dict) and (ans.get('decision') == 'stop' or ans.get('approve') is False) else '结论已答复')))
    return out


# 占位符 -> 来源（与图上的来源方框同名）
KEY_SOURCE = {
    'contract': 'contract', 'goal': 'contract', 'gates': 'contract', 'constraints': 'contract', 'domain': 'prompts',
    'domain_rules': 'prompts', 'decide_rules': 'prompts', 'metrics': 'project', 'config_scope': 'project', 'editable': 'project',
    'config_keys': 'project', 'checks': 'project', 'baseline_facts': 'baseline', 'baseline_code': 'material', 'kb_excerpts': 'material',
    'background': 'material', 'cards': 'literature', 'lessons': 'memory', 'memory': 'memory', 'user_proposal': 'userprop',
    'notes': 'notes', 'operator_notes': 'notes',
}


def segments(first, entries):
    """资料包（第 1 条消息）按条目标题切开，每段配上清单里的来源、精度、相关度。"""
    by_id = {e['id']: e for e in entries}
    marks = list(HEAD.finditer(first))
    out = []
    for k, mk in enumerate(marks):
        end = marks[k + 1].start() if k + 1 < len(marks) else len(first)
        e = by_id.get(mk.group(2), {})
        out.append(dict(kind=mk.group(1), id=mk.group(2), text=first[mk.end():end].strip()[:12000], chars=end - mk.start(),
                        source=e.get('source', ''), precision=e.get('precision'), score=e.get('score'), tokens=e.get('tokens'), priority=e.get('priority'),
                        src=source_of(dict(kind=mk.group(1), id=mk.group(2))), **{k: e[k] for k in SUMMARY_KEYS if k in e}))
    head = first[:marks[0].start()].strip() if marks else first.strip()
    if head:
        out.insert(0, dict(kind='', id='开头说明', text=head[:4000], chars=len(head), source='', precision=None, score=None, tokens=None, src=None))
    return out


def role_parts(tpl, text):
    """角色说明（第 2 条消息）由哪个模板渲染、每个占位符换成了什么。按模板里占位符前后的原文在实际文本里定位。"""
    if not tpl or not (_cf.KERNEL_PROMPTS / tpl).exists():
        return dict(tpl=None, path=None, keys=[])
    t = (_cf.KERNEL_PROMPTS / tpl).read_text(encoding='utf-8')
    pieces = re.split(r'\{\{(\w+)\}\}', t)
    keys, pos = [], 0
    for j in range(1, len(pieces), 2):
        key, lit = pieces[j], pieces[j - 1]
        nxt = pieces[j + 1] if j + 1 < len(pieces) else ''
        line = lit.strip('\n').split('\n')[-1] if lit.strip() else ''
        start = -1
        if line:
            a = text.find(line, pos)
            if a >= 0:
                start = a + len(line) + (1 if lit.endswith('\n') else 0)
        elif j == 1:
            start = 0
        value, found = '', start >= 0
        if found:
            stop = nxt.strip('\n').split('\n')[0] if nxt.strip() else ''
            b = text.find(stop, start) if stop else -1
            if b < 0:
                b = text.find('\n# ', start)
            if b < 0:
                b = len(text)
            value, pos = text[start:b], b
        keys.append(dict(key=key, src=KEY_SOURCE.get(key, 'artifacts'), found=found,
                         chars=len(value.strip()), preview=value.strip()[:300]))
    return dict(tpl=tpl, path=str(_cf.KERNEL_PROMPTS / tpl), keys=keys)


def _clip(v, n=20000):
    if isinstance(v, str):
        return v if len(v) <= n else v[:n] + f'\n…（共 {len(v)} 字，后面省略）'
    t = json.dumps(v, ensure_ascii=False, indent=1)
    return v if len(t) <= n else _clip(t, n)


def activity(run, act):
    """一个程序动作的完整记录：activity/<id>.json 的输入、输出、报错；小测给方案的小测记录。"""
    if act.startswith('pretest:'):
        pid = act.split(':', 1)[1]
        if not re.fullmatch(r'[A-Za-z0-9_-]+', pid or ''):
            return None
        fs = sorted(run.glob(f'step1/r*/pretests/{pid}.json'), key=lambda f: f.stat().st_mtime)
        if not fs:
            return None
        rec = json.load(open(fs[-1], encoding='utf-8'))
        return dict(kind='pretest', file=str(fs[-1]), record=_clip(rec, 60000))
    if not re.fullmatch(r'activity-[0-9a-f]+', act or ''):
        return None
    f = run / 'activity' / f'{act}.json'
    if not f.exists():
        return None
    d = json.load(open(f, encoding='utf-8'))
    inputs = d.get('inputs')
    if d.get('role') and isinstance(inputs, dict) and inputs.get('context_manifest') and 'messages' not in inputs:
        data = _cf.receipt(run.parent.parent, inputs, run)
        if 'messages' in data:
            inputs['messages'] = data['messages']
    lab = d.get('label')
    return dict(kind='activity', file=str(f), label=lab.get('zh') if isinstance(lab, dict) else lab, status=d.get('status'),
                started=d.get('started'), finished=d.get('finished'), seconds=d.get('seconds'), error=d.get('error'),
                family=d.get('family'), iteration=d.get('iteration'), parent=d.get('parent_activity'), tag=d.get('tag'),
                inputs=_clip(d.get('inputs')), output=_clip(d.get('output')), artifact=d.get('artifact'))
