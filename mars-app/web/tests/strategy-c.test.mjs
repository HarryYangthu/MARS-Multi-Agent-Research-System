import assert from 'node:assert/strict';
import test from 'node:test';
import { harness, nodes, visibleText } from './renderHarness.mjs';
const expanded = (view) => visibleText(view.html().replaceAll('<details', '<details open'));

test('efficiency shows counts and missing measurements in both languages', async () => {
  for (const lang of ['zh', 'en']) {
    const h = harness({ lang });
    const view = await h.mount(h.load('components/EfficiencyView.tsx').EfficiencyView, { value: {
      first_target_seconds: null, target_candidates: 2, full_trainings: 8, full_trainings_per_target: 4,
      gpu_idle_ratio: null, model_calls_per_target: 3, tokens_per_target: null,
      round_waste: { numerator: 1, denominator: 4, ratio: .25 }, duplicates: { numerator: 0, denominator: 4, ratio: 0 },
      time_composition: { training: { seconds: 30, wall_ratio: .5 } },
    } });
    const text = expanded(view);
    assert.ok(text.includes(h.t('首次达标时间')) && text.includes(h.t('显卡空闲比例')));
    assert.ok(text.includes('—') && text.includes('25%') && text.includes('1 / 4'));
  }
});

test('evidence preserves traceable revision controls and absent history', async () => {
  for (const lang of ['zh', 'en']) {
    const h = harness({ lang });
    const view = await h.mount(h.load('components/EvidenceTable.tsx').EvidenceTable, { value: {
      text: '[R1] Synthetic measured evidence', no_history: ['unseen'],
      rows: [{ kind: 'neighbour', sources: [{ object: 'X1', revision: 'R1', path: 'runs/memory/memory.sqlite#R1' }] }],
    } });
    const text = expanded(view);
    assert.ok(text.includes(h.t('依据表')) && text.includes('Synthetic measured evidence'));
    assert.ok(text.includes('X1') && text.includes(h.t('无历史')));
  }
});

test('minutes show every part without tick boxes and retain the discussion', async () => {
  const sections = ['goals_constraints', 'hypotheses', 'directions', 'refuted_directions', 'search_space', 'ablation_plan', 'open_questions'];
  for (const lang of ['zh', 'en']) {
    const h = harness({ lang, api: { discussionRead: async () => ({ id: 'discussion-test', status: 'draft', turns: [{ text: 'First question', response: { args: { text: 'Evidence response' } } }],
      minutes: Object.fromEntries(sections.map((name) => [name, ['Synthetic ' + name]])) }) } });
    const view = await h.mount(h.load('components/Discussion.tsx').Discussion, { id: 'discussion-test', onConfirmed() {} });
    const text = visibleText(view.html());
    assert.ok(text.includes('First question') && text.includes('Evidence response'));
    assert.equal((view.html().match(/type="checkbox"/g) ?? []).length, 0);
    for (const name of sections) assert.ok(view.html().includes('Synthetic ' + name));
    assert.match(view.html(), /<button(?![^>]*disabled)[^>]*>[^<]*(?:确认纪要|Confirm minutes)/);
  }
});

test('direct start removes a previously confirmed discussion from the submitted contract', async () => {
  for (const lang of ['zh', 'en']) {
    const submitted = [];
    const draft = { title: 'Synthetic study', objective: 'Synthetic goal', targets: { gates: [] }, budget: {}, external_research: false };
    const h = harness({ lang, api: {
      declaration: async () => ({ datasets: ['set-a'], default_datasets: ['set-a'] }),
      ask: async () => ({ action: 'research', args: draft }),
      confirmResearch: async (_name, contract) => { submitted.push(contract); return {}; },
    } });
    const view = await h.mount(h.load('components/ResearchContract.tsx').ResearchForm);
    const button = (text) => nodes(view.tree).find((node) => node.type === 'button' && node.props.children === h.t(text));
    nodes(view.tree).find((node) => node.type === 'textarea').props.onChange({ target: { value: 'Synthetic goal' } });
    await view.update();
    assert.equal(button('生成约定草稿').props.disabled, false);
    await button('生成约定草稿').props.onClick();
    await view.update();
    button('先讨论再开始').props.onClick();
    await view.update();
    const discussion = nodes(view.tree).find((node) => node.type?.name === 'Discussion');
    discussion.props.onConfirmed({ id: 'discussion-test' });
    await view.update();
    const card = () => nodes(view.tree).find((node) => node.type?.name === 'ContractCard');
    assert.equal(card().props.contract.discussion_id, 'discussion-test');
    button('直接开始').props.onClick();
    await view.update();
    assert.equal(card().props.contract.discussion_id, undefined);
    assert.equal(card().props.contract.objective, draft.objective);
    assert.equal(button('确认开始').props.disabled, false);
    await button('确认开始').props.onClick();
    assert.equal(submitted.length, 1);
    assert.equal(submitted[0].discussion_id, undefined);
    assert.equal(submitted[0].external_research, false);
    assert.equal(draft.discussion_id, undefined);
    view.unmount();
  }
});
