import assert from 'node:assert/strict';
import { harness } from './renderHarness.mjs';
import { readFile } from 'node:fs/promises';
import { createRequire } from 'node:module';
import vm from 'node:vm';
import test from 'node:test';
import ts from 'typescript';
import { renderToStaticMarkup } from 'react-dom/server';

const require = createRequire(import.meta.url);
const source = (path) => readFile(new URL('../src/' + path, import.meta.url), 'utf8');
const translate = (text) => text;
const compile = async (path, imports) => {
  const code = ts.transpileModule(await source(path), { compilerOptions: {
    module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX,
  } }).outputText;
  const context = { exports: {}, require: (name) => imports[name] ?? (/^\.\.?\/(format|payload|vocabulary|datasetNames)$/.test(name) ? harness().load(name.split('/').at(-1) + '.ts') : require(name)),
    window: { setTimeout, clearInterval, clearTimeout }, localStorage: { getItem: () => null } };
  vm.runInNewContext(code, context);
  return context.exports;
};

test('invalid remembered project selects the first real project and empty lists remain empty', async () => {
  const projects = await compile('projects.tsx', { './api': {} });
  const rows = [{ id: 'first' }, { id: 'second' }];
  assert.equal(projects.projectSelection(rows, 'deleted'), 'first');
  assert.equal(projects.projectSelection(rows, 'second'), 'second');
  assert.equal(projects.projectSelection([], 'deleted'), '');
  const app = await source('App.tsx');
  assert.ok(app.includes("route.page === 'projects' ? <ProjectSwitch /> : <NewProject />"));
  assert.ok(app.includes('if (loading)'));
  assert.ok(!app.includes('if (!current) return <div'));
});

test('loading shared model connections keeps all keys set, stays clean, and checks every role sequentially', async () => {
  const states = [], effects = [];
  let cursor = 0, mounting = true;
  const hooks = {
    useState(initial) {
      const index = cursor++;
      if (!(index in states)) states[index] = typeof initial === 'function' ? initial() : initial;
      return [states[index], (value) => { states[index] = typeof value === 'function' ? value(states[index]) : value; }];
    },
    useRef(initial) { return hooks.useState({ current: initial })[0]; },
    useEffect(effect) { cursor++; if (mounting) effects.push(effect); },
  };
  const view = { editable: true, path: 'models.yaml', check_available: true, checks: {}, keys: { SHARED_KEY: { set: true } },
    providers: { shared: { api_base: 'http://model.example/v1', api_key_env: 'SHARED_KEY' } },
    roles: Object.fromEntries(['strong', 'fast', 'coder'].map((name) => [name, { provider: 'shared', model: name, max_tokens: 8192, timeout: 900 }])),
    fallbacks: {}, profiles: {}, retry_window_minutes: 30 };
  const calls = [], saves = [];
  const api = { health: async () => ({}), models: async () => view,
    modelsCheck: async (role, skip, full) => { calls.push(full ? `${role}:full` : role); return { id: role }; },
    modelsCheckStatus: async (id) => ({ status: 'done', report: { profile: {} }, id }),
    modelsSave: async (body) => { saves.push(body); return { ...view, ...body }; },
  };
  const models = await compile('pages/Models.tsx', { react: hooks, '../api': { api },
    '../prefs': { useT: () => translate }, '../components/ui': { ErrorNote: () => null },
    '../components/Confirm': { useConfirm: () => async () => true } });
  const render = () => { cursor = 0; const value = models.Models(); mounting = false; return value; };
  render(); effects.forEach((effect) => effect());
  await new Promise(setImmediate);
  let tree = render();
  const walk = (node) => !node || typeof node !== 'object' ? [] : [node, ...[node.props?.children].flat(Infinity).flatMap(walk)];
  const buttons = () => walk(tree).filter((node) => node.type === 'button');
  const html = renderToStaticMarkup(tree);
  assert.equal((html.match(/>已设置</g) ?? []).length, 3);
  assert.ok(!html.includes('>未设置<'));
  assert.equal(buttons().find((node) => node.props.children === '保存配置').props.disabled, true);
  await buttons().find((node) => node.props.children === '测试 {role} 连接').props.onClick();
  assert.deepEqual(calls, ['strong']);
  tree = render();
  await buttons().find((node) => node.props.children === '测试全部连接').props.onClick();
  assert.deepEqual(calls, ['strong', 'strong', 'fast', 'coder']);
  tree = render();
  await buttons().find((node) => node.props.children === '开始完整体检').props.onClick();
  assert.deepEqual(calls.at(-1), 'strong:full');
  assert.equal(models.toRoleForm(view.roles.fast).provider, 'shared');
  const input = walk(tree).find((node) => node.type === 'input' && node.props.value === 'strong');
  input.props.onChange({ target: { value: 'edited-strong' } });
  tree = render();
  await buttons().find((node) => node.props.children === '保存配置').props.onClick();
  assert.equal(saves.length, 1);
  assert.deepEqual(Object.keys(saves[0].providers), ['shared']);
  assert.equal(saves[0].providers.shared.api_key_env, 'SHARED_KEY');
  for (const role of ['strong', 'fast', 'coder']) assert.equal(saves[0].roles[role].provider, 'shared');
});

