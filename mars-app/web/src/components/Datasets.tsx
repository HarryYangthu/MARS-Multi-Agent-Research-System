import { datasetDisplayName } from '../datasetNames';
import { useEffect, useMemo, useState } from 'react';
import { setup, type Dataset, type DatasetPage } from '../projectSetup';
import { useT } from '../prefs';
import { ErrorNote, OperationProgress } from './ui';
import { PathPicker } from './PathPicker';
import { api } from '../api';
import { useProjects } from '../projects';

export interface RemoteEntry { name: string; size: number; is_dir: boolean }
export function addRemoteDatasets(rows: Dataset[], directory: string, entries: RemoteEntry[]): Dataset[] {
  const added = [...rows];
  for (const entry of entries) {
    const data = `${directory.replace(/\/+$/, '')}/${entry.name}`;
    if (added.some((row) => row.location === 'remote' && row.data === data)) continue;
    const dot = entry.name.lastIndexOf('.');
    const stem = dot > 0 ? entry.name.slice(0, dot) : entry.name;
    const base = stem.replace(/[^A-Za-z0-9_.-]/g, '-').replace(/^-+|-+$/g, '').slice(0, 32) || 'dataset';
    let name = base;
    for (let n = 2; added.some((row) => row.name === name); n++) name = `${base}-${n}`;
    added.push({ name, data, location: 'remote', remote_size: entry.size, size: entry.size });
  }
  return added;
}

