import { useEffect, useState } from 'react';
import { projectUrl } from '../api';
import { setup, type ActivityRecord } from '../projectSetup';
import { useT } from '../prefs';
import { publicText } from '../vocabulary';
import { formatDuration, formatNumber } from '../format';
import { ErrorNote } from './ui';
import { ChartView } from './ChartView';
import ReactMarkdown from 'react-markdown';
import remarkGfm from 'remark-gfm';
import { useProjects } from '../projects';
import { datasetText } from '../datasetNames';

export function partialAnswer(output: unknown): string {
  if (typeof output !== 'string' || !/"action"\s*:\s*"answer"/.test(output)) return '';
  const match = output.match(/"text"\s*:\s*"((?:\\.|[^"\\])*)/);
  if (!match) return '';
  try { return JSON.parse('"' + match[1].replace(/\\u[0-9a-f]{0,3}$/i, '') + '"'); } catch { return ''; }
}
export function phaseGroups(items: ActivityRecord[]) {
  const groups = new Map<string, { key: string; label: string; round?: string; family?: string; iteration?: number; items: ActivityRecord[] }>();
  for (const item of items) {
    const label = typeof item.label === 'string' ? item.label : item.label.zh;
    const survey = item.tag?.startsWith('step1') || item.tag === 'tool.read_pdf' || /读取来源正文|检索论文与网页来源/.test(label), family = item.family, iteration = item.iteration;
    const key = survey ? `survey:${item.round ?? 'r0'}` : family ? `family:${family}:${iteration ?? ''}` : item.role === 'coder' || item.tag?.startsWith('step2') || item.tag?.startsWith('coder') || label === '构建检查' ? 'implementation' : 'finish';
    if (!groups.has(key)) groups.set(key, { key, label: survey ? '调研与提案' : family ? '家族' : key === 'implementation' ? '实施与评测' : '收尾', round: survey ? item.round : undefined, family, iteration, items: [] });
    groups.get(key)!.items.push(item);
  }
  return [...groups.values()];
}

export function activityTitle(item: ActivityRecord, label: string, subject = item.subject) {
  return subject && !label.toLocaleLowerCase().includes(subject.toLocaleLowerCase()) ? `${label} · ${subject}` : label;
}

export function activitySeconds(items: ActivityRecord[], now: number, active: boolean): number | null {
  const intervals = items.filter((item) => item.started > 0).map((item) => [item.started,
    item.status === 'running' && active ? now / 1000 : item.finished ?? item.started + (item.seconds ?? 0)]).sort((a, b) => a[0] - b[0]);
  if (!intervals.length) return null;
  let seconds = 0, end = 0;
  for (const [start, finish] of intervals) { seconds += Math.max(0, finish - Math.max(start, end)); end = Math.max(end, finish); }
  return seconds;
}

function Raw({ value }: { value: unknown }) {
  return <pre className="code-block activity-raw">{typeof value === 'string' ? value : JSON.stringify(value, null, 2)}</pre>;
}
export function groupActivities(items: ActivityRecord[]): ActivityRecord[][] {
  const groups: ActivityRecord[][] = [];
  for (const item of items) {
    const previous = groups.at(-1);
    const reading = (row: ActivityRecord) => row.status === 'completed' && (row.tag === 'step1.fetch' || row.tag === 'tool.read_pdf' || (typeof row.label === 'object' && /读取.*正文/.test(row.label.zh)));
    if (reading(item) && previous && reading(previous[0])) previous.push(item);
    else groups.push([item]);
  }
  return groups;
}

