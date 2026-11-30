import { useEffect, useState } from 'react';
import { api, setApiProject } from '../api';
import { workbench } from '../workbench';
import {
  setup,
  type Readiness,
  type SetupCard,
  type SetupTask,
} from '../projectSetup';
import { useT } from '../prefs';
import { ErrorNote } from './ui';
import { ActivityStream } from './ActivityStream';
import { DatasetEditor } from './Datasets';
import { PathPicker } from './PathPicker';
import { useProjects } from '../projects';

export function SetupConfirmation({
  card,
  onChange,
}: {
  card: SetupCard;
  onChange: (card: SetupCard) => void;
}) {
  const t = useT();
  const spec = card.spec ?? {};
  const metrics = spec.metrics ?? { primary: '', fields: {} };
  const patch = (value: Partial<SetupCard['spec']>) =>
    onChange({ ...card, spec: { ...spec, ...value } });
  return (
    <fieldset className="form setup-confirmation">
      <legend>{t('项目接入确认')}</legend>
      {(card.pending ?? []).map((item, index) => (
        <span className="tag" key={index}>
          {t('待填写')} · {item}
        </span>
      ))}
      <label>
        {t('项目描述')}
        <textarea
          value={spec.objective ?? ''}
          onChange={(e) => patch({ objective: e.target.value })}
        />
      </label>
      <label>
        {t('主指标')}
        <select
          value={metrics.primary}
          onChange={(e) =>
            patch({ metrics: { ...metrics, primary: e.target.value } })
          }
        >
          <option value="">—</option>
          {Object.keys(metrics?.fields ?? {}).map((key) => (
            <option key={key}>{key}</option>
          ))}
        </select>
      </label>
      {Object.entries(metrics?.fields ?? {}).map(([key, field]) => (
        <div className="target-grid" key={key}>
          <label>
            {key}
            <input
              value={field?.label ?? ''}
              onChange={(e) =>
                patch({
                  metrics: {
                    ...metrics,
                    fields: {
                      ...metrics.fields,
                      [key]: { ...field, label: e.target.value },
                    },
                  },
                })
              }
            />
          </label>
          <label>
            {t('方向')}
            <select
              value={field?.better ?? ''}
              onChange={(e) =>
                patch({
                  metrics: {
                    ...metrics,
                    fields: {
                      ...metrics.fields,
                      [key]: { ...field, better: e.target.value },
                    },
                  },
                })
              }
            >
              <option value="lower">{t('越低越好')}</option>
              <option value="higher">{t('越高越好')}</option>
            </select>
          </label>
          <button
            onClick={() =>
              patch({
                metrics: {
                  ...metrics,
                  fields: Object.fromEntries(
                    Object.entries(metrics?.fields ?? {}).filter(
                      ([name]) => name !== key,
                    ),
                  ),
                },
              })
            }
          >
            {t('删除')}
          </button>
        </div>
      ))}
      <label>
        {t('添加指标')}
        <input
          onKeyDown={(e) => {
            if (e.key === 'Enter' && e.currentTarget.value.trim()) {
              e.preventDefault();
              const key = e.currentTarget.value.trim();
              patch({
                metrics: {
                  ...metrics,
                  fields: {
                    ...metrics.fields,
                    [key]: { label: key, better: 'lower' },
                  },
                },
              });
              e.currentTarget.value = '';
            }
          }}
        />
      </label>
      {(['editable_files', 'context_files'] as const).map((key) => (
        <label key={key}>
          {t(key === 'editable_files' ? '可改文件' : '只读上下文文件')}
          <textarea
            value={(spec.repo?.[key] ?? []).join('\n')}
            onChange={(e) =>
              patch({
                repo: {
                  ...spec.repo,
                  [key]: e.target.value.split('\n').filter(Boolean),
                },
              })
            }
          />
        </label>
      ))}
      <DatasetEditor
        rows={spec.datasets ?? []}
        onChange={(datasets) => patch({ datasets })}
      />
      <label>
        {t('领域说明')}
        <textarea
          rows={6}
          value={card.domain}
          onChange={(e) => onChange({ ...card, domain: e.target.value })}
        />
      </label>
      <label>
        {t('评测脚本')}
        <textarea
          className="code-input"
          rows={14}
          value={card.evaluator}
          onChange={(e) => onChange({ ...card, evaluator: e.target.value })}
        />
      </label>
    </fieldset>
  );
}

