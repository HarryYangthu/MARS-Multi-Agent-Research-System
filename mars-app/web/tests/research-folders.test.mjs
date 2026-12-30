import assert from 'node:assert/strict';
import test from 'node:test';
import { harness, nodes } from './renderHarness.mjs';

const root = '/example/MARS-Research';
const research = { root, exists: true, configured: true, topics: [{name: 'Robotics', scopes: ['Navigation', 'Control']}], project_count: 2 };
const button = (view, text) => nodes(view.tree).find(n => n.type === 'button' && n.props.children === text);
const change = (node, value) => node.props.onChange({target: {value}});

test('the first use screen previews the selected parent and does not write until confirmation', async () => {
  const calls = [];
  const h = harness({ api: { researchRoot: async (path, preview) => {
    calls.push([path, preview]);
    return { ...research, root: '/new/MARS-Research', exists: !preview, configured: !preview, project_count: 0, topics: [] };
  }}});
  const view = await h.mount(h.load('components/ResearchFolders.tsx').ResearchFolders,
    {research: { ...research, configured: false }, onManual() {}});
  assert.match(view.html(), /选择研究目录/);
  assert.ok(button(view, '使用此目录'));
  assert.deepEqual(calls, []);
  button(view, '更换位置').props.onClick();
  await view.update();
  nodes(view.tree).find(n => n.props?.onPick).props.onPick('/new');
  await view.update();
  assert.deepEqual(calls, [['/new', true]]);
  assert.ok(view.html().includes('/new/MARS-Research'));
  await button(view, '使用此目录').props.onClick();
  assert.deepEqual(calls[1], ['/new/MARS-Research', false]);
});

for (const [lang, title, action] of [
  ['zh', '选择研究目录', '使用此目录'],
  ['en', 'Choose a research folder', 'Use this folder'],
]) {
  test('first use shows the same folder choice without local topic names or counts in ' + lang, async () => {
    const pages = [];
    for (const count of [0, 1, 12]) {
      const h = harness({ lang });
      const view = await h.mount(h.load('components/ResearchFolders.tsx').ResearchFolders, {
        research: { ...research, configured: false, exists: count > 0, topics: count ? research.topics : [], project_count: count },
        onManual() {},
      });
      assert.ok(view.html().includes(title));
      assert.ok(button(view, action));
      assert.ok(!view.html().includes('Robotics'));
      pages.push(view.html());
    }
    assert.equal(new Set(pages).size, 1);
  });
}

test('the wizard links a shared section and sends identical placement at preflight and creation', async () => {
  const calls = [];
  const h = harness({research, api: {
    models: async () => null,
    projectPreflight: async (...args) => { calls.push(args); return {checks: []}; },
    createProject: async (...args) => { calls.push(args); return {id: 'new'}; },
  }});
  const view = await h.mount(h.load('pages/Projects.tsx').NewProject);
  change(nodes(view.tree).find(n => n.type === 'input'), '新方案');
  await view.update();
  change(nodes(view.tree).filter(n => n.type === 'select')[1], 'Navigation');
  await view.update();
  assert.ok(view.html().includes(root + '/Robotics/projects/新方案'));
  assert.match(view.html(), /Common \+ Navigation/);
  button(view, '直接预检').props.onClick();
  await view.update();
  assert.equal(button(view, '创建项目').props.disabled, false);
  await button(view, '创建项目').props.onClick();
  assert.equal(calls[0][0], root + '/Robotics/projects/新方案');
  assert.equal(JSON.stringify(calls[0][2]), JSON.stringify({root, topic: 'Robotics', scope: 'Navigation'}));
  assert.deepEqual(calls[1], calls[0]);
});

test('a new topic is named in the wizard and stale topic choices are cleared when switching roots', async () => {
  const localValues = {'mars.project.draft': { config: {name: '模型 A'}, path: '/old', step: 5, folders: {root: '/old', topic: 'old', scope: 'v1'} }};
  const h = harness({research: {...research, topics: []}, localValues, api: {models: async () => null}});
  const view = await h.mount(h.load('pages/Projects.tsx').NewProject);
  assert.ok(view.html().includes('新课题名称'));
  assert.equal(button(view, '直接预检').props.disabled, true);
  change(nodes(view.tree).find(n => n.type === 'input'), '新课题');
  await view.update();
  assert.ok(view.html().includes(root + '/新课题/projects/模型 A'));
  assert.equal(button(view, '直接预检').props.disabled, false);
  assert.ok(!view.html().includes('v1'));
});