function ActionRow({ object, item, now }: { object: string; item: ActivityRecord; now: number }) {
  const t = useT();
  const { datasets } = useProjects();
  const title = datasetText(publicText(t(item.label)), datasets, t), subject = datasetText(item.subject ?? '', datasets, t);
  const showSubject = subject && activityTitle(item, title, subject) !== title;
  const [full, setFull] = useState<ActivityRecord | null>(null);
  const [error, setError] = useState('');
  const [sourceTitle, setSourceTitle] = useState('');
  const live = item.status === 'running';
  const seconds = item.seconds ?? (item.started ? Math.max(0, now / 1000 - item.started) : null);
  const status: Record<string, string> = { running: '进行中', completed: '完成', failed: '失败', skipped: '已跳过', unmodified: '未修订', interrupted: '已中断', degraded: '降级继续' };
  const load = () => setup.activity(object, item.activity_id).then(setFull, (e: Error) => setError(e.message));
  const problem = ['degraded', 'skipped', 'unmodified'].includes(item.status);
  return <details className={`activity-row ${item.status}`} open={live} onToggle={(e) => { if (e.currentTarget.open && !full && !live) void load(); }}>
    <summary><span>
      <span>{live ? '◌' : item.status === 'completed' ? '✓' : '·'} {title}</span>
      {showSubject && <> · <span className="activity-object" title={subject}>{subject.length > 70 ? subject.slice(0, 69) + '…' : subject}</span></>}
      {(problem || item.consequence) && <span className="activity-explanation small">{t('原因')} · {item.reason || t('原因未记录')}；{t('后果')} · {item.consequence || t('继续处理其余对象')}</span>}
    </span><span className="small muted">{t(status[item.status] ?? item.status)} · {formatDuration(seconds, t)}</span></summary>
    <div className="stack activity-detail">
      {live && item.next_step && <span className="small muted">{t('接下来')} · {publicText(t(item.next_step))}</span>}
      {item.purpose && <details><summary>{t('当前目标')}</summary><span>{item.purpose}</span></details>}
      {Boolean(item.sources?.length) && <details><summary>{t('输入材料')} · {formatNumber(item.sources?.length)}</summary>
        {item.sources?.map((source, i) => <div key={i} className="small"><button className="link-button" onClick={() => { setSourceTitle(source.source); if (!full) void load(); }}>{source.source}</button> · {t(({ full: '全文', card: '记录卡', index: '索引' } as Record<string, string>)[source.precision] ?? source.precision)}</div>)}
      </details>}
      {sourceTitle && full && <details open><summary>{sourceTitle} · {t('输入原文')}</summary><Raw value={full.inputs} /></details>}
      {(item.role || item.model) && <span>{t(({ strong: '强模型', fast: '快模型', coder: '编码模型', judge: '评审模型' } as Record<string, string>)[item.role ?? ''] ?? '')} · {item.model}</span>}
      <span className="small">{t('已收发 Token')} · {formatNumber(item.input_tokens)} / {formatNumber(item.output_tokens)}</span>
      {live && !item.output && <span role="status">{t(item.role ? '等待模型返回' : '等待输出')} · {formatDuration(seconds, t)}</span>}
      {error && <ErrorNote error={error} />}
      {(item.error || full?.error) && <details><summary>{t('错误原文')}</summary><Raw value={full?.error ?? item.error} /></details>}
      {item.curve?.length ? <ChartView height={180} data={{ title: t('训练曲线'), type: 'line', series: [{ x: item.curve.filter(Array.isArray).map((p) => p[0]), y: item.curve.filter(Array.isArray).map((p) => p[1]), label: t('训练曲线'), source: { table: 'curve' } }] }} /> : null}
      {(full?.inputs || live) && <details><summary>{t('输入材料')}</summary>{full?.inputs ? <Raw value={full.inputs} /> : <button onClick={() => void load()}>{t('查看')}</button>}</details>}
      {item.output || full?.output ? <details open={live && !item.tag?.startsWith('director.')}><summary>{t('输出原文')}</summary><Raw value={live ? item.output : full?.output ?? item.output} /></details> : null}
      {item.artifact && <a href={`#/files?artifact=${encodeURIComponent(item.artifact)}`}>{t('产物')}</a>}
    </div>
  </details>;
}

