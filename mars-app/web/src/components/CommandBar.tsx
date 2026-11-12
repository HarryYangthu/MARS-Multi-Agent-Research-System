import { createContext, useContext, useEffect, useMemo, useRef, useState, type ReactNode } from 'react';
import { commands, reports, type CommandRecord, type CommandResult, type Estimate, type TaskPlan } from '../commandClient';
import { useProjects } from '../projects';
import { useT } from '../prefs';
import { ChartView } from './ChartView';
import { ContractCard } from './ResearchContract';
import { ErrorNote } from './ui';
import { useExecutionEnvironment, ExecutionEnvironmentPicker } from './ExecutionEnvironment';
import { api, type Artifact, type Task } from '../api';
import { workbench } from '../workbench';
import { TaskBadge, TaskFailure } from './TaskBadge';
import { usePreparedChart } from '../usePreparedChart';
import type { ChartSpec } from '../workbench';

function ToolFigure({ id, spec }: { id: string; spec: ChartSpec }) {
  const { data, error } = usePreparedChart(spec);
  return <div className="stack">{error && <ErrorNote error={error} />}{data && <ChartView data={data} height={280} />}
    <a href={`#/figures/${id}`}>{spec.title || id}</a></div>;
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
    <a href={`#/files?artifact=${item.id}`}>{item.title}</a> <a download href={api.artifactUrl(item.id)}>{item.extension.slice(1).toUpperCase()}</a>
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
  if (typeof value === 'number') return <span>{value}</span>;
  return <dl className="kv estimate-value">
    {Object.entries(value).filter(([key]) => !['basis', 'assumptions', 'range'].includes(key)).map(([key, val]) => <div key={key}><dt>{key}</dt><dd>{JSON.stringify(val)}</dd></div>)}
    <div><dt>{t('依据')}</dt><dd>{value.basis}</dd></div><div><dt>{t('假设')}</dt><dd>{value.assumptions.join(' · ') || '—'}</dd></div><div><dt>{t('范围')}</dt><dd>{JSON.stringify(value.range)}</dd></div>
  </dl>;
}
export function ToolOutput({ value }: { value: unknown }) {
  if (value == null) return null;
  if (Array.isArray(value)) return <div className="stack">{value.map((item, i) => <ToolOutput key={i} value={item} />)}</div>;
  if (typeof value !== 'object') return <span>{String(value)}</span>;
  const obj = value as Record<string, unknown>;
  if (obj.artifact_dir && Array.isArray(obj.files)) return <AnalysisArtifacts files={obj.files as string[]} />;
  if ('basis' in obj && 'assumptions' in obj && 'range' in obj) return <EstimateValue value={obj as Estimate} />;
  if (obj.report_id) return <div className="actions"><a href={`#/reports/${obj.report_id}`}>{String(obj.report_id)}</a><a download href={reports.exportUrl(String(obj.report_id), String(obj.format))}>{String(obj.format)}</a></div>;
  if (obj.id && obj.spec) return <ToolFigure key={String(obj.id)} id={String(obj.id)} spec={obj.spec as ChartSpec} />;
  if (obj.id && obj.metrics) return <article className="card"><a href={`#/experiments?id=${encodeURIComponent(String(obj.id))}`}>{String(obj.id)}</a><ToolOutput value={obj.metrics} /></article>;
  if (obj.action) {
    const args = obj.args as { text?: string; title?: string; experiments?: string[] } | undefined;
    return <div className="stack">{args?.text || args?.title}<div className="actions">{args?.experiments?.map((id) => <a key={id} href={`#/experiments?id=${encodeURIComponent(id)}`}>{id}</a>)}</div>{obj.figure_id ? <a href={`#/figures/${obj.figure_id}`}>{String(obj.figure_id)}</a> : null}<ToolOutput value={obj.output} /></div>;
  }
  return <div className="stack">{Object.entries(obj).filter(([key]) => !['spec', 'data', 'figures', 'path', 'log_path', 'artifact_dir'].includes(key)).map(([key, item]) => <div key={key}><strong>{key}</strong><ToolOutput value={item} /></div>)}</div>;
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
    <div><dt>{t('预计耗时')}</dt><dd>{plan.estimated_seconds == null ? '—' : `${Math.ceil(plan.estimated_seconds)} ${t('秒')}`}</dd></div>
    <div><dt>{t('数据集')}</dt><dd>{plan.datasets.join(' · ') || '—'}</dd></div></dl>
    <details><summary>{t('参数')}</summary><pre>{JSON.stringify(plan.params, null, 2)}</pre></details>
    <button type="button" className="primary" disabled={disabled} onClick={onConfirm}>{t('确认并运行')}</button>
  </div>;
}

