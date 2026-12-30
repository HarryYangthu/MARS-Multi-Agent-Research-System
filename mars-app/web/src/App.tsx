import { HistoryPage } from './pages/HistoryPage';
import { HistoryAccess } from './components/HistoryAccess';
import { ProjectReadiness } from './components/ProjectReadiness';
import { memoryScope } from './projectSetup';
import { ErrorBoundary } from './components/ErrorBoundary';
import { useEffect, useRef, useState, type CSSProperties } from 'react';
import { api, studyHref, type Project, type RunSummary } from './api';
import { RemoveDialog } from './components/RemoveDialog';
import { RenameDialog } from './components/RenameDialog';
import { commands, type CommandRecord } from './commandClient';
import { RunList, ResearchList } from './pages/RunList';
import { ResearchOverview, topicHref, topicProjects, projectHref } from './pages/ResearchOverview';
import { projectPageHref } from './projects';
import { SystemView } from './components/SystemView';
import { RunView } from './pages/RunView';
import { NewRun } from './pages/NewRun';
import { HpoList, HpoView } from './pages/Hpo';
import { VerifyList, VerifyView } from './pages/Verify';
import { Models } from './pages/Models';
import { Doctor } from './components/Doctor';
import { Compute } from './pages/Compute';
import { Files } from './pages/Files';
import { DatasetManager } from './components/Datasets';
import { NewProject, ProjectSwitch } from './pages/Projects';
import { linkedProjectGroup, overviewHash, projectIdentity, readLocal, writeLocal, useProjects, type ProjectGroup } from './projects';
import { needsAttention, useInbox } from './activity';
import { ErrorNote, Splitter, useSplit, eventText, errorText, PopupMenu } from './components/ui';
import { useAlertNotifications, useNotificationPermission } from './notify';
import { usePrefs, useT, type Theme } from './prefs';
import { Experiments } from './pages/Experiments';
import { Figures } from './pages/Figures';
import { Batch } from './pages/Batch';
import { TaskFrame } from './components/TaskFrame';
import { CommandBar, CommandProvider } from './components/CommandBar';
import { Reports } from './pages/Reports';
import { ResultLevel, TaskBadge } from './components/TaskBadge';
import { startTime } from './experimentTable';

type Route =
  | { page: 'topic'; topic: string; scope: string; start: boolean }
  | { page: 'archive' }
  | { page: 'unavailable' }
  | { page: 'list'; linkedGroup?: ProjectGroup; editGroup?: boolean }
  | { page: 'run'; id: string }
  | { page: 'new' }
  | { page: 'research' }
  | { page: 'research-new'; id: string }
  | { page: 'experiments' }
  | { page: 'batch-new' }
  | { page: 'job'; id: string }
  | { page: 'figures'; id?: string }
  | { page: 'reports'; id?: string }
  | { page: 'refine' }
  | { page: 'models' }
  | { page: 'compute' }
  | { page: 'files' }
  | { page: 'datasets' }
  | { page: 'projects' }
  | { page: 'project-new' }
  | { page: 'project-settings' }
  | { page: 'settings' }
  | { page: 'verify' }
  | { page: 'verify-new' }
  | { page: 'verify-view'; id: string }
  | { page: 'hpo' }
  | { page: 'hpo-new' }
  | { page: 'hpo-view'; id: string };

