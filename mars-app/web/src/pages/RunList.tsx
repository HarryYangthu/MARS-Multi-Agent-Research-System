import { useEffect, useState } from 'react';
import { api, type Declaration, type RunSummary, type Task } from '../api';
import { workbench, type Experiment } from '../workbench';
import { useInbox } from '../activity';
import { ErrorNote, KindBadge, StateBadge } from '../components/ui';
import { TaskInbox } from '../components/TaskInbox';
import { TaskBadge, TaskIdentity, ResultLevel, taskHref } from '../components/TaskBadge';
import { ChartView } from '../components/ChartView';
import { researchCharts } from '../researchCharts';
import { GoalTable } from '../components/ResearchPanel';
import { formatNumber, shortId, startTime } from '../experimentTable';
import { useProjects } from '../projects';
import { useT } from '../prefs';

export function RunList({ runs, error }: { runs: RunSummary[] | null; error: string }) {
  const t = useT();
  const { current } = useProjects();
  const { items, dismiss } = useInbox(runs);
  const [tasks, setTasks] = useState<Task[]>([]);
  const [experiments, setExperiments] = useState<Experiment[]>([]);
  const [declaration, setDeclaration] = useState<Declaration | null>(null);
  const [loadError, setLoadError] = useState('');
  const [, setTaskCount] = useState(0);
  const latest = runs?.filter((run) => run.goal_progress?.length || run.frontier?.length).sort((a, b) => (b.started ?? '').localeCompare(a.started ?? ''))[0];
  const charts = researchCharts(latest?.frontier_view ?? latest?.frontier ?? [], t, latest?.goal_progress);
  useEffect(() => {
    let alive = true;
    const load = () => Promise.all([workbench.experiments(), api.jobs()]).then(([rows, jobs]) => {
      if (alive) { setExperiments(rows); setTasks(jobs.tasks); setLoadError(''); }
    }, (e: Error) => alive && setLoadError(e.message));
    load(); api.declaration().then((value) => alive && setDeclaration(value), () => {});
    const timer = setInterval(load, 5000);
    return () => { alive = false; clearInterval(timer); };
  }, []);
  const primary = declaration?.metrics.primary;
  const active = tasks.filter((task) => ['running', 'waiting_model'].includes(task.state));
  return <section className="stack overview-page"><div className="page-head"><h1>{t('概览')}</h1><span>{current?.name}</span></div>
    {(error || loadError) && <ErrorNote error={error || loadError} />}
    <section className="stack overview-block"><h2>{t('目标进度与折中前沿')}</h2><div className="overview-charts">
      <div className="card">{charts.progress ? <ChartView data={charts.progress} height={300} /> : <span className="muted">{t('暂无数据')}</span>}</div>
      <div className="card">{charts.frontier ? <ChartView data={charts.frontier} height={300} /> : <span className="muted">{t('暂无数据')}</span>}</div>
    </div>{Boolean(latest?.goal_progress?.length) && <GoalTable rows={latest!.goal_progress!} />}{latest && <a href={`#/runs/${encodeURIComponent(latest.id)}`}>{latest.title || t('研究')}</a>}</section>
    <section className="stack overview-block"><h2>{t('正在运行的任务')}</h2>{active.map((task) => <TaskRow key={task.id} task={task} />)}
      {runs?.filter((r) => r.state === 'running' && !r.task_id).map((run) => <RunCard key={run.id} run={run} />)}
      {!active.length && !runs?.some((r) => r.state === 'running' && !r.task_id) && <span className="muted">{t('暂无任务')}</span>}</section>
    <section className="stack overview-block"><h2>{t('等你处理的事')}</h2>{!current?.demo && <TaskInbox filter="all" onCount={setTaskCount} />}
      {tasks.filter((task) => task.state === 'awaiting_approval' && !task.params.run_id).map((task) => <TaskRow key={task.id} task={task} />)}
      {runs?.flatMap((run) => (run.controls?.suggestions ?? []).map((suggestion, i) => <a className="card" key={`${run.id}:suggestion:${i}`} href={`#/runs/${encodeURIComponent(run.id)}`}>{run.title || t('研究')} · {t(suggestion.text)}</a>))}
      {items.map((item) => <div className="card section-head" key={item.key}><a href={`#/runs/${encodeURIComponent(item.run.id)}`}>{item.run.title || t('研究')} · {t(item.kind === 'approval' ? '待确认' : item.kind === 'result' ? '新结果' : '异常')}</a><button aria-label={t('标记已处理')} onClick={() => dismiss(item.key)}>✓</button></div>)}
      {!items.length && !tasks.some((task) => ['interrupted', 'awaiting_approval'].includes(task.state) || task.error) && <span className="muted">{t('暂无待处理事项')}</span>}</section>
    <section className="stack overview-block"><div className="section-head"><h2>{t('最近结果')}</h2><a href="#/experiments">{t('实验')} →</a></div>
      {tasks.filter((task) => task.state === 'completed').slice(0, 8).map((task) => <div key={task.id}><TaskRow task={task} />{task.error && <ErrorNote error={task.error.split('\n')[0]} />}</div>)}
      <div className="table-wrap card"><table><thead><tr><th>{t('实验')}</th><th>{t('数据集')}</th><th>{t('状态')}</th><th>{(primary && declaration?.metrics.fields[primary]?.label) || t('指标')}</th></tr></thead><tbody>{[...experiments].sort((a, b) => b.created - a.created).slice(0, 8).map((row) => <tr key={row.id}><td><a href={`#/experiments?id=${encodeURIComponent(row.id)}`}>{row.display?.short_id || shortId(row.id)}</a>{row.external_import ? <span className="tag">{t('外部导入')}</span> : null}</td><td>{row.dataset}</td><td>{t(row.display?.cells.status ?? row.status)}</td><td>{primary ? formatNumber(row.metrics[primary]) : row.display?.metrics}</td></tr>)}</tbody></table></div>
    </section>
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
  return <a className="card run-card" href={`#/runs/${encodeURIComponent(run.id)}`}><div className="section-head"><strong>{run.title || t('研究')}</strong><span className="chips"><ResultLevel level={run.result_level} /><KindBadge kind={run.kind} />{run.task_state ? <TaskBadge state={run.task_state} /> : <StateBadge state={run.state} />}</span></div><span className="small muted">{startTime(run.started)} · {t('{n} 轮', { n: run.routes.reduce((n, route) => n + route.iterations, 0) })}</span>{run.result_summary && <span className="result-summary">{run.result_summary}</span>}</a>;
}
