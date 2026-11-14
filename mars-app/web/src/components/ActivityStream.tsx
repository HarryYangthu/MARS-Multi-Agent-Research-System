import { useEffect, useState } from 'react';
import { projectUrl } from '../api';
import { setup, type ActivityRecord } from '../projectSetup';
import { useT } from '../prefs';
import { ErrorNote } from './ui';
import { ChartView } from './ChartView';

function Raw({ value }: { value: unknown }) {
  return (
    <pre className="code-block activity-raw">
      {typeof value === 'string' ? value : JSON.stringify(value, null, 2)}
    </pre>
  );
}

function ActionRow({
  object,
  item,
  now,
}: {
  object: string;
  item: ActivityRecord;
  now: number;
}) {
  const t = useT();
  const [full, setFull] = useState<ActivityRecord | null>(null);
  const [error, setError] = useState('');
  const [sourceTitle, setSourceTitle] = useState('');
  const live = item.status === 'running';
  const seconds = item.seconds ?? Math.max(0, now / 1000 - item.started);
  const status: Record<string, string> = {
    running: '进行中',
    completed: '完成',
    failed: '失败',
    skipped: '已跳过',
    unmodified: '未修订',
    interrupted: '已中断',
    degraded: '降级继续',
  };
  return (
    <details
      className={`activity-row ${item.status}`}
      open={live}
      onToggle={(e) => {
        if (e.currentTarget.open && !full && !live)
          setup
            .activity(object, item.activity_id)
            .then(setFull, (e: Error) => setError(e.message));
      }}
    >
      <summary>
        <span>
          {live ? '◌' : item.status === 'completed' ? '✓' : '·'} {t(item.label)}
        </span>
        <span className="small muted">
          {t(status[item.status] ?? item.status)} · {Math.floor(seconds)}{' '}
          {t('秒')}
        </span>
      </summary>
      <div className="stack activity-detail">
        {live && item.next_step && (
          <span className="small muted">
            {t('接下来')} · {t(item.next_step)}
          </span>
        )}
        {item.purpose && (
          <details>
            <summary>{t('当前目标')}</summary>
            <span>{item.purpose}</span>
          </details>
        )}
        {Boolean(item.sources?.length) && (
          <details>
            <summary>
              {t('输入材料')} · {item.sources?.length}
            </summary>
            {item.sources?.map((source, index) => (
              <div key={index} className="small">
                <button
                  className="link-button"
                  onClick={() => {
                    setSourceTitle(source.source);
                    if (!full)
                      setup
                        .activity(object, item.activity_id)
                        .then(setFull, (e: Error) => setError(e.message));
                  }}
                >
                  {source.source}
                </button>{' '}
                ·{' '}
                {t(
                  (
                    { full: '全文', card: '记录卡', index: '索引' } as Record<
                      string,
                      string
                    >
                  )[source.precision] ?? source.precision,
                )}
              </div>
            ))}
          </details>
        )}
        {sourceTitle && full && (
          <details open>
            <summary>
              {sourceTitle} · {t('输入原文')}
            </summary>
            <Raw value={full.inputs} />
          </details>
        )}
        {(item.role || item.model) && (
          <span>
            {t(
              (
                {
                  strong: '强模型',
                  fast: '快模型',
                  coder: '编码模型',
                  judge: '评审模型',
                } as Record<string, string>
              )[item.role ?? ''] ?? '',
            )}{' '}
            · {item.model}
          </span>
        )}
        <span className="small">
          {t('已收发 Token')} · {item.input_tokens ?? '—'} /{' '}
          {item.output_tokens ?? '—'}
        </span>
        {live && !item.output && (
          <span role="status">
            {t(item.role ? '等待模型返回' : '等待输出')} · {Math.floor(seconds)}{' '}
            {t('秒')}
          </span>
        )}
        {error && <ErrorNote error={error} />}
        {item.error && <ErrorNote error={item.error} />}
        {item.curve?.length ? (
          <ChartView
            height={180}
            data={{
              title: t('训练曲线'),
              type: 'line',
              series: [
                {
                  x: item.curve.map((p) => p[0]),
                  y: item.curve.map((p) => p[1]),
                  label: t('训练曲线'),
                  source: { table: 'curve' },
                },
              ],
            }}
          />
        ) : null}
        {(full?.inputs || live) && (
          <details>
            <summary>{t('输入材料')}</summary>
            {full?.inputs ? (
              <Raw value={full.inputs} />
            ) : (
              <button
                onClick={() =>
                  setup
                    .activity(object, item.activity_id)
                    .then(setFull, (e: Error) => setError(e.message))
                }
              >
                {t('查看')}
              </button>
            )}
          </details>
        )}
        {item.output || full?.output ? (
          <details open={live}>
            <summary>{t('输出原文')}</summary>
            <Raw value={live ? item.output : (full?.output ?? item.output)} />
          </details>
        ) : null}
        {item.artifact && (
          <a href={`#/files?artifact=${encodeURIComponent(item.artifact)}`}>
            {t('产物')}
          </a>
        )}
      </div>
    </details>
  );
}

