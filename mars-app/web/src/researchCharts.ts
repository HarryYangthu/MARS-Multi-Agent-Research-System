import { datasetDisplayName } from './datasetNames';
import type { Candidate, GoalProgress, RunSummary } from './api';
import type { ChartData } from './workbench';

export function projectProgress(runs: RunSummary[]) {
  const rows = new Map<string, GoalProgress>(), frontier = new Map<string, Candidate>();
  for (const run of runs) {
    const candidates = (run.frontier_view ?? run.frontier ?? []).filter((c) => c.details?.feasible !== false);
    if (!candidates.length) continue;
    for (const candidate of candidates) frontier.set(candidate.id, candidate);
    for (const row of run.goal_progress ?? []) {
      if (row.value == null || !Number.isFinite(row.value)) continue;
      const key = `${row.key}:${row.dataset_label ?? row.dataset}`, previous = rows.get(key);
      if (!previous || (row.better === 'higher' ? row.value > previous.value! : row.value < previous.value!)) {
        rows.set(key, { ...row, source: { run_id: run.id, title: run.title, started: run.started } });
      }
    }
  }
  return { rows: [...rows.values()], frontier: [...frontier.values()] };
}

export function researchCharts(frontier: Candidate[], t: (text: string) => string, progressRows?: GoalProgress[]) {
  const dataset = (row: GoalProgress) => datasetDisplayName(row.dataset, [{ name: row.dataset, label: row.dataset_label, data: '' }], t);
  if (progressRows?.length) {
    const baselineOnly = progressRows.every((row) => row.baseline_only);
    const progress: ChartData = { title: t('目标进度'), type: 'bar', series: progressRows.map((row) => ({
      label: `${row.label} (${dataset(row)})`, x: (baselineOnly ? ['基线', '当前最好'] : ['基线', '当前最好', '可接受值', '期望值']).map((label) => t(label)),
      y: baselineOnly ? [row.baseline, row.value] : [row.baseline, row.value, row.acceptable, row.baseline_only ? null : row.expected], source: { table: row.key } })), x: { type: 'category' } };
    const objective = progressRows[0], second = progressRows[1] ?? objective;
    const measured = (candidate: Candidate, row: GoalProgress) => candidate.display?.objectives?.find((g) => g.key === row.key && g.dataset === row.dataset)?.value ?? null;
    const multiple = progressRows.length > 1;
    const tradeoff: ChartData = { title: t('折中前沿'), type: 'scatter', series: [{ label: t('折中前沿'),
      x: frontier.map((c) => multiple ? measured(c, objective) ?? '' : c.display?.label ?? c.family), y: frontier.map((c) => measured(c, second)),
      frontier: frontier.map(() => true), source: { table: objective.key } }, ...(!frontier.length ? [{ label: t('基线'), x: [multiple ? objective.baseline ?? '' : t('基线')], y: [second.baseline], source: { table: objective.key } }] : [])],
      x: { type: multiple ? 'value' : 'category', label: multiple ? `${objective.label} (${dataset(objective)})` : t('候选') }, y: { label: `${second.label} (${dataset(second)})` } };
    return { progress, frontier: tradeoff };
  }
  const objectives = frontier[0]?.details?.gates?.filter((gate) => gate?.acceptable !== undefined) ?? [];
  const value = (candidate: Candidate, index: number): number | null => {
    const gate = candidate.details?.gates?.filter((item) => item?.acceptable !== undefined)[index];
    if (!gate?.values?.length || !gate.values.every((item) => typeof item === 'number' && Number.isFinite(item))) return null;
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
