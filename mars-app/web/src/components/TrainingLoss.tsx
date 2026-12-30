import { useHistoryReader } from '../historyReader';
import { useEffect, useState } from 'react';
import { request } from '../api';
import { useT } from '../prefs';
import { ChartView } from './ChartView';
import { ErrorNote } from './ui';

interface Trace {
  id: string; dataset: string; seed: number; route?: string; iteration?: number;
  stage: string; baseline: boolean; metric: string; live: boolean; points: [number, number][];
}

export function TrainingLoss({ runId, running }: { runId: string; running: boolean }) {
  const t = useT();
  const history = useHistoryReader();
  const [rows, setRows] = useState<Trace[] | null>(null);
  const [error, setError] = useState('');
  const [selection, select] = useState('');
  useEffect(() => {
    let active = true;
    let timer: number;
    async function refresh() {
      try {
        const path = `/api/runs/${encodeURIComponent(runId)}/training-loss`;
        const next = await request<Trace[]>(history ? history.scoped(path) : path, undefined, history ? 'none' : undefined);
        if (active) { setRows(next); setError(''); }
      } catch (e) {
        if (active) setError((e as Error).message);
      } finally {
        if (active && running && !history) timer = window.setTimeout(refresh, 5000);
      }
    }
    void refresh();
    return () => { active = false; window.clearTimeout(timer); };
  }, [runId, running, history]);

  const group = (row: Trace) => `${row.dataset} · ${t('种子')} ${row.seed} · ${row.metric}`;
  const groups = [...new Set((rows ?? []).map(group))];
  const selected = groups.includes(selection) ? selection : groups[0];
  const traces = (rows ?? []).filter(row => group(row) === selected);
  return <div className="stack">
    <h3>{t('训练 Loss')}</h3>
    {error && <ErrorNote error={error} />}
    {!traces.length ? !error && <p className="muted">{t(rows === null ? '正在读取…' : running ? '等待训练上报 Loss' : '本次研究没有记录训练 Loss')}</p> : <>
      <select aria-label={t('数据集')} value={selected} onChange={e => select(e.target.value)}>
        {groups.map(key => <option key={key}>{key}</option>)}
      </select>
      <ChartView height={300} data={{ type: 'line', title: traces[0].metric === 'RMS' ? t('训练误差 RMS') : traces[0].metric,
        x: { label: t('步数'), numeric: true }, y: { label: traces[0].metric, numeric: true },
        series: traces.map(row => ({
          label: [row.baseline ? t('基线') : row.route, row.iteration && t('第 {k} 轮', { k: row.iteration }), t(({ screen: '筛选评测', verify: '全预算复验' } as Record<string, string>)[row.stage] ?? row.stage), row.live && t('运行中')].filter(Boolean).join(' · '),
          source: { table: 'curve' }, x: row.points.map(p => p[0]), y: row.points.map(p => p[1]),
        })),
      }} />
    </>}
  </div>;
}
