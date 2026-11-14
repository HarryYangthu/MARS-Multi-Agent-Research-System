import type { Declaration } from './api';

export function datasetDisplayName(name: string, datasets: Declaration['dataset_specs'] = [], t: (key: string) => string = (key) => key): string {
  return t(datasets?.find((row) => row.name === name)?.label || name);
}
export function datasetText(text: string, datasets: Declaration['dataset_specs'] = [], t: (key: string) => string = (key) => key) {
  const names = (datasets ?? []).map((row) => row.name).filter(Boolean).sort((a, b) => b.length - a.length);
  if (!names.length) return text;
  const pattern = names.map((name) => name.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')).join('|');
  return text.replace(new RegExp(`(?<![\\w])(?:${pattern})(?![\\w])`, 'g'), (name) => datasetDisplayName(name, datasets, t));
}