export function CommandBar({ page, objectId }: { page: string; objectId?: string }) {
  const t = useT();
  const { current } = useProjects();
  const { selected } = useContext(Selection);
  const execution = useExecutionEnvironment();
  const [text, setText] = useState('');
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
  const alive = useRef(true);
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
    try { await work(); } catch (e) { if (alive.current) setError((e as Error).message); }
    finally { if (alive.current) setBusy(false); }
  };
  const issue = () => act(async () => {
    const value = await commands.issue(text, { page, selected, ...(objectId ? { object: objectId } : {}) });
    if (alive.current) { setResult(value); setExpanded(true); setConfirmed(false); setChoices({}); setName(`research-${Date.now()}`); setText(''); }
  });
  const confirm = () => act(async () => {
    if (!result) return;
    await commands.confirm(result.job_id, result.action === 'research' ? { contract: result.args, name, environment: execution.environment } : {});
    if (alive.current) setConfirmed(true);
  });
  return <section className="command-bar" aria-label={t('指令栏')}>
    {(expanded || historyOpen || error) && <div className="command-output stack" aria-live="polite">
      {error && <ErrorNote error={error} />}
      {expanded && result && <>
        <div className="section-head"><a href={`#/jobs/${encodeURIComponent(result.job_id)}`}>{t('步骤')}</a><button type="button" aria-label={t('收起')} onClick={() => setExpanded(false)}>×</button></div>
        {result.action === 'research' && !confirmed && <><ContractCard contract={result.args} onChange={(args) => setResult({ ...result, args })} disabled={busy} />
          <label>{t('运行 id')}<input value={name} onChange={(e) => setName(e.target.value)} /></label><ExecutionEnvironmentPicker selection={execution} disabled={busy} />
          <button type="button" className="primary" disabled={busy || !name || !execution.ready} onClick={confirm}>{t('确认开始')}</button></>}
        {result.action === 'task' && result.confirmation?.consumes_compute && !confirmed && <TaskConfirmation plan={result.confirmation} onConfirm={confirm} disabled={busy} />}
        {result.action === 'figure' && result.data && <><ChartView data={result.data} height={280} /><a className="button" href={`#/figures/${result.figure_id}`}>{t('存入图表页')} ✓</a></>}
        {result.action === 'answer' && <><p>{result.args.text}</p><div className="actions">{result.args.experiments?.map((id) => <a key={id} href={`#/experiments?id=${encodeURIComponent(id)}`}>{id}</a>)}</div>
          {result.args.resolutions?.map((item, i) => <label key={JSON.stringify(item.path)}>{item.name}<select value={choices[i] ?? ''} onChange={(e) => setChoices((old) => ({ ...old, [i]: e.target.value }))}><option value="">—</option>{item.choices.map((c, j) => <option key={j} value={c.value}>{c.name}</option>)}</select></label>)}
          {result.args.resolutions && <button type="button" disabled={busy || result.args.resolutions.some((_, i) => choices[i] === undefined)} onClick={() => act(async () => {
            const value = await commands.resolve(result.job_id, result.args.resolutions!.map((item, i) => ({ path: item.path, value: choices[i] })));
            if (alive.current) { setResult(value); setChoices({}); }
          })}>{t('确认选择')}</button>}</>}
        {result.output && <ToolOutput value={result.output} />}
        {task && <><TaskBadge state={task.state} error={task.error} /><TaskFailure task={task} /></>}
        {confirmed && <a href={`#/jobs/${encodeURIComponent(result.job_id)}`}>{t('任务详情')} →</a>}
      </>}
      {historyOpen && <div className="stack">{history.map((record) => <div className="stack" key={record.id}><div className="section-head"><button className="link-button" onClick={() => { setResult(record.result ? { ...record.result, job_id: record.id } : null); setExpanded(true); setConfirmed(record.command.confirmed); }}>{record.command.text}</button><a href={`#/jobs/${record.id}`}><TaskBadge state={record.state} error={record.error} /></a></div><TaskFailure task={record} /></div>)}</div>}
    </div>}
    <form className="command-input" onSubmit={(e) => { e.preventDefault(); if (text.trim()) void issue(); }}>
      <button type="button" aria-pressed={historyOpen} onClick={() => setHistoryOpen(!historyOpen)}>{t('指令记录')}</button>
      <input aria-label={t('输入指令')} placeholder={t('输入指令')} value={text} onChange={(e) => setText(e.target.value)} disabled={busy || current?.demo} />
      <button type="submit" className="primary" disabled={busy || !text.trim() || current?.demo}>{t(busy ? '正在生成…' : '发送')}</button>
      {result && !expanded && <button type="button" onClick={() => setExpanded(true)}>{t('结果')}</button>}
    </form>
  </section>;
}