function parse(hash: string): Route {
  const parts = hash.split('?')[0].replace(/^#\/?/, '').split('/').filter(Boolean).map((value) => {
    try { return decodeURIComponent(value); } catch { return value; }
  });
  if (parts[0] === 'topics') {
    const query = new URLSearchParams(hash.split('?')[1]);
    return { page:'topic', topic:parts[1] ?? '', scope:query.get('scope') ?? '', start:query.get('start') === '1' };
  }
  if (parts[0] === 'archive') return { page:'archive' };
  if (parts[0] === 'projects' && parts[1] === 'new') return { page: 'project-new' };
  if (parts[0] === 'projects') return { page: 'projects' };
  if (parts[0] === 'project' && parts[1] === 'settings') return { page: 'project-settings' };
  if (parts[0] === 'settings') return { page: 'settings' };
  if (parts[0] === 'datasets' || (parts[0] === 'files' && new URLSearchParams(hash.split('?')[1]).get('tab') === 'datasets')) return { page: 'datasets' };
  if (parts[0] === 'files') return { page: 'files' };
  if (parts[0] === 'runs' && parts[1]) return { page: 'run', id: parts[1] };
  if (parts[0] === 'new') return { page: 'new' };
  if (parts[0] === 'experiments') return { page: 'experiments' };
  if (parts[0] === 'batch') return { page: 'batch-new' };
  if (parts[0] === 'jobs' && parts[1]) return { page: 'job', id: parts[1] };
  if (parts[0] === 'reports') return { page: 'reports', id: parts[1] };
  if (parts[0] === 'figures') return { page: 'figures', id: parts[1] };
  if (parts[0] === 'research' && parts[1] === 'new') return { page: 'research-new', id: parts[2] ?? '' };
  if (parts[0] === 'research') return { page: 'research' };
  if (parts[0] === 'refine') return { page: 'refine' };
  if (parts[0] === 'models') return { page: 'models' };
  if (parts[0] === 'compute') return { page: 'compute' };
  if (parts[0] === 'verify' && parts[1] === 'new') return { page: 'verify-new' };
  if (parts[0] === 'verify' && parts[1]) return { page: 'verify-view', id: parts[1] };
  if (parts[0] === 'verify') return { page: 'verify' };
  if (parts[0] === 'hpo' && parts[1] === 'new') return { page: 'hpo-new' };
  if (parts[0] === 'hpo' && parts[1]) return { page: 'hpo-view', id: parts[1] };
  if (parts[0] === 'hpo') return { page: 'hpo' };
  const overview = overviewHash(hash);
  if (overview.split('?')[0] === '#/') {
    const linkedGroup = linkedProjectGroup(overview);
    const editGroup = new URLSearchParams(overview.split('?')[1]).get('editGroup') === '1';
    if (linkedGroup || editGroup) return { page: 'list', linkedGroup: linkedGroup ?? undefined, editGroup };
  }
  return { page: 'list' };
}

const historyId = () => /^#\/history\/([a-zA-Z0-9_-]+)(?:\?|$)/.exec(window.location.hash)?.[1];

export function App() {
  const [archived, setArchived] = useState(historyId);
  useEffect(() => {
    const follow = () => setArchived(historyId());
    window.addEventListener('hashchange', follow);
    return () => window.removeEventListener('hashchange', follow);
  }, []);
  const { current, loading } = useProjects();
  const t = useT();
  if (archived) return <ErrorBoundary resetKey={archived}><HistoryPage key={archived} ident={archived} /></ErrorBoundary>;
  if (loading) return <div className="page">{t('正在打开项目…')}</div>;
  return <CommandProvider key={current?.id ?? 'empty'}><Workspace /></CommandProvider>;
}

