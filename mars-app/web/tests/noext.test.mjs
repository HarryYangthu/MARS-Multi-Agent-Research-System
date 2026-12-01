import test from 'node:test';
import assert from 'node:assert/strict';
import { harness, nodes, visibleText } from './renderHarness.mjs';

const contract = { title: 'Synthetic study', objective: 'Improve loss', constraints: [],
  targets: { gates: [{ metric: 'loss', max_worse: -1, acceptable: -.8 }] },
  budget: { research_sources: 6 }, approval_mode: 'key_nodes' };

test('contract review defaults, zero-source policy and unknown field names survive normalization', () => {
  const { reviewContract, normalizeContract } = harness().load('payload.ts');
  assert.equal(reviewContract(contract).external_research, true);
  assert.equal(reviewContract({ ...contract, external_research: false }).external_research, false);
  assert.equal(reviewContract({ ...contract, budget: { research_sources: 0 } }).external_research, false);
  assert.equal(reviewContract({ ...contract, external_research: true }, false).external_research, false);
  const unknown = normalizeContract({ ...contract, offline_mode: true, imaginary_budget: 12 });
  assert.deepEqual(Array.from(reviewContract(unknown).unrecognized_fields), ['imaginary_budget', 'offline_mode']);
  assert.equal(unknown.offline_mode, true);
});

test('editable and pending contract cards show bilingual access and unrecognized-field warnings', async () => {
  for (const lang of ['zh', 'en']) {
    for (const disabled of [false, true]) {
      const h = harness({ lang, api: { declaration: async () => ({ datasets: [], external_research: false }) } });
      const changes = [];
      const view = await h.mount(h.load('components/ResearchContract.tsx').ContractCard,
        { contract: { ...contract, external_research: true, offline_mode: true }, onChange: (value) => changes.push(value), disabled });
      const text = visibleText(view.html());
      assert.ok(text.includes(h.t('外部调研：关闭')));
      assert.ok(text.includes(h.t('项目已禁止外部调研，约定开启无效')));
      assert.ok(text.includes(`offline_mode · ${h.t('未识别、不会生效')}`));
      const select = nodes(view.tree).find((node) => node.type === 'select' && node.props.value === 'false');
      assert.equal(select.props.disabled, true);
      assert.equal(changes.length, 0);
    }
  }
});

test('the access switch edits a boolean and zero remains selectable in the source budget', async () => {
  const h = harness({ api: { declaration: async () => ({ datasets: [], external_research: true }) } });
  let changed;
  const view = await h.mount(h.load('components/ResearchContract.tsx').ContractCard,
    { contract, onChange: (value) => { changed = value; } });
  const select = nodes(view.tree).find((node) => node.type === 'select' && node.props.value === 'true');
  select.props.onChange({ target: { value: 'false' } });
  assert.equal(changed.external_research, false);
  const budget = nodes(view.tree).find((node) => node.type === 'input' && node.props.value === 6);
  assert.equal(budget.props.min, 0);
  budget.props.onChange({ target: { value: '0' } });
  assert.equal(changed.budget.research_sources, 0);
});

test('research details and task confirmations show the effective access state in both languages', async () => {
  for (const lang of ['zh', 'en']) {
    const h = harness({ lang });
    const review = { external_research: false, project_external_research: false, unrecognized_fields: ['offline_mode'] };
    const panel = await h.mount(h.load('components/ResearchPanel.tsx').ResearchPanel,
      { run: { id: 'study', state: 'finished', contract, contract_review: review }, refresh() {} });
    assert.ok(visibleText(panel.html()).includes(h.t('外部调研：关闭')));
    const confirmation = await h.mount(h.load('components/CommandBar.tsx').TaskConfirmation,
      { plan: { operation: 'survey', params: {}, contract_review: review }, onConfirm() {} });
    const text = visibleText(confirmation.html());
    assert.ok(text.includes(h.t('外部调研：关闭')));
    assert.ok(text.includes(`offline_mode · ${h.t('未识别、不会生效')}`));
  }
});

test('refine validates the contract and shows access warnings before the user confirms', async () => {
  for (const lang of ['zh', 'en']) {
    const sequence = [];
    let question = '';
    const h = harness({ lang, confirm: async (message) => { question = message; sequence.push('confirm'); return false; }, api: {
      declaration: async () => ({ datasets: ['sample'] }),
      templates: async () => [{ name: 'local', title: 'Local', yaml: 'synthetic contract' }],
      models: async () => ({ roles_required: [] }),
      checkContract: async () => { sequence.push('check'); return { contract, errors: [], yaml: 'synthetic contract',
        review: { external_research: false, project_external_research: false, unrecognized_fields: ['offline_mode'] } }; },
      refine: async () => { assert.fail('A declined confirmation started refine'); },
    } });
    const view = await h.mount(h.load('pages/Refine.tsx').Refine);
    nodes(view.tree).find((node) => node.type === 'textarea').props.onChange({ target: { value: 'Synthetic local design' } });
    await view.update();
    await nodes(view.tree).find((node) => node.type === 'button' && node.props.className === 'primary').props.onClick();
    assert.deepEqual(sequence, ['check', 'check', 'confirm']);
    assert.ok(question.includes(h.t('外部调研：关闭')));
    assert.ok(question.includes(h.t('项目已禁止外部调研，约定开启无效')));
    assert.ok(question.includes(`offline_mode · ${h.t('未识别、不会生效')}`));
  }
});

test('a project restriction is only flagged when the contract itself asks for external research', async () => {
  const h = harness();
  const { reviewContract } = h.load('payload.ts');
  assert.deepEqual(Array.from(reviewContract({ ...contract, id: 'task-id' }).unrecognized_fields), []);
  assert.equal(reviewContract({ ...contract, external_research: false }, false).requested_external_research, false);
  const { ResearchAccess } = h.load('components/ResearchContract.tsx');
  const quiet = await h.mount(ResearchAccess, { review: { external_research: false, project_external_research: false, requested_external_research: false, unrecognized_fields: [] } });
  assert.ok(!visibleText(quiet.html()).includes(h.t('项目已禁止外部调研，约定开启无效')));
  const flagged = await h.mount(ResearchAccess, { review: { external_research: false, project_external_research: false, requested_external_research: true, unrecognized_fields: [] } });
  assert.ok(visibleText(flagged.html()).includes(h.t('项目已禁止外部调研，约定开启无效')));
});

test('external paper selection keeps zero, model choice and automatic policy distinct', async () => {
  const h = harness();
  const { ExternalPapers, paperContract } = h.load('components/ResearchContract.tsx');
  const { reviewContract } = h.load('payload.ts');
  const changes = [];
  const view = await h.mount(ExternalPapers, { value: 'model', onChange: v => changes.push(v) });
  const inputs = nodes(view.tree).filter(n => n.type === 'input');
  assert.equal(inputs[1].props.value, '');
  for (const raw of ['10', '0', '', '-1', '1.2']) inputs[1].props.onChange({target:{value:raw}});
  inputs[0].props.onChange({target:{checked:false}});
  inputs[0].props.onChange({target:{checked:true}});
  assert.deepEqual(changes, [10, 0, 'model', undefined, 'model']);
  for (const value of changes) {
    const spec = paperContract(contract, value);
    assert.equal(spec.external_papers, value);
    assert.equal(reviewContract(spec).external_research, value !== 0);
    assert.deepEqual(Array.from(reviewContract(spec).unrecognized_fields), []);
  }
});