export function ActivityStream({
  objectId,
  active = false,
  onStop,
  onRetry,
}: {
  objectId: string;
  active?: boolean;
  onStop?: () => void;
  onRetry?: () => void;
}) {
  const t = useT();
  const [items, setItems] = useState<ActivityRecord[]>([]);
  const [now, setNow] = useState(Date.now());
  const [error, setError] = useState('');
  const [waiting, setWaiting] = useState(false);
  useEffect(() => {
    let alive = true;
    let scheduled: ReturnType<typeof setTimeout> | undefined;
    const load = () =>
      setup.activities(objectId).then(
        (rows) => {
          if (alive) {
            setItems(rows);
            setError('');
          }
        },
        (e: Error) => {
          if (alive) setError(e.message);
        },
      );
    load();
    const source = new EventSource(
      projectUrl(`/api/activity/${encodeURIComponent(objectId)}/stream`),
    );
    source.onmessage = () => {
      if (!scheduled)
        scheduled = setTimeout(() => {
          scheduled = undefined;
          load();
        }, 350);
    };
    const poll = setInterval(load, 5000);
    const timer = setInterval(() => setNow(Date.now()), 1000);
    return () => {
      alive = false;
      source.close();
      clearInterval(poll);
      clearInterval(timer);
      clearTimeout(scheduled);
    };
  }, [objectId]);
  const perform = (fn?: () => void) => {
    if (fn)
      Promise.resolve()
        .then(fn)
        .catch((e: Error) => setError(e.message));
  };
  const current = [...items]
    .reverse()
    .find((item) => item.status === 'running');
  const delayed = active && current && now / 1000 - (current.updated ?? current.started) > 120;
  const completed = items.filter((item) => item.status === 'completed').length;
  if (!items.length && !active && !error) return null;
  return (
    <section className="activity-stream stack" aria-label={t('活动')}>
      {active && (
        <div role="status" className="section-head">
          <strong>◌ {current ? t(current.label) : t('正在准备')}</strong>
          {onStop && (
            <button onClick={() => perform(onStop)}>{t('停止')}</button>
          )}
        </div>
      )}
      {error && <ErrorNote error={error} />}
      {delayed && !waiting && (
        <div className="note note-warn">
          {t('等待时间较长，可能卡住')}
          <div className="actions">
            <button onClick={() => setWaiting(true)}>{t('继续等')}</button>
            {onRetry && (
              <button onClick={() => perform(onRetry)}>
                {t('重试这一步')}
              </button>
            )}
            {onStop && (
              <button onClick={() => perform(onStop)}>{t('停止')}</button>
            )}
          </div>
        </div>
      )}
      <details open={active}>
        <summary>{t('已完成 {n} 个动作', { n: completed })}</summary>
        <div className="stack">
          {items.map((item) => (
            <ActionRow
              key={item.activity_id}
              object={objectId}
              item={
                !active && item.status === 'running'
                  ? {
                      ...item,
                      status: 'interrupted',
                      seconds: Math.max(
                        0,
                        (item.updated ?? item.started) - item.started,
                      ),
                    }
                  : item
              }
              now={now}
            />
          ))}
        </div>
      </details>
    </section>
  );
}
