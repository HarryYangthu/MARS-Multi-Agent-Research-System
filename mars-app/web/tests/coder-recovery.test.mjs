import assert from 'node:assert/strict';
import test from 'node:test';
import { harness, nodes } from './renderHarness.mjs';

test('missing projects expose relocation and submit the selected path to the relocation API', async () => {
  const calls = [];
  const h = harness({ projects: [{ id: 'retained', name: 'Moved project', path: '/old', missing: true, config: {} }],
    api: { relocateProject: async (...args) => { calls.push(args); return { id: 'retained' }; } } });
  const view = await h.mount(h.load('pages/Projects.tsx').ProjectSwitch);
  assert.match(view.html(), /重新定位项目/);
  nodes(view.tree).find((n) => n.type === 'button' && n.props.title === '/old').props.onClick();
  await view.update();
  nodes(view.tree).find((n) => n.type === 'input').props.onChange({ target: { value: '/new' } });
  await view.update();
  nodes(view.tree).find((n) => n.type === 'form').props.onSubmit({ preventDefault() {} });
  await view.update();
  assert.deepEqual(calls.map((args) => Array.from(args)), [['retained', '/new']]);
});

test('cloud warning remains visible on an otherwise ready project in both languages', async () => {
  for (const lang of ['zh', 'en']) {
    const h = harness({ lang, api: { request: async () => ({ ready: true, baseline: [], problems: [], checks: [
      { key: 'sync', ok: false, warning: true, label: { zh: '项目位于同步目录或含冲突副本', en: 'Project uses cloud sync or contains conflicting copies' },
        reason: '迁移到非同步位置', href: '#/project/settings' },
    ] }) } });
    const view = await h.mount(h.load('components/ProjectReadiness.tsx').ProjectReadiness);
    assert.match(view.html(), lang === 'zh' ? /迁移到非同步位置/ : /Move to a folder outside cloud sync/);
    assert.match(view.html(), lang === 'zh' ? />移动项目</ : />Move project</);
  }
});
