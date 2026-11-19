import assert from 'node:assert/strict';
import test from 'node:test';
import { harness, nodes } from './renderHarness.mjs';

test('the new project wizard adds research data from picked files and folders', async () => {
  const h = harness({ projects: [], api: { models: async () => null, folders: async () => ({ path: '/', entries: [] }) } });
  const view = await h.mount(h.load('pages/Projects.tsx').NewProject);
  nodes(view.tree).find((n) => n.type === 'button' && [n.props.children].flat(Infinity).includes('研究数据')).props.onClick();
  await view.update();
  nodes(view.tree).find((n) => n.type === 'button' && n.props.children === '选择多个文件').props.onClick();
  await view.update();
  const files = nodes(view.tree).find((n) => n.props?.onPickMany);
  assert.equal(files.props.multiple, true);
  files.props.onPickMany(['/data/a.mat', '/other/a.mat', '/data/a.mat']);
  await view.update();
  nodes(view.tree).find((n) => n.type === 'button' && n.props.children === '选择文件夹').props.onClick();
  await view.update();
  const folder = nodes(view.tree).find((n) => n.props?.onPick && !n.props.multiple);
  folder.props.onPick('/data/captures/');
  await view.update();
  const html = view.html();
  for (const text of ['/data/a.mat', '/other/a.mat', '/data/captures/']) assert.ok(html.includes(text), text);
  assert.ok(html.includes('a-2'));
});

test('preflight warnings show their detail', async () => {
  const h = harness({ projects: [], api: { models: async () => null,
    projectPreflight: async () => ({ checks: [{ key: 'w', title: '评测脚本', status: 'warn', detail: 'skeleton-detail' }, { key: 'p', title: '项目文件夹', status: 'pass', detail: 'pass-detail' }] }) } });
  const view = await h.mount(h.load('pages/Projects.tsx').NewProject);
  nodes(view.tree).find((n) => n.type === 'button' && [n.props.children].flat(Infinity).includes('预检并创建')).props.onClick();
  await view.update();
  await nodes(view.tree).find((n) => n.type === 'button' && n.props.children === '运行预检').props.onClick();
  await view.update();
  assert.ok(view.html().includes('skeleton-detail'));
  assert.ok(!view.html().includes('pass-detail'));
});

test('the execution step lists configured servers and shows a connection probe', async () => {
  const checked = [];
  const h = harness({ projects: [], api: { models: async () => null,
    remoteServers: async () => ({ servers: [{ name: 'gpu-a', device: 'cuda:0', max_parallel: 2 }] }),
    remoteCheck: async (name) => { checked.push(name); return { name, device: 'cuda:0', max_parallel: 2, seconds: 1.2, python: '3.10.0', root: '/w', root_exists: true, disk_free: 4 * 1024 ** 3,
      gpus: [{ index: 0, name: 'Accelerator X', memory_used_mb: 2048, memory_total_mb: 24576, utilization: 37 }], gpu_processes: 3, torch: '2.2.2', cuda: true }; } } });
  const view = await h.mount(h.load('pages/Projects.tsx').NewProject);
  nodes(view.tree).find((n) => n.type === 'button' && [n.props.children].flat(Infinity).includes('执行环境')).props.onClick();
  await view.update();
  nodes(view.tree).find((n) => n.type === 'input' && n.props.type === 'checkbox').props.onChange({ target: { checked: true } });
  await view.update();
  nodes(view.tree).find((n) => n.type === 'select').props.onChange({ target: { value: 'gpu-a' } });
  await view.update();
  await nodes(view.tree).find((n) => n.type === 'button' && n.props.children === '测试连接').props.onClick();
  await view.update();
  const html = view.html();
  assert.deepEqual(checked, ['gpu-a']);
  for (const text of ['已连通', 'Accelerator X', '37%', '2.2.2', '/w']) assert.ok(html.includes(text), text);
});

test('the readiness card edits editable files, domain text and location in place', async () => {
  const saved = [], domains = [], moved = [], refreshed = [];
  const project = { id: 'p1', name: 'Demo', path: '/synced/Demo', config: { name: 'Demo', repo: { path: 'code', ref: 'HEAD' } } };
  const state = { ready: false, baseline: [], problems: [], checks: [], editable: { repo: '/repo', editable_files: [], domain: '' } };
  const run = async (kind, element, value) => {
    const h = harness({ projects: [project], current: project, api: {
      request: async (path, init) => { domains.push([path, JSON.parse(init.body).text]); return { path: 'd.md' }; },
      saveProject: async (id, config) => { saved.push([id, config]); return project; },
      moveProject: async (id, path) => { moved.push([id, path]); return { ...project, id: 'p2', path }; } } });
    const view = await h.mount(h.load('components/ProjectReadiness.tsx').ReadinessEditor, { kind, state, onSaved: () => refreshed.push(kind) });
    nodes(view.tree).find((n) => n.type === element).props.onChange({ target: { value } });
    await view.update();
    await nodes(view.tree).find((n) => n.type === 'button' && n.props.className === 'primary').props.onClick();
    await view.update();
  };
  await run('code', 'textarea', 'src/model.py\n\nsrc/head.py');
  await run('domain', 'textarea', 'Background text');
  await run('sync', 'input', '/local/Demo');
  assert.equal(JSON.stringify(saved[0][1].repo.editable_files), JSON.stringify(['src/model.py', 'src/head.py']));
  assert.deepEqual(domains, [['/api/project/domain', 'Background text']]);
  assert.deepEqual(moved, [['p1', '/local/Demo']]);
  assert.deepEqual(refreshed, ['code', 'domain', 'sync']);
});

test('readiness rows for editable items expand on click, including items already satisfied', async () => {
  const h = harness({ api: { request: async () => ({ ready: false, baseline: [], problems: [], editable: { repo: '/repo', editable_files: ['src/a.py'], domain: 'Known' }, checks: [
    { key: 'code', ok: true, label: { zh: '代码仓与可改文件', en: 'Repository' }, reason: '', href: '#/project/settings' },
    { key: 'domain', ok: false, label: { zh: '领域说明', en: 'Domain' }, reason: '请补充研究背景', href: '#/project/settings', action: 'onboard' },
    { key: 'evaluate', ok: false, label: { zh: '评测脚本', en: 'Evaluation' }, reason: '待实现', href: '#/project/settings', action: 'onboard' },
  ] }) } });
  const view = await h.mount(h.load('components/ProjectReadiness.tsx').ProjectReadiness);
  await view.update();
  const toggles = () => nodes(view.tree).filter((n) => n.type === 'button' && n.props.className === 'readiness-toggle');
  assert.equal(toggles().length, 2);
  assert.ok(!view.html().includes('readiness-editor'));
  assert.ok(view.html().includes('>补齐<'));
  toggles()[0].props.onClick();
  await view.update();
  assert.equal(toggles()[0].props['aria-expanded'], true);
  assert.equal(nodes(view.tree).filter((n) => n.props?.kind).map((n) => n.props.kind).join(), 'code');
  toggles()[1].props.onClick();
  await view.update();
  assert.equal(nodes(view.tree).filter((n) => n.props?.kind).map((n) => n.props.kind).join(), 'domain');
  toggles()[1].props.onClick();
  await view.update();
  assert.equal(nodes(view.tree).filter((n) => n.props?.kind).length, 0);
});
