import { publicText } from '../vocabulary';
import { useEffect, useState } from 'react';
import { api, type ContextCall } from '../api';
import { useT } from '../prefs';
import { ErrorNote } from './ui';

export function ContextManifest({ runId, family, iteration }: { runId: string; family: string; iteration: number }) {
  const t = useT();
  const [open, setOpen] = useState(false);
  const [calls, setCalls] = useState<ContextCall[]>([]);
  const [manifest, setManifest] = useState<Record<string, unknown> | null>(null);
  const [error, setError] = useState('');
  useEffect(() => {
    if (!open) return;
    let alive = true;
    api.contextCalls().then((items) => {
      if (alive) setCalls(items.filter((c) => c.context_manifest?.startsWith(`runs/${runId}/context/`) && c.details?.family === family && c.details?.iteration === iteration));
    }, (e: Error) => { if (alive) setError(e.message); });
    return () => { alive = false; };
  }, [open, runId, family, iteration]);
  const select = async (id: string) => {
    setError('');
    try { setManifest(await api.callContext(id)); } catch (e) { setError((e as Error).message); }
  };
  return <details onToggle={(e) => setOpen(e.currentTarget.open)}>
    <summary>{t('上下文清单')}</summary>
    {error && <ErrorNote error={error} />}
    <div className="actions">{calls.map((call) => <button type="button" key={call.id} onClick={() => select(call.id)}>{publicText(call.details?.tag ?? '')}</button>)}</div>
    {manifest && <pre className="code-block">{JSON.stringify(manifest, null, 2)}</pre>}
  </details>;
}
