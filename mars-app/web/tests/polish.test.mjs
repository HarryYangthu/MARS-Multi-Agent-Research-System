import test from 'node:test';
import assert from 'node:assert/strict';
import { harness, nodes, visibleText } from './renderHarness.mjs';

const pages = [
  ['pages/RunList.tsx', 'RunList', { runs: [], error: '' }],
  ['pages/RunList.tsx', 'ResearchList', { runs: [], error: '' }],
  ['pages/RunView.tsx', 'RunView', { id: 'study' }],
  ['pages/NewRun.tsx', 'NewRun', {}],
  ['pages/NewRun.tsx', 'NewRun', { scenario: 'rsi' }],
  ['pages/NewRun.tsx', 'NewRun', { scenario: 'verify' }],
  ['pages/NewRun.tsx', 'NewRun', { scenario: 'hpo' }],
  ['pages/NewRun.tsx', 'NewRun', { scenario: 'refine' }],
  ['pages/Experiments.tsx', 'Experiments', {}], ['pages/Batch.tsx', 'Batch', {}],
  ['pages/Figures.tsx', 'Figures', { runs: [] }], ['pages/Figures.tsx', 'Figures', { id: 'figure', runs: [] }],
  ['pages/Reports.tsx', 'Reports', {}], ['pages/Reports.tsx', 'Reports', { id: 'report' }],
  ['pages/Files.tsx', 'Files', {}], ['pages/Projects.tsx', 'ProjectSwitch', {}],
  ['pages/Projects.tsx', 'NewProject', {}], ['pages/Projects.tsx', 'NewProject', { editing: true }],
  ['pages/Models.tsx', 'Models', {}], ['pages/Compute.tsx', 'Compute', {}],
  ['pages/Verify.tsx', 'VerifyList', {}], ['pages/Verify.tsx', 'VerifyView', { id: 'verify' }],
  ['pages/Verify.tsx', 'VerifyNew', {}], ['pages/Hpo.tsx', 'HpoList', {}],
  ['pages/Hpo.tsx', 'HpoView', { id: 'hpo' }], ['pages/Hpo.tsx', 'HpoNew', {}],
  ['pages/Refine.tsx', 'Refine', {}], ['components/TaskFrame.tsx', 'TaskFrame', { id: 'job' }],
  ['components/ProjectMaterials.tsx', 'ProjectMaterials', {}], ['components/Datasets.tsx', 'DatasetManager', {}],
  ['components/ProjectReadiness.tsx', 'ProjectReadiness', {}], ['components/Doctor.tsx', 'Doctor', {}],
  ['components/Insights.tsx', 'Insights', {}], ['components/Skills.tsx', 'Skills', {}],
];
for (const payload of [null, {}, [], [null, {}]]) {
  test(`every page renders empty API payload ${JSON.stringify(payload)}`, async (t) => {
    for (const [file, name, props] of pages) await t.test(`${file}:${name}:${JSON.stringify(props)}`, async () => {
      const h = harness({ transport: async () => new Response(JSON.stringify(payload), { headers: { 'content-type': 'application/json' } }) });
      const component = h.load(file)[name];
      assert.equal(typeof component, 'function');
      const view = await h.mount(component, props);
      const html = view.html();
      assert.doesNotMatch(html, /此区域加载出错|NaN|undefined/);
    });
  });
}

test('partial research budgets, contracts, frontiers and pending cards render without invented measurements', async () => {
  for (const budget of [undefined, null, {}, { used: {} }, { limits: {} }, { used: null, limits: null }]) {
    const h = harness();
    const { ResearchPanel } = h.load('components/ResearchPanel.tsx');
    const view = await h.mount(ResearchPanel, { run: { budget_status: budget, contract: {}, routes: null, pending_node: { kind: 'contract', payload: {} }, frontier: [{ id: 'candidate', display: {} }] }, refresh() {} });
    assert.doesNotThrow(() => view.html());
    assert.doesNotMatch(view.html(), /NaN|undefined|0\.0000/);
  }
});

