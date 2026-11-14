import { ActivityStream } from './ActivityStream';
import { OnboardingTask } from './ProjectReadiness';
import { useEffect, useState, type ReactNode } from 'react';
import { api, type Task } from '../api';
import { workbench, type Experiment } from '../workbench';
import { useProjects } from '../projects';
import { useT } from '../prefs';
import { ErrorNote, Identifier, Splitter, useSplit } from './ui';
import { CommandApproval, ToolOutput } from './CommandBar';
import type { CommandResult } from '../commandClient';
import { TaskBadge, TaskIdentity, TaskFailure } from './TaskBadge';
import { shortId } from '../experimentTable';
import { taskStepLabel, taskStepRows } from '../experimentTable';

export function TaskFrame({ id, children }: { id: string; children?: ReactNode }) {
  const t = useT();
  const { current } = useProjects();
  const [task, setTask] = useState<(Task & { result?: Record<string, unknown>; command?: { confirmed: boolean; text?: string } }) | null>(null);
  const [rows, setRows] = useState<Experiment[]>([]);
  const [error, setError] = useState('');
  const [step, setStep] = useState('');
  const left = useSplit('mars.task.steps', 200, 140, () => 350, 'before');
  const right = useSplit('mars.task.artifacts', 280, 200, () => 480, 'after');
  useEffect(() => {
    let alive = true;
    const load = () => workbench.job(id).then((data) => {
      if (alive) { setTask(data); setError(''); }
    }, (e: Error) => { if (alive && !children) setError(e.message); });
    load(); const timer = setInterval(load, 3000);
    workbench.experiments().then((data) => alive && setRows(data.filter((row) => row.task_id === id)), () => {});
    return () => { alive = false; clearInterval(timer); };
  }, [id, Boolean(children)]);
  useEffect(() => {
    let alive = true;
    workbench.experiments().then((data) => alive && setRows(data.filter((row) => row.task_id === id)), () => {});
    return () => { alive = false; };
  }, [id, task?.completed_steps?.length]);
  const steps = [...new Set([...(task?.completed_steps ?? []), ...(task?.current_step ? [task.current_step] : [])])];
  const selected = step || task?.current_step || steps.at(-1) || '';
  const shown = taskStepRows(rows, selected);
  const currentStep = !step || selected === task?.current_step;
  return <div className="task-frame" style={{ gridTemplateColumns: `${left.width}px 6px minmax(280px, 1fr) 6px ${right.width}px` }}>
    <aside className="task-steps card stack"><a href="#/experiments">← {t('实验')}</a><h2>{t('步骤')}</h2>{steps.map((name) => <button className={selected === name ? 'on' : ''} key={name} onClick={() => setStep(name)}>{task?.completed_steps.includes(name) ? '✓ ' : '● '}{taskStepLabel(name, t)}</button>)}</aside>
    <Splitter dragging={left.dragging} handle={left.handle} label="侧边栏宽度" />
    <section className="stack task-center">{task && <TaskFailure task={task} />}{children && currentStep ? children : <><div className="section-head">{task ? <TaskIdentity task={task} /> : <h1>{t('任务')}</h1>}{task && <TaskBadge state={task.state} error={task.error} />}</div><Identifier value={id} />
      {error && <ErrorNote error={error} />}
      {task?.command && !task.command.confirmed && ['awaiting_approval', 'interrupted'].includes(task.state) && task.result && !current?.demo
        ? <CommandApproval key={id} id={id} result={task.result as unknown as CommandResult} onDone={() => workbench.job(id).then(setTask, (e: Error) => setError(e.message))} />
        : task?.result && (['tool', 'analyze'].includes(task.kind) || 'action' in task.result) && <ToolOutput value={task.result} />}
      {task?.kind === 'onboard' ? <OnboardingTask id={id} /> : <ActivityStream objectId={id} active={task?.running} onStop={() => workbench.stop(id).then(setTask, (e: Error) => setError(e.message))} />}
      <h2>{taskStepLabel(selected, t)}</h2>{task && <div className="actions">{task.state === 'interrupted' && !task.error && !current?.demo && <button onClick={() => api.resumeJob(id).then(setTask, (e: Error) => setError(e.message))}>{t('继续')}</button>}{task.running && <button onClick={() => workbench.stop(id).then(setTask, (e: Error) => setError(e.message))}>{t('停止')}</button>}</div>}
      <div className="table-wrap"><table><thead><tr><th>{t('实验')}</th><th>{t('数据集')}</th><th>{t('种子')}</th><th>{t('指标')}</th></tr></thead><tbody>{shown.map((row) => <tr key={row.id}><td><a href={`#/experiments?id=${encodeURIComponent(row.id)}`}>{row.display?.short_id || shortId(row.id)}</a></td><td>{row.dataset}</td><td>{row.seed}</td><td>{row.display?.metrics}</td></tr>)}</tbody></table></div>
    </>}</section>
    <Splitter dragging={right.dragging} handle={right.handle} label="查看器宽度" />
    <aside className="task-artifacts card stack"><h2>{t('产物')}</h2>{rows.map((row) => <a key={row.id} href={`#/experiments?id=${encodeURIComponent(row.id)}`}>{row.display?.label || shortId(row.id)}</a>)}<a href="#/files">{t('资料')} →</a></aside>
  </div>;
}
