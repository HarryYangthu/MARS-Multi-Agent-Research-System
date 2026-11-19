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
