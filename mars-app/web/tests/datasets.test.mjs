import assert from 'node:assert/strict';
import test from 'node:test';
import { harness, nodes } from './renderHarness.mjs';

const rows = Array.from({ length: 300 }, (_, i) => ({ name: `sample-${i}`, label: `Sample ${i}`, data: `/inputs/${i}.csv`, tags: [i < 150 ? 'first' : 'second'], size: 12, missing: i === 1, baseline: i === 0 }));
const page = (offset = 0) => ({ items: rows.slice(offset, offset + 50), total: 300, filtered: 300, offset, limit: 50, tags: ['first', 'second'], default_datasets: rows.slice(0, 3).map((r) => r.name) });
const response = (body) => new Response(JSON.stringify(body), { headers: { 'content-type': 'application/json' } });
function managerTransport(calls) {
  return async (path, options = {}) => {
    const url = new URL(path, 'http://localhost');
    const method = options.method ?? 'GET';
    const body = options.body ? JSON.parse(options.body) : null;
    calls.push({ path: url.pathname, method, body, search: url.searchParams });
    if (method !== 'GET') return response(url.pathname.endsWith('/import') ? { imported: 300, names: [], total: 300 } : rows);
    if (url.pathname === '/api/datasets' && url.search) return response(page(Number(url.searchParams.get('offset') ?? 0)));
    if (url.pathname === '/api/datasets') return response(rows);
    throw new Error(`Unexpected ${path}`);
  };
}

test('dataset manager renders a paged table and imports links in one request', async () => {
  const calls = [];
  const h = harness({ transport: managerTransport(calls) });
  const view = await h.mount(h.load('components/Datasets.tsx').DatasetManager);
  assert.equal((view.html().match(/<tr>/g) ?? []).length, 51);
  assert.match(view.html(), /找不到/);
  assert.match(view.html(), /已测/);
  assert.doesNotMatch(view.html(), /训练配置/);
  nodes(view.tree).find((n) => n.type === 'input' && n.props['aria-label'] === '文件夹路径').props.onChange({ target: { value: '/inputs' } });
  await view.update();
  const button = (text) => nodes(view.tree).find((n) => n.type === 'button' && n.props.children === text);
  button('导入数据').props.onClick();
  await new Promise(setImmediate); await view.update();
  const imports = calls.filter((call) => call.path === '/api/datasets/import');
  assert.equal(imports.length, 1);
  assert.deepEqual(imports[0].body, { paths: [], folder: '/inputs', pattern: '*', recursive: false, mode: 'link', tags: [] });
  const table = nodes(view.tree).find((n) => typeof n.type === 'function' && n.type.name === 'DatasetTable');
  table.props.onSelect(['sample-0', 'sample-1', 'sample-2']); await view.update();
  assert.match(view.html(), /已选 3 份/);
  await button('设为默认选中集').props.onClick();
  assert.deepEqual(calls.find((c) => c.path === '/api/datasets/defaults').body.names, ['sample-0', 'sample-1', 'sample-2']);
  table.props.onUpdate('sample-0', { label: 'Edited', tags: ['tag'] });
  await new Promise(setImmediate); await view.update();
  assert.deepEqual(calls.find((c) => c.path === '/api/datasets/sample-0').body, { label: 'Edited', tags: ['tag'] });
  nodes(view.tree).find((n) => typeof n.type === 'function' && n.type.name === 'DatasetPages').props.onChange(1);
  await view.update(); await view.update();
  assert.equal(calls.filter((c) => c.method === 'GET').at(-1).search.get('offset'), '50');
});

test('shared picker keeps selections across pages, filters tags and shows evaluation count', async () => {
  let selected = ['sample-299'];
  const h = harness();
  const view = await h.mount(h.load('components/Datasets.tsx').DatasetPicker, { names: rows.map((r) => r.name), metadata: rows, value: selected, factor: 4, onChange: (v) => { selected = v; } });
  assert.equal(nodes(view.tree).filter((n) => n.type === 'input' && n.props.type === 'checkbox').length, 60);
  nodes(view.tree).find((n) => n.type === 'input' && n.props.type === 'checkbox').props.onChange({ target: { checked: true } });
  assert.deepEqual([...selected], ['sample-299', 'sample-0']);
  nodes(view.tree).find((n) => n.type === 'select').props.onChange({ target: { value: 'second' } }); await view.update();
  nodes(view.tree).find((n) => n.type === 'button' && n.props.children === '只选此标签').props.onClick();
  assert.equal(selected.length, 150);
  assert.equal(selected[0], 'sample-150');
  assert.match(view.html(), /4 次评测/);
});

