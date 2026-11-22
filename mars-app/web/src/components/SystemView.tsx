import { useState } from 'react';
import { api, projectUrl, type RunSummary } from '../api';
import { useConfirm } from './Confirm';
import { ErrorNote, StateBadge } from './ui';
import { TaskBadge } from './TaskBadge';
import { useT } from '../prefs';

const active = (run: RunSummary) => run.state === 'running' || run.task_state === 'running' || run.task_state === 'waiting_model';

/** The system view of one research run: what every Agent was given, where it came from, what it produced. */
export function SystemView({ runs }: { runs: RunSummary[] }) {
  const t = useT();
  const confirm = useConfirm();
  const [chosen, setChosen] = useState('');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const ordered = [...runs].sort((a, b) => String(b.started ?? '').localeCompare(String(a.started ?? '')));
  const run = ordered.find((item) => item.id === chosen) ?? ordered.find(active) ?? ordered[0];
  if (!run) return null;
  const stop = async () => {
    if (!(await confirm(t('中断研究 {id}？当前这一步立即停下，进度保留，之后可以续跑。', { id: run.id }), { danger: true }))) return;
    setBusy(true); setError('');
    try { await api.stop(run.id); }   // interrupt now and keep the checkpoint; the early closeout stays on the run page
    catch (e) { setError((e as Error).message); }
    finally { setBusy(false); }
  };
  return <section className="stack overview-block system-view"><div className="section-head"><h2>{t('系统视图')}</h2>
    <span className="chips"><select aria-label={t('运行')} value={run.id} onChange={(e) => setChosen(e.target.value)}>
      {ordered.map((item) => <option key={item.id} value={item.id}>{item.title ? `${item.id} · ${item.title}` : item.id}</option>)}</select>
      {run.task_state ? <TaskBadge state={run.task_state} error={run.task_error} /> : <StateBadge state={run.state} />}
      <a className="button" href={`#/runs/${encodeURIComponent(run.id)}`}>{t('打开运行')}</a>
      {active(run) && <button className="danger" disabled={busy} onClick={stop}>{t('中断运行')}</button>}</span></div>
    {error && <ErrorNote error={error} />}
    <iframe key={run.id} title={t('系统视图')} src={projectUrl(`/api/sysview/page?run=${encodeURIComponent(run.id)}`)} />
  </section>;
}
