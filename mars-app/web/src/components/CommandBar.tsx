import { DatasetPicker } from './Datasets';
import { setup, type Dataset } from '../projectSetup';
import { formatNumber, formatDuration } from '../format';
import { publicText } from '../vocabulary';
import type { RunSummary } from '../api';
import { ActivityStream } from './ActivityStream';
import { OnboardingTask } from './ProjectReadiness';
import { Fragment, createContext, useContext, useEffect, useMemo, useRef, useState, type ReactNode, type PointerEvent as ReactPointerEvent } from 'react';
import ReactMarkdown from 'react-markdown';
import remarkGfm from 'remark-gfm';
import { commands, reports, type CommandRecord, type CommandResult, type ControlPlan, type Estimate, type TaskPlan } from '../commandClient';
import { useProjects, readLocal, writeLocal } from '../projects';
import { useT } from '../prefs';
import { ChartView } from './ChartView';
import { ContractCard, ExternalPapers, ResearchAccess } from './ResearchContract';
import { ErrorNote, errorText } from './ui';
import { useExecutionEnvironment, ExecutionEnvironmentPicker } from './ExecutionEnvironment';
import { api, type Artifact, type Task, type DiscussionState, type ResearchContract } from '../api';
import { Discussion, MinutesReview, useMinutes } from './Discussion';
import { workbench } from '../workbench';
import { TaskBadge, TaskIdentity, TaskFailure } from './TaskBadge';
import { usePreparedChart } from '../usePreparedChart';
import type { ChartSpec } from '../workbench';
import { OperationProgress } from './OperationProgress';
import { taskStepLabel } from '../experimentTable';

function ToolFigure({ id, spec }: { id: string; spec: ChartSpec }) {
  const { data, error, loading } = usePreparedChart(spec);
  return <div className="stack">{error && <ErrorNote error={error} />}{data && <ChartView data={data} figureId={id} height={280} />}
    {loading && <OperationProgress title={spec.title} stage="取数" />}
    <a href={`#/figures/${id}`}>{data?.title || spec.title}</a></div>;
}

function AnalysisArtifacts({ files }: { files: string[] }) {
  const [items, setItems] = useState<Artifact[]>([]);
  const [error, setError] = useState('');
  const key = files.join('\n');
  useEffect(() => { let active = true;
    api.artifacts().then((rows) => { if (active) setItems(rows.filter((row) => files.includes(row.relative_path))); },
      (e: Error) => { if (active) setError(e.message); });
    return () => { active = false; };
  }, [key]);
  return <div className="stack">{error && <ErrorNote error={error} />}{items.map((item) => <div key={item.id}>
    {item.kind === 'fig' && <img className="artifact-image" src={api.artifactUrl(item.id)} alt={item.title} />}
    <a href={`#/files?artifact=${item.id}`}>{item.title}</a> <a download href={api.artifactUrl(item.id)}>{(item.extension ?? '').slice(1).toUpperCase()}</a>
  </div>)}</div>;
}

const Selection = createContext<{ selected: string[]; setSelected: (ids: string[]) => void }>({ selected: [], setSelected: () => {} });
export function CommandProvider({ children }: { children: ReactNode }) {
  const [selected, setSelected] = useState<string[]>([]);
  const value = useMemo(() => ({ selected, setSelected }), [selected]);
  return <Selection.Provider value={value}>{children}</Selection.Provider>;
}
export function useCommandObjects(ids: string[]) {
  const { setSelected } = useContext(Selection);
  useEffect(() => { setSelected(ids); return () => setSelected([]); }, [ids, setSelected]);
}

