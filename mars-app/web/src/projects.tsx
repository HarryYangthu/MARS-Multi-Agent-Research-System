import { createContext, useCallback, useContext, useEffect, useState, type ReactNode } from 'react';
import { api, setApiProject, type Project, type Declaration, type ResearchRoot } from './api';

export function readLocal<T>(key: string, fallback: T): T {
  try { return JSON.parse(localStorage.getItem(key) ?? 'null') as T ?? fallback; } catch { return fallback; }
}
export function writeLocal(key: string, value: unknown) {
  try { localStorage.setItem(key, JSON.stringify(value)); } catch { /* storage may be disabled */ }
}
interface ProjectsContext {
  research?: ResearchRoot;
  current: Project | null; projects: Project[]; defaultParent: string; error: string; loading: boolean;
  datasets?: Declaration['dataset_specs'];
  select: (id: string) => void; reload: (selectId?: string) => Promise<void>;
  group: ProjectGroup | null; saveGroup: (group: ProjectGroup) => void;
}
const Context = createContext<ProjectsContext | null>(null);

export interface ProjectGroup { name: string; ids: string[] }
const groupKey = 'mars.project-overview';

const hashQuery = () => new URLSearchParams(window.location.hash.split('?')[1]);

export function projectPageHref(hash: string, id: string): string {
  return `${hash}${hash.includes('?') ? '&' : '?'}project=${encodeURIComponent(id)}`;
}

export function groupHref(group: ProjectGroup): string {
  return '#/?' + new URLSearchParams({ name: group.name, members: group.ids.join(',') });
}

export function overviewHash(hash: string): string {
  return hash.replace(/^#\/project-overview\/?(?=\?|$)/, '#/');
}

export function linkedProjectGroup(hash: string): ProjectGroup | null {
  const params = new URLSearchParams(hash.split('?')[1]);
  const name = params.get('name')?.trim();
  const ids = [...new Set((params.get('members') ?? '').split(',').filter(Boolean))];
  return name && ids.length >= 2 ? { name, ids } : null;
}

export function projectSelection(projects: Project[], preferred: string): string {
  return projects.find((project) => project.id === preferred && !project.missing)?.id ?? projects.find((project) => !project.missing)?.id ?? '';
}

export function ProjectProvider({ children }: { children: ReactNode }) {
  const [projects, setProjects] = useState<Project[]>([]);
  const [currentId, setCurrentId] = useState('');
  const [defaultParent, setParent] = useState('');
  const [research, setResearch] = useState<ResearchRoot>();
  const [error, setError] = useState('');
  const [loading, setLoading] = useState(true);
  const [datasets, setDatasets] = useState<Declaration['dataset_specs']>([]);
  const [group, setGroup] = useState(() => readLocal<ProjectGroup | null>(groupKey, null));
  const saveGroup = (value: ProjectGroup) => { writeLocal(groupKey, value); setGroup(value); };
  useEffect(() => {
    let active = true;
    setDatasets([]);
    if (currentId) api.declaration().then((value) => { if (active) setDatasets(value.dataset_specs ?? []); }, () => {});
    return () => { active = false; };
  }, [currentId]);
  const reload = useCallback(async (selectId?: string) => {
    try {
      const found = await api.projects();
      // First start of a fresh install (only the default workspace and the demo): open the demo's real results.
      const demo = found.projects.length === 2 ? found.projects.find((p) => p.demo)?.id : undefined;
      const bundled = found.projects.find((p) => p.preferred)?.id;
      const fallback = bundled ?? demo ?? found.projects[0]?.id ?? '';
      const link = hashQuery().get('project');
      const preferred = selectId ?? (link && found.projects.some(p => p.id === link && !p.missing)
        ? link : readLocal<string>('mars.project', fallback));
      const id = projectSelection(found.projects, preferred);
      setApiProject(id);
      setResearch(found.research);
      setProjects(found.projects); setParent(found.default_parent); setCurrentId(id); setError('');
      writeLocal('mars.project', id);
    } catch (e) { setError((e as Error).message); }
    finally { setLoading(false); }
  }, []);
  useEffect(() => { void reload(); }, [reload]);
  useEffect(() => {
    const follow = () => {
      const id = hashQuery().get('project');
      if (!id || !projects.some(project => project.id === id && !project.missing)) return;
      setApiProject(id); setCurrentId(id); writeLocal('mars.project', id);
    };
    window.addEventListener('hashchange', follow);
    return () => window.removeEventListener('hashchange', follow);
  }, [projects]);
  const select = (id: string) => {
    if (!projects.some((p) => p.id === id && !p.missing)) {
      window.location.hash = '#/projects';
      return;
    }
    setApiProject(id); setCurrentId(id); writeLocal('mars.project', id);
    window.location.hash = projectPageHref('#/', id);
  };
  const found = projects.find((p) => p.id === currentId) ?? null;
  // The demo project is read-only: everything that starts or changes work treats it as not connected.
  const current = found?.demo ? { ...found, connected: false } : found;
  return <Context.Provider value={{ current, projects, research, datasets, defaultParent, error, loading, select, reload, group, saveGroup }}>{children}</Context.Provider>;
}
export function useProjects() {
  const context = useContext(Context);
  if (!context) throw new Error('useProjects outside ProjectProvider');
  return context;
}

export interface Visit { id: string; route?: string; iteration?: number; viewer?: string; viewedAt: string; events: number }
export function visitKey(pid: string) { return `mars.visit.${pid}`; }

export function projectIdentity(project: Pick<Project, 'path' | 'last_activity'>): string {
  const folder = (project.path ?? '').replace(/[\\/]+$/, '').split(/[\\/]/).at(-1) || '—';
  return `${folder} · ${project.last_activity ? new Date(project.last_activity * 1000).toLocaleString() : '—'}`;
}
