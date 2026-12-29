import { useEffect, useState, type ReactNode } from 'react';
import { api, type DiscussionState } from '../api';
import { useT } from '../prefs';
import { ErrorNote } from './ui';
import { ActivityStream } from './ActivityStream';

export const MINUTE_SECTIONS: Record<string, string> = {
  goals_constraints: '目标与约束', hypotheses: '假设及依据', directions: '候选方向',
  refuted_directions: '已否定方向', search_space: '搜索空间', ablation_plan: '消融计划', open_questions: '未决问题',
};
export type Minutes = Record<string, unknown[]>;
const SECTION_KEYS = Object.keys(MINUTE_SECTIONS);
/** The three parts that act after confirmation are shown first and open; the rest fold away. */
const EFFECTS: Record<string, string> = { goals_constraints: '研究约定按它起草', directions: '确认后作为提案进入辩论', hypotheses: '确认后写进实验记忆' };
const ORDER = [...Object.keys(EFFECTS), ...SECTION_KEYS.filter((key) => !(key in EFFECTS))];
const fields = (value: unknown) => typeof value === 'string'
  ? { content: value, basis: '' }
  : { content: String((value as Record<string, unknown>)?.content ?? ''), basis: String((value as Record<string, unknown>)?.basis ?? '') };
const change = (value: unknown, part: { content?: string; basis?: string }): unknown =>
  typeof value === 'string' ? part.content ?? value : { ...(value as Record<string, unknown>), ...part };

/** The user's working copy of drafted minutes; a new draft from the kernel replaces it. */
export function useMinutes(source: Minutes | null | undefined) {
  const from = source ?? null;
  const [draft, setDraft] = useState<{ from: Minutes | null; value: Minutes | null; editing: string }>({ from: null, value: null, editing: '' });
  const current = draft.from === from ? draft : { from, value: from, editing: '' };
  return {
    value: current.value,
    editing: current.editing,
    setValue: (value: Minutes) => setDraft({ ...current, value }),
    setEditing: (editing: string) => setDraft({ ...current, editing }),
    /** What goes to the kernel: every section, without lines the user emptied. */
    cleaned: (): Minutes => Object.fromEntries(SECTION_KEYS.map((key) => [key, (current.value?.[key] ?? []).filter((item) => fields(item).content.trim())])),
    sections: SECTION_KEYS,
  };
}

/** Drafted minutes: every line can be changed or removed, and one button confirms the whole. */
export function MinutesReview({ minutes, editing, onEditing, onChange, busy, confirmed, children, summaryOnly = false }: {
  minutes: Minutes; editing: string; onEditing: (id: string) => void; onChange: (value: Minutes) => void; busy: boolean; confirmed: boolean; children?: ReactNode; summaryOnly?: boolean;
}) {
  const t = useT();
  const put = (key: string, items: unknown[]) => onChange({ ...minutes, [key]: items });
  const list = (key: string) => {
    const items = minutes[key] ?? [];
    if (!items.length) return <p className="small muted">{t('无')}</p>;
    return <ul className="minutes-items">{items.map((item, i) => {
      const id = `${key}:${i}`, row = fields(item), structured = typeof item !== 'string';
      if (editing === id && !confirmed) return <li key={i} className="stack">
        <textarea aria-label={t('内容')} value={row.content} disabled={busy} onChange={(e) => put(key, items.map((old, n) => n === i ? change(old, { content: e.target.value }) : old))} />
        {structured && <input aria-label={t('依据')} placeholder={t('依据')} value={row.basis} disabled={busy} onChange={(e) => put(key, items.map((old, n) => n === i ? change(old, { basis: e.target.value }) : old))} />}
        <div className="actions"><button type="button" onClick={() => onEditing('')}>{t('完成')}</button></div></li>;
      return <li key={i}><span>{row.content}{row.basis && <span className="muted"> · {row.basis}</span>}</span>
        {!confirmed && <span className="minutes-item-actions"><button type="button" className="link-button" disabled={busy} onClick={() => onEditing(id)}>{t('改')}</button>
          <button type="button" className="link-button" disabled={busy} onClick={() => { onEditing(''); put(key, items.filter((_, n) => n !== i)); }}>{t('删')}</button></span>}</li>;
    })}</ul>;
  };
  return <div className="card stack minutes-review"><strong>{t('讨论纪要')}</strong>
    {summaryOnly ? <>
      {list('goals_constraints')}
      {Boolean(minutes.open_questions?.length) && <div><strong>{t('待澄清的需求')}</strong>{list('open_questions')}</div>}
    </> : <>{!confirmed && <p className="small muted">{t('每一条都可以改或删。不满意可以接着聊，再重新起草。')}</p>}
    {ORDER.map((key) => key in EFFECTS
      ? <div key={key} className="minutes-section"><div className="section-head"><strong>{t(MINUTE_SECTIONS[key])}</strong><span className="small muted">{t(EFFECTS[key])}</span></div>{list(key)}</div>
      : <details key={key} className="minutes-section" open={editing.startsWith(key + ':') || undefined}><summary>{t(MINUTE_SECTIONS[key])}（{(minutes[key] ?? []).length}）</summary>{list(key)}</details>)}</>}
    {children}
  </div>;
}
export function Discussion({ id = '', readOnly = false, onConfirmed, onUpdated }: { id?: string; readOnly?: boolean; onConfirmed?: (state: DiscussionState) => void; onUpdated?: (state: DiscussionState) => void }) {
  const t = useT();
  const [state, setState] = useState<DiscussionState | null>(null);
  const [text, setText] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  useEffect(() => { let alive = true; (id ? api.discussionRead(id) : api.beginDiscussion()).then((value) => { if (alive) { setState(value); onUpdated?.(value); } }, (e: Error) => alive && setError(e.message)); return () => { alive = false; }; }, [id]);
  const review = useMinutes(state?.minutes);
  const editable = !readOnly && state?.status !== 'confirmed';
  const act = async (operation: () => Promise<DiscussionState>) => {
    setBusy(true); setError('');
    try { const next = await operation(); setState(next); onUpdated?.(next); return next; }
    catch (e) { setError((e as Error).message); return null; }
    finally { setBusy(false); }
  };
  return <section className="stack discussion">
    {!readOnly && <h3>{t('研究前讨论')}</h3>}{busy && <ActivityStream objectId="director" active />}{error && <ErrorNote error={error} />}
    {state?.turns.map((turn, index) => <article key={index}><p>{turn.text}</p><p>{String(turn.response?.args?.text ?? turn.response?.args?.objective ?? '')}</p></article>)}
    {editable && <><textarea aria-label={t('讨论内容')} value={text} disabled={busy} onChange={(e) => setText(e.target.value)} />
      <div className="actions"><button disabled={busy || !text.trim()} onClick={() => void act(async () => {
        const value = await api.discussionTurn(text, state?.id ?? id); setText(''); return value;
      })}>{t('发送')}</button><button disabled={busy || !state?.turns.length} onClick={() => void act(() => api.draftMinutes(state!.id))}>{t('起草纪要')}</button></div></>}
    {state?.minutes && review.value && <MinutesReview summaryOnly={state.status !== 'confirmed' || state.minutes_format === 'requirements'} minutes={review.value} editing={review.editing} onEditing={review.setEditing} onChange={review.setValue} busy={busy} confirmed={!editable}>
      {editable && <div className="actions"><button className="primary" disabled={busy} onClick={() => void act(async () => {
        const next = await api.confirmMinutes(state.id, review.cleaned(), review.sections); onConfirmed?.(next); return next;
      })}>{t('确认纪要')}</button></div>}</MinutesReview>}
  </section>;
}
