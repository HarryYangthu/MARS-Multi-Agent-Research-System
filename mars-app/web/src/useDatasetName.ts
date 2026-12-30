import { useHistoryReader } from './historyReader';
import { useProjects } from './projects';
import { useT } from './prefs';
import { datasetDisplayName } from './datasetNames';

export function useDatasetName() {
  const { datasets } = useProjects(), t = useT();
  const history = useHistoryReader();
  return (name: string) => datasetDisplayName(name, history ? undefined : datasets, t);
}
export function useDatasetNames() {
  const name = useDatasetName();
  return (names: string[] | undefined, separator = '、') => (names ?? []).map(name).join(separator) || '—';
}
