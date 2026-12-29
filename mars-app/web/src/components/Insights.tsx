import { useEffect, useState } from 'react';
import { api, type Insight } from '../api';
import { useT } from '../prefs';
import { ErrorNote, Identifier, Splitter, useSplit } from './ui';

const STATUS = { valid: '有效', pending_review: '待复核', refuted: '已否定' } as const;

export function Insights() {
  const t = useT();
  const [items, setItems] = useState<Insight[] | null>(null);
  const [selected, setSelected] = useState('');
  const [error, setError] = useState('');
  const viewer = useSplit('mars.insights.viewer', 440, 300, () => Math.max(300, window.innerWidth - 690), 'after');
  useEffect(() => {
    let alive = true;
    api.insights().then((data) => { if (alive) setItems(data); }, (e: Error) => { if (alive) setError(e.message); });
    return () => { alive = false; };
  }, []);
  const current = items?.find((item) => item.id === selected);
  if (items?.length === 0 && !error) return <p className="card muted small">{t('这个项目还没有沉淀经验')}</p>;
  return <div className="library-layout" style={{ gridTemplateColumns: `minmax(0, 1fr) 6px ${viewer.width}px` }}>
    <div className="card stack">
      {error && <ErrorNote error={error} />}
      {items?.map((item) => <button type="button" key={item.id} aria-pressed={item.id === selected} onClick={() => setSelected(item.id)}>
        {item.body} <span className="tag">{t(item.disabled ? '已停用' : STATUS[item.status])}</span>
      </button>)}
      {items === null && !error && <p>{t('正在读取…')}</p>}
    </div>
    <Splitter dragging={viewer.dragging} handle={viewer.handle} label="查看器宽度" />
    <aside className="artifact-viewer">{current ? <InsightEditor key={current.id} item={current} onSave={(next) => setItems((previous) => (previous ?? []).map((item) => item.id === next.id ? next : item))} /> : <p>{t('选择一条经验')}</p>}</aside>
  </div>;
}

export function InsightEditor({ item, onSave }: { item: Insight; onSave: (value: Insight) => void }) {
  const t = useT();
  const [body, setBody] = useState(item.body);
  const [scope, setScope] = useState(item.scope);
  const [evidence, setEvidence] = useState<Record<string, unknown>[] | null>(null);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const save = async (changes: Partial<Insight>) => {
    setBusy(true); setError('');
    try { onSave(await api.editInsight(item.id, changes)); }
    catch (e) { setError((e as Error).message); }
    finally { setBusy(false); }
  };
  const showEvidence = async () => {
    setError('');
    try { setEvidence(await api.insightEvidence(item.id)); } catch (e) { setError((e as Error).message); }
  };
  return <div className="card form">
    <h2>{t('经验')}</h2>{error && <ErrorNote error={error} />}
    <label>{t('正文')}<textarea maxLength={200} rows={5} value={body} onChange={(e) => setBody(e.target.value)} /></label>
    <label>{t('适用范围')}<select value={scope === '*' ? 'project' : 'family'} onChange={(e) => setScope(e.target.value === 'project' ? '*' : '')}><option value="project">{t('全项目')}</option><option value="family">{t('家族')}</option></select></label>
    {scope !== '*' && <label>{t('家族')}<input value={scope} onChange={(e) => setScope(e.target.value)} /></label>}
    <dl className="kv"><dt>{t('状态')}</dt><dd>{t(STATUS[item.status])}</dd><dt>{t('实验条件')}</dt><dd><Identifier value={item.conditions} /></dd>
      <dt>{t('来源')}</dt><dd>{t(({ model: '模型', distill: '经验提炼', research: '自主研究', user: '用户' } as Record<string, string>)[item.source] ?? '经验提炼')}</dd><dt>{t('用户编辑')}</dt><dd>{t(item.user_edited ? '是' : '否')}</dd></dl>
    <div className="actions"><button type="button" disabled={busy || !body.trim() || !scope.trim()} onClick={() => save({ body, scope })}>{t('保存')}</button>
      <button type="button" disabled={busy} onClick={() => save({ disabled: !item.disabled })}>{t(item.disabled ? '启用' : '停用')}</button>
      <button type="button" onClick={showEvidence}>{t('查看证据')}</button></div>
    {evidence && <div className="stack">{evidence.map((row) => <div key={String(row.id)} className="card"><a href={`#/experiments?id=${encodeURIComponent(String(row.id))}`}>{String(row.id).slice(0, 8)} · {String(row.dataset ?? '—')}</a><p>{String((row.display as { metrics?: string } | undefined)?.metrics ?? '')}</p></div>)}</div>}
  </div>;
}
