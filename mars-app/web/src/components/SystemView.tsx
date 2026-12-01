import { useState } from 'react';
import { api, projectUrl, type RunSummary } from '../api';
import { useConfirm } from './Confirm';
import { ErrorNote, StateBadge } from './ui';
import { TaskBadge } from './TaskBadge';
import { useT } from '../prefs';

const active = (run: RunSummary) => run.task_state ? ['running', 'waiting_model'].includes(run.task_state) : run.state === 'running';

/** The system view of one research run: what every Agent was given, where it came from, what it produced. */
export function SystemView({ runs }: { runs: RunSummary[] | null }) {
  const t = useT();
  const confirm = useConfirm();
  const [chosen, setChosen] = useState('');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const ordered = [...(runs ?? [])].sort((a, b) => String(b.started ?? '').localeCompare(String(a.started ?? '')));
  const run = ordered.find((item) => item.id === chosen) ?? ordered.find(active) ?? ordered[0];
  const page = projectUrl(run ? `/api/sysview/page?run=${encodeURIComponent(run.id)}` : '/api/sysview/page');
  const stop = async () => {
    if (!run) return;
    if (!(await confirm(t('中断研究 {id}？当前这一步立即停下，进度保留，之后可以续跑。', { id: run.id }), { danger: true }))) return;
    setBusy(true); setError('');
    try { await api.stop(run.id); }   // interrupt now and keep the checkpoint; the early closeout stays on the run page
    catch (e) { setError((e as Error).message); }
    finally { setBusy(false); }
  };
  return <section className="stack overview-block system-view"><div className="section-head"><h1>{t('系统视图')}</h1>
    <span className="chips">{run ? <><select aria-label={t('运行')} value={run.id} onChange={(e) => setChosen(e.target.value)}>
      {ordered.map((item) => <option key={item.id} value={item.id} title={item.id}>{item.title ? `${item.title}${item.started ? ' · ' + String(item.started).slice(5, 16) : ''}` : item.id}</option>)}</select>
      {run.task_state ? <TaskBadge state={run.task_state} error={run.task_error} /> : <StateBadge state={run.state} />}
      <a className="button" href={`#/runs/${encodeURIComponent(run.id)}`}>{t('打开运行')}</a>
      {active(run) && <button className="danger" disabled={busy} onClick={stop}>{t('中断运行')}</button>}</>
      : <span className="muted">{t(runs ? '这个项目还没有研究运行，先看系统结构' : '正在读取…')}</span>}
      <a className="button" href={page} target="_blank" rel="noreferrer">{t('全屏')}</a></span></div>
    {error && <ErrorNote error={error} />}
    <iframe key={run?.id ?? ''} title={t('系统视图')} src={page} />
  </section>;
}
