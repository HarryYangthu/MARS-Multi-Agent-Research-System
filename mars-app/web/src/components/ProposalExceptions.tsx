import type { ProposalException } from '../api';
import { useT } from '../prefs';

export function ProposalExceptions({ items = [] }: { items?: ProposalException[] }) {
  const t = useT();
  const states: Record<string, string> = { skipped: '已跳过', discarded: '已丢弃', degraded: '已降级', unrevised: '未修订' };
  if (!items.length) return null;
  return <details><summary>{t('提案状态')} · {items.length}</summary>{items.map((item) =>
    <details key={item.id}><summary>{item.proposal_id} · {t(states[item.status] ?? item.status)} · {new Date(item.occurred_at * 1000).toLocaleString()}</summary>
      <p>{item.reason}</p><pre className="code-block">{typeof item.original === 'string' ? item.original : JSON.stringify(item.original, null, 2)}</pre>
    </details>
  )}</details>;
}
