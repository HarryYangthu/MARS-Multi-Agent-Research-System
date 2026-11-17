import { DatasetPicker } from './Datasets';
import { setup, type Dataset } from '../projectSetup';
import { formatNumber, formatDuration } from '../format';
import { publicText } from '../vocabulary';
import type { RunSummary } from '../api';
import { ActivityStream } from './ActivityStream';
import { OnboardingTask } from './ProjectReadiness';
import { createContext, useContext, useEffect, useMemo, useRef, useState, type ReactNode } from 'react';
import ReactMarkdown from 'react-markdown';
import remarkGfm from 'remark-gfm';
import { commands, reports, type CommandRecord, type CommandResult, type Estimate, type TaskPlan } from '../commandClient';
import { useProjects } from '../projects';
import { useT } from '../prefs';
import { ChartView } from './ChartView';
import { ContractCard, ResearchAccess } from './ResearchContract';
import { ErrorNote, errorText } from './ui';
import { useExecutionEnvironment, ExecutionEnvironmentPicker } from './ExecutionEnvironment';
import { api, type Artifact, type Task } from '../api';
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

export function CommandApproval({ id, result, onDone }: { id: string; result: CommandResult; onDone: () => void }) {
  const t = useT();
  const [contract, setContract] = useState(result.args);
  const [name, setName] = useState(`research-${id.replace('job-', '')}`);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const execution = useExecutionEnvironment();
  const confirm = async () => {
    if (busy) return;
    setBusy(true); setError('');
    try { await commands.confirm(id, result.action === 'research' ? { contract, name, environment: execution.environment } : {}); onDone(); }
    catch (e) { setError((e as Error).message); }
    finally { setBusy(false); }
  };
  return <div className="stack">{error && <ErrorNote error={error} />}
    {result.action === 'task' && result.confirmation && <TaskConfirmation plan={result.confirmation} disabled={busy} onConfirm={confirm} />}
    {result.action === 'research' && <><ContractCard contract={contract} onChange={setContract} disabled={busy} />
      <label>{t('运行 id')}<input value={name} onChange={(e) => setName(e.target.value)} /></label><ExecutionEnvironmentPicker selection={execution} disabled={busy} />
      <button type="button" className="primary" disabled={busy || !name || !execution.ready} onClick={confirm}>{t('确认开始')}</button></>}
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

export function CommandBar({ page, objectId, run }: { page: string; objectId?: string; run?: RunSummary }) {
  const t = useT();
  const { current } = useProjects();
  const { selected } = useContext(Selection);
  const execution = useExecutionEnvironment();
  const [text, setText] = useState('');
  const [datasetRows, setDatasetRows] = useState<Dataset[]>([]);
  const [datasetNames, setDatasetNames] = useState<string[]>([]);
  const [datasetOpen, setDatasetOpen] = useState(false);
  useEffect(() => { if (!datasetOpen) return; let active = true; setup.datasets().then((rows) => { if (active) setDatasetRows(rows); }, () => {}); return () => { active = false; }; }, [datasetOpen]);
  useEffect(() => { const insert = (event: Event) => { const names = (event as CustomEvent<{ names: string[] }>).detail.names;
    setDatasetNames(names); setText(t('分析数据集') + ' ' + names.join(', ')); input.current?.focus();
  }; window.addEventListener('mars:ask-datasets', insert); return () => window.removeEventListener('mars:ask-datasets', insert); }, [t]);
  const [focused, setFocused] = useState(false);
  const [result, setResult] = useState<CommandResult | null>(null);
  const [history, setHistory] = useState<CommandRecord[]>([]);
  const [historyOpen, setHistoryOpen] = useState(false);
  const [expanded, setExpanded] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [confirmed, setConfirmed] = useState(false);
  const [name, setName] = useState('');
  const [choices, setChoices] = useState<Record<number, string>>({});
  const [task, setTask] = useState<Task | null>(null);
  const [instruction, setInstruction] = useState('');
  const [pending, setPending] = useState<{ text: string; started: number; task?: CommandRecord } | null>(null);
  const cancelled = useRef(false);
  const alive = useRef(true);
  useEffect(() => { setExpanded(false); setHistoryOpen(false); setError(''); }, [page, objectId]);
  useEffect(() => { alive.current = true; return () => { alive.current = false; }; }, []);
  useEffect(() => {
    setTask(null);
    if (!result?.job_id) return;
    let active = true;
    const load = () => workbench.job(result.job_id).then((value) => { if (active) setTask(value); }, () => {});
    load(); const timer = window.setInterval(load, 3000);
    return () => { active = false; window.clearInterval(timer); };
  }, [result?.job_id, confirmed]);
  useEffect(() => {
    if (!historyOpen) return;
    let live = true;
    const load = () => commands.history().then((rows) => { if (live) setHistory(rows); }, (e: Error) => { if (live) setError(e.message); });
    load(); const timer = setInterval(load, 5000);
    return () => { live = false; clearInterval(timer); };
  }, [historyOpen, result?.job_id]);
  const act = async (work: () => Promise<void>) => {
    if (busy) return;
    setBusy(true); setError('');
    try { await work(); } catch (e) { if (alive.current) setError(t((e as Error).message)); }
    finally { if (alive.current) setBusy(false); }
  };
  const examples = commandExamples(page, run?.state);
  const input = useRef<HTMLInputElement>(null);
  const issue = () => act(async () => {
    const original = text;
    cancelled.current = false;
    setPending({ text: original, started: Date.now() }); setInstruction(original); setResult(null); setExpanded(true);
    try {
      const value = await commands.issue(original, { page, selected, ...(datasetNames.length ? { datasets: datasetNames } : {}), ...(objectId ? { object: objectId } : {}) }, {
        onTask: (task) => { if (alive.current) setPending((old) => old ? { ...old, task } : old); },
        cancelled: () => !alive.current || cancelled.current,
      });
      if (alive.current) { setResult(value); setExpanded(true); setConfirmed(false); setChoices({}); setName(`research-${Date.now()}`); setText(''); setDatasetNames([]); }
    } finally { if (alive.current) setPending(null); }
  });
  const cancel = async () => {
    if (!pending?.task) return;
    try { await workbench.stop(pending.task.id); cancelled.current = true; }
    catch (e) { setError((e as Error).message); }
  };
  const confirm = () => act(async () => {
    if (!result) return;
    await commands.confirm(result.job_id, result.action === 'research' ? { contract: result.args, name, environment: execution.environment } : {});
    if (alive.current) setConfirmed(true);
  });
  return <section className="command-bar" aria-label={t('指令栏')} onBlur={(event) => { if (!event.currentTarget.contains(event.relatedTarget as Node | null)) setFocused(false); }}>
    {(expanded || historyOpen || error || pending) && <div className="command-output stack" aria-live="polite">
      {error && <ErrorNote error={error} />}
      {pending && <OperationProgress title={pending.text} started={pending.started} stage={pending.task?.state === 'waiting_model' ? '等待模型' : taskStepLabel(pending.task?.current_step || 'interpret', t)} onCancel={pending.task ? () => void cancel() : undefined} />}
      {pending?.task && <ActivityStream objectId={pending.task.id} active onStop={() => void cancel()} />}
      {expanded && !pending && instruction && <strong>{instruction}</strong>}
      {expanded && result && <>
        <div className="section-head"><a href={`#/jobs/${encodeURIComponent(result.job_id)}`}>{t('任务详情')}</a><button type="button" aria-label={t('收起')} onClick={() => setExpanded(false)}>×</button></div>
        {result.action === 'onboard' && <OnboardingTask id={result.job_id} />}
        {result.action === 'research' && !confirmed && <><ContractCard contract={result.args} onChange={(args) => setResult({ ...result, args })} disabled={busy} />
          <label>{t('运行 id')}<input value={name} onChange={(e) => setName(e.target.value)} /></label><ExecutionEnvironmentPicker selection={execution} disabled={busy} />
          <button type="button" className="primary" disabled={busy || !name || !execution.ready} onClick={confirm}>{t('确认开始')}</button></>}
        {result.action === 'task' && result.confirmation?.consumes_compute && !confirmed && <TaskConfirmation plan={result.confirmation} onConfirm={confirm} disabled={busy} />}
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
      </>}
      {historyOpen && <div className="stack">{history.map((record) => <div className="stack" key={record.id}><div className="section-head"><button className="link-button" onClick={() => { setInstruction(record.command.text); setResult(record.result ? { ...record.result, job_id: record.id } : null); setExpanded(true); setConfirmed(record.command.confirmed); }}>{record.command.text}</button><a href={`#/jobs/${record.id}`}><TaskBadge state={record.state} error={record.error} /></a></div><TaskFailure task={record} /></div>)}</div>}
    </div>}
    {result && !expanded && <button className="command-collapsed" type="button" onClick={() => setExpanded(true)}><span>{task?.title || t('指令结果')}</span><span className="small muted">{task?.result_summary || t('展开')} ↑</span></button>}
    {focused && !busy && <div className="command-examples actions">{examples.map((example) => <button type="button" key={example} onPointerDown={(e) => e.preventDefault()} onClick={() => { setText(t(example)); input.current?.focus(); }}>{t(example)}</button>)}</div>}
    {datasetOpen && <div className="command-output stack"><DatasetPicker factor={null} names={datasetRows.map((r) => r.name)} metadata={datasetRows} value={datasetNames} onChange={setDatasetNames} /><button type="button" onClick={() => { setText((old) => `${old} ${datasetNames.join(', ')}`.trim()); setDatasetOpen(false); input.current?.focus(); }}>{t('插入数据集')}</button></div>}
    <form className="command-input" onSubmit={(e) => { e.preventDefault(); if (text.trim() && !busy && !current?.demo) void issue(); }}>
      <button type="button" aria-pressed={historyOpen} onClick={() => setHistoryOpen(!historyOpen)}>{t('指令记录')}</button>
      <button type="button" aria-pressed={datasetOpen} onClick={() => setDatasetOpen(!datasetOpen)}>{t('数据集')}</button>
      <input ref={input} onFocus={() => setFocused(true)} aria-label={t('输入指令')} placeholder={t('输入指令')} value={text} onChange={(e) => setText(e.target.value)} disabled={busy} readOnly={current?.demo} />
      <button type="submit" className="primary" disabled={busy || !text.trim() || current?.demo}>{t(busy ? '正在生成…' : '发送')}</button>
    </form>
  </section>;
}