test('focused examples distinguish running, completed, experiments and overview and fill input on click', async () => {
  const sets = [];
  for (const [page, state] of [['run', 'running'], ['run', 'finished'], ['experiments'], ['list']]) {
    const h = harness({ current: { demo: true } });
    const view = await h.mount(h.load('components/CommandBar.tsx').CommandBar, { page, run: { state } });
    const input = () => nodes(view.tree).find((node) => node.type === 'input' && node.props['aria-label'] === '输入指令');
    assert.equal(input().props.disabled, false);
    input().props.onFocus(); await view.update();
    const examples = nodes(view.tree).find((node) => node.props.className === 'command-examples actions');
    const buttons = nodes(examples).filter((node) => node.type === 'button');
    assert.equal(buttons.length, 3); sets.push(buttons.map((node) => node.props.children).join('|'));
    buttons[0].props.onClick(); await view.update();
    assert.equal(input().props.value, buttons[0].props.children);
    const bar = nodes(view.tree).find((node) => node.props.className === 'command-bar');
    bar.props.onBlur({ currentTarget: { contains: () => true }, relatedTarget: {} }); await view.update();
    assert.ok(nodes(view.tree).some((node) => node.props.className === 'command-examples actions'));
  }
  assert.equal(new Set(sets).size, 4);
});

test('duration, errors, percentages and large numbers use common formatting', () => {
  const h = harness(); const { formatDuration, formatNumber, formatPercent } = h.load('format.ts');
  assert.equal(formatDuration(0.2275 * 60), '14 秒');
  assert.equal(formatDuration(86400), '24 小时 0 分');
  assert.equal(formatDuration(null), '—');
  assert.equal(formatNumber(0.001234567, 3), '0.00123');
  assert.equal(formatNumber(1234567), '1,234,567');
  assert.equal(formatPercent(12.34567), '12.3%');
  assert.equal(formatNumber(Infinity), '—');
});

test('source activity groups retain each title and degradation has reason, consequence and expandable original error', async () => {
  const items = Array.from({ length: 6 }, (_, i) => ({ activity_id: String(i), label: { zh: '读取来源正文', en: 'Read source text' }, subject: `Paper ${i}`, status: 'completed', tag: 'step1.fetch', started: 1, seconds: 1 }));
  items.push({ activity_id: 'notice-7', label: { zh: '保留原方案继续研究', en: 'Continue original proposal' }, subject: '提案 A', status: 'unmodified', reason: '模型输出不完整，已重试 2 次', consequence: '沿用上一版方案继续', error: 'Original parse failure', seconds: 0 });
  const h = harness({ api: { request: async () => items } });
  const view = await h.mount(h.load('components/ActivityStream.tsx').ActivityStream, { objectId: 'study', active: true });
  const html = view.html();
  assert.match(html, /读取来源正文.*6.*篇/);
  for (let i = 0; i < 6; i++) assert.match(html, new RegExp(`Paper ${i}`));
  assert.match(visibleText(html), /提案 A.*模型输出不完整.*已重试 2 次.*沿用上一版方案继续/);
  assert.match(html, /错误原文/);
  assert.doesNotMatch(visibleText(html), /Original parse failure/);
});

test('public vocabulary removes internal terms and keeps evidence URLs intact', () => {
  const h = harness(); const { publicText } = h.load('vocabulary.ts');
  assert.equal(publicText('step1 → step2 / critique.peer / revise'), '调研与提案 → 实现与评测 / 质询 / 答辩修订');
  assert.match(publicText('[step1](https://example.org/step1) revise'), /\]\(https:\/\/example.org\/step1\)/);
});

test('project identity distinguishes equal display names and provides full path tooltip', async () => {
  const projects = ['first/toy-a', 'second/toy-b'].map((path, i) => ({ id: String(i), name: '示例：一维拟合', path: '/projects/' + path, last_activity: 1700000000 + i * 60 }));
  const h = harness({ projects });
  const view = await h.mount(h.load('pages/Projects.tsx').ProjectSwitch);
  const html = view.html();
  assert.match(html, /toy-a/); assert.match(html, /toy-b/);
  for (const project of projects) assert.ok(html.includes(`title="${project.path}"`));
});