export function OnboardingTask({
  id,
  onDone,
}: {
  id: string;
  onDone?: () => void;
}) {
  const t = useT();
  const [task, setTask] = useState<SetupTask | null>(null);
  const [card, setCard] = useState<SetupCard | null>(null);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const load = () =>
    workbench.job(id).then(
      (value) => setTask(value as SetupTask),
      (e: Error) => setError(e.message),
    );
  useEffect(() => {
    let alive = true;
    const refresh = () =>
      workbench.job(id).then(
        (value) => {
          if (alive) setTask(value as SetupTask);
        },
        (e: Error) => {
          if (alive) setError(e.message);
        },
      );
    void refresh();
    const timer = setInterval(refresh, 3000);
    return () => {
      alive = false;
      clearInterval(timer);
    };
  }, [id]);
  useEffect(() => {
    if (task?.state === 'completed') onDone?.();
  }, [task?.state]);
  const saved = task?.result?.card ?? task?.result?.output?.card;
  useEffect(() => {
    if (saved) setCard(saved);
  }, [JSON.stringify(saved)]);
  const act = async (fn: () => Promise<unknown>) => {
    setBusy(true);
    setError('');
    try {
      await fn();
      await load();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  };
  return (
    <div className="card stack">
      {error && <ErrorNote error={error} />}
      <ActivityStream
        objectId={id}
        active={task?.running}
        onStop={() => void act(() => workbench.stop(id))}
        onRetry={() =>
          void act(async () => {
            await workbench.stop(id);
            await api.resumeJob(id);
          })
        }
      />
      {task?.error && <ErrorNote error={task.error} />}
      {card && task?.state === 'awaiting_approval' && (
        <>
          <SetupConfirmation card={card} onChange={setCard} />
          <button
            className="primary"
            disabled={busy}
            onClick={() => act(() => setup.confirm(id, card))}
          >
            {t('确认并试跑基线')}
          </button>
        </>
      )}
      {task?.state === 'completed' && <strong>{t('基线评测完成')}</strong>}
      {Boolean(task?.result?.baseline) && (
        <pre className="code-block">
          {JSON.stringify(task?.result?.baseline, null, 2)}
        </pre>
      )}
      {task?.state === 'interrupted' && (
        <div className="actions">
          <button disabled={busy} onClick={() => act(() => api.resumeJob(id))}>
            {t('继续')}
          </button>
          {!task.repair_used && (
            <button disabled={busy} onClick={() => act(() => setup.repair(id))}>
              {t('根据错误修一轮')}
            </button>
          )}
        </div>
      )}
      <a href={`#/jobs/${id}`}>{t('任务详情')}</a>
    </div>
  );
}

/** `compact` is the one-line form for pages whose space belongs to research; the full list lives in project settings. */
export function ProjectReadiness({
  onReady,
  compact = false,
}: {
  onReady?: (ready: boolean) => void;
  compact?: boolean;
}) {
  const t = useT();
  const [state, setState] = useState<Readiness | null>(null);
  const [job, setJob] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [open, setOpen] = useState<string | null>(null);
  const load = () =>
    setup.readiness().then(
      (value) => {
        setState(value);
        onReady?.(value.ready);
      },
      (e: Error) => setError(e.message),
    );
  useEffect(() => {
    let alive = true;
    const refresh = () =>
      setup.readiness().then(
        (value) => {
          if (alive) {
            setState(value);
            onReady?.(value.ready);
          }
        },
        (e: Error) => {
          if (alive) setError(e.message);
        },
      );
    let timer = 0;
    const cycle = (): Promise<void> => refresh().finally(() => { if (alive) timer = window.setTimeout(cycle, 5000); });
    void cycle(); // the next check waits for the last answer; a large project takes longer than the interval
    void api.jobs().then(
      (value) => {
        const pending = value.tasks.find(
          (task) =>
            task.kind === 'onboard' &&
            [
              'running',
              'waiting_model',
              'awaiting_approval',
              'interrupted',
            ].includes(task.state),
        );
        if (alive && pending) setJob((current) => current || pending.id);
      },
      () => {},
    );
    return () => {
      alive = false;
      window.clearTimeout(timer);
    };
  }, []);
  const start = async (operation = 'draft') => {
    setBusy(true);
    try {
      setJob((await setup.start(operation)).id);
      setError('');
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  };
  if (compact) {
    // Only what blocks a research is worth a line here; optional items and warnings stay in project settings.
    const open = state?.checks?.filter((item) => !item.ok && !item.optional && !item.warning) ?? [];
    if (!open.length) return null;
    return (
      <section className="readiness-line">
        <strong>{open.length} {t('项未就绪')}</strong>
        {open.map((item) => (
          <span className="readiness-open" key={item.key}>
            {t(item.label)}{item.reason ? ` · ${t(item.reason)}` : ''}
            {item.action === 'baseline' && <button type="button" disabled={busy} onClick={() => start('baseline')}>{t('跑一次基线评测')}</button>}
          </span>
        ))}
        <a href="#/project/settings">{t('查看清单')} →</a>
        {error && <ErrorNote error={error} />}
        {job && <OnboardingTask id={job} onDone={load} />}
      </section>
    );
  }
  if (state?.ready && !state.checks?.some((item) => item.warning)) return null;
  return (
    <section className="card stack readiness">
      <div className="section-head">
        <h2>{t('项目就绪清单')}</h2>
        {/* A project whose required checks all pass is already set up: drafting a declaration would overwrite it. */}
        {state?.checks?.some((item) => !item.ok && !item.optional && !item.warning) && (
          <button className="primary" disabled={busy} onClick={() => start()}>
            {t('智能接入')}
          </button>
        )}
      </div>
      {error && <ErrorNote error={error} />}
      {state?.checks?.map((item) => {
        const editable = item.key === 'code' || item.key === 'domain' || item.key === 'sync';
        const opened = editable && open === item.key;
        return (
          <div className={`readiness-item${editable ? ' editable' : ''}`} key={item.key}>
            {editable ? (
              <button type="button" className="readiness-toggle" aria-expanded={opened} onClick={() => setOpen(opened ? null : item.key)}>
                {item.ok ? '✓' : '○'} {t(item.label)} <span aria-hidden="true">{opened ? '▾' : '▸'}</span>
              </button>
            ) : (
              <span>
                {item.ok ? '✓' : '○'} {t(item.label)}
              </span>
            )}
            {!item.ok && <span className="small muted">{t(item.reason)}</span>}
            {!item.ok && !editable && (item.action ? (
              <button
                disabled={busy}
                onClick={() =>
                  start(item.action === 'baseline' ? 'baseline' : 'draft')
                }
              >
                {t(item.action === 'baseline' ? '跑一次基线评测' : '补齐')}
              </button>
            ) : (
              <a href={item.href}>{t(item.key === 'datasets' ? '先导入数据' : '打开')}</a>
            ))}
            {opened && <ReadinessEditor kind={item.key} state={state} onSaved={() => { setOpen(null); load(); }} />}
          </div>
        );
      })}
      {job && <OnboardingTask id={job} onDone={load} />}
    </section>
  );
}

export function ReadinessEditor({ kind, state, onSaved }: { kind: string; state: Readiness; onSaved: () => void }) {
  const t = useT();
  const { current, defaultParent, reload } = useProjects();
  const editable = state.editable;
  const folder = (current?.path ?? '').replace(/[\\/]+$/, '').split(/[\\/]/).pop() ?? '';
  const [value, setValue] = useState(() =>
    kind === 'code' ? (editable?.editable_files ?? []).join('\n') : kind === 'domain' ? editable?.domain ?? '' : `${defaultParent}/${folder}`);
  const [picking, setPicking] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const save = async () => {
    setBusy(true); setError('');
    try {
      if (kind === 'code') {
        if (!current) return;
        const files = value.split('\n').map((line) => line.trim()).filter(Boolean);
        await api.saveProject(current.id, { ...current.config, repo: { ...(current.config?.repo ?? {}), editable_files: files } } as never);
        await reload(current.id);
      } else if (kind === 'domain') {
        await setup.saveDomain(value);
      } else if (current) {
        const moved = await api.moveProject(current.id, value.trim());
        setApiProject(moved.id);
        await reload(moved.id);
      }
      onSaved();
    } catch (e) { setError((e as Error).message); } finally { setBusy(false); }
  };
  const repo = editable?.repo ?? '';
  const addPicked = (paths: string[]) => {
    const relative = paths.map((path) => path.startsWith(`${repo}/`) ? path.slice(repo.length + 1) : path);
    setValue((old) => [...new Set([...old.split('\n').map((line) => line.trim()).filter(Boolean), ...relative])].join('\n'));
  };
  return <div className="readiness-editor stack">
    {kind === 'domain'
      ? <textarea rows={6} value={value} onChange={(e) => setValue(e.target.value)} />
      : kind === 'code'
        ? <textarea rows={3} className="mono" value={value} placeholder="src/model.py" onChange={(e) => setValue(e.target.value)} />
        : <input className="mono" value={value} onChange={(e) => setValue(e.target.value)} />}
    {error && <ErrorNote error={error} />}
    <div className="actions">
      {kind === 'code' && repo && <button type="button" disabled={busy} onClick={() => setPicking(true)}>{t('选择文件')}</button>}
      <button type="button" className="primary" disabled={busy || !value.trim() || (kind === 'sync' && value.trim() === current?.path)} onClick={save}>
        {busy ? t('正在保存…') : t(kind === 'sync' ? '移动项目' : '保存')}</button>
    </div>
    {picking && <PathPicker initial={repo} files multiple onPickMany={addPicked} onPick={(path) => addPicked([path])} onClose={() => setPicking(false)} />}
  </div>;
}
