import type { ReviewTrace } from '../api';
import { useT } from '../prefs';

export function ReviewDetails({ item }: { item: ReviewTrace }) {
  const t = useT();
  const revision: Record<string, string> = {
    revised: t({zh:'已修订',en:'Revised'}), field_replacement: t({zh:'已替换字段',en:'Field replaced'}),
    unrevised: t({zh:'修订未完成',en:'Revision incomplete'}), unchanged: t({zh:'保留原稿',en:'Unchanged'}),
  };
  const verdicts: Record<string,string> = {
    resolved: t({zh:'已解决',en:'Resolved'}), conflict:t({zh:'仍有冲突',en:'Conflict'}),
    test:t({zh:'待实验验证',en:'Needs testing'}),
  };
  const order = item.selection_order === 'measured' ? t({zh:'小测实测排序',en:'Measured ranking'})
    : item.selection_order === 'pending_pretest' ? t({zh:'等待小测',en:'Pending pretest'})
    : item.ranking_status === 'reviewed' ? t({zh:'评审排序',en:'Reviewer ranking'}) : '';
  const details = [item.revision_status && (revision[item.revision_status] || item.revision_status), order,
    item.ranking_status === 'default_order' && t({zh:'缺少有效评分，沿用默认顺序',en:'No valid score · default order'})]
    .filter(Boolean).join(' · ');
  if (!details && !item.review_gap && !item.fatal_verdicts?.length && !item.evidence_ids?.length && !item.revision_reason && !item.review_concern) return null;
  return <div className="review-trace small">
    {details && <div className="muted">{details}</div>}
    {item.fatal_verdicts?.length ? <div>{t({zh:'致命异议终审',en:'Final review of critical objections'})} · {item.fatal_verdicts.map(v => verdicts[v] || v || '—').join(' / ')}</div> : null}
    {item.review_concern ? <div className="tone-warn-text">{t({zh:'复核意见未直接改稿',en:'Concern only, no automatic edit'})} · {item.review_concern}</div>
      : item.review_gap && <div>{t({zh:'已修订否定条件',en:'Falsification criterion revised'})}</div>}
    {item.evidence_ids?.length ? <div>{t({zh:'方案引用',en:'References'})} · {item.evidence_ids.join(' · ')}</div> : null}
    {(item.review_gap || item.revision_reason) && <details><summary>{t({zh:'修订与复核',en:'Revision and review'})}</summary>
      {item.revision_reason && <p>{String(item.revision_reason)}</p>}{item.review_gap && <p>{String(item.review_gap)}</p>}
    </details>}
  </div>;
}
