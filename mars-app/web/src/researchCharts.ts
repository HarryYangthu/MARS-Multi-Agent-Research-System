import type { Candidate } from './api';
import type { ChartData } from './workbench';

export function researchCharts(frontier: Candidate[], t: (text: string) => string) {
  const objectives = frontier[0]?.details.gates?.filter((gate) => gate.acceptable !== undefined) ?? [];
  const value = (candidate: Candidate, index: number): number | null => {
    const gate = candidate.details.gates?.filter((item) => item.acceptable !== undefined)[index];
    if (!gate?.values.length || !gate.values.every((item) => typeof item === 'number' && Number.isFinite(item))) return null;
    return gate.min !== undefined ? Math.min(...gate.values) : Math.max(...gate.values);
  };
  const label = (index: number) => {
    const gate = objectives[index];
    return (gate.metric ?? `${gate.check}.${gate.field}`) + (gate.relative ? ' (%)' : '');
  };
  const scaledValue = (candidate: Candidate, index: number) => {
    const measured = value(candidate, index);
    return measured === null ? null : measured * (objectives[index].relative ? 100 : 1);
  };
  if (!frontier.length || !objectives.length) return { progress: null, frontier: null };
  const progress: ChartData = { title: t('目标进度'), type: 'bar', series: objectives.map((gate, index) => {
    const values = frontier.map((candidate) => value(candidate, index)).filter((item): item is number => item !== null);
    const best = values.length ? (gate.min !== undefined ? Math.max(...values) : Math.min(...values)) : null;
    return { label: label(index), x: [t('期望值'), t('可接受值'), t('实测')],
      y: [gate.min ?? gate.max ?? gate.max_worse ?? 0, gate.acceptable ?? null, best].map((v) => v == null ? null : v * (gate.relative ? 100 : 1)),
      source: { table: gate.metric ? `metrics.${gate.metric}` : `checks.${gate.check}.${gate.field}` } };
  }) };
  const tradeoff: ChartData = { title: t('折中前沿'), type: 'scatter',
    series: [{ label: t('折中前沿'), x: frontier.map((candidate) => objectives.length > 1 ? scaledValue(candidate, 0) ?? '' : candidate.id),
      y: frontier.map((candidate) => scaledValue(candidate, objectives.length > 1 ? 1 : 0)),
      frontier: frontier.map(() => true), source: progress.series[objectives.length > 1 ? 1 : 0].source }],
    x: { label: objectives.length > 1 ? label(0) : t('候选 ID'), type: objectives.length > 1 ? 'value' : 'category' },
    y: { label: label(objectives.length > 1 ? 1 : 0) } };
  return { progress, frontier: tradeoff };
}
