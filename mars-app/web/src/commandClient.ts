import { projectUrl, request, type ResearchContract, type Task, type ContractReview } from './api';
import type { ChartData, ChartSpec } from './workbench';

export interface TaskPlan {
  contract_review?: ContractReview;
  kind: string; operation: string; params: Record<string, unknown>; consumes_compute: boolean;
  evaluations: number | null; datasets: string[]; estimated_seconds: number | null; median_seconds: number | null;
}
export interface ControlPlan { target?: string; budget?: Record<string, number>; operation: string; run_id: string; run_title: string; route?: string; mode?: string; reason?: string }
export interface Resolution { path: (string | number)[]; name: string; choices: { name: string; value: string; source: unknown }[] }
export interface CommandResult {
  action: 'research' | 'task' | 'figure' | 'answer' | 'onboard' | 'control'; job_id: string;
  control?: ControlPlan;
  args: ResearchContract & { text?: string; discuss?: boolean; ready?: boolean; experiments?: string[]; figure?: ChartSpec; resolutions?: Resolution[] };
  confirmation?: TaskPlan; figure_id?: string; data?: ChartData; output?: Record<string, unknown>;
}
export interface CommandRecord extends Task { created_at?: number; command: { text: string; confirmed: boolean; context?: { minutes_preview?: unknown } }; result?: CommandResult }
const post = <T,>(path: string, body: unknown) => request<T>(path, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
export async function issueCommand(text: string, context: Record<string, unknown>, progress?: { onTask: (task: CommandRecord) => void; cancelled: () => boolean }): Promise<CommandResult> {
  const path = projectUrl('/api/commands');
  const receipt = await post<{ job_id: string }>(path, { text, context, background: true });
  const taskPath = path.replace('/api/commands', `/api/jobs/${encodeURIComponent(receipt.job_id)}`);
  while (!progress?.cancelled()) {
    const task = await request<CommandRecord>(taskPath);
    progress?.onTask(task);
    if (task.state === 'interrupted') throw new Error(task.error_message || task.error || '已取消');
    if (task.result?.action && ['completed', 'awaiting_approval'].includes(task.state)) return { ...task.result, job_id: receipt.job_id };
    await new Promise((resolve) => setTimeout(resolve, 200));
  }
  throw new Error('已取消');
}
export const commands = {
  issue: issueCommand,
  confirm: (id: string, body: { contract?: ResearchContract; name?: string; environment?: string } = {}) => post<CommandRecord>(`/api/commands/${encodeURIComponent(id)}/confirm`, body),
  resolve: (id: string, choices: { path: (string | number)[]; value: string }[]) => post<CommandResult>(`/api/commands/${encodeURIComponent(id)}/resolve`, choices),
  history: (scope = '') => request<CommandRecord[]>(`/api/commands?scope=${encodeURIComponent(scope)}`),
  conversation: (scope = '') => request<{ started: number }>(`/api/conversation?scope=${encodeURIComponent(scope)}`),
  newConversation: (scope = '') => post<{ started: number }>(`/api/conversation?scope=${encodeURIComponent(scope)}`, {}),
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
