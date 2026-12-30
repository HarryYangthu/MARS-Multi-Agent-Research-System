import { useEffect, useState } from 'react';
import { api, type HistoryEntry, type Project } from '../api';
import { useProjects } from '../projects';
import { useT } from '../prefs';
import { ErrorNote } from './ui';

// The archive index stores original project folder names. Display titles and
// context layer names can repeat. Ambiguous folders stay in the global list.
export function historyByProject(projects: Project[], entries: HistoryEntry[]) {
  const owners = new Map<string, string | null>();
  for (const project of projects) {
    if (project.demo || project.missing || !project.placement) continue;
    const folder = project.path.split(/[\\/]/).filter(Boolean).at(-1);
    if (folder) owners.set(folder, owners.has(folder) ? null : project.id);
  }
  const groups = new Map<string, HistoryEntry[]>();
  for (const entry of entries) {
    const key = owners.get(entry.project);
    if (!key) continue;
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key)!.push(entry);
  }
  return groups;
}

export function useProjectHistory(enabled = true) {
  const { projects, research } = useProjects();
  const count = enabled ? research?.history?.connected ?? 0 : 0;
  const [entries, setEntries] = useState<HistoryEntry[]>();
  const [error, setError] = useState('');
  useEffect(() => {
    if (!count) return;
    let active = true;
    setError('');
    api.history().then(items => { if (active) setEntries(items); },
      err => { if (active) setError((err as Error).message); });
    return () => { active = false; };
  }, [count, research?.history?.root]);
  return { groups: count && entries ? historyByProject(projects, entries) : undefined, error, count };
}

export function ProjectHistory({ limit }: { limit?: number }) {
  const {current} = useProjects();
  const {groups, error} = useProjectHistory(!!current?.placement);
  const t = useT();
  if (error) return <ErrorNote error={error} />;
  const entries = current && groups?.get(current.id);
  if (!current || !entries?.length) return null;
  return <section className="project-history stack overview-block">
    <div className="section-head">
      <h2>{t({zh:'历史研究', en:'Research history'})} <span className="muted small">· {entries.length} · {t({zh:'只读',en:'Read only'})}</span></h2>
      {limit && entries.length > limit && <a href={'#/research?project=' + encodeURIComponent(current.id)}>{t({zh:'查看全部',en:'View all'})}</a>}
    </div>
    <div>{entries.slice(0, limit).map(entry =>
      <a key={entry.id} href={'#/history/' + encodeURIComponent(entry.id) + '?from=' + encodeURIComponent(current.id)}>
        <span>{entry.title || entry.run_id}{!entry.full && <small className="muted"> · {entry.detached
          ? t({zh:'原始材料不可用，仅显示摘要',en:'Source unavailable, summary only'})
          : t({zh:'摘要',en:'Summary'})}</small>}</span>
        <span className="small muted">{t(entry.status === '已结题' ? {zh:'已结题',en:'Completed'} : {zh:'未结题',en:'Unfinished'})}</span>
        <span className="small muted">{entry.updated.slice(0,10)}</span><span aria-hidden="true">›</span>
      </a>)}</div>
  </section>;
}
