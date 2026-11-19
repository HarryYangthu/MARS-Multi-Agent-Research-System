import assert from 'node:assert/strict';
import test from 'node:test';
import { harness, visibleText } from './renderHarness.mjs';
const expanded = (view) => visibleText(view.html().replaceAll('<details', '<details open'));

test('exception originals and states remain visible in both languages', async () => {
  for (const lang of ['zh', 'en']) {
    const h = harness({ lang });
    const view = await h.mount(h.load('components/ProposalExceptions.tsx').ProposalExceptions, {
      items: [{ id: 'exception', proposal_id: 'P01', status: 'discarded', occurred_at: 42,
        reason: 'Synthetic transport failure', original: 'Complete abandoned proposal original' }],
    });
    const text = expanded(view);
    assert.ok(text.includes(h.t('已丢弃')) && text.includes('P01'));
    assert.ok(text.includes('Complete abandoned proposal original') && text.includes('Synthetic transport failure'));
  }
});

test('review disagreement, named scores, prediction and original version render in approval', async () => {
  for (const lang of ['zh', 'en']) {
    const candidate = { id: 'A', title: 'Final title', score: 5, judge_scores: [9, 1],
      precheck: [], one_sentence: 'Final summary', resource_estimate: '', critiques: { fatal: 0, major: 0, minor: 0, verdicts: [] },
      review_disagreement: true, reviewer_scores: [{ reviewer: 'fast', score: 1, raw: { innovation: 1 } }],
      original: { title: 'Original title' }, forecast: { status: 'predicted', prediction: {
        start_probability: .8, screen_probability: .6, target_probability: .5, delta_quantiles: [-1, 0, 1], dangerous_datasets: ['set-a'], failure_mode: 'generalization' } },
    };
    const h = harness({ lang, api: { proposals: async () => ({ pending: false, candidates: [candidate], round: 'r0' }), step1Story: async () => null } });
    const view = await h.mount(h.load('pages/ApprovalWorkbench.tsx').ApprovalWorkbench, {
      run: { id: 'synthetic', title: 'Synthetic', step1: [], routes: [], contract: {} }, round: 'r0', onDone() {},
    });
    const text = expanded(view);
    assert.ok(text.includes(h.t('评审分歧')) && text.includes('fast'));
    assert.ok(text.includes('Final title') && text.includes('Original title'));
    assert.ok(text.includes(h.t('起步概率')) && text.includes('80%'));
  }
});

test('inheritance differences and block ledger render without explanatory copy', async () => {
  for (const lang of ['zh', 'en']) {
    const h = harness({ lang, api: { declaration: async () => ({ datasets: [], default_datasets: [] }) } });
    const card = await h.mount(h.load('components/ResearchContract.tsx').ContractCard, {
      contract: { title: 'Synthetic', objective: 'Local goal', constraints: [], targets: { gates: [] }, budget: {},
        inheritance: { source: 'runs/previous/contract.yaml', source_hash: 'hash', changes: [{ field: 'budget.hours', before: 1, after: 2 }] } }, onChange() {},
    });
    const text = visibleText(card.html());
    assert.ok(text.includes(h.t('约定差异')) && text.includes('budget.hours'));
    assert.ok(text.includes('runs/previous/contract.yaml'));
    const panelHarness = harness({ lang });
    const panel = await panelHarness.mount(panelHarness.load('components/ResearchPanel.tsx').ResearchPanel, {
      run: { state: 'finished', block_ledger: [{ name: 'encoder', cost_account: { size: 4 }, remaining: 2,
        attempts: 3, wins: 1, success_rate: .4, priority: .8 }] }, refresh() {},
    });
    assert.ok(expanded(panel).includes(h.t('分块账本')) && expanded(panel).includes('encoder'));
  }
});