export function EstimateValue({ value }: { value: number | Estimate }) {
  const t = useT();
  if (value == null) return <span>—</span>;
  if (typeof value === 'number') return <span>{formatNumber(value)}</span>;
  return <dl className="kv estimate-value">
    {Object.entries(value).filter(([key]) => !['basis', 'assumptions', 'range', 'display'].includes(key)).map(([key, val]) => <div key={key}><dt>{t(key === 'value' ? '数值' : key.replaceAll('_', ' '))}</dt><dd><ToolOutput value={val} /></dd></div>)}
    <div><dt>{t('依据')}</dt><dd>{value.basis}</dd></div><div><dt>{t('假设')}</dt><dd>{(value.assumptions ?? []).join(' · ') || '—'}</dd></div><div><dt>{t('范围')}</dt><dd>{Array.isArray(value.range) ? `[${value.range.map((item) => typeof item === 'number' ? formatNumber(item) : String(item)).join(',')}]` : <ToolOutput value={value.range} />}</dd></div>
  </dl>;
}
export function ToolOutput({ value }: { value: unknown }) {
  const t = useT();
  if (value == null) return null;
  if (typeof value === 'boolean') return <span>{t(value ? '通过' : '未通过')}</span>;
  if (Array.isArray(value)) return <div className="stack">{value.map((item, i) => <ToolOutput key={i} value={item} />)}</div>;
  if (typeof value !== 'object') return <span>{typeof value === 'number' ? formatNumber(value) : String(value)}</span>;
  const obj = value as Record<string, unknown>;
  if (obj.statistics) {
    const display = obj.display as { summary?: import('../prefs').Label } | undefined;
    const stats = obj.statistics as { n?: number; pearson?: number; spearman?: number };
    return <div className="stack correlation-result"><p className="statistics-summary">{display?.summary ? t(display.summary) : `${stats.n ?? '—'} ${t('对样本')} · Pearson ${formatNumber(stats.pearson) ?? '—'} · Spearman ${formatNumber(stats.spearman) ?? '—'}`}</p><ToolOutput value={obj.saved_figures} /></div>;
  }
  if (obj.artifact_dir && Array.isArray(obj.files)) return <AnalysisArtifacts files={obj.files as string[]} />;
  if ('basis' in obj && 'assumptions' in obj && 'range' in obj) return <EstimateValue value={obj as Estimate} />;
  if (obj.report_id) return <div className="actions"><a href={`#/reports/${obj.report_id}`}>{t('报告')}</a><a download href={reports.exportUrl(String(obj.report_id), String(obj.format))}>{String(obj.format).toUpperCase()}</a></div>;
  if (obj.id && obj.spec) return <ToolFigure key={String(obj.id)} id={String(obj.id)} spec={obj.spec as ChartSpec} />;
  if (obj.id && obj.metrics) return <article className="card"><a href={`#/experiments?id=${encodeURIComponent(String(obj.id))}`}>{String(obj.id).slice(0, 8)}</a><ToolOutput value={obj.metrics} /></article>;
  if (obj.action) {
    const args = obj.args as { text?: string; title?: string; experiments?: string[] } | undefined;
    return <div className="stack"><AnswerText text={args?.text || args?.title || ''} /><div className="actions">{args?.experiments?.map((id) => <a key={id} href={`#/experiments?id=${encodeURIComponent(id)}`}>{id.slice(0, 8)}</a>)}</div>{obj.figure_id ? <a href={`#/figures/${obj.figure_id}`}>{t('图表')}</a> : null}<ToolOutput value={obj.output} /></div>;
  }
  const labels: Record<string, string> = { ok: '状态', passed: '通过', result: '结果', output: '结果', metrics: '指标', checks: '检查', cells: '评测结果', datasets: '数据集', seed: '种子', steps: '评测步数', evaluations: '评测次数', summary: '摘要', title: '标题', error: '错误', files: '文件', saved_figures: '图表', path: '路径' };
  return <dl className="kv tool-values">{Object.entries(obj).filter(([key]) => !['spec', 'data', 'figures', 'path', 'log_path', 'artifact_dir', 'display', 'job_id', 'task_id', 'candidate_id', 'run_id', 'id'].includes(key)).map(([key, item]) => <div key={key}><dt>{t(labels[key] ?? key.split('.').at(-1)!.replaceAll('_', ' '))}</dt><dd><ToolOutput value={typeof item === 'boolean' ? t(item ? '通过' : '未通过') : key === 'error' && typeof item === 'string' ? errorText(item) : item} /></dd></div>)}</dl>;
}

function AnswerText({ text }: { text: string }) {
  return <div className="markdown"><ReactMarkdown remarkPlugins={[remarkGfm]}>{publicText(text)}</ReactMarkdown></div>;
}

