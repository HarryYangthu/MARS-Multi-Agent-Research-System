import assert from 'node:assert/strict';
import test from 'node:test';
import { harness, nodes } from './renderHarness.mjs';

test('target checkpoint shows measurements and sends the selected training decision', async () => {
  const answers = [];
  const h = harness({ api: { approveNode: async (...args) => answers.push(args) } });
  const run = { id: 'study', pending_node: { kind: 'training_target', id: 't-80', payload: { steps: 80, limit: 160,
    readings: [{ dataset: 'sample', metric: 'residual', value: 3.25, baseline: 4, unit: 'dB' }] } } };
  const view = await h.mount(h.load('components/ResearchPanel.tsx').TrainingTarget, { run, refresh() {} });
  assert.match(view.html(), /3.25/);
  for (const label of ['采用当前结果', '继续训练']) {
    await nodes(view.tree).find(node => node.type === 'button' && node.props.children === label).props.onClick();
  }
  assert.deepEqual(answers, [['study', 't-80', false], ['study', 't-80', true]]);
});

test('long running activity with a fresh heartbeat stays live and degradation is visible in both languages', async () => {
  for (const lang of ['zh', 'en']) {
    const records = [
      { activity_id: 'quiet', label: { zh: '筛选评测', en: 'Screening' }, status: 'running', started: Date.now() / 1000 - 2000, updated: Date.now() / 1000 },
      { activity_id: 'fallback', label: { zh: '降级继续', en: 'Continuing with a fallback' }, status: 'degraded', started: Date.now() / 1000 - 2100 },
    ];
    const h = harness({ lang, api: { request: async () => records } });
    const view = await h.mount(h.load('components/ActivityStream.tsx').ActivityStream, { objectId: 'study', active: true });
    const html = view.html();
    assert.match(html, lang === 'zh' ? /降级继续/ : /Continuing with a fallback/);
    assert.doesNotMatch(html, /可能卡住|may be stalled/);
  }
});

test('budget closeout approval can be extended and resumes the same research with another round', async () => {
  const calls = [];
  const run = { id: 'selected-study', state: 'awaiting_approval', task_state: 'awaiting_approval',
    pending_node: { kind: 'conclusion', id: 'conclusion', payload: {} }, routes: [], contract: { budget: {} },
    budget_status: { exhausted: ['max_rounds'], used: { max_rounds: 2, hours: .2 }, limits: { max_rounds: 2, hours: 1 } } };
  const h = harness({ api: { researchControl: async (id, value) => calls.push([id, value]),
    resume: async (id) => calls.push(['resume', id]) } });
  const view = await h.mount(h.load('components/ResearchPanel.tsx').ResearchPanel, { run, refresh() {} });
  const extend = nodes(view.tree).find((n) => n.type === 'button' && n.props.children === '延长 30 分钟并继续');
  assert.ok(extend);
  await extend.props.onClick();
  assert.deepEqual(JSON.parse(JSON.stringify(calls)), [['selected-study', { action: 'budget', budget: { max_rounds: 3, hours: 1.5 } }], ['resume', 'selected-study']]);
  assert.equal(h.load('components/ResearchContract.tsx').researchBudgetValue({}, 'step1_minutes'), 45);
});
