import { projectUrl, request, type Task } from './api';
import type { Label } from './prefs';

export interface Experiment {
  display?: { label: string; short_id: string; candidate: Label; metrics: string; cells: Record<string, string | Label>; columns: Record<string, Label> };
  id: string; source: string; task_id: string; candidate_id: string; dataset: string; seed: number | null;
  metrics: Record<string, number | null>; checks: Record<string, unknown>; budget: Record<string, unknown>;
  created: number; status: string; external_import: number; artifact_dir: string; details: Record<string, unknown>;
  derived?: Record<string, unknown>; derived_provenance?: Record<string, unknown>;
}
export interface MemoryExperiment {
  id: string; object_id: string; candidate_id: string; direction: string; card: string; card_en?: string; evaluation_count: number;
  directions?: string[]; origin?: { kind: string }; condition_fingerprint?: string; change_signature?: string;
  completion: { status: string; reason: string }; conclusion: { text: string; category: string; scope?: string; caveats?: string[] }; archived: boolean; folded: boolean;
}
export interface MemoryPage<T> { items: T[]; total: number; offset: number; limit: number; next_offset: number | null }
export interface Candidate { id: string; parents: string[]; family: string; frontier: number; summary: string }
export type Source = { experiment: string; series: string } | { table: string; filter?: Record<string, unknown>; x?: string; columns?: string[]; join?: boolean | string[] };
export type ChartType = 'line' | 'scatter' | 'bar' | 'heatmap' | 'box' | 'lineage';
export interface ChartAxis { label?: string; field?: string; type?: string; scale?: string; numeric?: boolean; log_allowed?: boolean }
export interface ChartSpec {
  title: string; type: ChartType;
  series: { source: Source; transform?: Record<string, unknown>[]; label?: string }[];
  x?: ChartAxis;
  y?: ChartAxis;
}
export interface Statistics { n: number; pearson: number | null; spearman: number | null }
export interface ChartData extends Omit<ChartSpec, 'series'> {
  series: { x: (string | number)[]; y: (string | number | null)[]; label: string; source: Source;
    ids?: string[]; frontier?: boolean[]; z?: (number | null)[][]; box?: number[]; statistics?: Statistics | Statistics[][] }[];
  nodes?: { id: string; label: string; frontier: boolean; family: string }[];
  links?: { source: string; target: string }[];
}
export interface RawSeries { name: string; label?: string; kind?: string }
export interface FigureItem { id: string; title: string; type: ChartType }
const post = <T,>(path: string, body: unknown) => request<T>(path, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
export const workbench = {
  memoryQuery: (options: Record<string, string | number | boolean>, projectId?: string) =>
    request<MemoryPage<MemoryExperiment>>(`/api/memory/experiments?${new URLSearchParams(Object.entries(options).map(([key, value]) => [key, String(value)]))}`, undefined, projectId),
  memoryRead: <T,>(layer: string, options: Record<string, string | number> = {}, projectId?: string) =>
    request<T>(`/api/memory/${layer}?${new URLSearchParams(Object.entries(options).map(([key, value]) => [key, String(value)]))}`, undefined, projectId),
  correctMemory: (id: string, conclusion: MemoryExperiment['conclusion'], reason: string) => request<MemoryExperiment>(`/api/memory/experiments/${encodeURIComponent(id)}`, { method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ changes: { conclusion }, actor: 'human', reason }) }),
  importMemory: (manifest: string, dryRun: boolean) => request<{ added: number; skipped: number; conflicts: number }>('/api/memory/import', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ manifest, dry_run: dryRun }) }),
  memoryObjects: (options: Record<string, string | number>) => request<MemoryPage<Record<string, unknown>>>(`/api/memory/objects?${new URLSearchParams(Object.entries(options).map(([key, value]) => [key, String(value)]))}`),
  writeMemoryObject: (kind: string, payload: Record<string, unknown>, reason: string, id = '') => request<Record<string, unknown>>('/api/memory/objects', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ kind, payload, reason, actor: 'human', id }) }),
  memorySettings: (changes?: Record<string, unknown>) => changes ? request<{ quotas: Record<string, number> }>('/api/memory/settings', { method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(changes) }) : request<{ quotas: Record<string, number> }>('/api/memory/settings'),
  experiments: async () => {
    const rows: Experiment[] = [];
    for (let offset = 0; ; offset += 500) {
      const page = await request<Experiment[]>(`/api/experiments?limit=500&offset=${offset}`);
      rows.push(...page);
      if (page.length < 500) return rows;
    }
  },
  candidates: () => request<Candidate[]>('/api/archive/candidates?limit=10000'),
  figures: () => request<FigureItem[]>('/api/figures'),
  figure: (id: string) => request<ChartSpec>(`/api/figures/${encodeURIComponent(id)}`),
  prepare: (spec: ChartSpec) => post<ChartData>('/api/figures/prepare', { spec }),
  save: (spec: ChartSpec, id?: string) => post<{ id: string; spec: ChartSpec }>('/api/figures', { spec, id }),
  axes: (data: ChartData) => post<Pick<ChartData, 'x' | 'y'>>('/api/figures/axes', data),
  saveScale: (id: string, axis: 'x' | 'y', scale: string) => post(`/api/figures/${encodeURIComponent(id)}/scale`, { axis, scale }),
  presets: () => request<string[]>('/api/figures/presets'),
  preset: (kind: string, experiments: string[], x?: string, y?: string) => post<ChartSpec>('/api/figures/preset', { kind, experiments, x, y }),
  correlate: (body: { columns?: string[]; sources?: Source[]; filters?: Record<string, unknown> }) =>
    post<{ figures: ChartSpec[]; statistics: Statistics | Statistics[][] }>('/api/figures/correlate', body),
  resolve: (name: string) => request<{ name: string; exact: boolean; source: Source }[]>(`/api/figures/resolve?name=${encodeURIComponent(name)}`),
  manifest: (id: string) => request<{ series: RawSeries[] }>(`/api/experiments/${encodeURIComponent(id)}/data/manifest.json`),
  submit: (kind: string, params: Record<string, unknown>) => post<{ id: string }>('/api/jobs', { kind, params }),
  job: (id: string) => request<Task & { result?: Record<string, unknown> }>(`/api/jobs/${encodeURIComponent(id)}`),
  stop: (id: string) => post<Task>(`/api/jobs/${encodeURIComponent(id)}/stop`, {}),
  exportUrl: (id: string, format: string) => projectUrl(`/api/figures/${encodeURIComponent(id)}/export/${format}`),
  exportTable: async (ids: string[], columns: string[], format: 'csv' | 'xlsx') => {
    const response = await fetch(projectUrl('/api/experiments/export'), { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ ids, columns, format }) });
    if (!response.ok) throw new Error(await response.text());
    const url = URL.createObjectURL(await response.blob());
    const link = document.createElement('a'); link.href = url; link.download = `experiments.${format}`; link.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  },
};