function Workspace() {
  const t = useT();
  const [route, setRoute] = useState<Route>(() => parse(window.location.hash));
  const [runs, setRuns] = useState<RunSummary[] | null>(null);
  const [runsError, setRunsError] = useState('');
  const pendingDraft = useRef<{ id: string; saved: Promise<RunSummary> } | null>(null);
  const [createError, setCreateError] = useState('');
  const [revision, setRevision] = useState(0);
  const refreshRuns = (removed?: string, renamed?: { id: string; name: string }) => {
    if (removed) setRuns(items => items?.filter(run => run.id !== removed) ?? null);
    if (renamed) setRuns(items => items?.map(run => run.id === renamed.id ? { ...run, title: renamed.name } : run) ?? null);
    setRevision(value => value + 1);
  };
  const { current, error, research } = useProjects();
  const [collapsed, setCollapsed] = useState(() => readLocal('mars.sidebar.collapsed', false));
  const toggleSidebar = () => { writeLocal('mars.sidebar.collapsed', !collapsed); setCollapsed(!collapsed); };
  const sidebar = useSplit('mars.sidebar', 248, 190, () => Math.min(420, window.innerWidth - 640), 'before');

  useEffect(() => {
    let mounted = true;
    const onChange = async () => {
      const locationHash = window.location.hash;
      const hash = overviewHash(locationHash);
      if (hash !== locationHash) window.history.replaceState(window.history.state, '', hash);
      const next = parse(hash);
      const requested = new URLSearchParams(hash.split('?')[1]).get('project');
      // The provider remounts the workspace for a new project. Never issue a draft
      // write on the old project's behalf while that transition is pending.
      if (requested && (requested !== current?.id || current.missing)) {
        setRoute({page:'unavailable'});
        return;
      }
      if (!requested && current && (next.page === 'run' || (next.page === 'research-new' && next.id))) {
        window.history.replaceState(window.history.state, '', projectPageHref(hash, current.id));
      }
      if (next.page === 'research-new' && !next.id && current && !current.demo) {
        if (!pendingDraft.current) {
          const id = 'research-' + crypto.randomUUID();
          pendingDraft.current = { id, saved: api.saveStudyDraft(id) };
        }
        const { id, saved } = pendingDraft.current;
        setCreateError('');
        try {
          const draft = await saved;
          if (!mounted) return;
          pendingDraft.current = null;
          setRuns(items => [draft, ...(items ?? []).filter(item => item.id !== id)]);
          setRevision(value => value + 1);
          if (window.location.hash === hash) {
            window.history.replaceState(null, '', projectPageHref('#/research/new/' + id, current.id));
            setRoute({ page: 'research-new', id });
          }
        } catch (e) {
          if (mounted) {
            pendingDraft.current = null;
            setCreateError((e as Error).message);
            if (window.location.hash === hash) window.location.replace('#/research');
          }
        }
        return;
      }
      setRoute(next);
    };
    onChange();
    window.addEventListener('hashchange', onChange);
    return () => { mounted = false; window.removeEventListener('hashchange', onChange); };
  }, [current?.id]);

  useEffect(() => {
    if (!current?.id) return;
    let alive = true;
    let timer = 0;
    const load = async () => {
      try {
        const items = await api.runs(true);
        if (alive) { setRuns(items); setRunsError(''); }
      } catch (e) {
        if (alive) setRunsError((e as Error).message);
      } finally {
        if (alive) timer = window.setTimeout(load, 10000);
      }
    };
    void load();
    return () => { alive = false; window.clearTimeout(timer); };
  }, [current?.id, revision]);

  useEffect(() => {
    if (route.page === 'research-new' && runs?.some(run => !run.draft && run.id === route.id)) {
      if (current) window.location.replace(projectPageHref('#/runs/' + encodeURIComponent(route.id), current.id));
    }
  }, [route, runs, current?.id]);

  const creatingDraft = route.page === 'research-new' && !route.id && !current?.demo;
  const startedRuns = runs?.filter(run => !run.draft) ?? null;
  const overview = route.page === 'topic' ? <ResearchOverview key={route.topic} {...route} /> : null;
  const archive = route.page === 'archive' && research?.history ? <HistoryAccess folder={research.history} /> : null;
  const scoped = route.page !== 'topic' && route.page !== 'archive' && route.page !== 'unavailable';
  const invalidStudy = (route.page === 'run' || route.page === 'research-new' && !!route.id) &&
    runs !== null && !runs.some(run => run.id === route.id);
  const unavailable = route.page === 'unavailable' || invalidStudy;
  if (!current) return <main className="page stack">
    <nav className="actions"><a href="#/projects/new">{t('新建项目')}</a><a href="#/projects">{t('打开已有文件夹')}</a><a href="#/models">{t('模型连接')}</a></nav>
    {error && <ErrorNote error={error} />}
    {research?.configured && research.topics.map(item => <a key={item.name} href={topicHref(item.name)}>{t('研究')} · {item.name}</a>)}
    {research?.history && !archive && !overview && route.page !== 'projects' && route.page !== 'models' && <HistoryAccess folder={research.history} />}
    <ErrorBoundary resetKey={route.page}>{overview || archive || (route.page === 'models' ? <Models /> : route.page === 'projects' ? <ProjectSwitch /> : <NewProject />)}</ErrorBoundary>
  </main>;

  return (
    <div className={sidebar.dragging ? 'app dragging' : 'app'} style={{ gridTemplateColumns: `${collapsed ? 42 : sidebar.width}px ${collapsed ? 0 : 6}px minmax(0, 1fr)` }}>
      <ErrorBoundary resetKey={current.id}><Sidebar collapsed={collapsed} toggle={toggleSidebar} route={route} runs={runs} refresh={refreshRuns} /></ErrorBoundary>
      {collapsed ? <span /> : <Splitter dragging={sidebar.dragging} handle={sidebar.handle} label="侧边栏宽度" />}
      <main className="content" style={{ '--sidebar-width': `${collapsed ? 42 : sidebar.width}px` } as CSSProperties}>
        <div className="workspace-body">{createError && <ErrorNote error={createError} />}<ErrorBoundary resetKey={JSON.stringify(route)}>{unavailable ?
          <section className="page stack"><ErrorNote error={t({zh:'项目或研究任务不可用，请重新选择。',en:'Project or study unavailable. Select another project.'})} /><a href="#/projects">{t('项目管理')}</a></section>
          : creatingDraft ? <p>{t('正在读取…')}</p> : (route.page === 'run' || route.page === 'research-new' && !current.demo) ? (
          <Study key={route.id} id={route.id} draft={route.page === 'research-new'} run={runs?.find(item => item.id === route.id)} width={collapsed ? 42 : sidebar.width} />
        ) : (
          <div className="page">
            <BackLink route={route} />
            {overview}{archive}
            {route.page === 'list' && <RunList runs={startedRuns} error={runsError}
              linkedGroup={route.linkedGroup} editGroup={route.editGroup} refreshRuns={refreshRuns} />}
            {route.page === 'new' && <NewRun />}
            {route.page === 'research' && <ResearchList runs={runs} error={runsError} refresh={refreshRuns} />}
            {route.page === 'research-new' && <p>{t('演示项目（只读）')}</p>}
            {route.page === 'experiments' && <Experiments />}
            {route.page === 'batch-new' && <Batch />}
            {route.page === 'job' && <TaskFrame id={route.id} />}
            {route.page === 'reports' && <Reports key={route.id ?? 'new'} id={route.id} />}
            {route.page === 'figures' && <Figures key={route.id ?? 'new'} id={route.id} runs={startedRuns} />}
            {route.page === 'refine' && <NewRun scenario="refine" />}
            {route.page === 'files' && <Files project={current} readOnly={current?.demo} memoryPath={memoryScope(current?.config.memory_library)} />}
            {route.page === 'datasets' && <section className="stack"><h1>{t('数据集管理')}</h1><DatasetManager /></section>}
            {route.page === 'projects' && <ProjectSwitch />}
            {route.page === 'project-new' && <NewProject key="new" />}
            {route.page === 'project-settings' && <>{!current?.demo && <ProjectReadiness key={`ready-${current?.id}`} />}<NewProject key={current?.id} editing /></>}
            {route.page === 'settings' && <SettingsHome />}
            {route.page === 'models' && <Models />}
            {route.page === 'compute' && <Compute />}
            {route.page === 'verify' && <VerifyList />}
            {route.page === 'verify-new' && <NewRun scenario="verify" />}
            {route.page === 'verify-view' && <TaskFrame id={route.id}><VerifyView id={route.id} /></TaskFrame>}
            {route.page === 'hpo' && <HpoList />}
            {route.page === 'hpo-new' && <NewRun scenario="hpo" />}
            {route.page === 'hpo-view' && <TaskFrame id={route.id}><HpoView id={route.id} /></TaskFrame>}
          </div>
        )}
      </ErrorBoundary></div><ErrorBoundary resetKey={current.id}>{scoped && !unavailable && !creatingDraft &&
        (!(route.page === 'run' || route.page === 'research-new') || runs !== null) &&
        <CommandBar key={route.page === 'research-new' || route.page === 'run' ? route.page + route.id : 'workbench'} page={route.page} objectId={'id' in route ? route.id : undefined} runs={startedRuns} run={route.page === 'run' ? runs?.find((run) => run.id === route.id) : undefined} />}</ErrorBoundary>
      </main>
    </div>
  );
}

