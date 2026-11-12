import type { Candidate, Experiment } from './workbench';
export type Cell = string | number | boolean | null;
export type TableRow = Record<string, Cell> & { id: string };
export function flatten(value: Record<string, unknown>, prefix = ''): Record<string, Cell> {
  const result: Record<string, Cell> = {};
  for (const [key, item] of Object.entries(value)) {
    const name = prefix ? `${prefix}.${key}` : key;
    if (item !== null && typeof item === 'object' && !Array.isArray(item)) Object.assign(result, flatten(item as Record<string, unknown>, name));
    else if (['string', 'number', 'boolean'].includes(typeof item) || item === null) result[name] = item as Cell;
  }
  return result;
}
export function tableRows(experiments: Experiment[], candidates: Candidate[]): TableRow[] {
  const byId = new Map(candidates.map((candidate) => [candidate.id, candidate]));
  return experiments.map(({ display: _display, ...row }) => ({ ...flatten(row as unknown as Record<string, unknown>), id: row.id,
    family: byId.get(row.candidate_id)?.family ?? '', frontier: Boolean(byId.get(row.candidate_id)?.frontier) }));
}

export function formatNumber(value: unknown): string {
  return typeof value === 'number' ? Number.isFinite(value) ? Number(value.toPrecision(4)).toString() : '—' : value == null ? '—' : String(value);
}
export function shortId(value: string): string { return value.slice(0, 8); }
export function startTime(value: string | null | undefined): string { return value ? value.slice(5, 16) : '—'; }
export function tableColumns(rows: TableRow[]): string[] {
  return [...new Set(rows.flatMap((row) => Object.keys(row)))];
}
export function numericColumns(rows: TableRow[]): string[] {
  return tableColumns(rows).filter((column) => rows.some((row) => typeof row[column] === 'number' && Number.isFinite(row[column])));
}
export interface TableFilter { column: string; value: string; op: 'contains' | 'eq' | 'min' | 'max' }
export function selectRows(rows: TableRow[], filters: TableFilter[], sort: string, descending: boolean, pinned: string[]): TableRow[] {
  const pins = new Set(pinned);
  return rows.filter((row) => filters.every(({ column, value, op }) => {
    if (!value) return true;
    const cell = row[column];
    if (cell === null || cell === undefined) return false;
    if (op === 'min' || op === 'max') return typeof cell === 'number' && Number.isFinite(Number(value)) && (op === 'min' ? cell >= Number(value) : cell <= Number(value));
    return op === 'eq' ? String(cell) === value : String(cell).toLowerCase().includes(value.toLowerCase());
  })).sort((a, b) => {
    const pin = Number(pins.has(b.id)) - Number(pins.has(a.id));
    if (pin) return pin;
    const av = a[sort], bv = b[sort];
    if (av == null || bv == null) return av == null ? (bv == null ? 0 : 1) : -1;
    const compared = typeof av === 'number' && typeof bv === 'number' ? av - bv : String(av).localeCompare(String(bv), undefined, { numeric: true });
    return descending ? -compared : compared;
  });
}
export type VirtualRow = { group: string; count: number } | { row: TableRow };
export function groupedRows(rows: TableRow[], group: string): VirtualRow[] {
  if (!group) return rows.map((row) => ({ row }));
  const groups = new Map<string, TableRow[]>();
  for (const row of rows) { const name = String(row[group] ?? '—'); groups.set(name, [...(groups.get(name) ?? []), row]); }
  return [...groups].flatMap(([name, values]) => [{ group: name, count: values.length }, ...values.map((row) => ({ row }))]);
}
export function virtualWindow(count: number, scroll: number, height: number, rowHeight = 38) {
  const start = Math.max(0, Math.floor(scroll / rowHeight) - 5);
  const end = Math.min(count, Math.ceil((scroll + height) / rowHeight) + 5);
  return { start, end, before: start * rowHeight, after: (count - end) * rowHeight };
}

export function taskStepRows(rows: Experiment[], step: string): Experiment[] {
  if (!step || step === 'finish') return rows;
  return rows.filter((row) => row.details.stage === step || (step.startsWith('trial/') && row.details.stage === `trial-${step.split('/')[1]}` && row.dataset === step.split('/').slice(2).join('/')));
}
export function taskStepLabel(step: string, t: (key: string, params?: Record<string, number>) => string): string {
  if (step === 'finish') return t('结果');
  if (step.startsWith('cell/')) return t('评测 {n}', { n: Number(step.split('/')[1]) + 1 });
  return t(({ interpret: '理解指令', fetch_data: '取数', generate_chart: '生成图', tool: '执行', confirm: '确认', execute: '执行', resolve: '选择来源', implement: '实现', research: '研究', analyze: '分析', reference: '基线',
    step1: '调研与提案', contract: '研究约定确认', approve: '方案选定', evolve: '进化', verify: '复验', summary: '研究总结' } as Record<string, string>)[step] ?? step);
}
