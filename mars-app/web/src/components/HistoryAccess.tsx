import { useState } from 'react';
import { api, type HistoryDetail, type HistoryEntry, type HistoryFolder, type HistoryImport } from '../api';
import { useT } from '../prefs';
import { useProjects } from '../projects';
import { ErrorNote } from './ui';

const pageSize = 50;

function Records({ columns, rows }: { columns: string[]; rows: (string | number | null)[][] }) {
  const t = useT();
  const [page, setPage] = useState(0);
  const total = Math.ceil(rows.length / pageSize);
  if (!rows.length) return null;
  return <>
    <div className="table-wrap"><table>
      <thead><tr>{columns.map(title => <th key={title}>{title}</th>)}</tr></thead>
      <tbody>{rows.slice(page * pageSize, (page + 1) * pageSize).map((row, i) =>
        <tr key={i}>{row.map((value, j) => <td key={j}>{value ?? '—'}</td>)}</tr>)}</tbody>
    </table></div>
    {total > 1 && <div className="actions">
      <button type="button" disabled={page === 0} onClick={() => setPage(page - 1)}>{t({zh: '上一页', en: 'Previous'})}</button>
      <span>{page + 1} / {total}</span>
      <button type="button" disabled={page + 1 === total} onClick={() => setPage(page + 1)}>{t({zh: '下一页', en: 'Next'})}</button>
    </div>}
  </>;
}

export function HistoricalStudy({ study }: { study: HistoryDetail }) {
  const t = useT();
  return <article className="history-detail">
    <strong>{study.title}</strong>
    <span className="small muted">{study.project} · {study.run_id} · {study.updated}</span>
    <p>{study.report}</p>
    {study.results.length > 0 && <details>
      <summary>{t({zh: '实验结果', en: 'Results'})} · {study.results.length}</summary>
      <Records columns={[t({zh: '路线', en: 'Route'}), t({zh: '轮次', en: 'Round'}), t({zh: '阶段', en: 'Stage'}),
        t({zh: '数据集', en: 'Dataset'}), t({zh: '指标', en: 'Metric'}), t({zh: '数值', en: 'Value'}),
        t({zh: '基线', en: 'Baseline'}), t({zh: '步数', en: 'Steps'}), t({zh: '种子', en: 'Seed'})]}
        rows={study.results.map(r => [r.route, r.iteration, r.stage, r.dataset, r.metric, r.value, r.baseline, r.steps, r.seed])} />
    </details>}
    {study.events.length > 0 && <details>
      <summary>{t({zh: '研究记录', en: 'Events'})} · {study.events.length}</summary>
      <Records columns={[t({zh: '时间', en: 'Time'}), t({zh: '阶段', en: 'Stage'}), t({zh: '内容', en: 'Message'})]}
        rows={study.events.map(e => [e.ts, e.stage, e.message])} />
    </details>}
  </article>;
}

/** History snapshots have no project selection, execution links or Markdown/HTML rendering. */
export function HistoryAccess({ folder }: { folder: HistoryFolder }) {
  const t = useT();
  const { reload } = useProjects();
  const [entries, setEntries] = useState<HistoryEntry[]>();
  const [study, setStudy] = useState<HistoryDetail>();
  const [result, setResult] = useState<HistoryImport>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const open = async (action: 'import' | 'list' | 'read', id?: string) => {
    setError(''); setBusy(true);
    try {
      if (action === 'read' && id) {
        setStudy(await api.historyDetail(id));
        return;
      }
      if (action === 'import') {
        setResult(await api.importRuns());
        await reload();
      }
      setStudy(undefined);
      setEntries(await api.history());
    } catch (e) { setError((e as Error).message); }
    finally { setBusy(false); }
  };
  return <section className="card history-access">
    <div className="section-head">
      <h2>{t({zh: '历史研究', en: 'Research history'})}</h2>
      <span className="tag">{t({zh: '只读', en: 'Read only'})}</span>
    </div>
    <div className="mono small">{folder.root}</div>
    <div className="actions">
      <span className="small muted">{t({zh: '已发现', en: 'Detected'})} {folder.available} · {t({zh: '已接入', en: 'Connected'})} {folder.connected}</span>
      <button type="button" disabled={busy} onClick={() => open('import')}>{t({zh: '一键接入历史研究', en: 'Import history'})}</button>
      {!!folder.connected && <button type="button" disabled={busy} onClick={() => {
        if (entries) { setEntries(undefined); setStudy(undefined); } else return open('list');
      }}>{entries ? t({zh: '收起历史', en: 'Hide history'}) : t({zh: '查看历史', en: 'View history'})}</button>}
    </div>
    {!folder.available && <span className="small muted">{t({
      zh: '将 *.mars-history.json 放入 runs 或其一级项目目录，再点击接入。',
      en: 'Place *.mars-history.json in runs or its immediate project folders, then import.',
    })}</span>}
    {!!folder.invalid && <span className="small tone-warn-text">{t({zh: '历史目录不可用，请检查路径和权限。', en: 'Check the history folder and permissions.'})}</span>}
    {result && <div role="status" className="small">
      {t({zh: '新增', en: 'Added'})} {result.imported} · {t({zh: '重复', en: 'Duplicates'})} {result.skipped}
      {' · '}{t({zh: '冲突', en: 'Conflicts'})} {result.conflicts} · {t({zh: '无效', en: 'Invalid'})} {result.invalid}
    </div>}
    {error && <ErrorNote error={error} />}
    {entries && entries.length > 0 && <div className="history-entries">
      {entries.map(row => <button type="button" key={row.id} disabled={busy} aria-pressed={row.id === study?.id}
        onClick={() => open('read', row.id)}>
        <strong>{row.title}</strong>
        <span className="small muted">{row.project} · {row.run_id} · {t(row.status === '已结题' ?
          {zh: '已结题', en: 'Completed'} : {zh: '未结题', en: 'Unfinished'})} · {row.updated}</span>
      </button>)}
    </div>}
    {study && <HistoricalStudy key={study.id} study={study} />}
  </section>;
}
