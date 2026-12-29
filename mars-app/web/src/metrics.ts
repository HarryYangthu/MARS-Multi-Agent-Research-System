import { formatNumber } from './format';
/** Project-declared metrics: labels, directions and the gaps the core recorded (worse_by: negative = better). */
import type { CheckGates, IterationRow, MetricsDecl, Pair, StageEntry } from './api';

export const NO_METRICS: MetricsDecl = { primary: null, fields: {} };

export function metricLabel(metrics: MetricsDecl | undefined, name: string | null | undefined): string {
  if (!name) return '—';
  const meta = metrics?.fields?.[name];
  return `${meta?.label ?? name}${meta?.unit ? ` (${meta.unit})` : ''}`;
}

export function verificationLabel(training: IterationRow['training'], t: (key: string, params?: Record<string, number>) => string) {
  return training ? t('已训练 {steps} / {limit} 步', training) : t('完整验收');
}

export const primaryLabel = (metrics: MetricsDecl | undefined) => metricLabel(metrics, metrics?.primary);

export function relativeText(gap: number | null | undefined, t: (key: string, params?: Record<string, string>) => string): string {
  return typeof gap !== 'number' || !Number.isFinite(gap) ? '—' : gap === 0 ? t('与基线相同') : t(gap < 0 ? '优于基线 {a}' : '差于基线 {a}', { a: formatNumber(Math.abs(gap), 3) });
}
export function relativePair(values: Pair | undefined, t: (key: string, params?: Record<string, string>) => string): string {
  return Object.keys(values ?? {}).sort().map((key) => relativeText(values?.[key], t)).join(' / ') || '—';
}

/** Per dataset, the largest gap over the metrics the contract gates at verification (what decides the verdict). */
export function verifyGap(it: IterationRow): Pair {
  return Object.fromEntries(Object.entries(it.verify ?? {}).map(([d, row]) => {
    const gated = Object.keys(row?.gates ?? {});
    const values = (gated.length ? gated : Object.keys(row?.worse_by ?? {}).slice(0, 1))
      .map((m) => row?.worse_by?.[m]).filter((v): v is number => typeof v === 'number');
    return [d, values.length ? Math.max(...values) : null];
  }));
}

export function failedChecks(gates: CheckGates | null | undefined, metrics?: MetricsDecl): string[] {
  return (gates?.gates ?? []).filter((g) => !g.ok).map((g) => metricLabel(metrics, (g.field ?? '').split('.').at(-1)));
}

/** "check.field = values (≤ max)" for every check gate. */
export function checkLines(gates: CheckGates | null | undefined, metrics?: MetricsDecl): { text: string; ok: boolean }[] {
  return (gates?.gates ?? []).map((g) => {
    const bounds = [g.max !== undefined ? `≤ ${formatNumber(g.max)}` : '', g.min !== undefined ? `≥ ${formatNumber(g.min)}` : ''].filter(Boolean).join('，');
    const values = (g.values ?? []).map((v) => formatNumber(v)).join(' / ') || '—';
    return { text: `${metricLabel(metrics, (g.field ?? '').split('.').at(-1))} = ${values}（${bounds}）`, ok: g.ok };
  });
}

export const entryGap = (entry: StageEntry | undefined) =>
  entry?.primary ? entry.worse_by?.[entry.primary] ?? null : null;
