import { normalizeRun } from '../payload';
import type { RunDetail } from '../api';
import { useT } from '../prefs';

/** The Model RSI loop for each kind of run; the approval step is where the run pauses for the researcher. */
const FLOWS: Record<'rsi' | 'refine', string[]> = {
  rsi: ['研究约定确认', '分析', '调研', '提案与评审', '方案选定', '进化', '复验', '最终结论确认'],
  refine: ['研究约定确认', '结构化方案', '预检', '方案选定', '进化', '复验', '最终结论确认'],
};
const APPROVAL: Record<'rsi' | 'refine', number> = { rsi: 4, refine: 3 };

/** Which step a run is on, from the core's phase and the Step1 artifacts written so far. */
export function currentStep(run: RunDetail): { kind: 'rsi' | 'refine'; index: number; finished: boolean } {
  run = normalizeRun(run);
  const kind = run.kind === 'refine' ? 'refine' : 'rsi';
  if (run.phase === 'finished') return { kind, index: FLOWS[kind].length, finished: true };
  if (run.pending_node) {
    const indices: Record<string, number> = { contract: 0, proposals: APPROVAL[kind], verify: FLOWS[kind].length - 2,
      conclusion: FLOWS[kind].length - 1, paused: APPROVAL[kind] + 1, training_target: APPROVAL[kind] + 1 };
    return { kind, index: indices[run.pending_node.kind] ?? 0, finished: false };
  }
  if (run.phase === 'awaiting_approval') return { kind, index: APPROVAL[kind], finished: false };
  if (run.phase === 'step2') {
    const verifying = run.routes.some((r) => r.iterations.some((it) => it.screen_passed && it.verify_passed == null));
    return { kind, index: APPROVAL[kind] + (verifying ? 2 : 1), finished: false };
  }
  const round = run.step1.at(-1);
  const stages = round?.stages ?? [];
  const done = new Set(stages.filter(s => s.done).map(s => s.key));
  if (kind === 'refine') return { kind, index: done.has('proposals') || done.has('debate') ? 2 : 1, finished: false };
  const proposing = stages.some(s => ['proposals', 'critiques', 'debate', 'ranking'].includes(s.key)
    && (s.done || (s.status && s.status !== 'not_started')));
  if (proposing || round?.partial_proposals?.length || round?.proposal_exceptions?.length) return { kind, index: 3, finished: false };
  return { kind, index: done.has('analysis') || done.has('sources') || done.has('cards') ? 2 : 1, finished: false };
}

/**
 * "Model RSI": the steps a run goes through. Without `current` it explains what will happen (new-run page); with
 * it, the step the run is on is highlighted and earlier ones are ticked (workbench).
 */
export function RsiFlow({ kind, current, active = false, humanApproval = true, onSelect }: {
  kind: 'rsi' | 'refine'; current?: number; active?: boolean; humanApproval?: boolean; onSelect?: (step: string) => void;
}) {
  const t = useT();
  return <ol className="rsi-flow">
    {FLOWS[kind].map((text, i) => {
      const state = current === undefined ? '' : i < current ? 'done' : i === current ? (active ? 'now' : 'paused') : '';
      const approval = i === APPROVAL[kind];
      return <li key={text} className={state} aria-current={state === 'now' || state === 'paused' ? 'step' : undefined}>
        <span className="rsi-mark" aria-hidden="true">{state === 'done' ? '✓' : i + 1}</span>
        {onSelect ? <button className="link-button" onClick={() => onSelect(text)}>{t(approval && !humanApproval ? '自动选择方案' : text)}</button> : <span>{t(approval && !humanApproval ? '自动选择方案' : text)}</span>}
      </li>;
    })}
  </ol>;
}

/** Where the run is in the Model RSI loop; collapsed once it has finished. */
export function RunFlow({ run, onSelect }: { run: RunDetail; onSelect?: (step: string) => void }) {
  const t = useT();
  const { kind, index, finished } = currentStep(run);
  const humanApproval = run.approval_mode ? run.approval_mode !== 'ai' : run.contract?.human_approval !== false;
  return <details className="card run-flow" open>
    <summary>{t('研究进展')} · {finished ? t('已完成') : run.state === 'running' ? t('步骤 {n}', { n: index + 1 })
      : run.state === 'waiting_approval' ? t('步骤 {n} · 等你确认', { n: index + 1 }) : t('步骤 {n}', { n: index + 1 })}</summary>
    <RsiFlow kind={kind} current={index} onSelect={onSelect} active={run.state === 'running'} humanApproval={humanApproval} />
  </details>;
}

