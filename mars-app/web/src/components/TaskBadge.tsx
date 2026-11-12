import type { Task, TaskState } from '../api';
import { useT } from '../prefs';
import { ErrorNote } from './ui';
import { workbench } from '../workbench';
import { commands } from '../commandClient';
import { useState } from 'react';

export const TASK_LABEL: Record<TaskState, string> = {
  running: '运行中', waiting_model: '等待模型', awaiting_approval: '等你确认', interrupted: '已中断可继续', completed: '完成',
};

export function TaskBadge({ state, error }: { state: TaskState; error?: string | null }) {
  const t = useT();
  const tone = state === 'completed' ? 'state-finished' : state === 'running' ? 'state-running' : 'state-waiting_approval';
  return <span className={`badge ${error ? 'tone-bad-text' : tone}`}>{t(TASK_LABEL[state])}{state === 'completed' && error ? ` · ${t('失败')}` : ''}</span>;
}

export function TaskFailure({ task }: { task: Task & { command?: { text?: string; context?: Record<string, unknown> } } }) {
  const t = useT();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  if (task.state !== 'completed' || !task.error) return null;
  return <div className="stack"><ErrorNote error={task.error.split('\n')[0]} />{error && <ErrorNote error={error} />}
    <button type="button" disabled={busy} onClick={async () => {
      setBusy(true); setError('');
      try {
        const pending = task.command?.text && !task.params.name && ['tool', 'analyze'].includes(task.kind);
        const value = pending ? await commands.issue(task.command!.text!, task.command!.context ?? {}) : await workbench.submit(task.kind, task.params);
        window.location.hash = `#/jobs/${encodeURIComponent('job_id' in value ? value.job_id : value.id)}`;
      } catch (e) { setError((e as Error).message); }
      finally { setBusy(false); }
    }}>{t('重试')}</button>
  </div>;
}

export function taskHref(task: Task): string {
  if (task.kind === 'verify' || task.kind === 'hpo') return `#/${task.kind}/${encodeURIComponent(task.id)}`;
  return task.params.run_id ? `#/runs/${encodeURIComponent(String(task.params.run_id))}` : `#/jobs/${encodeURIComponent(task.id)}`;
}
