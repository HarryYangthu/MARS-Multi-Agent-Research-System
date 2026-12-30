import assert from 'node:assert/strict';
import test from 'node:test';
import { harness, nodes } from './renderHarness.mjs';

const root = '/example/MARS-Research';
const topics = [{ name: 'Robotics', scopes: ['Control', 'Mapping'] }];
const research = { root, exists: true, configured: true, topics, project_count: 0 };
const folder = { root: '/example/runs', available: 1, connected: 0, invalid: 0 };
const button = (view, text) => nodes(view.tree).find(n => n.type === 'button' && n.props.children === text);
const change = (node, value) => node.props.onChange({target: { value }});

test('Context path selection, preview, invalidation and explicit import bind the exact reviewed package', async () => {
  const calls = [];
  const h = harness({ research, api: { importContext: async (...args) => {
    calls.push(args);
    return { topics, files: 6, imported: args[3] ? 0 : 1, fingerprint: 'reviewed' };
  }}});
  let selected;
  const view = await h.mount(h.load('components/ContextAccess.tsx').ContextAccess,
    { research, onImported: value => { selected = value; } });
  button(view, '导入 Context').props.onClick();
  await view.update();
  for (const [name, files] of [['选择文件夹', false], ['选择 ZIP', true]]) {
    button(view, name).props.onClick();
    await view.update();
    const picker = nodes(view.tree).find(n => n.props?.onPick);
    assert.equal(picker.props.files, files);
    picker.props.onPick('/example/context.zip'); picker.props.onClose();
    await view.update();
  }
  assert.equal(calls.length, 0);
  await button(view, '检查并预览').props.onClick();
  await view.update();
  assert.ok(view.html().includes('Common + Control') && view.html().includes('Common + Mapping'));
  assert.ok(button(view, '确认导入'));
  assert.equal(selected, undefined);
  change(nodes(view.tree).filter(n => n.type === 'input')[1], 'Robotics');
  await view.update();
  assert.equal(button(view, '确认导入'), undefined);
  await button(view, '检查并预览').props.onClick();
  await view.update();
  await button(view, '确认导入').props.onClick();
  await view.update();
  assert.deepEqual(calls[2], [root, '/example/context.zip', 'Robotics', false, 'reviewed']);
  assert.deepEqual(selected, topics);
  assert.ok(view.html().includes('已导入课题'));
});

const entry = {id: 'a', project: 'Experiment', run_id: 'round-one', title: 'Snapshot', status: '已结题', updated: '2026-01-01 00:00:00'};
const detail = { ...entry, report: '<b>literal</b>', events: [{ts: entry.updated, stage: 'finish', message: 'Done'}],
  results: [{route: 'model', stage: 'test', iteration: 1, dataset: 'public', metric: 'score', value: 0.95, baseline: 0.81, seed: 42, steps: 200}] };

test('history imports in one action and shows read-only snapshots without opening a project', async () => {
  const calls = [];
  const h = harness({ research, api: {
    importRuns: async () => { calls.push('import'); return {...folder, imported: 1, conflicts: 0, skipped: 0, connected: 1}; },
    history: async () => { calls.push('list'); return [entry]; },
    historyDetail: async id => { calls.push(id); return detail; },
  }});
  const view = await h.mount(h.load('components/HistoryAccess.tsx').HistoryAccess, {folder});
  await button(view, '一键接入历史研究').props.onClick();
  await view.update();
  assert.deepEqual(calls, ['import','list']);
  assert.ok(view.html().includes('Snapshot'));
  await nodes(view.tree).find(n => n.type === 'button' && n.props['aria-pressed'] === false).props.onClick();
  await view.update();
  assert.deepEqual(calls, ['import', 'list', 'a']);
  assert.match(view.html(), /&lt;b&gt;literal&lt;\/b&gt;/);
  for (const value of ['Done', '0.95', '0.81', '42', '200', 'test']) assert.ok(view.html().includes(value));
  assert.ok(!view.html().includes('href='));
});

test('English history view can reopen stored results with an empty runs folder', async () => {
  const h = harness({ lang: 'en', api: {history: async () => [entry]} });
  const view = await h.mount(h.load('components/HistoryAccess.tsx').HistoryAccess,
    { folder: {...folder, available: 0, connected: 1} });
  assert.match(view.html(), /mars-history.json/);
  await button(view, 'View history').props.onClick();
  await view.update();
  assert.match(view.html(), /Completed/);
  assert.ok(button(view, 'Hide history'));
});
