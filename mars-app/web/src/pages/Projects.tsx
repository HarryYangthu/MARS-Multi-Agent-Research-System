import { DatasetEditor, RemoteDatasetPicker, addRemoteDatasets } from '../components/Datasets';
import { useEffect, useState } from 'react';
import { api, setApiProject, type ModelsView, type PreflightCheck, type ProjectConfig, type RemoteProbe } from '../api';
import { PathPicker } from '../components/PathPicker';
import { ContextAccess } from '../components/ContextAccess';
import { HistoryAccess } from '../components/HistoryAccess';
import { ResearchFolders, projectFolder, type FolderDraft } from '../components/ResearchFolders';
import { ErrorNote, OperationProgress } from '../components/ui';
import { readLocal, useProjects, writeLocal, projectIdentity } from '../projects';
import { useT } from '../prefs';
import { useConfirm } from '../components/Confirm';
import { RemoveDialog } from '../components/RemoveDialog';
import type { Project } from '../api';
import { memoryScope } from '../projectSetup';

const STEPS = ['项目文件夹', '模型连接', '代码与资料', '执行环境', '研究数据', '预检并创建'];
export function restoreProjectStep(draft: { step: number; step_order?: number } | null): number {
  const step = draft?.step ?? 0;
  return Math.max(0, Math.min(5, draft?.step_order === 2 ? step : step === 3 ? 4 : step === 4 ? 3 : step));
}
const EMPTY: ProjectConfig = { name: '', objective: '', repo: { path: '', ref: 'HEAD', commit: '', editable_files: [] },
  datasets: [], context_sources: [], remote: { enabled: false, name: '', device: 'cuda:0', parallel: 2, data_path: '' }, model_mode: 'shared' };


export function ProjectSwitch() {
  const t = useT();
  const { current, projects, research, select, reload, error: loadError } = useProjects();
  const [picker, setPicker] = useState(false);
  const [path, setPath] = useState('');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [relocating, setRelocating] = useState('');
  const [removing, setRemoving] = useState<Project | null>(null);
  const open = async (value: string) => {
    setBusy(true); setError('');
    try { const found = relocating ? await api.relocateProject(relocating, value) : await api.openProject(value); await reload(found.id); window.location.hash = '#/'; }
    catch (e) { setError((e as Error).message); } finally { setBusy(false); }
  };
  return <section className="stack project-switch-page">
    <div className="page-head"><div><h1>{t('项目切换')}</h1></div>
      <a className="button" href="#/?editGroup=1">{t('编辑项目汇总')}</a></div>
    {(error || loadError) && <ErrorNote error={error || loadError} />}
    {research && <ResearchFolders key={research.root} research={research} />}
    {research?.history && <HistoryAccess folder={research.history} />}
    {busy && <OperationProgress title={path || t('打开项目')} stage="正在打开…" />}
    <div className="project-tiles">{projects.map((project) => <div className="managed-item" key={project.id}><button type="button"
      title={project.path} className={`project-tile card${project.id === current?.id ? ' selected' : ''}`} onClick={() => {
        if (project.missing) { setRelocating(project.id); setPath(project.path); setPicker(true); } else select(project.id);
      }}>
      <div className="section-head"><strong>{project.name}</strong>{project.id === current?.id && <span className="badge tone-info">{t('当前')}</span>}</div>
      <span className="mono small muted">{projectIdentity(project)}</span>
      <span className="small">{t(project.missing ? '重新定位项目' : project.connected ? '已连接研究内核' : '项目文件与产物浏览')}</span>
    </button><button className="remove-item" onClick={() => setRemoving(project)}>{t('删除项目')}</button></div>)}</div>
    {removing && <RemoveDialog project={removing} onClose={() => setRemoving(null)} onRemoved={() => reload()} />}
    <div className="actions"><a className="button primary" href="#/projects/new">+ {t('新建项目')}</a>
      <button type="button" onClick={() => { setRelocating(''); setPicker(true); }}>{t('打开已有文件夹')}</button></div>
    <form className="card form" onSubmit={(e) => { e.preventDefault(); void open(path); }}>
      <label><span>{t('项目文件夹路径')}</span><input value={path} onChange={(e) => setPath(e.target.value)} placeholder="/…/my-research" /></label>
      <div className="actions"><button disabled={busy || !path.trim()}>{busy ? t('正在打开…') : t(relocating ? '重新定位项目' : '打开项目')}</button></div>
    </form>
    {picker && <PathPicker onClose={() => setPicker(false)} onPick={(p) => { setPath(p); void open(p); }} />}
  </section>;
}

