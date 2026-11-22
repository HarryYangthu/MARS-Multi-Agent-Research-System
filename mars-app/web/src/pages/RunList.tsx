import { formatMetric } from '../format';
import { useEffect, useState } from 'react';
import { api, type Declaration, type RunSummary, type Task } from '../api';
import { workbench, type Experiment } from '../workbench';
import { useInbox } from '../activity';
import { ErrorNote, KindBadge, StateBadge, errorText } from '../components/ui';
import { TaskInbox } from '../components/TaskInbox';
import { TaskBadge, TaskIdentity, ResultLevel, taskHref } from '../components/TaskBadge';
import { ChartView } from '../components/ChartView';
import { projectProgress, researchCharts } from '../researchCharts';
import { GoalTable } from '../components/ResearchPanel';
import { shortId, startTime } from '../experimentTable';
import { projectIdentity, useProjects } from '../projects';
import { ProjectReadiness } from '../components/ProjectReadiness';
import { setup } from '../projectSetup';
import { SystemView } from '../components/SystemView';
import { useT } from '../prefs';

export function RunList({ runs, error }: { runs: RunSummary[] | null; error: string }) {
  const t = useT();
  const { current } = useProjects();
  const { items, dismiss } = useInbox(runs);
  const [tasks, setTasks] = useState<Task[]>([]);
  const [experiments, setExperiments] = useState<Experiment[]>([]);
  const [declaration, setDeclaration] = useState<Declaration | null>(null);
  const [loadError, setLoadError] = useState('');
  const [ready, setReady] = useState(Boolean(current?.demo));
  const [dashboard, setDashboard] = useState<{ active: Task[]; recent: Task[]; baseline_progress: import('../api').GoalProgress[] }>({ active: [], recent: [], baseline_progress: [] });
  const [, setTaskCount] = useState(0);
  const progress = projectProgress(runs ?? []);
  const goalRows = progress.rows.length ? progress.rows : dashboard.baseline_progress;
  const charts = researchCharts(progress.frontier, t, goalRows);
  useEffect(() => {
    let alive = true;
    const load = () => Promise.all([workbench.experiments(), api.jobs(), setup.dashboard()]).then(([rows, jobs, dashboard]) => {
      if (alive) { setExperiments(rows); setTasks(jobs.tasks); setDashboard(dashboard); setLoadError(''); }
    }, (e: Error) => alive && setLoadError(e.message));
    // The next read starts only after the last one answered: on a large project these take longer than the interval,
    // and overlapping reads would hold every connection the browser allows this host.
    let timer = 0;
    const cycle = () => load().finally(() => { if (alive) timer = window.setTimeout(cycle, 5000); });
    cycle(); api.declaration().then((value) => alive && setDeclaration(value), () => {});
    return () => { alive = false; window.clearTimeout(timer); };
  }, []);
  const primary = declaration?.metrics?.primary;
  const active = dashboard.active;
  return <section className="stack overview-page"><div className="page-head"><h1>{t('概览')}</h1><a className="button" href="#/files?tab=datasets">{t('数据集')} · {declaration?.datasets?.length ?? 0}</a><span title={current?.path}>{current?.name}<span className="small muted"> · {current && projectIdentity(current)}</span></span></div>
    {(error || loadError) && <ErrorNote error={error || loadError} />}
    {Boolean(runs?.length) && <SystemView runs={runs ?? []} />}
    {!current?.demo && <ProjectReadiness onReady={setReady} />}
    {(ready || goalRows.length > 0 || progress.frontier.length > 0) && <section className="stack overview-block"><h2>{t('目标进度与折中前沿')}</h2><div className="overview-charts">
      <div className="card">{charts.progress ? <ChartView data={charts.progress} height={300} /> : <span className="muted">{t('暂无数据')}</span>}</div>
      <div className="card">{charts.frontier ? <ChartView data={charts.frontier} height={300} /> : <span className="muted">{t('暂无数据')}</span>}</div>
    </div>{Boolean(goalRows.length) && <GoalTable rows={goalRows} />}{goalRows.length > 0 && !progress.frontier.length && <span className="muted">{t('候选尚未产生')}</span>}</section>}
    <section className="stack overview-block"><h2>{t('正在运行的任务')}</h2>{active.map((task) => <TaskRow key={task.id} task={task} />)}
      {!active.length && <span className="muted">{t('暂无任务')}</span>}</section>
    <section className="stack overview-block"><h2>{t('等你处理的事')}</h2>{!current?.demo && <TaskInbox filter="all" onCount={setTaskCount} />}
      {tasks.filter((task) => task.state === 'awaiting_approval' && !task.params?.run_id).map((task) => <TaskRow key={task.id} task={task} />)}
      {runs?.flatMap((run) => (run.controls?.suggestions ?? []).map((suggestion, i) => <a className="card" key={`${run.id}:suggestion:${i}`} href={`#/runs/${encodeURIComponent(run.id)}`}>{run.title || t('研究')} · {t(suggestion.text)}</a>))}
      {items.filter((item) => !(item.kind === 'error' && tasks.some((task) => task.params?.run_id === item.run.id && task.state === 'interrupted'))).map((item) => <div className="card section-head" key={item.key}><a href={`#/runs/${encodeURIComponent(item.run.id)}`}>{item.run.title || t('研究')} · {t(item.kind === 'approval' ? '待确认' : item.kind === 'result' ? '新结果' : '异常')}</a><button aria-label={t('标记已处理')} onClick={() => dismiss(item.key)}>✓</button></div>)}
      {!items.length && !tasks.some((task) => ['interrupted', 'awaiting_approval'].includes(task.state) || task.error) && <span className="muted">{t('暂无待处理事项')}</span>}</section>
    {(ready || experiments.length > 0 || dashboard.recent.length > 0) && <section className="stack overview-block"><div className="section-head"><h2>{t('最近结果')}</h2><a href="#/experiments">{t('实验')} →</a></div>
      {dashboard.recent.map((task) => <div key={task.id}><TaskRow task={task} />{task.error && <ErrorNote error={task.error.split('\n')[0]} />}</div>)}
      <div className="table-wrap card"><table><thead><tr><th>{t('实验')}</th><th>{t('数据集')}</th><th>{t('状态')}</th><th>{(primary && declaration?.metrics?.fields?.[primary]?.label) || t('指标')}</th></tr></thead><tbody>{[...experiments].sort((a, b) => b.created - a.created).slice(0, 8).map((row) => <tr key={row.id}><td><a href={`#/experiments?id=${encodeURIComponent(row.id)}`}>{row.display?.short_id || shortId(row.id)}</a>{row.external_import ? <span className="tag">{t('外部导入')}</span> : null}</td><td>{t(row.display?.cells?.dataset ?? row.dataset)}</td><td>{t(row.display?.cells?.status ?? row.status)}</td><td>{primary ? formatMetric(row.metrics?.[primary], declaration?.metrics?.fields?.[primary]?.label ?? primary) : row.display?.metrics}</td></tr>)}</tbody></table></div>
    </section>}
  </section>;
}

