import { useEffect, useState } from 'react';
import { api, type DiscussionState } from '../api';
import { useT } from '../prefs';
import { ErrorNote } from './ui';
import { ActivityStream } from './ActivityStream';

export const MINUTE_SECTIONS: Record<string, string> = {
  goals_constraints: '目标与约束', hypotheses: '假设及依据', directions: '候选方向',
  refuted_directions: '已否定方向', search_space: '搜索空间', ablation_plan: '消融计划', open_questions: '未决问题',
};
const content = (value: unknown): string => {
  if (typeof value === 'string') return value;
  const row = value as Record<string, unknown>;
  return [row?.content, row?.basis, (row?.proposal as Record<string, unknown> | undefined)?.title].filter(Boolean).join(' · ');
};
export function Discussion({ id = '', onConfirmed, onUpdated }: { id?: string; onConfirmed: (state: DiscussionState) => void; onUpdated?: (state: DiscussionState) => void }) {
  const t = useT();
  const [state, setState] = useState<DiscussionState | null>(null);
  const [text, setText] = useState('');
  const [checked, setChecked] = useState<string[]>([]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  useEffect(() => { let alive = true; (id ? api.discussionRead(id) : api.beginDiscussion()).then((value) => { if (alive) { setState(value); onUpdated?.(value); } }, (e: Error) => alive && setError(e.message)); return () => { alive = false; }; }, [id]);
  const act = async (operation: () => Promise<DiscussionState>) => {
    setBusy(true); setError('');
    try { const next = await operation(); setState(next); onUpdated?.(next); return next; }
    catch (e) { setError((e as Error).message); return null; }
    finally { setBusy(false); }
  };
  return <section className="stack discussion">
    <h3>{t('研究前讨论')}</h3>{busy && <ActivityStream objectId="director" active />}{error && <ErrorNote error={error} />}
    {state?.turns.map((turn, index) => <article key={index}><p>{turn.text}</p><p>{String(turn.response?.args?.text ?? turn.response?.args?.objective ?? '')}</p></article>)}
    {state?.status !== 'confirmed' && <><textarea aria-label={t('讨论内容')} value={text} disabled={busy} onChange={(e) => setText(e.target.value)} />
      <div className="actions"><button disabled={busy || !text.trim()} onClick={() => void act(async () => {
        const value = await api.discussionTurn(text, state?.id ?? id); setText(''); setChecked([]); return value;
      })}>{t('发送')}</button><button disabled={busy || !state?.turns.length} onClick={() => void act(() => api.draftMinutes(state!.id))}>{t('起草纪要')}</button></div></>}
    {state?.minutes && <div className="stack">{Object.entries(MINUTE_SECTIONS).map(([key, label]) => <div key={key}>
      <label><input type="checkbox" checked={checked.includes(key) || state.status === 'confirmed'} disabled={busy || state.status === 'confirmed'} onChange={(e) => setChecked((items) => e.target.checked ? [...items, key] : items.filter((item) => item !== key))} />{t(label)}</label>
      <ul>{(state.minutes?.[key] ?? []).map((item, i) => <li key={i}>{content(item)}</li>)}</ul></div>)}
      <button disabled={busy || checked.length !== 7 || state.status === 'confirmed'} onClick={() => void act(async () => {
        const next = await api.confirmMinutes(state.id, state.minutes!, checked); onConfirmed(next); return next;
      })}>{t('确认纪要')}</button></div>}
  </section>;
}