export function NewProject({ editing = false }: { editing?: boolean }) {
  const t = useT();
  const confirm = useConfirm();
  const { current, defaultParent, reload, research } = useProjects();
  const query = new URLSearchParams(window.location.hash.split('?')[1]);
  const createTopic = !editing && query.get('newTopic') === '1';
  const source = !editing && research?.topics.find(item => item.name === query.get('topic'));
  const topic = source ? source.name : '';
  const layer = query.get('scope') ?? '';
  const scope = source && source.scopes.includes(layer) ? layer : '';
  const draftKey = editing ? `mars.project.settings.${current?.id}` : createTopic ? 'mars.project.draft.new-topic' : topic
    ? 'mars.project.draft.' + JSON.stringify([research?.root, topic, scope]) : 'mars.project.draft';
  const [draft] = useState(() => readLocal<{ config: ProjectConfig; path: string; step: number; step_order?: number; folders?: FolderDraft } | null>(draftKey, null));
  const [config, setConfig] = useState<ProjectConfig>(() => editing && current ? { ...EMPTY, ...current.config, name: current.name ?? '' } : draft?.config ?? EMPTY);
  const [manualPath, setPath] = useState(() => editing ? current?.path ?? '' : draft?.path ?? `${defaultParent}/`);
  const changedRoot = !!draft?.folders?.root && draft.folders.root !== research?.root;
  const [folders, setFolders] = useState<FolderDraft>(() => changedRoot ? {} : draft?.folders ??
    (topic || createTopic ? {root:research?.root,topic,scope} : { manual: !!draft?.config?.name && !editing }));
  const automatic = !editing && research && !folders.manual;
  const setup = automatic && (!research.configured || !research.exists || !!research.error);
  const destination = automatic && !setup ? projectFolder(research, folders, config.name) : undefined;
  const placement = destination?.placement;
  const path = destination?.path ?? manualPath;
  const incomplete = !config.name.trim() || !path.trim() || (placement && !placement.topic);
  const fingerprint = JSON.stringify([path, config, placement]);
  const [step, setStep] = useState(() => changedRoot ? 0 : restoreProjectStep(draft));
  const [checks, setChecks] = useState<PreflightCheck[] | null>(null);
  const [checkedFor, setCheckedFor] = useState('');
  const [models, setModels] = useState<ModelsView | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [picker, setPicker] = useState<{ files: boolean; initial?: string; choose: (p: string) => void; many?: (paths: string[]) => void } | null>(null);
  useEffect(() => { if (!setup) api.models().then(setModels, () => undefined); }, [setup]);
  useEffect(() => {
    if (!setup) writeLocal(draftKey, { config, path: manualPath, step, step_order: 2, folders: { ...folders, root: placement?.root } });
  }, [config, manualPath, step, folders, setup]);
  useEffect(() => { setChecks(null); }, [fingerprint]);
  const patch = (values: Partial<ProjectConfig>) => setConfig((c) => ({ ...c, ...values }));
  const repo = config.repo ?? EMPTY.repo!;
  const remote = config.remote ?? EMPTY.remote!;
  const datasets = config.datasets ?? [];
  // Picked files become paths relative to the repository; ones outside it are ignored.
  const addEditable = (paths: string[]) => {
    const root = repo.path.replace(/[\\/]+$/, '');
    const current = (Array.isArray(repo.editable_files) ? repo.editable_files : String(repo.editable_files ?? '').split('\n')).map((x) => x.trim()).filter(Boolean);
    const picked = paths.filter((p) => p.startsWith(`${root}/`) || p.startsWith(`${root}\\`)).map((p) => p.slice(root.length + 1).replace(/\\/g, '/'));
    patch({ repo: { ...repo, editable_files: [...new Set([...current, ...picked])] } });
  };
  const choosePath = (choose: (p: string) => void, files = false, initial?: string) => setPicker({ choose, files, initial });
  const [servers, setServers] = useState<{ name: string }[]>([]);
  const [probe, setProbe] = useState<RemoteProbe | { error: string } | null>(null);
  const [probing, setProbing] = useState(false);
  useEffect(() => { if (!setup) api.remoteServers?.().then((value) => setServers(value?.servers ?? []), () => undefined); }, [setup]);
  const checkServer = async () => {
    setProbing(true); setProbe(null);
    try { setProbe(await api.remoteCheck(remote.name ?? '')); } catch (e) { setProbe({ error: (e as Error).message }); }
    finally { setProbing(false); }
  };
  const addDatasets = (paths: string[]) => {
    const rows = [...datasets];
    for (const data of paths) {
      if (rows.some((row) => row.data === data)) continue;
      const base = data.replace(/[\\/]+$/, '').split(/[\\/]/).pop()!.replace(/\.[^.]+$/, '') || 'data';
      let name = base;
      for (let n = 2; rows.some((row) => row.name === name); n++) name = `${base}-${n}`;
      rows.push({ name, data });
    }
    patch({ datasets: rows });
  };
  const preflight = async () => {
    setBusy(true); setError('');
    try { setChecks((await api.projectPreflight(path, config, placement)).checks); setCheckedFor(fingerprint); } catch (e) { setError((e as Error).message); }
    finally { setBusy(false); }
  };
  const save = async () => {
    setBusy(true); setError('');
    try {
      let id = current?.id ?? '';
      if (editing && current && !current.builtin && path.trim() !== current.path) {
        // A new location moves the whole folder (runs, caches, .mars/project_id included); the project's id follows the path.
        if (!(await confirm(t('移动项目 {a} → {b}？', { a: current.path, b: path.trim() })))) return;
        id = (await api.moveProject(current.id, path.trim())).id;
        setApiProject(id);
      }
      const found = editing && current ? await api.saveProject(id, config) : await api.createProject(path, config, placement);
      writeLocal(draftKey, null); await reload(found.id); window.location.hash = '#/';
    } catch (e) { setError((e as Error).message); } finally { setBusy(false); }
  };
  if (setup && research) return <ResearchFolders research={research} onManual={() => setFolders({ manual: true })} />;
  return <section>
    <div className="page-head"><h1>{t(editing ? '项目设置' : '新建项目')}</h1><a className="button" href="#/">{t('稍后继续')}</a></div>
    {error && <ErrorNote error={error} />}
    {busy && <OperationProgress title={config.name || t('项目')} stage="进行中" />}
    <div className="wizard">
      <nav className="wizard-steps" aria-label={t('项目设置步骤')}>{STEPS.map((name, i) => <button type="button" key={name}
        aria-current={step === i ? 'step' : undefined} className={step === i ? 'on' : ''} onClick={() => setStep(i)}>
        <span className={`step-number${i < step ? ' done' : ''}`}>{i < step ? '✓' : i + 1}</span>{t(editing && i === 5 ? '预检并保存' : name)}
      </button>)}</nav>
      <div className="card form wizard-content">
        <div className="section-head"><h2>{t(editing && step === 5 ? '预检并保存' : STEPS[step])}</h2>
          {step === 0 && !editing && research && <button type="button" className="small" onClick={() => setFolders({ ...folders, manual: !folders.manual })}>
            {t(placement ? { zh: '单独指定项目位置', en: 'Choose a standalone location' } : { zh: '使用研究目录', en: 'Use research folder' })}</button>}
        </div>
        {step === 0 && <>
          <div className="form-row">
          {destination && research && <>
            {research.topics.length > 0 && <label>{t({ zh: '课题', en: 'Topic' })}
              <select value={destination.selected} onChange={e => setFolders({ topic: e.target.value })}>
                {research.topics.map(item => <option key={item.name} value={item.name}>{item.name}</option>)}
                <option value="">{t({ zh: '新建课题', en: 'New topic' })}</option>
              </select></label>}
            {!destination.selected && <label>{t({ zh: '新课题名称', en: 'New topic name' })}
              <input value={folders.newTopic ?? ''} onChange={e => setFolders({ topic: '', newTopic: e.target.value })} /></label>}
          </>}
          <label>{t('项目名称')}<input value={config.name} onChange={(e) => {
            const name = e.target.value; patch({ name });
            if (!editing && (manualPath === `${defaultParent}/` || manualPath === `${defaultParent}/${config.name}`)) setPath(`${defaultParent}/${name}`);
          }} /></label>
          </div>
          {destination && placement ? <>
            {research && <ContextAccess key={research.root} research={research} onImported={topics => {
              const first = topics.length === 1 ? topics[0] : undefined;
              setFolders({ topic: first?.name, scope: first?.scopes.length === 1 ? first.scopes[0] : '' });
            }} />}
            {destination.scopes.length > 0 && <label>{t({ zh: '共享知识', en: 'Shared knowledge' })}
              <select value={placement.scope} onChange={e => setFolders({ ...folders, scope: e.target.value })}>
                <option value="">{t({ zh: '新建与项目同名的专题', en: 'Create a topic section named after the project' })}</option>
                {destination.scopes.map(name => <option key={name} value={name}>Common + {name}</option>)}
              </select></label>}
            <div className="project-destination small" aria-live="polite">
              <strong>{t({ zh: '自动创建', en: 'Created automatically' })}</strong>
              <span className="mono">{incomplete ? placement.root : path}</span>
              {!incomplete && <span>{t({ zh: '只读知识', en: 'Read-only knowledge' })} · {placement.topic}/context/　Common + {placement.scope || config.name.trim()}</span>}
            </div>
          </> : <label>{t('保存位置')}<div className="path-bar"><input value={path} disabled={editing && current?.builtin} onChange={(e) => setPath(e.target.value)} />
            {!(editing && current?.builtin) && <button type="button" onClick={() => choosePath((parent) => setPath(`${parent}/${config.name || 'my-research'}`))}>{t('浏览…')}</button>}</div></label>}
          {editing && !current?.builtin && path.trim() !== current?.path && <span className="small tone-warn-text">{t('项目将移动')}</span>}
          <label>{t('项目描述')}<textarea rows={placement ? 2 : 4} value={config.objective ?? ''} onChange={(e) => patch({ objective: e.target.value })} /></label>
          {editing && current?.builtin && <span className="tag">{t('默认工作区')}</span>}
        </>}
        {step === 1 && <>
          {models && <div className="table-wrap"><table><thead><tr><th>{t('角色')}</th><th>{t('模型')}</th><th>Key</th></tr></thead><tbody>
            {Object.entries(models.roles).map(([role, value]) => <tr key={role}><td className="mono">{role}</td><td>{value.model || '—'}</td><td>{t(models.keys[models.providers[value.provider ?? '']?.api_key_env ?? '']?.set ? '已设置' : '未设置')}</td></tr>)}
          </tbody></table></div>}
          {!models && <p className="muted">—</p>}
          <a className="button" href="#/models">{t('模型连接')} →</a>
        </>}
        {step === 2 && <>
          {!editing && <Placement value={config.copy_repo !== false} onChange={(copy_repo) => patch({ copy_repo })} t={t}
            copy="复制代码仓" link="引用代码仓" />}
          {editing && current && !current.builtin && /^(\/|[A-Za-z]:[\\/]|~)/.test(repo.path) && !repo.path.startsWith(`${current.path}/`) && <div className="placement">
            <span><button type="button" disabled={busy} onClick={async () => {
              if (!(await confirm(t('复制 {a} → {b}/code/？', { a: repo.path, b: current.path })))) return;
              setBusy(true); setError('');
              try { const found = await api.codeIn(current.id); await reload(found.id); patch({ repo: { ...repo, ...found.config.repo } }); }
              catch (e) { setError((e as Error).message); } finally { setBusy(false); }
            }}>{busy ? t('正在复制…') : t('复制进项目 code/')}</button></span>
          </div>}
          <label>{t(editing ? (repo.path.startsWith('code/') ? '研究代码仓（项目内 code/）' : '研究代码仓（只读引用）') : config.copy_repo === false ? '研究代码仓（只读引用）' : '研究代码仓')}<div className="path-bar"><input value={repo.path} onChange={(e) => patch({ repo: { ...repo, path: e.target.value } })} />
            <button type="button" onClick={() => choosePath((value) => patch({ repo: { ...repo, path: value } }))}>{t('浏览…')}</button></div></label>
          <div className="form-row"><label>{t('分支或引用')}<input value={repo.ref} onChange={(e) => patch({ repo: { ...repo, ref: e.target.value } })} /></label>
            <label>{t('固定提交')}<input className="mono" value={repo.commit} onChange={(e) => patch({ repo: { ...repo, commit: e.target.value } })} /></label></div>
          <label>{t('编码 Agent 可以修改的文件')}<textarea rows={4} className="mono" value={Array.isArray(repo.editable_files) ? repo.editable_files.join('\n') : repo.editable_files}
            onChange={(e) => patch({ repo: { ...repo, editable_files: e.target.value.split('\n') } })} placeholder="src/model.py" /></label>
          <div className="actions"><button type="button" disabled={!repo.path.trim()} onClick={() => setPicker({ files: true, initial: repo.path, choose: (p) => addEditable([p]), many: addEditable })}>{t('选择文件…')}</button>
            <span className="small muted">{t('留空表示仓内文件都可以改。要限定范围时每行填一个仓内相对路径，可用通配符，如 src/*.py')}</span></div>
          <h3>{placement ? t({ zh: '项目补充资料', en: 'Additional project files' }) : t('背景资料')}</h3>
          {(config.context_sources ?? []).map((source, i) => <div className="path-bar" key={`${i}:${source}`}><span className="mono grow">{source}</span>
            <button type="button" aria-label={t('移除资料')} onClick={() => patch({ context_sources: config.context_sources?.filter((_, n) => n !== i) })}>×</button></div>)}
          {config.memory_library?.path && <div className="path-bar"><span className="badge tone-good">{t({ zh: '记忆库', en: 'Memory' })}</span><span className="mono grow">{memoryScope(config.memory_library)}</span>
            <button type="button" aria-label={t('移除资料')} onClick={() => patch({ memory_library: null })}>×</button></div>}
          <div className="actions"><button type="button" onClick={() => choosePath((p) => patch({ context_sources: [...(config.context_sources ?? []), p] }), true)}>{t('添加文件')}</button>
            <button type="button" onClick={() => choosePath((p) => patch({ context_sources: [...(config.context_sources ?? []), p] }))}>{t('添加文件夹')}</button></div>
          <span className="small muted">{placement ? t({ zh: '课题知识已自动关联。这里只添加项目专用附件。', en: 'Topic knowledge is linked automatically. Add project-specific files here.' }) :
            t({ zh: '可选择记忆库或课题下的一个 Context 子项目。资料保留在原位置，按研究阶段读取。', en: 'Select a memory library or one Context project within a topic. Sources stay in place and load by research stage.' })}</span>
        </>}
        {step === 4 && <>
          {!editing && <Placement value={config.copy_data === true} onChange={(copy_data) => patch({ copy_data })} t={t}
            copy="复制数据" link="引用数据" />}
          <div className="actions"><button type="button" onClick={() => setPicker({ files: true, choose: (p) => addDatasets([p]), many: addDatasets })}>{t('选择多个文件')}</button>
            <button type="button" onClick={() => choosePath((p) => addDatasets([p]))}>{t('选择文件夹')}</button></div>
          {remote.enabled && <RemoteDatasetPicker remoteName={remote.name ?? ''} onAdd={(directory, entries) => patch({ datasets: addRemoteDatasets(datasets, directory, entries) })} />}
          <DatasetEditor rows={datasets} onChange={(rows) => patch({ datasets: rows })} />
          {editing && <a href="#/datasets">{t('数据集管理')} · {datasets.length} →</a>}
          <label>{t('原始数据上限 (GB)')}<input type="number" min={0} step="any" value={config.storage?.raw_data_limit_gb ?? ''}
            onChange={(e) => patch({ storage: e.target.value === '' ? null : { raw_data_limit_gb: Number(e.target.value) } })} /></label>
        </>}
        {step === 3 && <>
          <label className="inline"><input type="checkbox" checked={!!remote.enabled} onChange={(e) => patch({ remote: { ...remote, enabled: e.target.checked } })} />{t('使用远程 GPU（SSH）')}</label>
          {remote.enabled ? <>
            <label>{t('本机设置中的服务器名称')}<div className="path-bar">{servers.length
              ? <select value={remote.name ?? ''} onChange={(e) => { setProbe(null); patch({ remote: { ...remote, name: e.target.value } }); }}><option value="">—</option>{servers.map((s) => <option key={s.name} value={s.name}>{s.name}</option>)}</select>
              : <input value={remote.name ?? ''} onChange={(e) => { setProbe(null); patch({ remote: { ...remote, name: e.target.value } }); }} />}
              <button type="button" disabled={!remote.name || probing} onClick={checkServer}>{probing ? t('正在连接…') : t('测试连接')}</button></div></label>
            {probe && <RemoteProbeResult probe={probe} />}
            <div className="form-row"><label>{t('设备')}<input value={remote.device ?? ''} onChange={(e) => patch({ remote: { ...remote, device: e.target.value } })} /></label>
              <label>{t('同时运行的训练数')}<input type="number" min={1} value={remote.parallel ?? 2} onChange={(e) => patch({ remote: { ...remote, parallel: Number(e.target.value) } })} /></label></div>
            <label>{t('服务器上的数据位置')}<input value={remote.data_path ?? ''} onChange={(e) => patch({ remote: { ...remote, data_path: e.target.value } })} /></label>
          </> : <p>{t('本机 CPU')}</p>}
        </>}
        {step === 5 && <>
          <span><button type="button" disabled={busy} onClick={preflight}>{busy ? t('正在检查…') : t('运行预检')}</button></span>
          {checks && <ul className="check-list">{checks.map((c) => <li key={c.key} className={`check-${c.status}`}><span>{c.status === 'pass' ? '✓' : c.status === 'warn' ? '△' : '✕'}</span><div><strong>{t(c.title)}</strong>{c.status !== 'pass' && c.detail && <p>{c.detail}</p>}</div></li>)}</ul>}
          <button type="button" className="primary" disabled={busy || incomplete || (!editing && (!checks || checkedFor !== fingerprint || checks.some((c) => c.status === 'error')))} onClick={save}>
            {busy ? t('正在保存…') : t(editing ? '保存项目设置' : '创建项目')}
          </button>
        </>}
        <div className="wizard-footer"><button type="button" disabled={step === 0} onClick={() => setStep((s) => s - 1)}>{t('上一步')}</button>
          {placement && step === 0 && <button type="button" disabled={incomplete || busy} onClick={() => { setStep(5); void preflight(); }}>{t({ zh: '直接预检', en: 'Skip to preflight' })}</button>}
          {step < STEPS.length - 1 && <button type="button" className="primary" onClick={() => setStep((s) => s + 1)}>{t(step === 4 ? '去预检' : '下一步')}</button>}</div>
      </div>
    </div>
    {picker && <PathPicker initial={picker.initial} files={picker.files} multiple={!!picker.many} onPickMany={picker.many} onClose={() => setPicker(null)} onPick={picker.choose} />}
  </section>;
}

