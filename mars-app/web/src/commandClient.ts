import { projectUrl, request, type ResearchContract, type Task } from './api';
import type { ChartData, ChartSpec } from './workbench';

export interface TaskPlan {
  kind: string; operation: string; params: Record<string, unknown>; consumes_compute: boolean;
  evaluations: number | null; datasets: string[]; estimated_seconds: number | null; median_seconds: number | null;
}
export interface Resolution { path: (string | number)[]; name: string; choices: { name: string; value: string; source: unknown }[] }
export interface CommandResult {
  action: 'research' | 'task' | 'figure' | 'answer'; job_id: string;
  args: ResearchContract & { text?: string; experiments?: string[]; figure?: ChartSpec; resolutions?: Resolution[] };
  confirmation?: TaskPlan; figure_id?: string; data?: ChartData; output?: Record<string, unknown>;
}
export interface CommandRecord extends Task { command: { text: string; confirmed: boolean }; result?: CommandResult }
const post = <T,>(path: string, body: unknown) => request<T>(path, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
export const commands = {
  issue: (text: string, context: Record<string, unknown>) => post<CommandResult>('/api/commands', { text, context }),
  confirm: (id: string, body: { contract?: ResearchContract; name?: string; environment?: string } = {}) => post<CommandRecord>(`/api/commands/${encodeURIComponent(id)}/confirm`, body),
  resolve: (id: string, choices: { path: (string | number)[]; value: string }[]) => post<CommandResult>(`/api/commands/${encodeURIComponent(id)}/resolve`, choices),
  history: () => request<CommandRecord[]>('/api/commands'),
};
export interface Estimate { basis: string; assumptions: string[]; range: unknown; [key: string]: unknown }
export interface ReportSource { experiment: string; config: string; external_import: number }
export interface ReportBlock {
  type: 'text' | 'figure' | 'table' | 'number'; text?: string; figure?: string; experiment?: string; metric?: string; field?: string;
  query?: { filters?: Record<string, unknown>; limit?: number }; columns?: string[];
}
export interface ReportSpec { title: string; blocks: ReportBlock[]; template?: string }
export interface PreparedBlock extends ReportBlock { value?: number | Estimate; estimates?: Estimate[]; data?: ChartData; rows?: unknown[][]; sources?: ReportSource[];
  display_columns?: import('./prefs').Label[]; display_rows?: import('./prefs').Label[][] }
export interface PreparedReport { title: string; blocks: PreparedBlock[] }
export const reports = {
  list: () => request<{ id: string; title: string }[]>('/api/reports'),
  load: (id: string) => request<ReportSpec>(`/api/reports/${encodeURIComponent(id)}`),
  prepare: (spec: ReportSpec) => post<PreparedReport>('/api/reports/prepare', { spec }),
  save: (spec: ReportSpec, id?: string) => post<{ id: string; spec: ReportSpec }>('/api/reports', { spec, id }),
  templates: () => request<{ name: string; format: string }[]>('/api/reports/templates'),
  exportUrl: (id: string, fmt: string, template?: string) => projectUrl(`/api/reports/${encodeURIComponent(id)}/export/${fmt}${template ? `?template=${encodeURIComponent(template)}` : ''}`),
};
