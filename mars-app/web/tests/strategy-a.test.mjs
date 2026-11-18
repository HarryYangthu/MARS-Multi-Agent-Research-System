import assert from 'node:assert/strict';
import test from 'node:test';
import { harness, visibleText, nodes } from './renderHarness.mjs';

test('pretest states, numeric readings and legacy absence render in both languages', async () => {
  for (const lang of ['zh', 'en']) {
    const h = harness({ lang });
    const component = h.load('components/PretestResult.tsx');
    for (const [status, label] of [['passed', '小测通过'], ['repaired', '修复后通过'], ['failed', '小测未过']]) {
      const view = await h.mount(component.PretestResult, { test: { status, passed: status !== 'failed', improvement: 0.25 } });
      const text = visibleText(view.html());
      assert.ok(text.includes(h.t(label)));
      assert.match(text, /0.25/);
    }
    assert.equal(component.pretestLabel(null), '—');
  }
});

test('approval preserves measured order and marks a manually selected failed pretest', async () => {
  for (const lang of ['zh', 'en']) {
    const chosen = [];
    const make = (id, passed) => ({ id, title: id, score: passed ? 1 : 10, judge_scores: [],
      precheck: passed ? [] : ['小测未过'], duplicate_of: null,
      one_sentence: '', resource_estimate: '', critiques: { fatal: 0, major: 0, minor: 0, verdicts: [] },
      pretest: { status: passed ? 'passed' : 'failed', passed },
    });
    const approval = { pending: true, round: 'r0', routes_budget: 1, candidates: [make('A', true), make('B', false)], default_selection: ['A'] };
    const h = harness({ lang, api: { approval: async () => approval, step1Story: async () => null,
      approve: async (_id, selected) => chosen.push([...selected]) } });
    const view = await h.mount(h.load('pages/ApprovalWorkbench.tsx').ApprovalWorkbench,
      { run: { id: 'run', title: 'Run', kind: 'rsi', phase: 'awaiting_approval', step1: [], routes: [], contract: {} }, onDone() {} });
    const text = visibleText(view.html());
    assert.ok(text.includes(h.t('小测通过')) && text.includes(h.t('小测未过')));
    assert.ok(text.indexOf('A') < text.lastIndexOf('B'));
    const boxes = nodes(view.tree).filter((node) => node.type === 'input' && node.props.type === 'checkbox');
    assert.equal(boxes.length, 2);
    assert.equal(boxes[0].props.checked, true);
    assert.equal(boxes[1].props.checked, false);
    assert.ok(!boxes[1].props.disabled);
  }
});

test('the process view follows the saved measured order and legacy contracts keep their fields', () => {
  const h = harness();
  const { proposalOrder } = h.load('components/EvolutionStory.tsx');
  const items = [{ id: 'B', rank: 1, score: 10, precheck: [] }, { id: 'A', rank: 0, score: 0, precheck: [] }];
  assert.deepEqual(items.sort(proposalOrder).map((row) => row.id), ['A', 'B']);
  const { reviewContract } = h.load('payload.ts');
  const review = reviewContract({ task_type: 'configuration', strategy: { version: 1, pretest: true } });
  assert.deepEqual(Array.from(review.unrecognized_fields), []);
});

test('cancelled evaluation rows have a localized state', async () => {
  for (const lang of ['zh', 'en']) {
    const h = harness({ lang, workbench: { memoryRead: async () => ({ items: [{ id: 'cancel', dataset: 'set-a', seed: 1, budget: { steps: 20 }, metrics: {}, status: 'cancelled' }], total: 1, offset: 0, limit: 24, next_offset: null }) } });
    const view = await h.mount(h.load('components/ExperimentMemory.tsx').MemoryEvaluations, { id: 'record' });
    assert.ok(visibleText(view.html()).includes(h.t('已取消')));
  }
});