function Study({ id, run, width, draft }: { id: string; run?: RunSummary; width: number; draft: boolean }) {
  const { current } = useProjects();
  const [system, setSystem] = useState(() => draft || new URLSearchParams(window.location.search).get('system') === '1');
  const t = useT();
  return <><div className="tabs study-tabs">
    <button aria-pressed={system} onClick={() => setSystem(true)}>{t('系统视图')}</button>
    <button aria-pressed={!system} onClick={() => setSystem(false)}>{t('详情')}</button>
    {current?.placement && <span className="scope-trail study-scope small">
      <a href={topicHref(current.placement.topic)}>{current.placement.topic}</a><span>/</span>
      <a href={projectPageHref('#/', current.id)}>{current.name}</a><span>/</span>
      <span>{run?.title || (draft ? t('新建研究') : id)}</span>
    </span>}
  </div>{system ? <SystemView id={id} draft={draft} run={run} /> : draft ?
    <DraftDetails id={id} /> : <RunView id={id} sidebarWidth={width} />}</>;
}

function DraftDetails({ id }: { id: string }) {
  const t = useT();
  const [history, setHistory] = useState<CommandRecord[]>([]);
  const [error, setError] = useState('');
  useEffect(() => {
    let active = true;
    const load = () => commands.history(id).then(rows => { if (active) { setHistory(rows); setError(''); } },
      e => { if (active) setError(e.message); });
    void load();
    const timer = window.setInterval(load, 5000);
    return () => { active = false; window.clearInterval(timer); };
  }, [id]);
  const plan = history.find(row => row.result?.action === 'research')?.result?.args;
  const goal = plan?.objective || history.at(-1)?.command.text;
  return <section className="page stack"><h1>{plan?.title || t('新建研究')}</h1>
    {error && <ErrorNote error={error} />}
    {goal && <div><h2>{t('研究目标')}</h2><p>{goal}</p></div>}
    <p className="muted">{t('在下方对话栏输入研究目标，确认启动建议后点击 Start。')}</p>
  </section>;
}

