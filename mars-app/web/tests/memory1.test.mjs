import assert from 'node:assert/strict';
import test from 'node:test';
import { harness, nodes } from './renderHarness.mjs';

const item = { id: 'R1', object_id: 'E1', candidate_id: 'c1', direction: 'component', card: '改动：调整参数。条件：20步。对照：4条。结果：完成。结论：无定论。', card_en: 'Change: setting. Conditions: 20 steps. Control: 4. Result: completed. Conclusion: pending.', evaluation_count: 4, completion: { status: 'completed', reason: '' }, conclusion: { text: '', category: '' }, archived: false, folded: false };
const page = (items, total = items.length) => ({ items, total, offset: 0, limit: 24, next_offset: null });

test('experiment view queries bounded logical groups and filters, with labels in both languages', async () => {
  for (const lang of ['zh', 'en']) {
    const calls = [];
    const h = harness({ lang, workbench: { memoryQuery: async (options) => { calls.push(options); return page([item], 40); } } });
    const ui = await h.mount(h.load('components/ExperimentMemory.tsx').ExperimentMemory);
    assert.ok(ui.html().includes(lang === 'zh' ? '实验卡片' : 'Experiment cards'));
    assert.equal(calls[0].limit, 24);
    assert.ok(!ui.html().includes('可通过') && !ui.html().includes('You can'));
    const field = nodes(ui.tree).find((node) => node.type === 'input' && node.props['aria-label'] === (lang === 'zh' ? '部件' : 'Component'));
    field.props.onChange({ target: { value: 'component' } }); await ui.update();
    assert.equal(calls.at(-1).component, 'component');
    assert.equal(calls.at(-1).offset, 0);
    ui.unmount();
  }
});

test('card expands by experiment revision and evaluation details paginate without mutations', async () => {
  const calls = [];
  const h = harness({ lang: 'en', workbench: { memoryRead: async (layer, options) => { calls.push({ layer, options }); return page([{ id: 'raw1', dataset: 'set-a', seed: 1, metrics: { quality: 2 }, budget: { steps: 20 }, status: 'completed' }], 4); } } });
  const card = await h.mount(h.load('components/ExperimentMemory.tsx').ExperimentCard, { item });
  assert.ok(card.html().includes(item.card_en));
  const button = nodes(card.tree).find((node) => node.type === 'button' && node.props['aria-expanded'] === false);
  button.props.onClick(); await card.update();
  assert.ok(nodes(card.tree).some((node) => node.props?.id === 'R1'));
  card.unmount();
  const details = harness({ lang: 'en', workbench: { memoryRead: async (layer, options) => { calls.push({ layer, options }); return page([{ id: 'raw1', dataset: 'set-a', seed: 1, metrics: { quality: 2 }, budget: { steps: 20 }, status: 'completed' }], 4); } } });
  const detail = await details.mount(details.load('components/ExperimentMemory.tsx').MemoryEvaluations, { id: 'R1' });
  assert.ok(detail.html().includes('set-a') && detail.html().includes('quality: 2'));
  assert.deepEqual(JSON.parse(JSON.stringify(calls.at(-1))), { layer: 'evaluations', options: { id: 'R1', limit: 24, offset: 0 } });
  detail.unmount();
});

test('evaluation statuses and full budgets use the selected interface language', async () => {
  for (const [lang, expected] of [['zh', '失败'], ['en', 'Failed']]) {
    const h = harness({ lang, workbench: { memoryRead: async () => page([{ id: 'raw', dataset: 'set-a', seed: 1, metrics: {}, budget: { steps: 0 }, status: 'failed' }]) } });
    const detail = await h.mount(h.load('components/ExperimentMemory.tsx').MemoryEvaluations, { id: 'R1' });
    assert.ok(detail.html().includes(expected));
    assert.ok(detail.html().includes(lang === 'zh' ? '完整预算' : 'Full budget'));
    detail.unmount();
  }
});

test('unknown historical completion is shown without a crash label', async () => {
  for (const [lang, expected] of [['zh', '状态未记录'], ['en', 'Status not recorded']]) {
    const h = harness({ lang });
    const view = await h.mount(h.load('components/ExperimentMemory.tsx').ExperimentCard,
      { item: { ...item, completion: { status: 'unknown', reason: '' } } });
    assert.ok(view.html().includes(expected));
    view.unmount();
  }
});

test('compact cards render whole protocol and progress text without parsing their punctuation', async () => {
  const compact = {
    ...item,
    card: '外部·改动：width 16→24、rate=0.001等3项。条件：15200步·1种子·1份数据。对照：基线Δ中位-2/最差-1(set-a)。结果：未跑满 300/15200步·quality中位2/最差3。结论：待结论。',
    card_en: 'External · Change width 16→24 (3 changes). Conditions 15200 steps. Control Δ-2/-1(set-a). Result Incomplete 300/15200 steps·quality 2/3. Conclusion pending.',
    completion: { status: 'incomplete', reason: '', steps_done: 300, steps_planned: 15200 },
    origin: { kind: 'external' },
  };
  for (const lang of ['zh', 'en']) {
    const h = harness({ lang });
    const view = await h.mount(h.load('components/ExperimentMemory.tsx').ExperimentCard, { item: compact });
    assert.ok(view.html().includes(lang === 'zh' ? compact.card : compact.card_en));
    assert.ok(view.html().includes('300/15200'));
    view.unmount();
  }
});
