import { request, type ProjectConfig, type Task } from './api';
import type { Label } from './prefs';

export function memoryScope(library: ProjectConfig['memory_library']): string | undefined {
  if (library?.format !== 'context' || !library.project) return library?.path;
  return [library.path, library.project].join(' / ');
}

export interface Dataset { location?: 'local' | 'remote'; remote_size?: number; path?: string; origin?: string; import_mode?: string; name: string; data: string; config?: string; label?: string; tags?: string[]; size?: number | null; modified?: number | null; missing?: boolean; baseline?: boolean; evaluable?: boolean }
export interface DatasetPage { items: Dataset[]; total: number; filtered: number; offset: number; limit: number; tags: string[]; default_datasets: string[] }
export interface Material { id: string; path: string; name: string; description: string; automatic: boolean; enabled: boolean; indexed: boolean; image: boolean; image_readable?: boolean; image_status?: string; text?: string; error?: string }
export interface Readiness { editable?: { repo: string; editable_files: string[]; domain: string }; ready: boolean; checks: { key: string; label: Label; ok: boolean; reason: string; href: string; action?: string; warning?: boolean; optional?: boolean }[]; problems: string[]; baseline: { dataset: string; metrics: Record<string, number> }[] }
export interface SetupCard { spec: { objective?: string; metrics?: { primary: string; fields: Record<string, { label: string; better: string }> }; repo?: { editable_files?: string[]; context_files?: string[] }; datasets?: Dataset[] }; evaluator: string; domain: string; pending: string[] }
export interface SetupTask extends Task { result?: { card?: SetupCard; output?: { card?: SetupCard }; baseline?: unknown }; repair_used?: boolean }
export interface ActivityRecord { facts_only?: boolean; answer_text?: string; round?: string; family?: string; iteration?: number; tag?: string; subject?: string; reason?: string; consequence?: string; activity_id: string; label: Label; status: string; started: number; seconds?: number; finished?: number; updated?: number; role?: string; model?: string; transport?: string; input_tokens?: number; output_tokens?: number; output?: unknown; inputs?: unknown; error?: string; artifact?: string; curve?: number[][]; purpose?: string; next_step?: Label; sources?: { source: string; kind: string; precision: string; tokens: number }[] }
const send = <T,>(path: string, body: unknown, method = 'POST') => request<T>(path, { method, headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
export const setup = {
  dashboard: () => request<{ active: Task[]; recent: Task[]; baseline_progress: import('./api').GoalProgress[] }>('/api/dashboard'),
  readiness: () => request<Readiness>('/api/project/readiness'),
  saveDomain: (text: string) => send<{ path: string }>('/api/project/domain', { text }, 'PUT'),
  start: (operation = 'draft') => send<{ id: string }>('/api/project/onboard', { operation }),
  confirm: (id: string, card: SetupCard) => send<SetupTask>(`/api/project/onboard/${id}/confirm`, card),
  repair: (id: string) => send(`/api/project/onboard/${id}/repair`, {}),
  materials: () => request<Material[]>('/api/materials'),
  material: (id: string) => request<Material>(`/api/materials/${id}`),
  add: (body: unknown) => send<Material[]>('/api/materials', body),
  update: (id: string, body: unknown) => send<Material[]>(`/api/materials/${id}`, body, 'PATCH'),
  remove: (id: string) => request<Material[]>(`/api/materials/${id}`, { method: 'DELETE' }),
  datasets: () => request<Dataset[]>('/api/datasets'),
  datasetPage: (values: { offset?: number; limit?: number; search?: string; tag?: string }) => request<DatasetPage>(`/api/datasets?${new URLSearchParams(Object.entries(values).map(([k, v]) => [k, String(v)]))}`),
  importDatasets: (body: unknown) => send<{ imported: number; names: string[]; total: number }>('/api/datasets/import', body),
  updateDataset: (name: string, changes: Partial<Dataset>) => send(`/api/datasets/${encodeURIComponent(name)}`, changes, 'PATCH'),
  removeDatasets: (names: string[]) => send('/api/datasets/remove', { names }),
  defaultDatasets: (names: string[]) => send('/api/datasets/defaults', { names }),
  saveDatasets: (rows: Dataset[]) => send<Dataset[]>('/api/datasets', rows, 'PUT'),
  discover: (body: unknown) => send<Dataset[]>('/api/datasets/discover', body),
  activities: (id: string) => request<ActivityRecord[]>(`/api/activity/${encodeURIComponent(id)}`),
  activity: (object: string, id: string) => request<ActivityRecord>(`/api/activity/${encodeURIComponent(object)}/record/${id}`),
};