test('nested optional fields in newly created and interrupted records remain renderable', async (t) => {
  const run = { id: 'study', state: 'stopped', kind: 'rsi', task_state: 'interrupted', contract: null, budget_status: {},
    metrics: null, alerts: null, controls: { suggestions: null }, routes: [{ id: 'F01', iterations: [], running_iteration: 1 }],
    step1: [{ round: 'r0', stages: null, ranking: null, cards: null, directions: null }],
    frontier: [{ id: 'c', details: null, display: {} }], pending_node: { kind: 'contract', payload: {} } };
  const experiment = { id: 'e', dataset: 'sample', created: 1, metrics: null, checks: null, details: null, display: {} };
  const payloads = {
    '/api/runs': [run], '/api/runs/study': run,
    '/api/experiments': [experiment], '/api/archive/candidates': [{ id: 'c', parents: null }],
    '/api/jobs': { tasks: [{ id: 'job', state: 'interrupted', params: null, completed_steps: null }] },
    '/api/jobs/job': { id: 'job', state: 'interrupted', params: null, completed_steps: null },
    '/api/declaration': { metrics: { fields: null }, datasets: null },
    '/api/models': { providers: { missing: null }, roles: { missing: null }, profiles: null, checks: null },
    '/api/hpo/hpo': { counts: null, spec: null, trials: null },
    '/api/verify/verify': { implementation: {}, comparison: { datasets: { sample: {} }, metrics: null }, targets: null },
  };
  for (const lang of ['zh', 'en']) for (const [file, name, props] of pages) await t.test(lang + '/' + name, async () => {
    const h = harness({ lang, transport: async (path) => new Response(JSON.stringify(payloads[String(path).split('?')[0]] ?? {}), { headers: { 'content-type': 'application/json' } }) });
    const actual = props.runs ? { ...props, runs: [h.load('payload.ts').normalizeRun(run)] } : props;
    const view = await h.mount(h.load(file)[name], actual);
    assert.doesNotThrow(() => view.html());
    assert.doesNotMatch(view.html(), /NaN|undefined|此区域加载出错|This area could not load/);
  });
});

test('all five substage states are visible, including degraded artifacts', async () => {
  const h = harness();
  const { Step1Card } = h.load('pages/RunView.tsx');
  for (const status of ['not_started', 'running', 'completed', 'skipped', 'degraded']) {
    const view = await h.mount(Step1Card, { runId: 'study', open: true, round: { round: 'r0', stages: [{ key: 'sources', done: status === 'degraded', status }] } });
    assert.match(view.html(), new RegExp(h.load('vocabulary.ts').stageStatus(status)));
  }
});


test('a region boundary exposes a copyable stack and remounts only its own children on retry or navigation', async () => {
  let copied = '';
  const h = harness({ clipboard: { writeText: async (value) => { copied = value; } } });
  const { ErrorBoundary } = h.load('components/ErrorBoundary.tsx');
  const child = { type: 'span', props: { children: 'Region content' } };
  const boundary = new ErrorBoundary({ children: child, resetKey: 'first' });
  boundary.setState = (change) => { boundary.state = { ...boundary.state, ...(typeof change === 'function' ? change(boundary.state) : change) }; };
  boundary.state = { ...boundary.state, ...ErrorBoundary.getDerivedStateFromError(new Error('Render regression')) };
  boundary.componentDidCatch(new Error('Render regression'), { componentStack: 'Child panel stack' });
  const fallback = boundary.render(), view = await h.mount(fallback.type, fallback.props);
  assert.match(view.html(), /此区域加载出错/); assert.match(view.html(), /Child panel stack/);
  assert.doesNotMatch(visibleText(view.html()), /Child panel stack/);
  await nodes(view.tree).find((n) => n.type === 'button' && n.props.children === '复制').props.onClick();
  assert.match(copied, /Render regression/); assert.match(copied, /Child panel stack/);
  nodes(view.tree).find((n) => n.type === 'button' && n.props.children === '重新加载').props.onClick();
  assert.equal(boundary.state.error, ''); assert.equal(boundary.state.generation, 1);
  assert.equal(boundary.render().props.children, child);
  boundary.state.error = 'previous route failed'; boundary.props = { children: child, resetKey: 'next' };
  boundary.componentDidUpdate({ resetKey: 'first' });
  assert.equal(boundary.state.error, ''); assert.equal(boundary.state.generation, 2);
});


