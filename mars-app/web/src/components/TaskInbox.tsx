import { useEffect, useState } from 'react';
import { api, type Task } from '../api';
import { useT } from '../prefs';
import { ErrorNote } from './ui';
import { TaskBadge, TaskIdentity, TaskFailure, taskHref } from './TaskBadge';

export function TaskInbox({ filter, onCount }: { filter: string; onCount: (count: number) => void }) {
  const t = useT();
  const [tasks, setTasks] = useState<Task[]>([]);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState<string | null>(null);
  useEffect(() => {
    let alive = true;
    const load = () => api.jobs().then((data) => {
      if (alive) { setTasks(data.tasks.filter((task) => task.state === 'interrupted' || task.state === 'completed' && task.error)); setError(''); }
    }, (e: Error) => { if (alive) setError(e.message); });
    load();
    const timer = window.setInterval(load, 10000);
    return () => { alive = false; window.clearInterval(timer); };
  }, []);
  useEffect(() => { onCount(tasks.length); }, [tasks.length, onCount]);
  if ((!tasks.length && !error) || !['all', 'error'].includes(filter)) return null;
  return <div className="inbox">
    {error && <ErrorNote error={error} />}
    {tasks.map((task) => <div className="inbox-row" key={task.id}>
      <a href={taskHref(task)}><TaskIdentity task={task} /></a>
      <TaskBadge state={task.state} error={task.error} />
      <TaskFailure task={task} />
      {task.state === 'interrupted' && !task.error && <button disabled={busy !== null} onClick={async () => {
        setBusy(task.id);
        try {
          const resumed = await api.resumeJob(task.id);
          setTasks((old) => old.filter((item) => item.id !== resumed.id));
        } catch (e) { setError((e as Error).message); }
        finally { setBusy(null); }
      }}>{t('继续')}</button>}
    </div>)}
  </div>;
}
