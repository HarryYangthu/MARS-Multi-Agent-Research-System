import { useState } from 'react';
import { api, type Task } from '../api';
import { useT } from '../prefs';
import { ErrorNote } from './ui';
import { TaskBadge, TaskIdentity, TaskFailure, taskHref } from './TaskBadge';

export function TaskInbox({ tasks }: { tasks: Task[] }) {
  const t = useT();
  const [error, setError] = useState('');
  const [busy, setBusy] = useState<string | null>(null);
  if (!tasks.length) return null;
  return <div className="inbox">
    {error && <ErrorNote error={error} />}
    {tasks.map((task) => <div className="inbox-row" key={task.id}>
      <a href={taskHref(task)}><TaskIdentity task={task} compact /></a>
      <TaskBadge state={task.state} error={task.error} />
      <TaskFailure task={task} />
      {task.state === 'interrupted' && !task.error && <button disabled={busy !== null} onClick={async () => {
        setBusy(task.id);
        try {
          const resumed = await api.resumeJob(task.id);
          window.location.hash = taskHref(resumed);
        } catch (e) { setError((e as Error).message); }
        finally { setBusy(null); }
      }}>{t('继续')}</button>}
    </div>)}
  </div>;
}