export function CommandApproval({ id, result, studyId, onDone }: { id: string; result: CommandResult; studyId?: string; onDone: () => void }) {
  const t = useT();
  const [contract, setContract] = useState(result.args);
  const [name, setName] = useState(studyId || `research-${id.replace('job-', '')}`);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const execution = useExecutionEnvironment();
  const confirm = async () => {
    if (busy) return;
    setBusy(true); setError('');
    try {
      const started = await commands.confirm(id, result.action === 'research' ? { contract, name, environment: execution.environment } : {});
      onDone();
      if (result.action === 'research' && typeof started?.params?.run_id === 'string') window.location.hash = '#/runs/' + encodeURIComponent(started.params.run_id);
    }
    catch (e) { setError((e as Error).message); }
    finally { setBusy(false); }
  };
  return <div className="stack">{error && <ErrorNote error={error} />}
    {result.action === 'task' && result.confirmation && <TaskConfirmation plan={result.confirmation} disabled={busy} onConfirm={confirm} />}
    {result.action === 'control' && result.control && <ControlConfirmation plan={result.control} disabled={busy} onConfirm={confirm} />}
    {result.action === 'research' && <><ContractCard contract={contract} onChange={setContract} disabled={busy} />
      <label>{t('运行 id')}<input readOnly={Boolean(studyId)} value={name} onChange={(e) => setName(e.target.value)} /></label><ExecutionEnvironmentPicker selection={execution} disabled={busy} />
      <button type="button" className="primary" disabled={busy || !name || !execution.ready} onClick={confirm}>Start</button></>}
  </div>;
}
const CONTROLS: Record<string, { name: string; effect: string; stops?: boolean }> = {
  continue_study: { name: '继续当前研究', effect: '保留已有产物，从建议的步骤重新执行。' },
  resume_research: { name: '继续当前研究', effect: '从已保存的检查点继续。' },
  rework: { name: '在当前研究中修改', effect: '保留已有产物，从建议的步骤重新执行。' },
  adjust_budget: { name: '修改研究预算', effect: '将所列预算应用到当前研究。' },
  stop_research: { name: '提前结束研究', effect: '不再开始新的步骤，收尾并生成报告。已完成的结果保留。', stops: true },
  interrupt_research: { name: '立即中断研究', effect: '停止正在进行的步骤，保留检查点，之后可以继续。不生成报告。', stops: true },
  pause_route: { name: '暂停路线', effect: '这条路线在开始下一个候选前停下，其他路线继续。之后可以恢复。', stops: true },
  resume_route: { name: '恢复路线', effect: '这条路线继续进行。' },
  set_approval: { name: '切换审批方式', effect: '从下一个审批节点起按新的方式执行。' },
};
const APPROVALS: Record<string, string> = { key_nodes: '关键节点', stepwise: '逐步', ai_takeover: 'AI 接管' };
/** Run control asked for in the dialogue: nothing happens until the user confirms what, on which run, and the consequence. */
export function ControlConfirmation({ plan, onConfirm, disabled }: { plan: ControlPlan; onConfirm: () => void; disabled?: boolean }) {
  const t = useT();
  const item = CONTROLS[plan.operation] ?? { name: plan.operation, effect: '' };
  return <div className="card stack task-confirmation"><h2>{t('确认操作')}</h2><dl className="kv">
    <div><dt>{t('操作')}</dt><dd>{t(item.name)}{plan.route ? ` ${plan.route}` : ''}{plan.mode ? ` → ${t(APPROVALS[plan.mode] ?? plan.mode)}` : ''}</dd></div>
    <div><dt>{t('研究')}</dt><dd><a href={`#/runs/${encodeURIComponent(plan.run_id)}`}>{plan.run_title}</a></dd></div>
    <div><dt>{t('后果')}</dt><dd>{t(item.effect)}</dd></div>
    {plan.target && <div><dt>{t('起始步骤')}</dt><dd>{t(({analysis:'分析', proposal:'提案', code:'编码'} as Record<string,string>)[plan.target] ?? plan.target)}</dd></div>}
    {plan.budget && <div><dt>{t('预算')}</dt><dd>{JSON.stringify(plan.budget)}</dd></div>}
    {plan.reason && <div><dt>{t('原因')}</dt><dd>{plan.reason}</dd></div>}</dl>
    <button type="button" className={item.stops ? 'danger' : 'primary'} disabled={disabled} onClick={onConfirm}>{['continue_study','resume_research','rework','adjust_budget'].includes(plan.operation) ? 'Start' : t('确认执行')}</button>
  </div>;
}
export function TaskConfirmation({ plan, onConfirm, disabled }: { plan: TaskPlan; onConfirm: () => void; disabled?: boolean }) {
  const t = useT();
  const operation = ({ batch: '批量仿真', verify: '仿真验证', evaluate: '评测', research: '研究', survey: '调研', hpo: '超参寻优', refine: '方案完善', plot: '图表', correlate: '相关性', report: '报告' } as Record<string, string>)[plan.operation] ?? plan.operation;
  return <div className="card stack task-confirmation"><h2>{t('任务确认')}</h2><dl className="kv">
    <div><dt>{t('任务')}</dt><dd>{t(operation)}</dd></div><div><dt>{t('评测次数')}</dt><dd>{plan.evaluations ?? '—'}</dd></div>
    <div><dt>{t('预计耗时')}</dt><dd>{plan.estimated_seconds == null ? '—' : formatDuration(plan.estimated_seconds, t)}</dd></div>
    <div><dt>{t('数据集')}</dt><dd>{(plan.datasets ?? []).join(' · ') || '—'}</dd></div></dl>
    {plan.contract_review && <ResearchAccess review={plan.contract_review} />}
    <details><summary>{t('参数')}</summary><pre>{JSON.stringify(plan.params, null, 2)}</pre></details>
    <button type="button" className="primary" disabled={disabled} onClick={onConfirm}>{t('确认并运行')}</button>
  </div>;
}

export function commandExamples(page: string, state?: string): string[] {
  if (page === 'run') return state === 'finished' ? ['这次研究得到了什么结果', '总结有效和无效的方向', '下一步怎样复验'] : ['它现在在干什么', '目前调研了哪些内容', '为什么选这个方向'];
  if (['experiments', 'verify', 'verify-view', 'hpo', 'hpo-view', 'job'].includes(page)) return ['对比选中的实验', '画训练曲线', '哪个结果最好'];
  if (page === 'files') return ['项目还缺哪些资料', '帮我接入这个项目'];
  return ['目前有哪些研究结果', '还有哪些任务需要处理', '下一步做什么'];
}

type Panel = 'collapsed' | 'open' | 'full';
interface Place { dx: number; dy: number; h: number }
const PLACE = 'mars.dialogue.place';

/** One earlier exchange with the director, read from the project's saved instruction records. */
/** What the director drafted, in a few lines; the full form opens only when the user wants to change something. */
function ContractSummary({ contract }: { contract: ResearchContract }) {
  const t = useT();
  const gates = (contract.targets?.gates ?? []).map((gate) => {
    const name = gate.metric ?? gate.check ?? gate.field ?? '';
    const limit = gate.max_worse !== undefined ? `${t('最多允许劣化')} ${gate.max_worse}` : gate.max !== undefined ? `≤ ${gate.max}` : gate.min !== undefined ? `≥ ${gate.min}` : '';
    return [name, limit].filter(Boolean).join(' ');
  }).filter(Boolean);
  return <div className="contract-summary stack">
    <strong>{contract.title || t('研究约定')}</strong>
    <p>{contract.objective}</p>
    <div className="small muted">{gates.length > 0 && <span>{t('验收')}：{gates.join('；')}　</span>}<span>{contract.targets?.datasets?.length ?? 0} {t('份数据')}</span>　<span>{t('外部调研')}：{t(contract.external_papers === 0 || contract.external_research === false ? '关闭' : '开启')}</span></div>
  </div>;
}

