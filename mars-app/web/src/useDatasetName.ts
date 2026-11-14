import { useProjects } from './projects';
import { useT } from './prefs';
import { datasetDisplayName } from './datasetNames';

export function useDatasetName() {
  const { datasets } = useProjects(), t = useT();
  return (name: string) => datasetDisplayName(name, datasets, t);
}
export function useDatasetNames() {
  const name = useDatasetName();
  return (names: string[] | undefined, separator = '、') => (names ?? []).map(name).join(separator) || '—';
}
