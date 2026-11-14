/** Display values only; calculations and editable inputs keep the original precision. */
export function formatNumber(value: unknown, digits = 4): string {
  if (typeof value !== 'number') return value == null ? '—' : String(value);
  if (!Number.isFinite(value)) return '—';
  if (value !== 0 && (Math.abs(value) < 0.0001 || Math.abs(value) >= 1e21)) return Number(value.toPrecision(digits)).toString();
  if (Number.isInteger(value)) return value.toLocaleString('en-US', { maximumFractionDigits: 0 });
  return Number(value.toPrecision(Math.max(1, digits))).toLocaleString('en-US', { maximumSignificantDigits: Math.max(1, digits) });
}

export function formatDuration(seconds: unknown, t: (key: string) => string = (key) => key): string {
  if (typeof seconds !== 'number' || !Number.isFinite(seconds) || seconds < 0) return '—';
  if (seconds < 1) return t('不到 1 秒');
  const total = Math.round(seconds), hours = Math.floor(total / 3600), minutes = Math.floor(total % 3600 / 60);
  if (seconds < 60) return `${total} ${t('秒')}`;
  return hours ? `${formatNumber(hours)} ${t('小时')} ${minutes} ${t('分')}` : `${minutes} ${t('分')} ${total % 60} ${t('秒')}`;
}

export const formatPercent = (value: unknown) => typeof value === 'number' && Number.isFinite(value) ? `${formatNumber(value, 3)}%` : '—';

export const formatMetric = (value: unknown, name: string) => formatNumber(value, /误差|损失|error|loss|rmse|mse|mae/i.test(name) ? 3 : 4);
