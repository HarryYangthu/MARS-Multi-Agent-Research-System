import assert from 'node:assert/strict';
import test from 'node:test';
import { harness, nodes } from './renderHarness.mjs';

const button = (view, text) => nodes(view.tree).find((n) => n.type === 'button' && [n.props.children].flat(Infinity).includes(text));
const child = (view, name) => nodes(view.tree).find((n) => typeof n.type === 'function' && n.type.name === name);
const entries = [{ name: 'sample.csv', size: 5, is_dir: false }, { name: 'sample.bin', size: 9, is_dir: false }, { name: 'tree', size: 64, is_dir: true }];

test('server picker reads current profile, selects multiple entries and preserves listing sizes', async () => {
  const calls = [], additions = [];
  const h = harness({ api: { remoteDirectory: async (name, path) => { calls.push({ name, path }); return { path, entries, truncated: true }; } } });
  const view = await h.mount(h.load('components/Datasets.tsx').RemoteDatasetPicker, { remoteName: 'draft-gpu', onAdd: (path, rows) => additions.push({ path, rows }) });
  nodes(view.tree).find((n) => n.type === 'input').props.onChange({ target: { value: '/server data' } });
  await view.update();
  await button(view, '读取').props.onClick(); await view.update();
  assert.deepEqual(calls, [{ name: 'draft-gpu', path: '/server data' }]);
  assert.match(view.html(), /5 B/); assert.match(view.html(), /文件夹/); assert.match(view.html(), /已达条目上限/);
  for (const name of ['sample.csv', 'tree']) {
    nodes(view.tree).find((n) => n.props?.['aria-label'] === name).props.onChange({ target: { checked: true } });
  }
  await view.update(); await button(view, '添加所选').props.onClick(); await view.update();
  assert.equal(additions[0].path, '/server data');
  assert.deepEqual([...additions[0].rows].map((r) => r.name), ['sample.csv', 'tree']);
  await view.update({ remoteName: 'different-gpu', onAdd() {} });
  assert.doesNotMatch(view.html(), /sample.csv/);
});

test('server picker exposes connection errors and never adds stale paths', async () => {
  const h = harness({ api: { remoteDirectory: async () => { throw new Error('offline connection refused'); } } });
  const view = await h.mount(h.load('components/Datasets.tsx').RemoteDatasetPicker, { remoteName: 'offline', onAdd() { assert.fail('No list was read'); } });
  nodes(view.tree).find((n) => n.type === 'input').props.onChange({ target: { value: '/missing' } }); await view.update();
  await button(view, '读取').props.onClick(); await view.update();
  assert.match(view.html(), /offline connection refused/);
  assert.equal(button(view, '添加所选'), undefined);
});

test('wizard orders environment before data and uses draft remote name instead of current project', async () => {
  const h = harness({ current: { config: { remote: { enabled: true, name: 'current-project-gpu' } } }, api: { models: async () => null } });
  const view = await h.mount(h.load('pages/Projects.tsx').NewProject);
  const nav = nodes(view.tree).find((n) => n.type === 'nav');
  assert.deepEqual(nodes(nav).filter((n) => n.type === 'button').map((n) => n.props.children.at(-1)), ['项目文件夹', '模型连接', '代码与资料', '执行环境', '研究数据', '预检并创建']);
  button(view, '研究数据').props.onClick(); await view.update();
  assert.equal(child(view, 'RemoteDatasetPicker'), undefined);
  assert.ok(button(view, '选择多个文件'));
  assert.ok(button(view, '去预检'));
  button(view, '执行环境').props.onClick(); await view.update();
  nodes(view.tree).find((n) => n.type === 'input' && n.props.type === 'checkbox').props.onChange({ target: { checked: true } }); await view.update();
  const label = nodes(view.tree).find((n) => n.type === 'label' && n.props.children[0] === '本机设置中的服务器名称');
  nodes(label).find((n) => n.type === 'input').props.onChange({ target: { value: 'draft-gpu' } }); await view.update();
  button(view, '研究数据').props.onClick(); await view.update();
  const picker = child(view, 'RemoteDatasetPicker');
  assert.equal(picker.props.remoteName, 'draft-gpu');
  picker.props.onAdd('/server', entries); await view.update();
  assert.match(view.html(), /服务器/); assert.match(view.html(), /5 B/); assert.match(view.html(), /sample-2/);
  const rows = child(view, 'DatasetEditor').props.rows;
  assert.deepEqual([...rows].map((r) => [r.name, r.location, r.data, r.remote_size]), [['sample', 'remote', '/server/sample.csv', 5], ['sample-2', 'remote', '/server/sample.bin', 9], ['tree', 'remote', '/server/tree', 64]]);
  child(view, 'RemoteDatasetPicker').props.onAdd('/server', entries); await view.update();
  assert.equal(child(view, 'DatasetEditor').props.rows.length, 3);
});

test('old new-project and editing drafts restore the same content after reordering', async () => {
  for (const editing of [false, true]) for (const oldStep of [3, 4, 5]) {
    const key = editing ? 'mars.project.settings.copy' : 'mars.project.draft';
    const localValues = { [key]: { config: { name: 'Draft', datasets: [] }, path: '/draft', step: oldStep } };
    const h = harness({ current: { name: 'Existing', config: { datasets: [] } }, localValues, api: { models: async () => null } });
    const view = await h.mount(h.load('pages/Projects.tsx').NewProject, { editing });
    const heading = nodes(view.tree).find((n) => n.type === 'h2').props.children;
    assert.equal(heading, oldStep === 3 ? '研究数据' : oldStep === 4 ? '执行环境' : editing ? '预检并保存' : '预检并创建');
    assert.equal(localValues[key].step_order, 2);
    assert.equal(localValues[key].step, oldStep === 3 ? 4 : oldStep === 4 ? 3 : 5);
  }
  const h = harness();
  const { restoreProjectStep } = h.load('pages/Projects.tsx');
  assert.equal(restoreProjectStep({ step: 3, step_order: 2 }), 3);
  assert.equal(restoreProjectStep({ step: 4, step_order: 2 }), 4);
});

test('dataset manager imports selected remote paths and renders server status in both languages', async () => {
  for (const lang of ['zh', 'en']) {
    const calls = [];
    const row = { name: 'sample', data: '/server/sample.csv', location: 'remote', size: 5, missing: false };
    const h = harness({ lang, current: { config: { remote: { enabled: true, name: 'project-gpu' } } }, api: { request: async (path, options) => {
      calls.push({ path, body: options?.body && JSON.parse(options.body) });
      return path.startsWith('/api/datasets?') ? { items: [row], total: 1, filtered: 1, tags: [], default_datasets: [] } : { imported: 1 };
    } } });
    const view = await h.mount(h.load('components/Datasets.tsx').DatasetManager);
    assert.match(view.html(), lang === 'zh' ? /服务器/ : /Server/); assert.match(view.html(), /5 B/);
    const picker = child(view, 'RemoteDatasetPicker');
    assert.equal(picker.props.remoteName, 'project-gpu');
    await picker.props.onAdd('/server/', [entries[0]]); await view.update();
    assert.deepEqual(calls.find((c) => c.path === '/api/datasets/import').body, { location: 'remote', paths: ['/server/sample.csv'] });
  }
});
