import { useState } from 'react';
import { api, studyHref, type Artifact, type RunDetail, type RunSummary, type TechnicalPoint } from '../api';
import { ErrorNote, KindBadge, StateBadge, errorText } from '../components/ui';
import { TaskBadge, ResultLevel } from '../components/TaskBadge';
import { ChartView } from '../components/ChartView';
import { projectProgress, researchCharts } from '../researchCharts';
import { GoalTable } from '../components/ResearchPanel';
import { startTime } from '../experimentTable';
import { useProjects } from '../projects';
import { useEffect } from 'react';
import { MermaidView } from '../components/StructureView';
import { MetricTable } from '../components/Metrics';
import { ArtifactView } from './Files';
import { RemoveDialog } from '../components/RemoveDialog';
import { useT } from '../prefs';

export function RunList({ runs, error }: { runs: RunSummary[] | null; error: string }) {
  const t = useT();
  const progress = projectProgress(runs ?? []);
  const goalRows = progress.rows;
  const charts = researchCharts(progress.frontier, t, goalRows);
  return <section className="stack overview-page">
    <TechnicalOverview runs={runs} />
    {error && <ErrorNote error={error} />}
    {goalRows.length > 0 && <section className="stack overview-block"><h2>{t('目标进度与折中前沿')}</h2>
      {progress.frontier.length > 0 && <div className="overview-charts">
        {charts.progress && <div className="card"><ChartView data={charts.progress} height={300} /></div>}
        {charts.frontier && <div className="card"><ChartView data={charts.frontier} height={300} /></div>}
      </div>}
      <GoalTable rows={goalRows} />{!progress.frontier.length && <span className="muted">{t('候选尚未产生')}</span>}</section>}
  </section>;
}

function SandboxSwitch() {
  const t = useT();
  const [enabled, setEnabled] = useState<boolean | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  useEffect(() => {
    let active = true;
    api.executionSandbox().then(value => { if (active) setEnabled(value); }, e => { if (active) setError(e.message); });
    return () => { active = false; };
  }, []);
  return <div><label title={t('用于新启动的主控、编码和本机评测进程')}>
    <input type="checkbox" role="switch" checked={enabled === true} disabled={enabled === null || busy}
      onChange={async e => {
        setBusy(true); setError('');
        try { setEnabled(await api.setExecutionSandbox(e.target.checked)); }
        catch (err) { setError((err as Error).message); }
        finally { setBusy(false); }
      }} /> {t('本机执行沙箱')}</label>{error && <ErrorNote error={error} />}</div>;
}

function TechnicalOverview({ runs }: { runs: RunSummary[] | null }) {
  const t = useT();
  const [selected, select] = useState('');
  const [files, setFiles] = useState<Artifact[]>([]);
  const [error, setError] = useState('');
  const [preview, setPreview] = useState<Artifact | null>(null);
  useEffect(() => {
    if (!selected) return;
    let live = true;
    api.artifacts().then(rows => { if (live) { setFiles(rows); setError(''); } }, e => { if (live) setError(e.message); });
    return () => { live = false; };
  }, [selected]);
  const groups = new Map<string, { run: RunSummary; point: TechnicalPoint }[]>();
  for (const run of runs ?? []) for (const point of run.technical_points ?? []) {
    const key = point.title === point.id ? run.id + '/' + point.id : point.title.trim();
    const list = groups.get(key) ?? [];
    list.push({ run, point }); groups.set(key, list);
  }
  return <section className="stack overview-block"><div className="section-head"><h1>{t('项目概览')}</h1><SandboxSwitch /></div><h2>{t('技术点')}</h2>
    {!groups.size ? <p className="muted">{t(runs ? '暂无提案或仿真记录' : '正在读取…')}</p> : <table><thead><tr>
      {['技术点', '研究', '仿真轮次', '结论'].map(k => <th key={k}>{t(k)}</th>)}</tr></thead><tbody>
      {[...groups].map(([key, rows]) => <tr key={key}><td><button onClick={() => { select(key); setPreview(null); }}>{rows[0].point.title}</button></td>
        <td>{new Set(rows.map(r => r.run.id)).size}</td><td>{rows.reduce((n,r) => n + r.point.iterations, 0)}</td>
        <td>{rows.find(r => r.point.conclusion)?.point.conclusion || '—'}</td></tr>)}</tbody></table>}
    {error && <ErrorNote error={error} />}
    {groups.get(selected)?.map(({run, point}) => <article className="card stack" key={[run.id,point.round,point.id].join('/')}>
      <h3>{point.title}</h3><a href={`#/runs/${encodeURIComponent(run.id)}?route=${encodeURIComponent(point.route ?? '')}&iteration=${point.iteration ?? 0}`}>{run.title || run.id} · {point.round} {point.id}</a>
      {point.description && <p>{point.description}</p>}{point.conclusion && <p>{point.conclusion}</p>}
      {point.diagram && <MermaidView text={point.diagram} />}
      {point.iteration && <MeasuredResults id={run.id} point={point} />}
      {files.filter(f => f.run_id === run.id && Boolean(point.route) && f.route === point.route).map(f => <button key={f.id} onClick={() => setPreview(f)}>{f.title}</button>)}
    </article>)}
    {preview && <ArtifactView item={preview} />}</section>;
}

