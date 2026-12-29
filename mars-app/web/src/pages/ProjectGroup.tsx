import { useEffect, useState, type ReactNode } from 'react';
import { api, studyHref, type Project, type RunSummary } from '../api';
import { ExperimentMemory } from '../components/ExperimentMemory';
import { ResultLevel, TaskBadge } from '../components/TaskBadge';
import { ErrorNote, StateBadge } from '../components/ui';
import { startTime } from '../experimentTable';
import { useT } from '../prefs';
import { projectPageHref, type ProjectGroup } from '../projects';
import { workbench } from '../workbench';
import { OverviewCandidates } from './OverviewCandidates';
import type { OverviewRun } from './overviewEvidence';
import './projectGroup.css';

const tabs = ['候选方案', '研究', '实验记录'] as const;
type GroupTab = typeof tabs[number];
type SourcedRun = OverviewRun & { sourceProject: { id: string; name: string } };
type SourceData = {
  runs?: RunSummary[];
  memory?: { active: number; total: number };
  runsError?: string;
  memoryError?: string;
};

function useGroupSources(projectIds: string[], currentId: string | undefined, revision: number) {
  const ids = JSON.stringify(projectIds);
  const [data, setData] = useState<Record<string, SourceData>>({});
  useEffect(() => {
    let active = true;
    setData({});
    const update = (id: string, patch: SourceData) => {
      if (active) setData(previous => ({ ...previous, [id]: { ...previous[id], ...patch } }));
    };
    for (const id of JSON.parse(ids) as string[]) {
      if (id !== currentId) api.runs(false, id).then(
        runs => update(id, { runs: runs.filter(run => !run.draft) }),
        (error: Error) => update(id, { runsError: error.message }),
      );
      Promise.all([
        workbench.memoryQuery({ limit: 1 }, id),
        workbench.memoryQuery({ limit: 1, include_archived: true, include_folded: true }, id),
      ]).then(
        ([activePage, allPage]) => update(id, { memory: { active: activePage.total, total: allPage.total } }),
        (error: Error) => update(id, { memoryError: error.message }),
      );
    }
    return () => { active = false; };
  }, [ids, currentId, revision]);
  return data;
}

export function GroupEditor({ projects, group, cancel, save }: {
  projects: Project[]; group: ProjectGroup | null; cancel: () => void; save: (group: ProjectGroup) => void;
}) {
  const t = useT();
  const [name, setName] = useState(group?.name ?? '');
  const [ids, setIds] = useState(group?.ids ?? []);
  const eligible = ids.filter(id => projects.some(project => project.id === id));
  return <section className="stack project-group">
    <h1>{t('项目汇总')}</h1>
    <form className="card stack" onSubmit={event => {
      event.preventDefault();
      if (name.trim() && eligible.length >= 2) save({ name: name.trim(), ids: eligible });
    }}>
      <label>{t('汇总名称')}<input value={name} maxLength={80} required onChange={event => setName(event.target.value)} /></label>
      <fieldset className="stack"><legend>{t('选择至少两个项目')}</legend>
        {projects.map(project => <label className="inline" key={project.id}>
          <input type="checkbox" checked={ids.includes(project.id)} onChange={event => {
            setIds(event.target.checked ? [...ids, project.id] : ids.filter(id => id !== project.id));
          }} />{project.name}
        </label>)}
      </fieldset>
      <div className="actions">
        <button type="submit" className="primary" disabled={!name.trim() || eligible.length < 2}>{t('保存项目汇总')}</button>
        <button type="button" onClick={cancel}>{t('取消')}</button>
      </div>
    </form>
  </section>;
}