function PastTurn({ record, reload, studyId }: { record: CommandRecord; studyId?: string; reload: () => void }) {
  const t = useT();
  const result = record.result ? { ...record.result, job_id: record.id } : null;
  const waiting = !(studyId && result?.action === 'research') && result && !record.command.confirmed && record.state === 'awaiting_approval'
    && (['research', 'control'].includes(result.action) || Boolean(result.action === 'task' && result.confirmation?.consumes_compute));
  return <div className="dialogue-turn stack">
    <p className="dialogue-me">{record.command.text}</p>
    <div className="dialogue-reply stack">
      {result?.action === 'answer' && <><AnswerText text={result.args.text ?? ''} /><div className="actions">{result.args.experiments?.map((id) => <a key={id} href={`#/experiments?id=${encodeURIComponent(id)}`}>{id.slice(0, 8)}</a>)}</div></>}
      {result?.action === 'figure' && result.figure_id && <a href={`#/figures/${result.figure_id}`}>{t('图表')} →</a>}
      {result && waiting && <CommandApproval id={record.id} studyId={studyId} result={result} onDone={reload} />}
      {result && !waiting && !['answer', 'figure'].includes(result.action) && <div className="actions"><a href={`#/jobs/${encodeURIComponent(record.id)}`}>{record.title || t('任务详情')} →</a><TaskBadge state={record.state} error={record.error} /></div>}
      <TaskFailure task={record} />
    </div>
  </div>;
}

