import { useEffect, useState } from 'react';
import { workbench, type Experiment, type MemoryExperiment, type MemoryPage } from '../workbench';
import { usePrefs, useT } from '../prefs';
import { useProjects } from '../projects';
import { ErrorNote } from './ui';
import { formatNumber } from '../experimentTable';
import { useDatasetName } from '../useDatasetName';

const STATUS: Record<string, string | { zh: string; en: string }> = { completed: '跑满', incomplete: '未跑满', gate_stopped: '被门限中止', crashed: '崩溃', unknown: { zh: '状态未记录', en: 'Status not recorded' } };
const EVALUATION_STATUS: Record<string, { zh: string; en: string }> = { completed: { zh: '完成', en: 'Completed' }, failed: { zh: '失败', en: 'Failed' }, legacy: { zh: '历史记录', en: 'Historical record' }, legacy_summary: { zh: '历史摘要', en: 'Historical summary' }, external_unverified: { zh: '外部导入', en: 'External import' } };
const EMPTY = { items: [], total: 0, offset: 0, limit: 24, next_offset: null };

export function ExperimentMemory() {
  const t = useT();
  const { current } = useProjects();
  const [page, setPage] = useState<MemoryPage<MemoryExperiment>>(EMPTY);
  const [offset, setOffset] = useState(0);
  const [component, setComponent] = useState('');
  const [dataset, setDataset] = useState('');
  const [category, setCategory] = useState('');
  const [archived, setArchived] = useState(false);
  const [error, setError] = useState('');
  useEffect(() => {
    let alive = true;
    const options = { limit: 24, offset, include_archived: archived, ...(component ? { component } : {}), ...(dataset ? { dataset } : {}), ...(category ? { conclusion_category: category } : {}) };
    const load = () => workbench.memoryQuery(options).then((value) => { if (alive) { setPage(value); setError(''); } }, (e: Error) => alive && setError(e.message));
    load(); const timer = setInterval(load, 5000);
    return () => { alive = false; clearInterval(timer); };
  }, [current?.id, offset, component, dataset, category, archived]);
  return <div className="stack experiment-memory">
    <div className="actions"><h2>{t('实验卡片')} · {page.total}</h2>
      <input aria-label={t('部件')} placeholder={t('部件')} value={component} onChange={(e) => { setComponent(e.target.value); setOffset(0); }} />
      <input aria-label={t('数据集')} placeholder={t('数据集')} value={dataset} onChange={(e) => { setDataset(e.target.value); setOffset(0); }} />
      <select aria-label={t('结论类别')} value={category} onChange={(e) => { setCategory(e.target.value); setOffset(0); }}><option value="">{t('结论类别')}</option>{[['supported', '支持'], ['refuted', '否定'], ['inconclusive', '无定论']].map(([v, label]) => <option key={v} value={v}>{t(label)}</option>)}</select>
      <label><input type="checkbox" checked={archived} onChange={(e) => { setArchived(e.target.checked); setOffset(0); }} />{t('归档')}</label>
    </div>
    {error && <ErrorNote error={error} />}
    {page.items.map((item) => <ExperimentCard key={item.object_id} item={item} />)}
    <div className="actions"><button disabled={!offset} onClick={() => setOffset(Math.max(0, offset - 24))}>{t('上一页')}</button><span>{page.total ? offset + 1 : 0}–{offset + page.items.length} / {page.total}</span><button disabled={page.next_offset === null} onClick={() => setOffset(page.next_offset!)}>{t('下一页')}</button></div>
  </div>;
}

export function ExperimentCard({ item }: { item: MemoryExperiment }) {
  const t = useT();
  const { lang } = usePrefs();
  const [open, setOpen] = useState(false);
  return <article className="card stack" data-experiment={item.object_id}>
    <div className="actions"><strong>{item.direction}</strong><span className="tag">{t(STATUS[item.completion.status] ?? item.completion.status)}</span>{item.archived && <span className="tag">{t('归档')}</span>}<span>{t('评测明细')} · {item.evaluation_count}</span></div>
    <div>{lang === 'en' ? item.card_en ?? item.card : item.card}</div>
    {item.completion.reason && <ErrorNote error={item.completion.reason} />}
    <button aria-expanded={open} onClick={() => setOpen(!open)}>{t(open ? '收起评测' : '展开评测')}</button>
    {open && <MemoryEvaluations id={item.id} />}
  </article>;
}

export function MemoryEvaluations({ id }: { id: string }) {
  const t = useT(), datasetName = useDatasetName();
  const [page, setPage] = useState<MemoryPage<Experiment>>(EMPTY);
  const [offset, setOffset] = useState(0), [error, setError] = useState('');
  useEffect(() => {
    let alive = true;
    workbench.memoryRead<MemoryPage<Experiment>>('evaluations', { id, limit: 24, offset }).then((data) => { if (alive) { setPage(data); setError(''); } }, (e: Error) => alive && setError(e.message));
    return () => { alive = false; };
  }, [id, offset]);
  return <div className="stack">{error && <ErrorNote error={error} />}<div className="table-wrap"><table><thead><tr>{['数据集', '种子', '步数', '指标', '状态'].map((label) => <th key={label}>{t(label)}</th>)}</tr></thead><tbody>{page.items.map((row) => <tr key={row.id}><td>{datasetName(row.dataset)}</td><td>{row.seed ?? '—'}</td><td>{row.budget.steps === 0 ? t({ zh: '完整预算', en: 'Full budget' }) : String(row.budget.steps ?? '—')}</td><td>{Object.entries(row.metrics).map(([name, value]) => `${name}: ${formatNumber(value)}`).join(' · ')}</td><td>{t(EVALUATION_STATUS[row.status] ?? row.status)}</td></tr>)}</tbody></table></div><div className="actions"><button disabled={!offset} onClick={() => setOffset(Math.max(0, offset - 24))}>{t('上一页')}</button><span>{offset + page.items.length} / {page.total}</span><button disabled={page.next_offset === null} onClick={() => setOffset(page.next_offset!)}>{t('下一页')}</button></div></div>;
}