/** `compact` keeps the step list folded while work is in progress: a conversation shows the status line, not every step. */
export function ActivityStream({ objectId, active = false, compact = false, onStop, onRetry }: { objectId: string; active?: boolean; compact?: boolean; onStop?: () => void; onRetry?: () => void }) {
  const t = useT();
  const { datasets } = useProjects();
  const [items, setItems] = useState<ActivityRecord[]>([]);
  const [now, setNow] = useState(Date.now());
  const [error, setError] = useState('');
  const [waiting, setWaiting] = useState(false);
  useEffect(() => {
    let alive = true;
    let scheduled: ReturnType<typeof setTimeout> | undefined;
    const load = () => setup.activities(objectId).then((rows) => { if (alive) { setItems(rows); setError(''); } }, (e: Error) => { if (alive) setError(e.message); });
    setItems([]); setWaiting(false); load();
    const source = new EventSource(projectUrl(`/api/activity/${encodeURIComponent(objectId)}/stream`));
    source.onmessage = () => { if (!scheduled) scheduled = setTimeout(() => { scheduled = undefined; load(); }, 350); };
    const poll = setInterval(load, 5000), timer = setInterval(() => setNow(Date.now()), 1000);
    return () => { alive = false; source.close(); clearInterval(poll); clearInterval(timer); clearTimeout(scheduled); };
  }, [objectId]);
  const perform = (fn?: () => void) => { if (fn) Promise.resolve().then(fn).catch((e: Error) => setError(e.message)); };
  const current = [...items].reverse().find((item) => item.status === 'running');
  const delayed = active && current && now / 1000 - (current.updated ?? current.started) > 120;
  const completed = items.filter((item) => item.status === 'completed').length;
  const answering = [...items].reverse().find((item) => item.tag?.startsWith('director.') && item.status !== 'failed');
  const answer = active ? answering?.answer_text || (answering?.facts_only ? '' : partialAnswer(answering?.output)) : '';
  if (!items.length && !active && !error) return null;
  const row = (item: ActivityRecord) => <ActionRow key={item.activity_id} object={objectId} item={!active && item.status === 'running' ? { ...item, status: 'interrupted', seconds: item.started ? Math.max(0, (item.updated ?? item.started) - item.started) : 0 } : item} now={now} />;
  return <section className="activity-stream stack" aria-label={t('活动')}>
    {answer && <div className="markdown streaming-answer" aria-live="polite"><ReactMarkdown remarkPlugins={[remarkGfm]}>{publicText(answer)}</ReactMarkdown></div>}
    {active && <div role="status" className="section-head"><strong>◌ {current ? datasetText(activityTitle(current, publicText(t(current.label))), datasets, t) : t('正在准备')}</strong>{onStop && <button onClick={() => perform(onStop)}>{t('停止')}</button>}</div>}
    {error && <ErrorNote error={error} />}
    {delayed && !waiting && <div className="note note-warn">{t('等待时间较长，可能卡住')}<div className="actions"><button onClick={() => setWaiting(true)}>{t('继续等')}</button>{onRetry && <button onClick={() => perform(onRetry)}>{t('重试这一步')}</button>}{onStop && <button onClick={() => perform(onStop)}>{t('停止')}</button>}</div></div>}
    <details open={active && !compact}><summary>{t('已完成 {n} 个动作', { n: completed })}</summary><div className="stack">
      {phaseGroups(items).map((phase) => {
        return <details key={phase.key} className="activity-phase" open={active && phase.items.some((item) => ['running', 'degraded', 'unmodified', 'skipped'].includes(item.status))}>
          <summary>{t(phase.label)}{phase.round ? ` · ${t('第 {n} 轮', { n: Number(phase.round.slice(1)) + 1 })}` : ''}{phase.family ? ` ${phase.family}` : ''}{phase.iteration ? ` · ${t('第 {n} 轮', { n: phase.iteration })}` : ''} · {t('{n} 个动作', { n: phase.items.length })} · {formatDuration(activitySeconds(phase.items, now, active), t)}</summary>
          <div className="stack">{groupActivities(phase.items).map((group) => group.length === 1 ? row(group[0]) : <details key={group[0].activity_id}><summary>{t('读取来源正文')} · {group.length} {t('篇')}</summary><div className="stack">{group.map(row)}</div></details>)}</div>
        </details>;
      })}
    </div></details>
  </section>;
}