export function CommandBar({ page, objectId, run, runs }: { page: string; objectId?: string; run?: RunSummary; runs?: RunSummary[] | null }) {
  const t = useT();
  const { current } = useProjects();
  const { selected } = useContext(Selection);
  const execution = useExecutionEnvironment();
  const [text, setText] = useState('');
  const [datasetRows, setDatasetRows] = useState<Dataset[]>([]);
  const datasetKey = page === 'research-new' ? 'mars.study.datasets.' + current?.id + '.' + objectId : '';
  const [datasetNames, setDatasetNames] = useState<string[]>(() => datasetKey ? readLocal(datasetKey, []) : []);
  useEffect(() => { if (datasetKey) writeLocal(datasetKey, datasetNames); }, [datasetKey, datasetNames]);
  const [datasetOpen, setDatasetOpen] = useState(false);
  useEffect(() => { if (!datasetOpen) return; let active = true; setup.datasets().then((rows) => { if (active) setDatasetRows(rows); }, () => {}); return () => { active = false; }; }, [datasetOpen]);
  useEffect(() => { const insert = (event: Event) => { const names = (event as CustomEvent<{ names: string[] }>).detail.names;
    setDatasetNames(names); setText(t('分析数据集') + ' ' + names.join(', ')); input.current?.focus();
  }; window.addEventListener('mars:ask-datasets', insert); return () => window.removeEventListener('mars:ask-datasets', insert); }, [t]);
  const [focused, setFocused] = useState(false);
  const [result, setResult] = useState<CommandResult | null>(null);
  const [history, setHistory] = useState<CommandRecord[]>([]);
  const [started, setStarted] = useState(0);
  const [editing, setEditing] = useState(false);
  const [panel, setPanel] = useState<Panel>('collapsed');
  const expanded = panel !== 'collapsed';
  const open = () => setPanel((old) => old === 'collapsed' ? 'open' : old);
  const [place, setPlace] = useState<Place>(() => readLocal<Place>(PLACE, { dx: 0, dy: 0, h: 0 }));
  useEffect(() => { writeLocal(PLACE, place); }, [place]);
  const [opacity, setOpacity] = useState(() => readLocal('mars.dialogue.opacity', 1));
  const [chosenRun, setChosenRun] = useState<string | null>(null);
  const onRun = page === 'run' && Boolean(objectId);
  const options = [...(runs ?? [])].sort((a, b) => String(b.started ?? '').localeCompare(String(a.started ?? '')));
  const active = options.find(item => item.state === 'running' || item.task_state === 'waiting_model' || item.task_state === 'running');
  const defaultId = onRun ? objectId : (active ?? options[0])?.id;
  const draft = page === 'research-new';
  const papersKey = 'mars.external-papers.' + current?.id + '.' + objectId;
  const [papers, setPapers] = useState(() => readLocal<ResearchContract['external_papers'] | 'auto' | null>(papersKey, null));
  const [allowExternal, setAllowExternal] = useState(true);
  useEffect(() => {
    if (!draft) return;
    let active = true;
    api.declaration().then(value => { if (active) setAllowExternal(value.external_research !== false); }, () => {});
    return () => { active = false; };
  }, [draft, current?.id]);
  const draftPapers = !allowExternal || papers === 'auto' ? undefined : papers ?? (result?.action === 'research' ? result.args.external_papers : undefined);
  const targetId = draft ? objectId : chosenRun === '' ? '' : options.some(item => item.id === chosenRun) ? chosenRun : defaultId;
  const originalDiscussion = !draft && (run?.id === targetId ? run : options.find(item => item.id === targetId))?.discussion_id;
  const targetRef = useRef(targetId);
  targetRef.current = targetId;
  const loadingTarget = runs === null && !draft && !onRun && chosenRun === null;
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [confirmed, setConfirmed] = useState(false);
  const [name, setName] = useState('');
  const [choices, setChoices] = useState<Record<number, string>>({});
  const [task, setTask] = useState<Task | null>(null);
  const [instruction, setInstruction] = useState('');
  const [pending, setPending] = useState<{ text: string; started: number; task?: CommandRecord } | null>(null);
  const [discussing, setDiscussing] = useState(false);
  const [discussion, setDiscussion] = useState<DiscussionState | null>(null);
  const [saying, setSaying] = useState('');
  const cancelled = useRef(false);
  const alive = useRef(true);
  const stream = useRef<HTMLDivElement>(null);
  useEffect(() => { setError(''); setChosenRun(null); }, [page, objectId]);
  useEffect(() => { alive.current = true; return () => { alive.current = false; }; }, []);
  useEffect(() => {
    // The discussion in progress is kept by the project, so any browser picks it up again.
    setDiscussion(null); setDiscussing(false);
    if (!current?.id) return;
    let active = true;
    setResult(null); setHistory([]); setStarted(0); setInstruction(''); setText(''); setConfirmed(false);
    api.discussionCurrent(targetId ?? '').then((value) => { if (active && value) { setDiscussion(value); setDiscussing(true); if (draft) open(); } }, () => {});
    return () => { active = false; };
  }, [current?.id, targetId]);
  useEffect(() => {
    setTask(null);
    if (!result?.job_id) return;
    let active = true;
    const load = () => workbench.job(result.job_id).then((value) => { if (active) setTask(value); }, () => {});
    load(); const timer = window.setInterval(load, 3000);
    return () => { active = false; window.clearInterval(timer); };
  }, [result?.job_id, confirmed]);
  const [reloads, setReloads] = useState(0);
  useEffect(() => {
    if (!expanded) return;
    let live = true;
    const load = () => Promise.resolve().then(() => commands.history(targetId ?? '')).then((rows) => { if (live) setHistory(rows); }, () => {});
    Promise.resolve().then(() => commands.conversation(targetId ?? '')).then((value) => { if (live) setStarted(value.started); }, () => {});
    load(); const timer = setInterval(load, 5000);
    return () => { live = false; clearInterval(timer); };
  }, [expanded, result?.job_id, confirmed, reloads, current?.id, targetId]);
  const act = async (work: () => Promise<void>) => {
    if (busy) return;
    setBusy(true); setError('');
    try { await work(); } catch (e) { if (alive.current) setError(t((e as Error).message)); }
    finally { if (alive.current) setBusy(false); }
  };
  const examples = commandExamples(page, run?.state);
  const input = useRef<HTMLInputElement>(null);
  const context = draft ? { page: 'study-draft', object: targetId } : targetId ? { page: 'run', object: targetId } : chosenRun === '' || onRun ? { page: 'list' } : { page, ...(objectId ? { object: objectId } : {}) };
  const issue = async (original = text, extra: Record<string, unknown> = {}) => {
    cancelled.current = false;
    setPending({ text: original, started: Date.now() }); setInstruction(original); setResult(null); open();
    const typed = text; if (original === text) setText('');
    try {
      const prior = result && !confirmed && ['control', 'research'].includes(result.action) ? { previous_suggestion: { action: result.action, args: result.args } } : {};
      const value = await commands.issue(original, { ...context, ...prior, selected, ...(datasetNames.length ? { datasets: datasetNames } : {}), ...extra }, {
        onTask: (task) => { if (alive.current) setPending((old) => old ? { ...old, task } : old); },
        cancelled: () => !alive.current || cancelled.current,
      });
      if (!alive.current || targetRef.current !== targetId) return;
      if (value.action === 'answer' && value.args.discussion_id) {
        // A research idea: the director's reply opened a discussion, and the following turns continue it.
        const next = await api.discussionRead(value.args.discussion_id);
        if (!alive.current || targetRef.current !== targetId) return;
        setDiscussion(next);
        setDiscussing(true); setInstruction(''); setText(''); if (!draft) setDatasetNames([]); open();
      } else { setResult(value); setEditing(false); open(); setConfirmed(false); setChoices({}); setName(draft && objectId ? objectId : `research-${Date.now()}`); setText(''); if (!draft) setDatasetNames([]); }
    } catch (e) { if (alive.current && original === typed) setText(typed); throw e; }
    finally { if (alive.current) setPending(null); }
  };
  const cancel = async () => {
    if (!pending?.task) return;
    try { await workbench.stop(pending.task.id); cancelled.current = true; }
    catch (e) { setError((e as Error).message); }
  };
  const confirm = () => act(async () => {
    if (!result) return;
    const startedTask = await commands.confirm(result.job_id, result.action === 'research' ? { contract: result.args, name, environment: execution.environment } : {});
    if (alive.current) {
      setConfirmed(true);
      if (result.action === 'research' && typeof startedTask?.params?.run_id === 'string') {
        window.location.hash = '#/runs/' + encodeURIComponent(startedTask.params.run_id);
      }
      if (discussion?.id) { setDiscussion(await api.discussionRead(discussion.id)); setDiscussing(false); }
    }
  });
  // The pre-research discussion uses the same input; its turns, minutes and confirmation go through the discussion interface.
  const keep = (value: DiscussionState) => { setDiscussion(value); };
  const talk = () => act(async () => {
    const original = text;
    setResult(null); setSaying(original); setText(''); open();
    try {
      let next = await api.discussionTurn(original, discussion?.id ?? '');
      keep(next);
      if (next.turns[next.turns.length - 1]?.response?.args?.ready && next.status !== 'draft') { next = await api.draftMinutes(next.id); if (alive.current) keep(next); }
    }
    catch (e) { if (alive.current) setText(original); throw e; }
    finally { if (alive.current) setSaying(''); }
  });
  const review = useMinutes(discussion?.minutes);
  const draftMinutes = () => act(async () => { setResult(null); keep(await api.draftMinutes(discussion!.id)); });
  const suggestStart = async () => {
    if (!discussion) return;
    const saved = discussion.status === 'draft' ? discussion : await api.draftMinutes(discussion.id);
    if (!alive.current || targetRef.current !== targetId) return;
    if (saved !== discussion) keep(saved);
    const minutes = (saved === discussion ? review.cleaned() : saved.minutes) ?? {};
    const minutes_preview = { id: saved.id, minutes: { goals_constraints: minutes.goals_constraints ?? [], open_questions: minutes.open_questions ?? [] }, digest: saved.transcript_digest };
    return issue('根据当前纪要建议研究起点和理由，等我点 Start。', { page: targetId ? 'run' : 'new-research', object: targetId, minutes_preview });
  };
  const [starting, setStarting] = useState(false);
  const startDraft = () => act(async () => {
    setStarting(true);
    try {
      const savedMinutes = discussion?.status === 'draft';
      const started = await api.startStudyDraft(objectId!, {
        discussion_id: discussion?.id, text: text.trim(), datasets: datasetNames, external_papers: draftPapers,
        environment: execution.environment, contract: result?.action === 'research' ? result.args : undefined,
        ...(savedMinutes ? { minutes: review.cleaned(), transcript_digest: discussion.transcript_digest } : {}),
      });
      if (alive.current) {
        setConfirmed(true);
        window.location.hash = '#/runs/' + encodeURIComponent(started.run_id);
      }
    } finally { if (alive.current) setStarting(false); }
  });
  const leaveDiscussion = () => { const id = discussion?.id; setDiscussing(false); setDiscussion(null); if (id) void api.leaveDiscussion(id).catch(() => {}); };
  const drag = (kind: 'move' | 'size') => (event: ReactPointerEvent) => {
    if ((event.target as HTMLElement).closest('button, input, label') || panel === 'full') return;
    const x = event.clientX, y = event.clientY, start = place, height = start.h || stream.current?.getBoundingClientRect().height || 320;
    const box = bar.current?.getBoundingClientRect();
    const moved = (delta: number, before: number, after: number) => Math.max(before, Math.min(after, delta));
    const move = (ev: PointerEvent) => setPlace(kind === 'move'
      ? { ...start, dx: start.dx + moved(ev.clientX - x, box ? -box.left : -Infinity, box ? window.innerWidth - box.right : Infinity),
          dy: start.dy + moved(ev.clientY - y, box ? -box.top : -Infinity, box ? window.innerHeight - box.bottom : Infinity) }
      : { ...start, h: Math.round(Math.max(140, Math.min(window.innerHeight * 0.7, height + y - ev.clientY))) });
    const up = () => { window.removeEventListener('pointermove', move); window.removeEventListener('pointerup', up); };
    window.addEventListener('pointermove', move); window.addEventListener('pointerup', up); event.preventDefault();
  };
  const past = history.filter((record) => !(draft && record.command.context?.minutes_preview) && record.id !== result?.job_id && record.id !== pending?.task?.id && !(discussion && record.result?.args?.discussion_id === discussion.id)).slice(0, 30).reverse();
  const talking = discussing && discussion?.status !== 'confirmed';
  useEffect(() => {
    const output = stream.current;
    const content = output?.firstElementChild;
    if (!expanded || !output || !content) return;
    let following = true;
    let lastTop = output.scrollTop;
    const onScroll = () => {
      const top = output.scrollTop;
      if (output.scrollHeight - output.clientHeight - top <= 2) following = true;
      else if (top < lastTop) following = false;
      lastTop = top;
    };
    const follow = () => {
      if (!following) return;
      output.scrollTop = output.scrollHeight;
      lastTop = output.scrollTop;
    };
    follow();
    output.addEventListener('scroll', onScroll);
    const observer = new ResizeObserver(follow);
    observer.observe(content);
    observer.observe(output);
    return () => {
      observer.disconnect();
      output.removeEventListener('scroll', onScroll);
    };
  }, [expanded, current?.id, targetId]);
  const bar = useRef<HTMLElement>(null);
  useEffect(() => {
    // Leave room under the page for the open dialogue, so nothing at the page's bottom stays hidden behind it.
    const element = bar.current, host = element?.parentElement;
    if (!element || !host?.style || typeof ResizeObserver === 'undefined') return;
    const set = () => host.style.setProperty('--dialogue-space', panel === 'full' ? '0px' : `${Math.round(element.getBoundingClientRect().height)}px`);
    const observer = new ResizeObserver(set); observer.observe(element); set();
    return () => { observer.disconnect(); host.style.removeProperty('--dialogue-space'); };
  }, [panel]);
  const style = { opacity, '--dx': `${place.dx}px`, '--dy': `${place.dy}px`, ...(place.h ? { '--h': `${place.h}px` } : {}) } as React.CSSProperties;
  return <section className="command-bar" ref={bar} data-panel={panel} style={style} aria-label={t('指令栏')}
    onKeyDown={(event) => { if (event.key === 'Escape' && expanded) setPanel('collapsed'); }}
    onBlur={(event) => { if (!event.currentTarget.contains(event.relatedTarget as Node | null)) setFocused(false); }}>
    <div className="dialogue-head director-tools" onPointerDown={drag('move')}>
      {draft && !current?.demo && <button type="button" className="primary" onClick={startDraft}
        title={t('启动研究')} disabled={busy || confirmed || !execution.ready}>{starting ? t('正在启动研究') : 'Start · ' + t('启动研究')}</button>}
      {draft && !current?.demo && <ExternalPapers value={draftPapers} disabled={busy || confirmed || !allowExternal}
        onChange={value => { setPapers(value ?? 'auto'); writeLocal(papersKey, value ?? 'auto'); }} />}
      <span className="command-scope small muted">{current?.placement && <span title={current.name}>
        {current.placement.topic} / {current.name}
      </span>}</span>
      <label>{t('透明度')} <input aria-label={t('透明度')} type="range" min="0.35" max="1" step="0.05" value={opacity}
        onChange={e => { const value = Number(e.target.value); setOpacity(value); writeLocal('mars.dialogue.opacity', value); }} /></label>
      <button type="button" className="link-button" title={expanded ? 'Esc' : undefined} aria-expanded={expanded} onClick={() => setPanel(expanded ? 'collapsed' : 'open')}>{expanded ? t('收起') + ' ↓' : t('展开') + ' ↑'}</button>
    </div>
    {expanded && <><div className="dialogue-grip" onPointerDown={drag('size')} title={t('拖动调整高度')} />
      <div className="actions dialogue-actions">
        <button type="button" className="link-button" disabled={busy} title={t('另起一段对话：之前的内容留在这里，但不再带给主控')} onClick={() => act(async () => { const value = await commands.newConversation(targetId ?? ''); if (alive.current) { setStarted(value.started); setResult(null); setInstruction(''); setReloads((n) => n + 1); } })}>{t('新对话')}</button>
        <button type="button" className="link-button" onClick={() => setPanel(panel === 'full' ? 'open' : 'full')}>{t(panel === 'full' ? '还原' : '全屏')}</button></div></>}
    {(expanded || error || pending) && <div className="command-output" ref={stream} aria-live="polite">
      <div className="stack dialogue-messages">
      {expanded && originalDiscussion && originalDiscussion !== discussion?.id && <details key={originalDiscussion} className="dialogue-discussion">
        <summary>{t('研究前讨论')}</summary>
        <Discussion id={originalDiscussion} readOnly />
      </details>}
      {expanded && past.map((record, index) => <Fragment key={record.id}>
        {started > 0 && (record.created_at ?? 0) >= started && (index === 0 || (past[index - 1].created_at ?? 0) < started) && <p className="dialogue-divider">{t('新对话 · 以上内容不再带给主控')}</p>}
        <PastTurn record={record} studyId={draft ? objectId : undefined} reload={() => setReloads((n) => n + 1)} /></Fragment>)}
      {expanded && started > 0 && past.length > 0 && (past[past.length - 1].created_at ?? 0) < started && <p className="dialogue-divider">{t('新对话 · 以上内容不再带给主控')}</p>}
      {expanded && !pending && instruction && <p className="dialogue-me">{instruction}</p>}
      {expanded && (talking || Boolean(discussion?.turns.length)) && <div className="dialogue-discussion stack">
        <div className="section-head"><strong>{t('研究前讨论')}</strong>{talking && <button type="button" className="link-button" disabled={busy} onClick={leaveDiscussion}>{t('放弃这次讨论')}</button>}</div>
        {discussion?.turns.map((turn, index) => <div className="dialogue-turn stack" key={index}><p className="dialogue-me">{turn.text}</p>
          {turn.response && <div className="dialogue-reply"><AnswerText text={String(turn.response.args?.text ?? turn.response.args?.objective ?? '')} /></div>}</div>)}
        {saying && <><p className="dialogue-me">{saying}</p><ActivityStream objectId="director" active compact /></>}
        {discussion?.minutes && review.value && <MinutesReview summaryOnly={draft || discussion.minutes_format === 'requirements'} minutes={review.value} editing={review.editing} onEditing={review.setEditing} onChange={value => { setResult(null); review.setValue(value); }} busy={busy} confirmed={discussion.status === 'confirmed'}>
          {draft && discussion.status === 'open' && <button type="button" disabled={busy} onClick={draftMinutes}>{t('重新起草')}</button>}
          {!draft && discussion.status !== 'confirmed' && <div className="actions"><button type="button" className="primary" disabled={busy || discussion.status === 'open'} onClick={() => void act(suggestStart)}>{t('生成启动建议')}</button>
            <button type="button" disabled={busy} onClick={draftMinutes}>{t('重新起草')}</button>
            {discussion.status === 'open' && <span className="small muted">{t('起草之后又聊了新内容，需要重新起草才能确认')}</span>}</div>}</MinutesReview>}
        {talking && !discussion?.minutes && <div className="actions"><button type="button" disabled={busy || !discussion?.turns.length} onClick={draftMinutes}>{t('起草纪要')}</button>{!draft && <span className="small muted">{t('聊清楚后起草纪要，确认后生成研究约定')}</span>}</div>}
      </div>}
      {expanded && result && <div className="dialogue-reply stack">
        <div className="section-head"><a className="small" href={`#/jobs/${encodeURIComponent(result.job_id)}`}>{t('任务详情')}</a></div>
        {result.action === 'onboard' && <OnboardingTask id={result.job_id} />}
        {result.action === 'research' && !draft && !confirmed && <><strong>{t('建议新建研究')}</strong>{editing ? <ContractCard contract={result.args} onChange={(args) => setResult({ ...result, args })} disabled={busy} /> : <ContractSummary contract={result.args} />}
          <button type="button" className="link-button" onClick={() => setEditing(!editing)}>{t(editing ? '收起修改' : '修改约定')}</button>
          <label>{t('运行 id')}<input readOnly={draft} value={name} onChange={(e) => setName(e.target.value)} /></label><ExecutionEnvironmentPicker selection={execution} disabled={busy} />
          {!draft && <button type="button" className="primary" disabled={busy || !name || !execution.ready} onClick={confirm}>Start</button>}</>}
        {result.action === 'task' && result.confirmation?.consumes_compute && !confirmed && <TaskConfirmation plan={result.confirmation} onConfirm={confirm} disabled={busy} />}
        {result.action === 'control' && result.control && !confirmed && <ControlConfirmation plan={result.control} onConfirm={confirm} disabled={busy} />}
        {result.action === 'control' && confirmed && <span className="badge">{t('已执行')}</span>}
        {result.action === 'figure' && result.data && <><ChartView data={result.data} figureId={result.figure_id} height={280} /><a className="button" href={`#/figures/${result.figure_id}`}>{t('存入图表页')} ✓</a></>}
        {result.action === 'answer' && <><AnswerText text={result.args.text ?? ''} /><div className="actions">{result.args.experiments?.map((id) => <a key={id} href={`#/experiments?id=${encodeURIComponent(id)}`}>{id.slice(0, 8)}</a>)}</div>
          {result.args.resolutions?.map((item, i) => <label key={JSON.stringify(item.path)}>{item.name}<select value={choices[i] ?? ''} onChange={(e) => setChoices((old) => ({ ...old, [i]: e.target.value }))}><option value="">—</option>{(item.choices ?? []).map((c, j) => <option key={j} value={c.value}>{c.name}</option>)}</select></label>)}
          {result.args.resolutions && <button type="button" disabled={busy || result.args.resolutions.some((_, i) => choices[i] === undefined)} onClick={() => act(async () => {
            const value = await commands.resolve(result.job_id, result.args.resolutions!.map((item, i) => ({ path: item.path, value: choices[i] })));
            if (alive.current) { setResult(value); setChoices({}); }
          })}>{t('确认选择')}</button>}</>}
        {result.output && <ToolOutput value={result.output} />}
        {task && <><TaskIdentity task={task} /><TaskBadge state={task.state} error={task.error} /><TaskFailure task={task} /></>}
        {confirmed && <a href={`#/jobs/${encodeURIComponent(result.job_id)}`}>{t('任务详情')} →</a>}
      </div>}
      {error && <ErrorNote error={error} />}
      {pending && expanded && <p className="dialogue-me">{pending.text}</p>}
      {pending && <OperationProgress title={expanded ? '' : pending.text} started={pending.started} stage={pending.task?.state === 'waiting_model' ? '等待模型' : taskStepLabel(pending.task?.current_step || 'interpret', t)} onCancel={pending.task ? () => void cancel() : undefined} />}
      {pending?.task && <ActivityStream objectId={pending.task.id} active compact />}
      </div>
    </div>}
    {!expanded && result && <button className="command-collapsed" type="button" onClick={() => setPanel('open')}>
      <span>{task?.title || instruction || t('指令结果')}</span><span className="small muted">{(result && task?.result_summary) || t('展开')} ↑</span></button>}
    {focused && !busy && !talking && <div className="command-examples actions">{examples.map((example) => <button type="button" key={example} onPointerDown={(e) => e.preventDefault()} onClick={() => { setText(t(example)); input.current?.focus(); }}>{t(example)}</button>)}</div>}
    {datasetOpen && <div className="command-extra stack"><DatasetPicker factor={null} names={datasetRows.map((r) => r.name)} metadata={datasetRows} value={datasetNames} onChange={setDatasetNames} /><button type="button" onClick={() => { setText((old) => `${old} ${datasetNames.join(', ')}`.trim()); setDatasetOpen(false); input.current?.focus(); }}>{t('插入数据集')}</button></div>}
    <form className="command-input" onSubmit={(e) => { e.preventDefault(); if (text.trim() && !busy && !loadingTarget && !current?.demo) void (talking ? talk() : act(() => issue())); }}>
      <select className="dialogue-target" aria-label={t('对话对象')} title={t('这句话是对谁说的')}
        disabled={draft || busy || Boolean(saying)} value={targetId || ''} onChange={e => setChosenRun(e.target.value)}>
        {draft && <option value={objectId}>{t('新建研究')}{objectId ? ' · ' + objectId.slice(-6) : ''}</option>}
        {loadingTarget && <option value="" disabled>{t('正在读取…')}</option>}
        {onRun && objectId && !options.some(item => item.id === objectId) && <option value={objectId}>{t('研究')} · {run?.title || objectId}</option>}
        {!draft && options.map(item => <option key={item.id} value={item.id}>{t('研究')} · {item.title || item.id} · {item.id}</option>)}
        {!draft && !loadingTarget && <option value="">{t('项目')} · {current?.name}</option>}
      </select>
      {!expanded && <button type="button" onClick={() => setPanel('open')}>{t('对话记录')}</button>}
      <button type="button" aria-pressed={datasetOpen} onClick={() => setDatasetOpen(!datasetOpen)}>{t('数据集')}</button>
      <input ref={input} onFocus={() => setFocused(true)} aria-label={t('输入指令')} placeholder={t(talking ? '和主控讨论这次研究' : draft ? '从研究目标、想法或方案开始' : '问进展、下指令，或说说想做的研究')} value={text} onChange={(e) => setText(e.target.value)} disabled={busy} readOnly={current?.demo} />
      <button type="submit" className="primary" disabled={busy || loadingTarget || !text.trim() || current?.demo}>{t(busy ? '正在生成…' : '发送')}</button>
    </form>
  </section>;
}
