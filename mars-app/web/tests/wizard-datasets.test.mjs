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
