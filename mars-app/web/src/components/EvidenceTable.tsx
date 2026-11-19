import { useState } from 'react';
import type { ProposalEvidence } from '../api';
import { useT } from '../prefs';
import { workbench } from '../workbench';
import { ErrorNote } from './ui';

export function EvidenceTable({ value }: { value?: ProposalEvidence }) {
  const t = useT();
  const [record, setRecord] = useState<unknown>(null);
  const [error, setError] = useState('');
  if (!value) return null;
  const read = async (id: string) => {
    try { setError(''); setRecord(await workbench.memoryRead('record', { id })); }
    catch (e) { setError((e as Error).message); }
  };
  return <details><summary>{t('依据表')}</summary>
    {error && <ErrorNote error={error} />}
    <pre className="wrap">{value.text}</pre>
    {!!value.no_history?.length && <div>{t('无历史')} · {value.no_history.join(' / ')}</div>}
    <div className="actions">{Array.from(new Map((value.rows ?? []).flatMap((row) => row.sources ?? []).map((source) => [source.revision, source])).values()).map((source) =>
      <button key={source.revision} title={source.path} onClick={() => void read(source.revision)}>{source.object}</button>)}</div>
    {record != null && <details open><summary>{t('原始记录')}</summary><pre className="wrap">{JSON.stringify(record, null, 2)}</pre></details>}
  </details>;
}