test('empty shared picker gives a direct import entry in both languages', async () => {
  for (const lang of ['zh', 'en']) {
    const h = harness({ lang });
    const view = await h.mount(h.load('components/Datasets.tsx').DatasetPicker, { names: [], value: [], onChange() {} });
    assert.match(view.html(), /#\/files\?tab=datasets/);
    assert.match(view.html(), lang === 'zh' ? /先导入数据/ : /Import data first/);
  }
});

test('research drafts start with defaults and preserve explicit target selections', async () => {
  const h = harness({ api: { declaration: async () => ({ datasets: rows.map((r) => r.name), default_datasets: ['sample-2', 'sample-7'] }) } });
  const contract = { title: 'Study', objective: 'Lower loss', targets: { gates: [] }, constraints: [], budget: {}, approval_mode: 'key_nodes' };
  const view = await h.mount(h.load('components/ResearchContract.tsx').ContractCard, { contract, onChange() {} });
  const pickers = () => nodes(view.tree).filter((n) => typeof n.type === 'function' && n.type.name === 'DatasetPicker');
  assert.deepEqual([...pickers()[0].props.value], ['sample-2', 'sample-7']);
  await view.update({ contract: { ...contract, targets: { gates: [], datasets: ['sample-1'] } }, onChange() {} });
  assert.deepEqual([...pickers()[0].props.value], ['sample-1']);
});

test('dataset row action names data in the command input and submission context', async () => {
  const calls = [];
  const h = harness({ workbench: { job: async () => ({ id: 'question', state: 'completed' }) }, api: { commands: { issue: async (text, context) => { calls.push({ text, context }); return { job_id: 'question', action: 'answer', args: { text: 'Structure read' } }; } }, jobs: async () => ({ tasks: [] }) } });
  const view = await h.mount(h.load('components/CommandBar.tsx').CommandBar, { page: 'files' });
  h.fireWindow('mars:ask-datasets', { detail: { names: ['sample-1', 'sample-3'] } }); await view.update();
  assert.match(nodes(view.tree).find((n) => n.type === 'input' && n.props['aria-label'] === '输入指令').props.value, /sample-1, sample-3/);
  nodes(view.tree).find((n) => n.type === 'form' && n.props.className === 'command-input').props.onSubmit({ preventDefault() {} });
  await new Promise(setImmediate); await view.update();
  assert.deepEqual([...calls[0].context.datasets], ['sample-1', 'sample-3']);
});

test('changing a task selection removes inherited phase data outside the chosen set', () => {
  const h = harness();
  const { withDatasetSelection } = h.load('components/ResearchContract.tsx');
  const contract = { targets: { gates: [], datasets: ['old'] }, budget: { screen: { datasets: ['old'], seeds: [1, 2] }, prequick: { dataset: 'old', steps: 5 } } };
  const selected = withDatasetSelection(contract, ['sample-1', 'sample-2']);
  assert.deepEqual([...selected.targets.datasets], ['sample-1', 'sample-2']);
  assert.equal(selected.budget.screen.datasets, undefined);
  assert.equal(selected.budget.prequick.dataset, undefined);
  assert.deepEqual([...selected.budget.prequick.datasets], ['sample-1']);
  assert.deepEqual(contract.budget.screen.datasets, ['old']);
});

test('inserting dataset names for a command does not invent an evaluation count', async () => {
  const h = harness();
  const view = await h.mount(h.load('components/Datasets.tsx').DatasetPicker, { names: ['sample-0'], metadata: rows, value: ['sample-0'], factor: null, onChange() {} });
  assert.match(view.html(), /已选 1 份/);
  assert.doesNotMatch(view.html(), /次评测/);
});
