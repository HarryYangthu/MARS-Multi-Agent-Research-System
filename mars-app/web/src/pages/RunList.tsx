import { useEffect, useState } from 'react';
import { api, type Declaration, type RunSummary, type Task } from '../api';
import { workbench, type Candidate, type Experiment } from '../workbench';
import { numericColumns, tableRows } from '../experimentTable';
import { useInbox } from '../activity';
import { ErrorNote, KindBadge, StateBadge } from '../components/ui';
import { TaskInbox } from '../components/TaskInbox';
import { TaskBadge, taskHref } from '../components/TaskBadge';
import { ChartView } from '../components/ChartView';
import { usePreparedChart } from '../usePreparedChart';
import { useProjects } from '../projects';
import { useT } from '../prefs';

export function RunList({ runs, error }: { runs: RunSummary[] | null; error: string }) {
  const t = useT();
  const { current } = useProjects();
  const { items, dismiss } = useInbox(runs);
  const [tasks, setTasks] = useState<Task[]>([]);
  const [experiments, setExperiments] = useState<Experiment[]>([]);
  const [candidates, setCandidates] = useState<Candidate[]>([]);
  const [declaration, setDeclaration] = useState<Declaration | null>(null);
  const [loadError, setLoadError] = useState('');
  const [, setTaskCount] = useState(0);
  const progress = usePreparedChart();
  const frontier = usePreparedChart();
  useEffect(() => {
    let alive = true;
    const load = () => Promise.all([workbench.experiments(), workbench.candidates(), api.jobs()]).then(([rows, catalog, jobs]) => {
      if (alive) { setExperiments(rows); setCandidates(catalog); setTasks(jobs.tasks); setLoadError(''); }
    }, (e: Error) => alive && setLoadError(e.message));
    load(); api.declaration().then((value) => alive && setDeclaration(value), () => {});
    const timer = setInterval(load, 5000);
    return () => { alive = false; clearInterval(timer); };
  }, []);
  const primary = declaration?.metrics.primary;
  useEffect(() => {
    const numeric = numericColumns(tableRows(experiments, candidates));
    const metric = primary ? `metrics.${primary}` : numeric.find((c) => c.startsWith('metrics.'));
    const resource = numeric.find((c) => c.startsWith('checks.')) || numeric.find((c) => c.startsWith('metrics.') && c !== metric);
    const filters = { external_import: 0, status: ['completed', 'legacy'] };
    if (!metric || !experiments.some((r) => !r.external_import && ['completed', 'legacy'].includes(r.status))) { progress.setSpec(null); frontier.setSpec(null); return; }
    progress.setSpec({ title: t('目标进度'), type: 'line', series: [{ source: { table: metric, x: 'created', filter: filters },
      transform: [{ op: 'aggregate', reducer: declaration?.metrics.fields[primary ?? '']?.better === 'higher' ? 'max' : 'min', cumulative: true }], label: metric }], x: { label: t('时间'), type: 'time' }, y: { label: metric } });
    if (resource) frontier.setSpec({ title: t('折中前沿'), type: 'scatter', series: [{ source: { table: metric, x: resource, filter: filters }, label: metric }], x: { label: resource }, y: { label: metric } });
  }, [experiments, candidates, declaration, primary, t, progress.setSpec, frontier.setSpec]);
  const active = tasks.filter((task) => ['running', 'waiting_model'].includes(task.state));
  return <section className="stack overview-page"><div className="page-head"><h1>{t('概览')}</h1><span>{current?.name}</span></div>
    {(error || loadError) && <ErrorNote error={error || loadError} />}
    <section className="stack overview-block"><h2>{t('目标进度与折中前沿')}</h2><div className="overview-charts">
      <div className="card">{progress.data ? <ChartView data={progress.data} height={300} /> : <span className="muted">{t('暂无数据')}</span>}</div>
      <div className="card">{frontier.data ? <ChartView data={frontier.data} height={300} /> : <span className="muted">{t('暂无数据')}</span>}</div>
    </div>{(progress.error || frontier.error) && <ErrorNote error={progress.error || frontier.error} />}</section>
    <section className="stack overview-block"><h2>{t('正在运行的任务')}</h2>{active.map((task) => <TaskRow key={task.id} task={task} />)}
      {runs?.filter((r) => r.state === 'running' && !r.task_id).map((run) => <RunCard key={run.id} run={run} />)}
      {!active.length && !runs?.some((r) => r.state === 'running' && !r.task_id) && <span className="muted">{t('暂无任务')}</span>}</section>
    <section className="stack overview-block"><h2>{t('等你处理的事')}</h2>{!current?.demo && <TaskInbox filter="all" onCount={setTaskCount} />}
      {tasks.filter((task) => task.state === 'awaiting_approval' && !task.params.run_id).map((task) => <TaskRow key={task.id} task={task} />)}
      {items.map((item) => <div className="card section-head" key={item.key}><a href={`#/runs/${encodeURIComponent(item.run.id)}`}>{item.run.title || item.run.id} · {t(item.kind === 'approval' ? '待确认' : item.kind === 'result' ? '新结果' : '异常')}</a><button aria-label={t('标记已处理')} onClick={() => dismiss(item.key)}>✓</button></div>)}
      {!items.length && !tasks.some((task) => ['interrupted', 'awaiting_approval'].includes(task.state)) && <span className="muted">{t('暂无待处理事项')}</span>}</section>
    <section className="stack overview-block"><div className="section-head"><h2>{t('最近结果')}</h2><a href="#/experiments">{t('实验')} →</a></div>
      <div className="table-wrap card"><table><thead><tr><th>{t('实验')}</th><th>{t('数据集')}</th><th>{t('状态')}</th><th>{primary || t('指标')}</th></tr></thead><tbody>{experiments.slice(-8).reverse().map((row) => <tr key={row.id}><td><a href={`#/experiments?id=${encodeURIComponent(row.id)}`}>{row.id}</a>{row.external_import ? <span className="tag">{t('外部导入')}</span> : null}</td><td>{row.dataset}</td><td>{t(row.status)}</td><td>{primary ? row.metrics[primary] ?? '—' : Object.entries(row.metrics).map(([key, value]) => `${key}: ${value ?? '—'}`).join(' · ')}</td></tr>)}</tbody></table></div>
    </section>
  </section>;
}

function TaskRow({ task }: { task: Task }) {
  return <a className="card section-head" href={taskHref(task)}><strong>{String(task.params.title || task.id)}</strong><TaskBadge state={task.state} /></a>;
}

export function ResearchList({ runs, error }: { runs: RunSummary[] | null; error: string }) {
  const t = useT(); const { current } = useProjects();
  return <section className="stack"><div className="page-head"><h1>{t('研究')}</h1>{!current?.demo && <a className="button primary" href="#/research/new">+ {t('自主研究')}</a>}</div>{error && <ErrorNote error={error} />}{runs?.map((run) => <RunCard key={run.id} run={run} />)}</section>;
}
function RunCard({ run }: { run: RunSummary }) {
  const t = useT();
  return <a className="card run-card" href={`#/runs/${encodeURIComponent(run.id)}`}><div className="section-head"><strong>{run.title || run.id}</strong><span className="chips"><KindBadge kind={run.kind} /><StateBadge state={run.state} /></span></div><span className="mono small">{run.id} · {t('{n} 轮', { n: run.routes.reduce((n, route) => n + route.iterations, 0) })}</span></a>;
}
