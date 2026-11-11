import type { Task, TaskState } from '../api';
import { useT } from '../prefs';

export const TASK_LABEL: Record<TaskState, string> = {
  running: '运行中', waiting_model: '等待模型', awaiting_approval: '等你确认', interrupted: '已中断可继续', completed: '完成',
};

export function TaskBadge({ state }: { state: TaskState }) {
  const t = useT();
  const tone = state === 'completed' ? 'state-finished' : state === 'running' ? 'state-running' : 'state-waiting_approval';
  return <span className={`badge ${tone}`}>{t(TASK_LABEL[state])}</span>;
}

export function taskHref(task: Task): string {
  if (task.kind === 'verify' || task.kind === 'hpo') return `#/${task.kind}/${encodeURIComponent(task.id)}`;
  return task.params.run_id ? `#/runs/${encodeURIComponent(String(task.params.run_id))}` : `#/jobs/${encodeURIComponent(task.id)}`;
}