export function Sidebar({ route, runs, refresh, collapsed, toggle }: {
  collapsed?: boolean; toggle?: () => void;
  route: Route; runs: RunSummary[] | null; refresh: (removed?: string, renamed?: { id: string; name: string }) => void;
}) {
  const t = useT();
  const { theme, setTheme, lang, setLang } = usePrefs();
  useAlertNotifications();
  const { current, projects, select, reload, research } = useProjects();
  const top = route.page === 'topic';
  const globalPage = top || route.page === 'archive' || route.page === 'unavailable';
  const topic = top ? route.topic : current?.placement?.topic;
  const topics = research?.configured && research.exists ? research.topics : [];
  const choices = topic && research ? topicProjects(projects, research, topic) : projects.filter(p => !p.placement);
  const scopedHref = (url: string) => current?.placement ? projectPageHref(url, current.id) : url;
  const [action, setAction] = useState<{ kind: 'rename' | 'remove'; project: Project; run?: RunSummary } | null>(null);
  const inbox = useInbox(runs);
  const creating = route.page === 'project-new';
  const flagged = new Set(inbox.items.map((item) => item.run.id));
  const pinKey = 'mars.pins.' + current?.id;
  const [pins, setPins] = useState<string[]>(() => readLocal(pinKey, []));
  const [newest, ...older] = [...(runs ?? [])].sort((a, b) => (b.started ?? '').localeCompare(a.started ?? ''));
  const pinned = older.filter(run => pins.includes(run.id));
  const remaining = older.filter(run => !pins.includes(run.id));
  const currentRun = route.page === 'run' || route.page === 'research-new' ? route.id : null;
  const listRef = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (currentRun === newest?.id && listRef.current) listRef.current.scrollTop = 0;
  }, [currentRun, newest?.id]);
  const nav: [string, string, boolean][] = [
    ['#/', '概览', route.page === 'list'],
    ['#/research', topics.length ? '研究任务' : '研究', ['research', 'research-new', 'run', 'new', 'refine', 'verify-new', 'hpo-new'].includes(route.page)],
    ['#/files', 'Memory', route.page === 'files'],
    ['#/settings', '设置', ['settings', 'models', 'project-settings', 'compute', 'datasets'].includes(route.page)],
  ];
  const themes: [Theme, string][] = [['light', '浅色'], ['dark', '深色'], ['system', '跟随系统']];

  const rowActions = (project: Project, run?: RunSummary) => {
    const name = run ? run.title || run.id : project.name;
    const renameLabel = `${t(run ? '重命名研究' : '重命名项目')} · ${name}`;
    const removeLabel = `${t(run ? '删除研究' : '删除项目')} · ${name}`;
    return <span className="side-actions">
      {run && <button type="button" aria-label={t(pins.includes(run.id) ? '取消置顶' : '置顶研究')} aria-pressed={pins.includes(run.id)} onClick={() => {
        const next = pins.includes(run.id) ? pins.filter(id => id !== run.id) : [...pins, run.id];
        writeLocal(pinKey, next); setPins(next);
      }}>⤒</button>}
      <button type="button" aria-label={renameLabel} title={renameLabel} onClick={() => setAction({ kind: 'rename', project, run })}>✎</button>
      <button type="button" aria-label={removeLabel} title={removeLabel} onClick={() => setAction({ kind: 'remove', project, run })}>×</button>
    </span>;
  };
  const attentionNote = (run: RunSummary) =>
    run.state === 'waiting_approval' ? `◆ ${t('等待确认')}` : !needsAttention(run) ? `● ${t('新结果')}` : run.alerts[0] ? `△ ${t(run.alerts[0].code === 'stopped' ? '进程已退出' : run.alerts[0].code === 'stalled' ? '可能停滞' : '模型服务异常')}` : '';
  const runLink = (run: RunSummary) => {
    const note = run.draft ? t('未启动') : flagged.has(run.id) ? attentionNote(run)
      : run.state === 'running' ? eventText(run.last_event?.message ?? '') : '';
    return (
      <div key={run.id} className="side-item"><a className={run.id === currentRun ? 'side-run active' : 'side-run'} href={studyHref(run, current?.id)}
        aria-current={run.id === currentRun ? 'page' : undefined}>
        <strong>{run.title || t(run.draft ? '新研究' : '研究')}</strong><span className="small muted">{startTime(run.started)}</span>
        {run.state === 'finished' && !run.task_error ? <ResultLevel stopReason={run.stop_reason} level={run.result_level} /> : run.task_state && <TaskBadge state={run.task_state} error={run.task_error} />}
        {run.task_error && <span className="small tone-bad-text">{errorText(run.task_error)}</span>}
        {note && <span className="small">{note}</span>}
      </a>{current && rowActions(current, run)}</div>
    );
  };


  if (collapsed) return <aside className="sidebar collapsed-side"><button onClick={toggle} aria-label={t('展开侧边栏')}>»</button></aside>;
  return (
    <aside className="sidebar" aria-label={t('导航')}>
      <div className="section-head"><a className="brand" href="#/">MARS <span className="small muted">RESEARCH</span></a><button onClick={toggle} aria-label={t('收起侧边栏')}>«</button></div>
      {!!topics.length && !creating && <div className="research-selector">
        <a className={top ? 'active' : ''} href={topicHref(topic || topics[0].name)}>
          <span className="small muted">{t('研究')}</span>
          <strong>{topic || t(current?.demo ? '演示' : '独立项目')}</strong><span aria-hidden="true">›</span>
        </a>
        <PopupMenu><summary aria-label={t('切换研究')}>⌄</summary><div className="project-popover topic-options">
          {topics.map(row => <a key={row.name} href={topicHref(row.name)}>{row.name}</a>)}
          {projects.filter(p => !p.placement && !p.missing).map(p =>
            <a key={p.id} href={projectPageHref('#/',p.id)}>{t(p.demo ? '演示' : '独立项目')} · {p.name}</a>)}
          <a href="#/projects/new?newTopic=1">+ {t('新建研究领域')}</a><a href="#/projects">{t('项目管理')}</a>
        </div></PopupMenu>
      </div>}
      {creating ? <div className="project-creating"><span className="small muted">{t('项目')}</span><strong>{t('新项目 · 设置中')}</strong></div> : <PopupMenu className="project-menu" key={current?.id}>
        <summary title={top ? topic : current?.path} aria-label={t('切换项目')}><span><span className="small muted">{t('项目')}</span><strong>{top ? t('全部项目') : current?.name}</strong>{!top && current?.demo && <span className="tag">{t('演示')}</span>}</span><span aria-hidden="true">⌄</span></summary>
        <div className="project-popover">
          <span className="small muted">{topic || t('最近打开')}</span>
          {choices.map((project) => <div key={project.id} className="side-item"><button type="button" title={project.path} className={!top && current?.id === project.id ? 'selected' : ''} onClick={(e) => {
            select(project.id); const details = e.currentTarget.closest('details'); if (details) details.open = false;
          }}><strong>{project.name}</strong><span className="small muted ellipsis">{project.placement?.scope ? 'Common + ' + project.placement.scope : projectIdentity(project)}</span></button>{rowActions(project)}</div>)}
          <a href={topic ? projectHref(topic) : '#/projects/new'} onClick={(e) => { const details = e.currentTarget.closest('details'); if (details) details.open = false; }}>+ {t('新建项目')}</a>
          <a href="#/projects" onClick={(e) => { const details = e.currentTarget.closest('details'); if (details) details.open = false; }}>{t('项目管理')}</a>
        </div>
      </PopupMenu>}
      {top ? <nav className="side-nav" aria-label={t('功能')}>
        <a href={topicHref(topic!)} className="active" aria-current="page">{t('研究概览')}</a>
        <a href={topicHref(topic!, 'Common')}>{t('共享知识')}</a>
        <a href="#/projects">{t('项目管理')}</a>
      </nav> : <nav className="side-nav" aria-label={t('功能')}>
        {nav.map(([href, label, active]) => (
          <a key={href} href={scopedHref(href)} className={active ? 'active' : ''} aria-current={active ? 'page' : undefined}
            aria-disabled={creating || undefined} tabIndex={creating ? -1 : undefined} onClick={(event) => { if (creating) event.preventDefault(); }}>
            <span className="nav-label"><span className="nav-glyph" aria-hidden="true">{href === '#/' ? '⌂' : href === '#/experiments' ? '▤' : href === '#/research' ? '◇' : href === '#/files' ? '▧' : href === '#/figures' ? '▥' : '⚙'}</span>{t(label)}</span>
            {href === '#/' && inbox.items.length > 0 && <span className="count">{inbox.items.length}</span>}
          </a>
        ))}
      </nav>}
      {top ? <a className="button primary" href={topicHref(topic!, route.scope, true)}>+ {t('新建研究')}</a>
        : current && !current.demo && !creating && !globalPage && <a className="button" href={scopedHref('#/research/new')}>+ {t('新建研究')}</a>}
      {!creating && research?.history && (research.history.available > 0 || research.history.connected > 0) &&
        <a className="button small" href="#/archive?history=1">{t({zh: '历史研究', en: 'Research history'})} · {t({zh:'已接入',en:'Connected'})} {research.history.connected}</a>}
      <div className="side-runs" ref={listRef}>
        {globalPage ? null : creating ? <span className="side-group">{t('暂无运行')}</span> : <>
        {runs === null && <span className="side-group">{t('正在读取…')}</span>}
        {newest && runLink(newest)}
        {pinned.length > 0 && <span className="side-group">{t('已置顶')}</span>}
        {pinned.map(runLink)}
        {pinned.length > 0 && remaining.length > 0 && <span className="side-group">{t('研究')}</span>}
        {remaining.map(runLink)}
        </>}
      </div>
      <div className="side-foot">
        {action?.kind === 'remove' && <RemoveDialog project={action.project} run={action.run} onClose={() => setAction(null)}
          onRemoved={async () => {
            if (action.run) refresh(action.run.id);
            if ((action.run && currentRun === action.run.id) || (!action.run && current?.id === action.project.id)) window.location.hash = '#/';
            await reload();
          }} />}
        {action?.kind === 'rename' && <RenameDialog project={action.project} run={action.run} onClose={() => setAction(null)}
          onSaved={async name => { if (action.run) refresh(undefined, { id: action.run.id, name }); await reload(); }} />}
        <div className="seg" role="group" aria-label={t('主题')}>
          {themes.map(([value, label]) => (
            <button key={value} type="button" className={theme === value ? 'on' : ''} aria-pressed={theme === value} onClick={() => setTheme(value)}>
              {t(label)}
            </button>
          ))}
        </div>
        <div className="seg" role="group" aria-label="Language">
          <button type="button" className={lang === 'zh' ? 'on' : ''} aria-pressed={lang === 'zh'} onClick={() => setLang('zh')}>中文</button>
          <button type="button" className={lang === 'en' ? 'on' : ''} aria-pressed={lang === 'en'} onClick={() => setLang('en')}>English</button>
        </div>
      </div>
    </aside>
  );
}

