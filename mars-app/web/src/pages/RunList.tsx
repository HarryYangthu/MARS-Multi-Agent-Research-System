import { useEffect, useState } from 'react';
import { api, type RunSummary, type Task } from '../api';
import { useInbox } from '../activity';
import { ErrorNote, KindBadge, StateBadge, errorText } from '../components/ui';
import { TaskInbox } from '../components/TaskInbox';
import { TaskBadge, TaskIdentity, ResultLevel, taskHref } from '../components/TaskBadge';
import { ChartView } from '../components/ChartView';
import { projectProgress, researchCharts } from '../researchCharts';
import { GoalTable } from '../components/ResearchPanel';
import { startTime } from '../experimentTable';
import { useProjects } from '../projects';
import { ProjectReadiness } from '../components/ProjectReadiness';
import { setup } from '../projectSetup';
import { SystemView } from '../components/SystemView';
import { RemoveDialog } from '../components/RemoveDialog';
import { useT } from '../prefs';

export function RunList({ runs, error }: { runs: RunSummary[] | null; error: string }) {
  const t = useT();
  const { current } = useProjects();
  const { items, dismiss } = useInbox(runs);
  const [tasks, setTasks] = useState<Task[]>([]);
  const [loadError, setLoadError] = useState('');
  const [dashboard, setDashboard] = useState<{ active: Task[]; recent: Task[]; baseline_progress: import('../api').GoalProgress[] }>({ active: [], recent: [], baseline_progress: [] });
  const progress = projectProgress(runs ?? []);
  const goalRows = progress.rows.length ? progress.rows : dashboard.baseline_progress;
  const charts = researchCharts(progress.frontier, t, goalRows);
  useEffect(() => {
    let alive = true;
    const load = () => Promise.all([api.jobs(), setup.dashboard()]).then(([jobs, dashboard]) => {
      if (alive) { setTasks(jobs.tasks); setDashboard(dashboard); setLoadError(''); }
    }, (e: Error) => alive && setLoadError(e.message));
    // The next read starts only after the last one answered: on a large project these take longer than the interval,
    // and overlapping reads would hold every connection the browser allows this host.
    let timer = 0;
    const cycle = () => load().finally(() => { if (alive) timer = window.setTimeout(cycle, 5000); });
    cycle();
    return () => { alive = false; window.clearTimeout(timer); };
  }, []);
  const active = dashboard.active;
  const interrupted = current?.demo ? [] : tasks.filter((task) => task.state === 'interrupted' || (task.state === 'completed' && task.error));
  const approvals = tasks.filter((task) => task.state === 'awaiting_approval' && !task.params?.run_id);
  const suggestions = (runs ?? []).flatMap((run) =>
    (run.controls?.suggestions ?? []).map((suggestion) => ({ run, suggestion })));
  const notices = items.filter((item) => !(item.kind === 'error' && interrupted.some((task) => task.params?.run_id === item.run.id)));
  const hasPending = interrupted.length + approvals.length + suggestions.length + notices.length > 0;
  return <section className="stack overview-page">
    {(error || loadError) && <ErrorNote error={error || loadError} />}
    {active.length > 0 && <section className="stack overview-block"><h2>{t('正在运行的任务')}</h2>
      {active.map((task) => <TaskRow key={task.id} task={task} />)}</section>}
    {hasPending && <section className="stack overview-block"><h2>{t('等你处理的事')}</h2>
      {!current?.demo && <TaskInbox tasks={interrupted} />}
      {approvals.map((task) => <TaskRow key={task.id} task={task} />)}
      {suggestions.map(({ run, suggestion }, i) => <a className="card" key={`${run.id}:suggestion:${i}`} href={`#/runs/${encodeURIComponent(run.id)}`}>{run.title || t('研究')} · {t(suggestion.text)}</a>)}
      {notices.map((item) => <div className="card section-head" key={item.key}><a href={`#/runs/${encodeURIComponent(item.run.id)}`}>{item.run.title || t('研究')} · {t(item.kind === 'approval' ? '待确认' : item.kind === 'result' ? '新结果' : '异常')}</a><button aria-label={t('标记已处理')} onClick={() => dismiss(item.key)}>✓</button></div>)}
    </section>}
    <SystemView runs={runs} />
    {!current?.demo && <ProjectReadiness compact />}
    {goalRows.length > 0 && <section className="stack overview-block"><h2>{t('目标进度与折中前沿')}</h2>
      {progress.frontier.length > 0 && <div className="overview-charts">
        {charts.progress && <div className="card"><ChartView data={charts.progress} height={300} /></div>}
        {charts.frontier && <div className="card"><ChartView data={charts.frontier} height={300} /></div>}
      </div>}
      <GoalTable rows={goalRows} />{!progress.frontier.length && <span className="muted">{t('候选尚未产生')}</span>}</section>}
  </section>;
}

export function TaskRow({ task }: { task: Task }) {
  return <a className="card section-head" href={taskHref(task)}><TaskIdentity task={task} compact />
    <TaskBadge state={task.state} error={task.error} /></a>;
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