export function RemoteDatasetPicker({ remoteName, onAdd }: { remoteName: string; onAdd: (path: string, entries: RemoteEntry[]) => Promise<unknown> | void }) {
  const t = useT();
  const [path, setPath] = useState('');
  const [listing, setListing] = useState<{ name: string; path: string; entries: RemoteEntry[]; truncated: boolean } | null>(null);
  const [selected, setSelected] = useState<string[]>([]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  useEffect(() => { setListing(null); setSelected([]); setError(''); }, [remoteName]);
  const listed = listing?.name === remoteName && listing.path === path ? listing : null;
  const read = async () => {
    setBusy(true); setError(''); setListing(null); setSelected([]);
    try { setListing({ ...(await api.remoteDirectory(remoteName, path)), name: remoteName }); }
    catch (e) { setError((e as Error).message); } finally { setBusy(false); }
  };
  const add = async () => {
    if (!listed) return;
    setBusy(true); setError('');
    try { await onAdd(listed.path, listed.entries.filter((entry) => selected.includes(entry.name))); setSelected([]); }
    catch (e) { setError((e as Error).message); } finally { setBusy(false); }
  };
  return <div className="stack">
    {error && <ErrorNote error={error} />}
    {busy && <OperationProgress title={t('服务器目录')} stage="正在读取…" />}
    <div className="path-bar"><label className="grow">{t('服务器目录')}<input value={path} onChange={(e) => { setPath(e.target.value); setSelected([]); }} /></label>
      <button type="button" disabled={busy || !path.trim() || !remoteName.trim()} onClick={read}>{t('读取')}</button></div>
    {listed && <>
      <div className="table-wrap"><table><thead><tr><th>{t('选择')}</th><th>{t('名称')}</th><th>{t('大小')}</th><th>{t('类型')}</th></tr></thead>
        <tbody>{listed.entries.map((entry) => <tr key={entry.name}><td><input type="checkbox" aria-label={entry.name} checked={selected.includes(entry.name)}
          onChange={(e) => setSelected((old) => e.target.checked ? [...old, entry.name] : old.filter((name) => name !== entry.name))} /></td>
          <td>{entry.name}</td><td>{entry.size} B</td><td>{t(entry.is_dir ? '文件夹' : '文件')}</td></tr>)}</tbody></table></div>
      {listed.truncated && <span role="status">{t('已达条目上限')}</span>}
      <span><button type="button" disabled={busy || !selected.length} onClick={add}>{t('添加所选')}</button></span>
    </>}
  </div>;
}

export function DatasetPicker({ names, value, onChange, factor = 1, metadata: supplied }: {
  names: string[]; value: string[]; onChange: (names: string[]) => void; factor?: number | null; metadata?: Dataset[];
}) {
  const t = useT();
  const [rows, setRows] = useState<Dataset[]>([]);
  const [search, setSearch] = useState('');
  const [tag, setTag] = useState('');
  const [page, setPage] = useState(0);
  useEffect(() => { if (supplied) return; let alive = true;
    setup.datasets().then((data) => { if (alive) setRows(data); }, () => {});
    return () => { alive = false; };
  }, [Boolean(supplied)]);
  const catalog = supplied ?? rows;
  const metadata = useMemo(() => new Map(catalog.map((row) => [row.name, row])), [catalog]);
  const filtered = names.filter((name) => { const row = metadata.get(name);
    return (!tag || row?.tags?.includes(tag)) && `${name} ${row?.label ?? ''} ${row?.data ?? ''} ${row?.tags?.join(' ') ?? ''}`.toLowerCase().includes(search.toLowerCase());
  });
  const tags = [...new Set(catalog.flatMap((row) => row.tags ?? []))].sort();
  if (!names.length) return <a className="button primary" href="#/files?tab=datasets">{t('先导入数据')}</a>;
  return <div className="stack dataset-picker" role="group" aria-label={t('数据集')}>
    <div className="section-head"><span>{t('已选 {n} 份', { n: value.length })}</span>{factor !== null && <span>{value.length * factor} {t('次评测')}</span>}</div>
    <div className="actions">
      <input type="search" aria-label={t('搜索数据集')} placeholder={t('搜索数据集')} value={search} onChange={(e) => { setSearch(e.target.value); setPage(0); }} />
      <select aria-label={t('标签')} value={tag} onChange={(e) => { setTag(e.target.value); setPage(0); }}><option value="">{t('全部标签')}</option>{tags.map((tag) => <option key={tag}>{tag}</option>)}</select>
      <button type="button" onClick={() => onChange(filtered)}>{t(tag ? '只选此标签' : '全选')}</button>
      <button type="button" onClick={() => onChange([])}>{t('清空')}</button>
    </div>
    <div className="dataset-options">{filtered.slice(page * 60, (page + 1) * 60).map((name) => <label className="inline" key={name} title={metadata.get(name)?.data}>
      <input type="checkbox" checked={value.includes(name)} onChange={(e) => onChange(e.target.checked ? [...value, name] : value.filter((v) => v !== name))} />
      {datasetDisplayName(name, catalog, t)}{metadata.get(name)?.missing && <span className="tone-bad-text"> · {t('找不到')}</span>}
    </label>)}</div>
    <DatasetPages page={page} total={filtered.length} size={60} onChange={setPage} />
  </div>;
}

function DatasetPages({ page, total, size, onChange }: { page: number; total: number; size: number; onChange: (page: number) => void }) {
  const t = useT();
  return total > size ? <div className="actions"><button type="button" disabled={!page} onClick={() => onChange(page - 1)}>{t('上一页')}</button>
    <span>{page + 1} / {Math.ceil(total / size)}</span><button type="button" disabled={(page + 1) * size >= total} onClick={() => onChange(page + 1)}>{t('下一页')}</button></div> : null;
}

function DatasetTable({ rows, selected, onSelect, onUpdate, onRemove, onAsk }: {
  rows: Dataset[]; selected?: string[]; onSelect?: (names: string[]) => void; onUpdate: (name: string, changes: Partial<Dataset>) => void;
  onRemove: (name: string) => void; onAsk?: (row: Dataset) => void;
}) {
  const t = useT();
  const size = (n?: number | null) => n == null ? '—' : n < 1024 ? `${n} B` : n < 1048576 ? `${(n / 1024).toFixed(1)} KiB` : `${(n / 1048576).toFixed(1)} MiB`;
  return <div className="table-wrap"><table className="dataset-table"><thead><tr>
    {onSelect && <th><input type="checkbox" aria-label={t('选择本页')} checked={rows.length > 0 && rows.every((r) => selected?.includes(r.name))} onChange={(e) => onSelect(e.target.checked ? [...new Set([...(selected ?? []), ...rows.map((r) => r.name)])] : (selected ?? []).filter((n) => !rows.some((r) => r.name === n)))} /></th>}
    {['名称', '原地址', '大小', '标签', '状态', '基线', '操作'].map((key) => <th key={key}>{t(key)}</th>)}
  </tr></thead><tbody>{rows.map((row) => <tr key={row.name}>
    {onSelect && <td><input type="checkbox" aria-label={row.label || row.name} checked={selected?.includes(row.name) ?? false} onChange={(e) => onSelect(e.target.checked ? [...(selected ?? []), row.name] : (selected ?? []).filter((n) => n !== row.name))} /></td>}
    <td><input aria-label={t('名称')} defaultValue={row.label || row.name} onBlur={(e) => { if (e.target.value !== (row.label || row.name)) onUpdate(row.name, { label: e.target.value }); }} /></td>
    <td><span className="dataset-address mono" title={row.origin ? `${row.origin} → ${row.path ?? row.data}` : row.path ?? row.data}>{row.path ?? row.data}</span></td><td className="num">{size(row.size)}</td>
    <td><input aria-label={t('标签')} defaultValue={(row.tags ?? []).join(', ')} onBlur={(e) => onUpdate(row.name, { tags: e.target.value.split(/[,，]/).map((v) => v.trim()).filter(Boolean) })} /></td>
    <td className={row.location !== 'remote' && row.missing ? 'tone-bad-text' : ''}>{t(row.location === 'remote' ? '服务器' : row.missing ? '找不到' : row.evaluable === false ? '缺少配置' : '可用')}</td>
    <td>{t(row.baseline ? '已测' : '未测')}</td><td><div className="actions">
      {onAsk && <button type="button" onClick={() => onAsk(row)}>{t('问主控')}</button>}
      <details><summary>{t('配置覆盖')}</summary><input aria-label={t('配置覆盖')} defaultValue={row.config ?? ''} onBlur={(e) => onUpdate(row.name, { config: e.target.value })} /></details>
      <button type="button" onClick={() => onRemove(row.name)}>{t('移除数据集')}</button>
    </div></td>
  </tr>)}</tbody></table></div>;
}

export function DatasetEditor({ rows, onChange }: { rows: Dataset[]; onChange: (rows: Dataset[]) => void }) {
  const [page, setPage] = useState(0);
  return <div className="stack"><DatasetTable rows={rows.slice(page * 50, (page + 1) * 50)}
    onUpdate={(name, changes) => onChange(rows.map((r) => r.name === name ? { ...r, ...changes } : r))}
    onRemove={(name) => onChange(rows.filter((r) => r.name !== name))} />
    <DatasetPages page={page} size={50} total={rows.length} onChange={setPage} /></div>;
}

const EMPTY_PAGE: DatasetPage = { items: [], total: 0, filtered: 0, tags: [], offset: 0, limit: 50, default_datasets: [] };
export function DatasetManager() {
  const t = useT();
  const { current } = useProjects();
  const remote = current?.config?.remote;
  const [data, setData] = useState(EMPTY_PAGE);
  const [selected, setSelected] = useState<string[]>([]);
  const [search, setSearch] = useState('');
  const [filterTag, setFilterTag] = useState('');
  const [page, setPage] = useState(0);
  const [folder, setFolder] = useState('');
  const [pattern, setPattern] = useState('*');
  const [recursive, setRecursive] = useState(false);
  const [mode, setMode] = useState('link');
  const [tag, setTag] = useState('');
  const [picking, setPicking] = useState<'files' | 'folder' | null>(null);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [saved, setSaved] = useState(false);
  const load = () => setup.datasetPage({ offset: page * 50, limit: 50, search, tag: filterTag }).then(setData);
  useEffect(() => { let alive = true;
    setup.datasetPage({ offset: page * 50, limit: 50, search, tag: filterTag }).then((value) => { if (alive) setData(value); }, (e: Error) => { if (alive) setError(e.message); });
    return () => { alive = false; }; }, [page, search, filterTag]);
  const act = async (fn: () => Promise<unknown>) => { setError(''); setSaved(false); setBusy(true);
    try { await fn(); await load(); setSaved(true); } catch (e) { setError((e as Error).message); } finally { setBusy(false); }
  };
  const importFiles = (paths: string[] = []) => act(() => setup.importDatasets({ paths, ...(paths.length ? {} : { folder, pattern, recursive }), mode, tags: tag ? [tag] : [] }));
  const ask = (names: string[]) => window.dispatchEvent(new CustomEvent('mars:ask-datasets', { detail: { names } }));
  return <section className="stack dataset-manager">
    {error && <ErrorNote error={error} />}{busy && <OperationProgress title={t('数据集')} stage="导入或保存" />}
    <fieldset disabled={busy} className="form">
      <div className="actions"><select aria-label={t('导入方式')} value={mode} onChange={(e) => setMode(e.target.value)}>
        <option value="link">{t('链接')}</option><option value="copy">{t('复制到项目')}</option><option value="move">{t('移动到项目')}</option></select>
        <button type="button" onClick={() => setPicking('files')}>{t('选择多个文件')}</button><button type="button" onClick={() => setPicking('folder')}>{t('选择文件夹')}</button>
      </div>
      <div className="actions"><input aria-label={t('文件夹路径')} placeholder={t('文件夹路径')} value={folder} onChange={(e) => setFolder(e.target.value)} />
        <input aria-label={t('通配规则')} value={pattern} onChange={(e) => setPattern(e.target.value)} />
        <label className="inline"><input type="checkbox" checked={recursive} onChange={(e) => setRecursive(e.target.checked)} />{t('递归')}</label>
        <input aria-label={t('导入标签')} placeholder={t('导入标签')} value={tag} onChange={(e) => setTag(e.target.value)} />
        <button type="button" className="primary" disabled={!folder} onClick={() => void importFiles()}>{t('导入数据')}</button>
      </div>
    </fieldset>
    {remote?.enabled && <RemoteDatasetPicker remoteName={remote.name ?? ''} onAdd={(directory, entries) => act(() => setup.importDatasets({ location: 'remote', paths: entries.map((entry) => `${directory.replace(/\/+$/, '')}/${entry.name}`) }))} />}
    <div className="actions"><input type="search" aria-label={t('搜索数据集')} placeholder={t('搜索数据集')} value={search} onChange={(e) => { setSearch(e.target.value); setPage(0); }} />
      <select aria-label={t('标签筛选')} value={filterTag} onChange={(e) => { setFilterTag(e.target.value); setPage(0); }}><option value="">{t('全部标签')}</option>{data.tags.map((v) => <option key={v}>{v}</option>)}</select>
      <span>{data.filtered} / {data.total} · {t('已选 {n} 份', { n: selected.length })}</span>
      <button type="button" disabled={busy} onClick={() => act(async () => { const rows = await setup.datasets(); setSelected(rows.filter((r) => (!filterTag || r.tags?.includes(filterTag)) && `${r.name} ${r.label ?? ''} ${r.data} ${r.tags?.join(' ')}`.toLowerCase().includes(search.toLowerCase())).map((r) => r.name)); })}>{t(filterTag ? '只选此标签' : '全选')}</button>
      <button type="button" onClick={() => setSelected([])}>{t('清空')}</button>
      <button type="button" onClick={() => setSelected(data.default_datasets)}>{t('默认选中集')} · {data.default_datasets.length}</button>
      <button type="button" disabled={busy} onClick={() => act(() => setup.defaultDatasets(selected))}>{t('设为默认选中集')}</button>
      <button type="button" disabled={!selected.length} onClick={() => ask(selected)}>{t('问主控')}</button>
      {saved && <span role="status">{t('已保存')}</span>}
    </div>
    <fieldset disabled={busy}><DatasetTable rows={data.items} selected={selected} onSelect={setSelected}
      onUpdate={(name, changes) => void act(() => setup.updateDataset(name, changes))}
      onRemove={(name) => void act(async () => { await setup.removeDatasets([name]); setSelected((old) => old.filter((n) => n !== name)); if (data.items.length === 1 && page) setPage(page - 1); })}
      onAsk={(row) => ask([row.name])} /></fieldset>
    <DatasetPages page={page} total={data.filtered} size={50} onChange={setPage} />
    {picking && <PathPicker files={picking === 'files'} multiple={picking === 'files'} onPick={setFolder} onPickMany={(paths) => void importFiles(paths)} onClose={() => setPicking(null)} />}
  </section>;
}