/** One level up from every page except home; detail pages of searches and checks have their own list link. */
const PARENT: Partial<Record<Route['page'], [string, string]>> = {
  new: ['#/research', '研究'], 'research-new': ['#/research', '研究'], refine: ['#/experiments', '实验'], 'verify-new': ['#/experiments', '实验'], 'hpo-new': ['#/experiments', '实验'], 'batch-new': ['#/experiments', '实验'],
  files: ['#/', '返回首页'], compute: ['#/', '返回首页'], settings: ['#/', '返回首页'], projects: ['#/', '返回首页'],
  'project-new': ['#/', '返回首页'], 'project-settings': ['#/settings', '返回设置'], models: ['#/settings', '返回设置'], datasets: ['#/settings', '返回设置'],
  verify: ['#/', '返回首页'], hpo: ['#/', '返回首页'],
};

function BackLink({ route }: { route: Route }) {
  const t = useT();
  const parent = PARENT[route.page];
  return parent ? <a className="back-link" href={parent[0]}>← {t(parent[1])}</a> : null;
}

export function SettingsHome() {
  const t = useT();
  const notifications = useNotificationPermission();
  const { current } = useProjects();
  const [autoResume, setAutoResume] = useState<boolean | null>(null);
  const [error, setError] = useState('');
  const [saving, setSaving] = useState(false);
  useEffect(() => { api.jobSettings().then((value) => setAutoResume(value.auto_resume), (e: Error) => setError(e.message)); }, []);
  return <section className="stack"><h1>{t('设置')}</h1><div className="project-tiles">
    <a className="card run-card" href="#/project/settings"><h2>{t('项目设置')}</h2><span className="muted">{current?.name}</span></a>
    <a className="card run-card" href="#/datasets"><h2>{t('数据集管理')}</h2></a>
    <a className="card run-card" href="#/models"><h2>{t('模型连接')}</h2></a>
    <a className="card run-card" href="#/compute"><h2>{t('算力')}</h2></a>
  </div>
    <Doctor />
    <div className="card section-head"><strong>{t('系统通知')}</strong>
      {notifications.permission === 'default' && <button onClick={notifications.request}>{t('开启系统通知')}</button>}
      {notifications.permission === 'granted' && <span className="badge tone-good">{t('已开启')}</span>}
      {notifications.permission === 'denied' && <div className="actions" aria-label={t('系统通知被浏览器禁止')}><span className="badge tone-muted">{t('已禁止')}</span>{notifications.canRequest && <button onClick={notifications.request}>{t('重新申请')}</button>}</div>}
      {notifications.permission === 'unsupported' && <span>{t('不可用')}</span>}
    </div>
    {!current?.demo && <label className="card inline"><input type="checkbox" checked={autoResume === true} disabled={autoResume === null || saving}
      onChange={async (event) => {
        const value = event.target.checked;
        setSaving(true);
        try { setAutoResume((await api.saveJobSettings(value)).auto_resume); setError(''); }
        catch (e) { setError((e as Error).message); }
        finally { setSaving(false); }
      }} />{t('启动时自动继续')}</label>}
    {error && <ErrorNote error={error} />}
  </section>;
}