test('notification denial appears in settings and failed jobs show causes and retry controls', async () => {
  const app = await source('App.tsx');
  assert.ok(!app.slice(app.indexOf('function Sidebar'), app.indexOf('function SettingsHome')).includes('系统通知被浏览器禁止'));
  assert.ok(app.slice(app.indexOf('function SettingsHome')).includes('系统通知被浏览器禁止'));
  const tasks = await compile('components/TaskBadge.tsx', { '../api': { api: {} }, '../prefs': { useT: () => translate },
    './ui': { ErrorNote: ({ error }) => error }, '../workbench': {}, '../commandClient': {},
    '../experimentTable': await compile('experimentTable.ts', {}) });
  const task = { id: 'failed-job', kind: 'batch', state: 'completed', error: 'evaluation unavailable', params: {} };
  const html = renderToStaticMarkup(require('react').createElement(tasks.TaskFailure, { task }));
  assert.ok(html.includes('evaluation unavailable') && html.includes('继续'));
  const badge = renderToStaticMarkup(tasks.TaskBadge({ state: 'completed', error: task.error }));
  assert.ok(badge.includes('已中断可继续') && !badge.includes('完成'));
  const inbox = await source('components/TaskInbox.tsx');
  const overview = await source('pages/RunList.tsx');
  assert.ok(overview.includes("task.state === 'completed' && task.error") && inbox.includes('<TaskFailure'));
  const bar = await source('components/CommandBar.tsx');
  assert.ok(bar.includes('workbench.job(result.job_id)') && bar.includes('<TaskFailure task={record}'));
});

test('percentage contracts and progress use percent values without changing saved ratios', async () => {
  const form = await compile('components/ResearchContract.tsx', { '../api': {}, '../projects': {},
    '../prefs': { useT: () => translate }, './ui': {}, './ExecutionEnvironment': {}, './Discussion': harness().load('components/Discussion.tsx'), './Datasets': { DatasetPicker: () => null } });
  const gate = { metric: 'score', max_worse: -.2, acceptable: -.16, relative: true, values: [-.21] };
  const contract = { title: 'Measured goal', objective: 'Reduce error', constraints: [], targets: { gates: [gate] }, budget: { evaluations: 10 }, approval_mode: 'key_nodes' };
  const html = renderToStaticMarkup(require('react').createElement(form.ContractCard, { contract, onChange: () => {} }));
  assert.ok(html.includes('value="20"') && html.includes('value="16"') && html.includes('%'));
  const charts = await compile('researchCharts.ts', {});
  const result = charts.researchCharts([{ id: 'c', details: { gates: [gate] } }], translate);
  assert.deepEqual(JSON.parse(JSON.stringify(result.progress.series[0].y)), [-20, -16, -21]);
  assert.equal(gate.max_worse, -.2);
});

test('settings installation checks show the saved CLI report and run the same API', async () => {
  const states = [], effects = [];
  let cursor = 0, mounting = true, runs = 0;
  const hooks = {
    useState(initial) { const i = cursor++; if (!(i in states)) states[i] = initial;
      return [states[i], (value) => { states[i] = typeof value === 'function' ? value(states[i]) : value; }]; },
    useEffect(effect) { cursor++; if (mounting) effects.push(effect); },
  };
  const report = { ok: false, checked_at: 1, checks: [{ name: 'System sandbox', ok: false, detail: 'sandbox unavailable', fix: 'Check system permissions' }] };
  const { Doctor } = await compile('components/Doctor.tsx', { react: hooks, '../prefs': { useT: () => translate },
    '../api': { api: { doctorReport: async () => report, doctorRun: async () => { runs++; return { ...report, checked_at: 2 }; } } },
    './ui': { ErrorNote: ({ error }) => error } });
  const render = () => { cursor = 0; const tree = Doctor(); mounting = false; return tree; };
  render(); effects.forEach((effect) => effect()); await new Promise(setImmediate);
  const tree = render();
  const html = renderToStaticMarkup(tree);
  assert.ok(html.includes('sandbox unavailable') && html.includes('Check system permissions') && html.includes('失败'));
  const nodes = (node) => !node || typeof node !== 'object' ? [] : [node, ...[node.props?.children].flat(Infinity).flatMap(nodes)];
  await nodes(tree).find((node) => node.type === 'button').props.onClick();
  assert.equal(runs, 1);
  assert.ok((await source('App.tsx')).includes('<Doctor />'));
});