export function TaskRow({ task }: { task: Task }) {
  return <a className="card section-head" href={taskHref(task)}><TaskIdentity task={task} />
    <TaskBadge state={task.state} error={task.error} /></a>;
}

export function ResearchList({ runs, error }: { runs: RunSummary[] | null; error: string }) {
  const t = useT(); const { current } = useProjects();
  return <section className="stack"><div className="page-head"><h1>{t('研究')}</h1>{!current?.demo && <a className="button primary" href="#/research/new">+ {t('自主研究')}</a>}</div>{error && <ErrorNote error={error} />}{runs?.map((run) => <RunCard key={run.id} run={run} />)}</section>;
}
function RunCard({ run }: { run: RunSummary }) {
  const t = useT();
  return <a className="card run-card" href={`#/runs/${encodeURIComponent(run.id)}`}><div className="section-head"><strong>{run.title || t('研究')}</strong><span className="chips"><ResultLevel level={run.state === 'finished' && !run.task_error ? run.result_level : null} /><KindBadge kind={run.kind} />{run.task_state ? <TaskBadge state={run.task_state} error={run.task_error} /> : <StateBadge state={run.state} />}</span></div><span className="small muted">{startTime(run.started)} · {t('{n} 轮', { n: run.routes.reduce((n, route) => n + route.iterations, 0) })}</span>{run.task_error && <span className="small tone-bad-text">{errorText(run.task_error)}</span>}{run.result_summary && <span className="result-summary">{run.result_summary}</span>}</a>;
}