export function GroupOverview({ group, projects, edit, currentId, currentRuns, currentError, refreshRuns, tools, currentProgress }: {
  group: ProjectGroup; projects: Project[]; edit: () => void; currentId?: string;
  currentRuns: RunSummary[] | null; currentError: string; refreshRuns?: () => void;
  tools: ReactNode; currentProgress: ReactNode;
}) {
  const t = useT();
  const [tab, setTab] = useState<GroupTab>('候选方案');
  const [filter, setFilter] = useState('');
  const [revision, setRevision] = useState(0);
  const sources = group.ids.map(id => projects.find(project => project.id === id) ?? { id, name: id, connected: false, missing: true });
  const usable = sources.filter(project => project.connected && !project.missing);
  const data = useGroupSources(usable.map(project => project.id), currentId, revision);
  const sourceRuns = (id: string) => id === currentId ? currentRuns : data[id]?.runs;
  const sourceError = (id: string) => id === currentId ? currentError : data[id]?.runsError;
  const selectedSources = sources.filter(project => !filter || project.id === filter);
  const visible = selectedSources.filter(project => project.connected && !project.missing);
  const runs: SourcedRun[] = visible.flatMap(project => (sourceRuns(project.id) ?? []).map(run => ({
    ...run, sourceProject: { id: project.id, name: project.name },
  }))).sort((a, b) => (b.started ?? '').localeCompare(a.started ?? ''));
  const readingRuns = visible.some(({ id }) => !sourceRuns(id) && !sourceError(id));
  const completeScope = visible.length > 0 && visible.length === selectedSources.length;
  const showRunCount = completeScope && visible.every(({ id }) => sourceRuns(id));
  const showMemoryCount = completeScope && visible.every(({ id }) => data[id]?.memory);
  const countMemory = (key: 'active' | 'total') => showMemoryCount
    ? visible.reduce((total, { id }) => total + (data[id]?.memory?.[key] ?? 0), 0)
    : '—';

  const navigation = <div className="stack project-group-navigation">
    <dl className="card project-group-stats">
      <div><dt>{t('研究')}</dt><dd>{showRunCount ? runs.length : '—'}</dd></div>
      <div><dt>{t('当前实验记录')}</dt><dd>{countMemory('active')}</dd></div>
      <div><dt>{t('实验记录含归档')}</dt><dd>{countMemory('total')}</dd></div>
    </dl>
    {selectedSources.filter(({ missing, connected }) => missing || !connected)
      .map(project => <ErrorNote key={project.id} error={t('项目 {name} 暂不可读取', { name: project.name })} />)}
    {visible.flatMap(({ id, name }) => [sourceError(id), data[id]?.memoryError].filter(Boolean)
      .map((error, index) => <ErrorNote key={`${id}-${index}`} error={`${name} · ${error}`} />))}
    <div className="seg project-group-tabs" role="group" aria-label={t('汇总内容')}>
      {tabs.map(item => <button key={item} type="button" className={tab === item ? 'on' : ''}
        aria-pressed={tab === item} onClick={() => setTab(item)}>{t(item)}</button>)}
    </div>
    {tab === '候选方案' && readingRuns && runs.length > 0 &&
      <p className="small muted" role="status">{t('正在读取其他项目的研究…')}</p>}
  </div>;
  const section = <>
    {tab === '研究' && <div className="run-grid">
      {readingRuns && <p className="small muted" role="status">{t('正在读取…')}</p>}
      {runs.map(run => <GroupRun key={JSON.stringify([run.sourceProject.id, run.id])} run={run} />)}
      {!readingRuns && showRunCount && !runs.length && <p className="small muted">{t('暂无运行')}</p>}
    </div>}
    {tab === '实验记录' && visible.map(project => <details className="card project-group-experiments" key={project.id}
      open={visible.length === 1 ? true : undefined}>
      <summary>{project.name} · {data[project.id]?.memory?.active ?? '—'} / {data[project.id]?.memory?.total ?? '—'}</summary>
      <SourceExperiments projectId={project.id} revision={revision} />
    </details>)}
  </>;
  return <section className="stack project-group">
    <OverviewCandidates runs={runs.length || !readingRuns ? runs : null} title={t('方案总览')}
      tools={<>
        <select className="project-group-source" aria-label={t('来源项目')} value={filter} onChange={event => setFilter(event.target.value)}>
          <option value="">{group.name} · {t('全部项目')}</option>
          {usable.map(project => <option key={project.id} value={project.id}>{project.name}</option>)}
        </select>
        <button type="button" onClick={() => { refreshRuns?.(); setRevision(value => value + 1); }}>{t('刷新')}</button>
        <button type="button" onClick={edit}>{t('编辑项目汇总')}</button>
        {tools}
      </>}
      navigation={navigation}>
      {tab === '候选方案' ? undefined : section}
    </OverviewCandidates>
    {tab === '候选方案' && (!filter || filter === currentId) &&
      visible.some(project => project.id === currentId) && currentProgress}
  </section>;
}

function GroupRun({ run }: { run: SourcedRun }) {
  return <a className="card run-card" href={projectPageHref(studyHref(run), run.sourceProject.id)}>
    <div className="section-head">
      <strong>{run.title || run.id}</strong>
      {run.state === 'finished' && !run.task_error ? <ResultLevel stopReason={run.stop_reason} level={run.result_level} />
        : run.task_state ? <TaskBadge state={run.task_state} error={run.task_error} /> : <StateBadge state={run.state} />}
    </div>
    <span className="small muted">{run.sourceProject.name} · {startTime(run.started)}</span>
  </a>;
}

function SourceExperiments({ projectId, revision }: { projectId: string; revision: number }) {
  const t = useT();
  return <div className="stack">
    <a className="small" href={projectPageHref('#/files', projectId)}>{t('打开原项目 Memory')}</a>
    <ExperimentMemory key={revision} projectId={projectId} />
  </div>;
}
