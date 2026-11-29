import { formatDuration } from '../format';
import { publicText } from '../vocabulary';
import { useEffect, useState } from 'react';
import { useT } from '../prefs';

export function OperationProgress({ title, stage, started, onCancel }: { title: string; stage: string; started?: number; onCancel?: () => void }) {
  const t = useT();
  const [begin] = useState(() => started ?? Date.now());
  const [now, setNow] = useState(Date.now);
  useEffect(() => { const timer = setInterval(() => setNow(Date.now()), 250); return () => clearInterval(timer); }, []);
  const seconds = Math.floor((now - begin) / 1000);
  if (seconds < 1) return null;
  return <article className="card operation-progress" role="status">{title && <strong>{title}</strong>}<div className="actions"><span>{publicText(t(stage))}</span><span>{t('已用时')} {formatDuration(seconds, t)}</span>{onCancel && <button type="button" onClick={onCancel}>{t('取消')}</button>}</div></article>;
}
