import type { RunEfficiency } from '../api';
import { useT } from '../prefs';
import { formatDuration, formatPercent } from '../format';
import { formatNumber } from '../experimentTable';

export function EfficiencyView({ value }: { value?: RunEfficiency }) {
  const t = useT();
  if (!value) return null;
  const duration = (n: number | null | undefined) => n == null ? '—' : formatDuration(n, t);
  const ratio = (n: number | null | undefined) => n == null ? '—' : formatPercent(n * 100);
  return <details className="efficiency"><summary>{t('运行效率')}</summary><dl className="kv">
    <div><dt>{t('首次达标时间')}</dt><dd>{duration(value.first_target_seconds)}</dd></div>
    <div><dt>{t('达标候选')}</dt><dd>{formatNumber(value.target_candidates)}</dd></div>
    <div><dt>{t('跑满训练数')}</dt><dd>{formatNumber(value.full_trainings)}</dd></div>
    <div><dt>{t('每个达标候选的跑满训练数')}</dt><dd>{formatNumber(value.full_trainings_per_target)}</dd></div>
    <div><dt>{t('轮次浪费率')}</dt><dd>{ratio(value.round_waste?.ratio)} · {value.round_waste?.numerator ?? '—'} / {value.round_waste?.denominator ?? '—'}</dd></div>
    <div><dt>{t('重复率')}</dt><dd>{ratio(value.duplicates?.ratio)} · {value.duplicates?.numerator ?? '—'} / {value.duplicates?.denominator ?? '—'}</dd></div>
    <div><dt>{t('显卡空闲比例')}</dt><dd>{ratio(value.gpu_idle_ratio)}</dd></div>
    <div><dt>{t('每个达标候选的模型调用数')}</dt><dd>{formatNumber(value.model_calls_per_target)}</dd></div>
    <div><dt>{t('每个达标候选的词元数')}</dt><dd>{formatNumber(value.tokens_per_target)}</dd></div>
  </dl><table><thead><tr><th>{t('时间构成')}</th><th>{t('耗时')}</th><th>{t('墙上时间占比')}</th></tr></thead>
    <tbody>{Object.entries(value.time_composition ?? {}).map(([key, item]) => <tr key={key}>
      <th>{t(({ training: '训练', coding: '写代码', model: '模型调用', waiting: '等待' } as Record<string, string>)[key] ?? key)}</th>
      <td>{duration(item.seconds)}</td><td>{ratio(item.wall_ratio)}</td></tr>)}</tbody></table>
  </details>;
}
