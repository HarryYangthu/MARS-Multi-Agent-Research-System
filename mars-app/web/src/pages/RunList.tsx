import { useState } from 'react';
import { api, type RunSummary } from '../api';
import { ErrorNote, KindBadge, StateBadge, errorText } from '../components/ui';
import { TaskBadge, ResultLevel } from '../components/TaskBadge';
import { ChartView } from '../components/ChartView';
import { projectProgress, researchCharts } from '../researchCharts';
import { GoalTable } from '../components/ResearchPanel';
import { startTime } from '../experimentTable';
import { useProjects } from '../projects';
import { SystemView } from '../components/SystemView';
import { RemoveDialog } from '../components/RemoveDialog';
import { useT } from '../prefs';

export function RunList({ runs, error }: { runs: RunSummary[] | null; error: string }) {
  const t = useT();
  const progress = projectProgress(runs ?? []);
  const goalRows = progress.rows;
  const charts = researchCharts(progress.frontier, t, goalRows);
  return <section className="stack overview-page">
    <SystemView runs={runs} />
    {error && <ErrorNote error={error} />}
    {goalRows.length > 0 && <section className="stack overview-block"><h2>{t('目标进度与折中前沿')}</h2>
      {progress.frontier.length > 0 && <div className="overview-charts">
        {charts.progress && <div className="card"><ChartView data={charts.progress} height={300} /></div>}
        {charts.frontier && <div className="card"><ChartView data={charts.frontier} height={300} /></div>}
      </div>}
      <GoalTable rows={goalRows} />{!progress.frontier.length && <span className="muted">{t('候选尚未产生')}</span>}</section>}
  </section>;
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
  return <section className="stack"><div className="page-head"><h1>{t('研究')}</h1>{!current?.demo && <a className="button primary" href="#/research/new">+ {t('自主研究')}</a>}</div>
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
  return <a className="card run-card" href={`#/runs/${encodeURIComponent(run.id)}`}><div className="section-head"><strong>{run.title || t('研究')}</strong><span className="chips"><ResultLevel level={run.state === 'finished' && !run.task_error ? run.result_level : null} /><KindBadge kind={run.kind} />{run.task_state ? <TaskBadge state={run.task_state} error={run.task_error} /> : <StateBadge state={run.state} />}</span></div><span className="small muted">{startTime(run.started)} · {t('{n} 轮', { n: run.routes.reduce((n, route) => n + route.iterations, 0) })}</span>{run.task_error && <span className="small tone-bad-text">{errorText(run.task_error)}</span>}{run.result_summary && <span className="result-summary">{run.result_summary}</span>}</a>;
}
