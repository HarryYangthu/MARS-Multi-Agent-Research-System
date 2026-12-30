import { useEffect, useState } from 'react';
import { api, studyHref, type RunSummary } from '../api';
import { projectPageHref } from '../projects';
import { ErrorNote, KindBadge, StateBadge, errorText } from '../components/ui';
import { TaskBadge, ResultLevel } from '../components/TaskBadge';
import { ChartView } from '../components/ChartView';
import { projectProgress, researchCharts } from '../researchCharts';
import { GoalTable } from '../components/ResearchPanel';
import { startTime } from '../experimentTable';
import { groupHref, useProjects, type ProjectGroup } from '../projects';
import { OverviewCandidates } from './OverviewCandidates';
import { ProjectHistory } from '../components/ProjectHistory';
import { GroupEditor, GroupOverview } from './ProjectGroup';
import { RemoveDialog } from '../components/RemoveDialog';
import { useT } from '../prefs';
import { userStopped } from '../vocabulary';

export function RunList({ runs, error, linkedGroup, editGroup, refreshRuns }: {
  runs: RunSummary[] | null; error: string; linkedGroup?: ProjectGroup; editGroup?: boolean; refreshRuns?: () => void;
}) {
  const { current, projects, group, saveGroup } = useProjects();
  const [editing, setEditing] = useState(false);
  const explicitProject = new URLSearchParams(window.location.hash.split('?')[1]).has('project');
  const selectedGroup = linkedGroup ?? (!explicitProject && current && group?.ids.includes(current.id) ? group : null);
  if (editGroup || editing) return <GroupEditor key={selectedGroup?.name} group={selectedGroup ?? group ?? null}
    projects={projects.filter(project => project.connected && !project.missing)}
    cancel={() => {
      setEditing(false);
      if (editGroup) window.location.hash = linkedGroup ? groupHref(linkedGroup) : '#/';
    }}
    save={value => {
      saveGroup(value);
      setEditing(false);
      window.location.hash = current && value.ids.includes(current.id) ? '#/' : groupHref(value);
    }} />;
  const progress = <OverviewProgress runs={runs} label={selectedGroup ? current?.name : undefined} />;
  if (selectedGroup) return <section className="stack overview-page">
    <GroupOverview key={selectedGroup.ids.join(',')} group={selectedGroup} projects={projects}
      edit={() => setEditing(true)} currentId={current?.id} currentRuns={runs} currentError={error}
      refreshRuns={refreshRuns} tools={<SandboxSwitch />} currentProgress={progress} />
  </section>;
  return <section className="stack overview-page">
    <TechnicalOverview runs={runs} />
    {error && <ErrorNote error={error} />}
    {progress}
    <ProjectHistory limit={5} />
  </section>;
}

function TechnicalOverview({ runs }: { runs: RunSummary[] | null }) {
  const t = useT();
  return <section className="stack overview-block">
    <OverviewCandidates runs={runs} title={t('方案总览')} tools={<SandboxSwitch />} />
  </section>;
}

function OverviewProgress({ runs, label }: { runs: RunSummary[] | null; label?: string }) {
  const t = useT();
  const progress = projectProgress((runs ?? []).filter(run => !userStopped(run.stop_reason) && run.result_level !== 'not_reached' && !run.task_error));
  const goalRows = progress.rows;
  if (!goalRows.length) return null;
  const charts = researchCharts(progress.frontier, t, goalRows);
  return <section className="stack overview-block">
    <h2>{[label, t('目标进度与折中前沿')].filter(Boolean).join(' · ')}</h2>
    {progress.frontier.length > 0 && <div className="overview-charts">
      {charts.progress && <div className="card"><ChartView data={charts.progress} height={300} /></div>}
      {charts.frontier && <div className="card"><ChartView data={charts.frontier} height={300} /></div>}
    </div>}
    <GoalTable rows={goalRows} />{!progress.frontier.length && <span className="muted">{t('候选尚未产生')}</span>}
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
  return <section className="stack"><div className="page-head"><h1>{t(current?.placement ? '研究任务' : '研究')}</h1>{!current?.demo && <div className="actions">
    <a className="button primary" href={current?.placement ? projectPageHref('#/research/new',current.id) : '#/research/new'}>+ {t('新建研究')}</a></div>}</div>
    {(error || actionError) && <ErrorNote error={actionError || error} />}
    {runs?.map((run) => <div className="managed-item" key={run.id}><RunCard run={run} />
      <button className="remove-item" onClick={() => setRemoving(run)}>{t('删除研究')}</button></div>)}
    <ProjectHistory />
    {!!current?.hidden_runs?.length && <details className="card"><summary>{t('已移除的研究')} ({current.hidden_runs.length})</summary>
      {current.hidden_runs.map(id => <div className="section-head" key={id}><span className="mono small">{id}</span>
        <button onClick={() => restore(id)}>{t('重新显示')}</button></div>)}</details>}
    {current && removing && <RemoveDialog project={current} run={removing} onClose={() => setRemoving(null)}
      onRemoved={async () => { refresh(removing.id); await reload(); }} />}
  </section>;
}
function RunCard({ run }: { run: RunSummary }) {
  const { current } = useProjects();
  const t = useT();
  return <a className="card run-card" href={studyHref(run, current?.id)}><div className="section-head"><strong>{run.title || t(run.draft ? '新研究' : '研究')}</strong><span className="chips"><ResultLevel stopReason={run.stop_reason} level={run.state === 'finished' && !run.task_error ? run.result_level : null} /><KindBadge kind={run.kind} />{run.task_state ? <TaskBadge state={run.task_state} error={run.task_error} /> : <StateBadge state={run.state} />}</span></div><span className="small muted">{startTime(run.started)} · {run.draft ? t('未启动') : t('{n} 轮', { n: run.routes.reduce((n, route) => n + route.iterations, 0) })}</span>{run.task_error && <span className="small tone-bad-text">{errorText(run.task_error)}</span>}{run.result_summary && <span className="result-summary">{run.result_summary}</span>}</a>;
}