/** Where the code or the data of a new project lives: copied into the project folder, or referenced in place. */
function Placement({ value, onChange, copy, link, t }: { value: boolean; onChange: (copy: boolean) => void; copy: string; link: string; t: (s: string) => string }) {
  return <div className="placement">
    <label className="inline"><input type="radio" checked={value} onChange={() => onChange(true)} />{t(copy)}</label>
    <label className="inline"><input type="radio" checked={!value} onChange={() => onChange(false)} />{t(link)}</label>
  </div>;
}

function RemoteProbeResult({ probe }: { probe: RemoteProbe | { error: string } }) {
  const t = useT();
  if ('error' in probe) return <div className="check-report"><p className="tone-bad-text">{t('未连通')}</p><ErrorNote error={probe.error} /></div>;
  const gb = (bytes?: number | null) => bytes == null ? '—' : `${(bytes / 1024 ** 3).toFixed(0)} GB`;
  return <div className="check-report">
    <p className="tone-good-text">{t('已连通')} · {probe.seconds} s</p>
    <table><tbody>
      {probe.gpus.map((gpu) => <tr key={String(gpu.index)}><th>GPU {gpu.index}</th><td>{gpu.name}</td>
        <td>{gpu.memory_used_mb == null ? '—' : `${(gpu.memory_used_mb / 1024).toFixed(1)} / ${((gpu.memory_total_mb ?? 0) / 1024).toFixed(0)} GB`}</td>
        <td>{gpu.utilization == null ? '—' : `${gpu.utilization}%`}</td></tr>)}
      {!probe.gpus.length && <tr><th>GPU</th><td colSpan={3} className="tone-bad-text">{probe.gpu_error || '—'}</td></tr>}
      <tr><th>{t('GPU 进程')}</th><td colSpan={3}>{probe.gpu_processes ?? '—'}</td></tr>
      <tr><th>Python</th><td colSpan={3}>{probe.python}</td></tr>
      <tr><th>PyTorch</th><td colSpan={3} className={probe.torch && probe.cuda ? '' : 'tone-bad-text'}>{probe.torch ? `${probe.torch} · CUDA ${probe.cuda ? '✓' : '✕'}` : probe.torch_error || '—'}</td></tr>
      <tr><th>{t('工作目录')}</th><td colSpan={3} className={probe.root_exists ? 'mono' : 'mono tone-bad-text'}>{probe.root} · {t(probe.root_exists ? '可用' : '不存在')} · {t('剩余')} {gb(probe.disk_free)}</td></tr>
    </tbody></table>
  </div>;
}
