import { formatDuration } from '../format';
import { publicText, userStopped } from '../vocabulary';
import { taskStepLabel } from '../experimentTable';
import { api, type Task, type TaskState } from '../api';
import { useT } from '../prefs';
import { ErrorNote } from './ui';
import { useState } from 'react';

export const TASK_LABEL: Record<TaskState, string> = {
  running: '运行中', waiting_model: '等待模型', awaiting_approval: '等你确认', interrupted: '已中断可继续', completed: '完成',
};

export function ResultLevel({ level, stopReason }: { level?: string | null; stopReason?: string | null }) {
  const t = useT();
  if (userStopped(stopReason)) return <span className="badge state-stopped">{t('已停止')}</span>;
  const labels: Record<string, string> = { expected: '达到期望', acceptable: '可接受', not_reached: '未达到' };
  return level && labels[level] ? <span className={`badge result-${level}`}>{t(labels[level])}</span> : null;
}

export function TaskIdentity({ task, compact = false }: { task: Task; compact?: boolean }) {
  const t = useT();
  const seconds = task.duration_seconds;
  let title = task.title || String(task.params?.title || t('任务'));
  if (compact && title.length > 96) {
    const jsonStart = title.indexOf('{');
    if (jsonStart >= 0) {
      try {
        const contract = JSON.parse(title.slice(jsonStart));
        if (typeof contract?.title === 'string' && contract.title.trim()) title = contract.title.trim();
      } catch { /* Free-form instructions can contain braces. */ }
    }
    if (title.length > 96) title = title.slice(0, 95) + '…';
  }
  return <div className="task-identity"><strong>{t(title)}</strong>
    <div className="actions small muted">{task.kind_label && <span>{t(task.kind_label)}</span>}
      {seconds != null && <span>{formatDuration(seconds, t)}</span>}
      {task.state !== 'completed' && task.current_step && <span>{task.current_activity ? publicText(t(task.current_activity)) : taskStepLabel(task.current_step, t)}</span>}
      {task.rounds !== undefined && <span>{t('{n} 轮', { n: task.rounds })}</span>}
      <ResultLevel stopReason={task.stop_reason} level={task.state === 'completed' && !task.error ? task.result_level : null} /></div>
    {task.result_summary && <span className="result-summary">{task.result_summary}</span>}</div>;
}

export function TaskBadge({ state, error }: { state: TaskState; error?: string | null }) {
  const t = useT();
  const tone = state === 'completed' ? 'state-finished' : state === 'running' ? 'state-running' : 'state-waiting_approval';
  return <span className={`badge ${error ? 'tone-bad-text' : tone}`}>{t(TASK_LABEL[state === 'completed' && error ? 'interrupted' : state] ?? '未开始')}</span>;
}

export function TaskFailure({ task }: { task: Task & { command?: { text?: string; context?: Record<string, unknown> } } }) {
  const t = useT();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  if (!['interrupted', 'completed'].includes(task.state) || !task.error) return null;
  const message = task.error_message || task.error.split('\n')[0].replace(/^(?:[\w.]+(?:Error|Exception|Stopped|Unavailable):\s*)+/, '');
  return <div className="stack"><ErrorNote error={message} />{error && <ErrorNote error={error} />}
    <button type="button" disabled={busy} onClick={async () => {
      setBusy(true); setError('');
      try {
        const value = await api.resumeJob(task.id);
        window.location.hash = value.state === 'awaiting_approval' ? `#/jobs/${encodeURIComponent(value.id)}` : taskHref(value);
      } catch (e) { setError((e as Error).message); }
      finally { setBusy(false); }
    }}>{t('继续')}</button>
  </div>;
}

export function taskHref(task: Task): string {
  if (task.kind === 'verify' || task.kind === 'hpo') return `#/${task.kind}/${encodeURIComponent(task.id)}`;
  return task.params?.run_id ? `#/runs/${encodeURIComponent(String(task.params?.run_id))}` : `#/jobs/${encodeURIComponent(task.id)}`;
}