function MeasuredResults({ id, point }: { id: string; point: TechnicalPoint }) {
  const [run, setRun] = useState<RunDetail | null>(null);
  const [error, setError] = useState('');
  useEffect(() => {
    let live = true;
    api.run(id).then(value => { if (live) setRun(value); }, e => { if (live) setError(e.message); });
    return () => { live = false; };
  }, [id, point.iteration]);
  if (error) return <ErrorNote error={error} />;
  const row = run?.routes.find(r => r.id === point.route)?.iterations.find(i => i.iteration === point.iteration);
  if (!run || !row) return null;
  const measurements = Object.keys(row.verify ?? {}).length ? row.verify : row.screen;
  return <>{Object.entries(measurements ?? {}).map(([dataset, entry]) => <div key={dataset}>
    <strong>{dataset}</strong><MetricTable metrics={run.metrics} entry={entry} /></div>)}</>;
}

export function ResearchList({ runs, error, refresh }: {
  runs: RunSummary[] | null; error: string; refresh: (removed?: string) => void;
}) {
  const t = useT();
  const { current, reload } = useProjects();
  const [removing, setRemoving] = useState<RunSummary | null>(null);
  const [actionError, setActionError] = useState('');
  const restore = async (id: string) => {
    if (!current) return;
    try { await api.restoreRun(current, id); setActionError(''); refresh(); await reload(); }
    catch (e) { setActionError((e as Error).message); }
  };
  return <section className="stack"><div className="page-head"><h1>{t('研究')}</h1>{!current?.demo && <a className="button primary" href="#/research/new">+ {t('新建研究')}</a>}</div>
    {(error || actionError) && <ErrorNote error={actionError || error} />}
    {runs?.map((run) => <div className="managed-item" key={run.id}><RunCard run={run} />
      <button className="remove-item" onClick={() => setRemoving(run)}>{t('删除研究')}</button></div>)}
    {!!current?.hidden_runs?.length && <details className="card"><summary>{t('已移除的研究')} ({current.hidden_runs.length})</summary>
      {current.hidden_runs.map(id => <div className="section-head" key={id}><span className="mono small">{id}</span>
        <button onClick={() => restore(id)}>{t('重新显示')}</button></div>)}</details>}
    {current && removing && <RemoveDialog project={current} run={removing} onClose={() => setRemoving(null)}
      onRemoved={async () => { refresh(removing.id); await reload(); }} />}
  </section>;
}
function RunCard({ run }: { run: RunSummary }) {
  const t = useT();
  return <a className="card run-card" href={studyHref(run)}><div className="section-head"><strong>{run.title || t(run.draft ? '新研究' : '研究')}</strong><span className="chips"><ResultLevel level={run.state === 'finished' && !run.task_error ? run.result_level : null} /><KindBadge kind={run.kind} />{run.task_state ? <TaskBadge state={run.task_state} error={run.task_error} /> : <StateBadge state={run.state} />}</span></div><span className="small muted">{startTime(run.started)} · {run.draft ? t('未启动') : t('{n} 轮', { n: run.routes.reduce((n, route) => n + route.iterations, 0) })}</span>{run.task_error && <span className="small tone-bad-text">{errorText(run.task_error)}</span>}{run.result_summary && <span className="result-summary">{run.result_summary}</span>}</a>;
}