test('implementation substeps display the current event status before the first iteration artifact exists', async () => {
  const run = { id: 'study', state: 'running', kind: 'rsi', phase: 'step2', contract: {}, routes: [{ id: 'F01', title: 'Test proposal', status: 'active', running_iteration: 1, iterations: [], step_status: { implementation: 'completed', checks: 'running' } }] };
  const h = harness({ api: { run: async () => run, streamUrl: () => '', exportUrl: () => '', notes: async () => [] } });
  const view = await h.mount(h.load('pages/RunView.tsx').RunView, { id: 'study' });
  const text = visibleText(view.html());
  assert.match(text, /实现 · 完成/); assert.match(text, /检查 · 进行中/); assert.match(text, /起步检查 · 未开始/);
});


test('empty read defaults preserve write receipts, saved chart specs and the background command flow', async () => {
  const calls = [];
  const spec = { title: 'Saved chart', type: 'line', series: [{ source: { table: 'metrics.score' } }] };
  const h = harness({ transport: async (path, init) => {
    calls.push([String(path), init?.method ?? 'GET']);
    const p = String(path).split('?')[0];
    const value = p === '/api/commands' ? { job_id: 'job-qa' }
      : p === '/api/jobs/job-qa' ? { id: 'job-qa', state: 'completed', params: null, result: { action: 'answer', args: { text: 'Recorded answer', experiments: [] } } }
      : p === '/api/figures/saved' ? spec : { id: 'saved', run_id: 'study', spec };
    return new Response(JSON.stringify(value), { headers: { 'content-type': 'application/json' } });
  } });
  const api = h.load('api.ts').api, workbench = h.load('workbench.ts').workbench, client = h.load('commandClient.ts');
  assert.equal((await api.start('study', '', true)).run_id, 'study');
  assert.equal((await api.verifyCreate({})).id, 'saved');
  assert.equal((await api.hpoCreate({})).id, 'saved');
  assert.equal((await workbench.save(spec)).id, 'saved');
  assert.equal((await client.reports.save({ title: '', blocks: [] })).id, 'saved');
  assert.deepEqual(JSON.parse(JSON.stringify(await workbench.figure('saved'))), spec);
  const answer = await client.issueCommand('Read evidence', {});
  assert.equal(answer.job_id, 'job-qa'); assert.equal(answer.args.text, 'Recorded answer');
  assert.ok(calls.some(([path]) => path.includes('/api/jobs/job-qa')));
});


test('focusing and choosing examples in a read-only demo cannot submit a command through Enter', async () => {
  let issued = 0;
  const h = harness({ current: { demo: true }, api: { commands: { issue: async () => { issued++; return {}; } } } });
  const view = await h.mount(h.load('components/CommandBar.tsx').CommandBar, { page: 'list' });
  nodes(view.tree).find((n) => n.type === 'input' && n.props.type !== 'range').props.onFocus(); await view.update();
  const examples = nodes(view.tree).find((n) => n.props.className === 'command-examples actions');
  nodes(examples).find((n) => n.type === 'button').props.onClick(); await view.update();
  nodes(view.tree).find((n) => n.type === 'form').props.onSubmit({ preventDefault() {} });
  await new Promise(setImmediate);
  assert.equal(issued, 0);
});
