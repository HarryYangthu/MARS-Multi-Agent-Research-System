import assert from 'node:assert/strict';
import test from 'node:test';
import { harness, nodes } from './renderHarness.mjs';

const datasets = Array.from({ length: 500 }, (_, i) => ({ name: `capture-${i}`, label: `Capture ${i}`, data: `/data/${i}`, tags: [i < 250 ? 'batch-a' : 'batch-b'] }));

test('500 dataset choices are searched and selected by tag with a bounded visible list', async () => {
  let selected = [];
  const h = harness({ api: { request: async () => datasets } });
  const { DatasetPicker } = h.load('components/Datasets.tsx');
  const view = await h.mount(DatasetPicker, { names: datasets.map((d) => d.name), value: [], onChange: (value) => { selected = value; }, factor: 3 });
  assert.equal(nodes(view.tree).filter((n) => n.type === 'input' && n.props.type === 'checkbox').length, 60);
  nodes(view.tree).find((n) => n.type === 'select').props.onChange({ target: { value: 'batch-b' } });
  await view.update();
  nodes(view.tree).find((n) => n.type === 'button' && n.props.children === '只选此标签').props.onClick();
  assert.equal(selected.length, 250);
  assert.equal(selected[0], 'capture-250');
  const search = nodes(view.tree).find((n) => n.type === 'input' && n.props.type === 'search');
  search.props.onChange({ target: { value: 'Capture 499' } });
  await view.update();
  assert.equal(nodes(view.tree).filter((n) => n.type === 'input' && n.props.type === 'checkbox').length, 1);
  assert.match(view.html(), /Capture 499/);
});

test('readiness links missing work and disappears after all checks pass', async () => {
  let complete = false;
  let ready;
  const h = harness({ api: { request: async () => ({ ready: complete, checks: [{ key: 'datasets', label: { zh: '数据集', en: 'Datasets' }, ok: false, reason: 'Missing data', href: '#/files?tab=datasets' }], baseline: [], problems: [] }) } });
  const { ProjectReadiness } = h.load('components/ProjectReadiness.tsx');
  const view = await h.mount(ProjectReadiness, { onReady: (value) => { ready = value; } });
  assert.match(view.html(), /智能接入/);
  assert.match(view.html(), /#\/files\?tab=datasets/);
  assert.equal(ready, false);
  complete = true;
  // A new mount represents the persisted state after baseline completion.
  const readyHarness = harness({ api: { request: async () => ({ ready: true, checks: [], baseline: [], problems: [] }) } });
  const second = await readyHarness.mount(readyHarness.load('components/ProjectReadiness.tsx').ProjectReadiness, {});
  assert.equal(second.html(), '');
});

test('activity rows show role, model, elapsed time, output and original inputs in both languages', async () => {
  for (const lang of ['zh', 'en']) {
    const record = { activity_id: 'activity-1', label: { zh: '分析问题与研究方向', en: 'Analyzing the problem and research directions' }, status: 'running', started: Date.now() / 1000 - 130, model: 'local-model', role: 'strong', transport: 'nonstream', output: 'Observed model output', input_tokens: 23, output_tokens: 7 };
    const h = harness({ lang, api: { request: async () => [record] } });
    const { ActivityStream } = h.load('components/ActivityStream.tsx');
    const view = await h.mount(ActivityStream, { objectId: 'study', active: true, onStop() {}, onRetry() {} });
    const html = view.html();
    assert.match(html, /local-model/);
    assert.match(html, /Observed model output/);
    assert.match(html, /23 \/ 7/);
    assert.match(html, lang === 'zh' ? /可能卡住/ : /may be stalled/);
    assert.match(html, lang === 'zh' ? /重试这一步/ : /Retry this step/);
  }
});

test('command focus gives short page-specific examples that fill the input', async () => {
  const h = harness();
  const { CommandBar } = h.load('components/CommandBar.tsx');
  const view = await h.mount(CommandBar, { page: 'run', objectId: 'research' });
  nodes(view.tree).find((n) => n.type === 'input' && n.props['aria-label'] === '输入指令').props.onFocus();
  await view.update();
  const example = nodes(view.tree).find((n) => n.type === 'button' && n.props.children === '目前调研了哪些内容');
  assert.ok(example);
  example.props.onClick();
  await view.update();
  assert.equal(nodes(view.tree).find((n) => n.type === 'input' && n.props['aria-label'] === '输入指令').props.value, '目前调研了哪些内容');
});

test('an incomplete project shows one line naming what is not ready instead of the checklist or empty charts', async () => {
  const readiness = { ready: false, checks: [{ key: 'datasets', label: { zh: '数据集', en: 'Datasets' }, ok: false, reason: 'Missing data', href: '#/files' }, { key: 'models', label: { zh: '模型', en: 'Models' }, ok: true, reason: '', href: '#/models' }], baseline: [], problems: [] };
  const h = harness({ api: {
    request: async (path) => path === '/api/project/readiness' ? readiness : { active: [], recent: [], baseline_progress: [] },
    jobs: async () => ({ tasks: [] }), declaration: async () => ({ metrics: { primary: 'score', fields: {} } }),
  }, workbench: { experiments: async () => [] } });
  const page = await h.mount(h.load('pages/RunList.tsx').RunList, { runs: [], error: '' });
  assert.equal(page.tree.props.children.find(Boolean).type.name, 'SystemView');
  assert.doesNotMatch(page.html(), /暂无数据|项目就绪清单|正在运行的任务|等你处理的事/);
  const line = await h.mount(h.load('components/ProjectReadiness.tsx').ProjectReadiness, { compact: true });
  assert.match(line.html(), /1 项未就绪/);
  assert.match(line.html(), /数据集 · Missing data/);
  assert.match(line.html(), /#\/project\/settings/);
  assert.doesNotMatch(line.html(), /项目就绪清单|模型/);
  const done = harness({ api: { request: async () => ({ ...readiness, ready: true, checks: readiness.checks.map((item) => ({ ...item, ok: true })) }) } });
  const ready = await done.mount(done.load('components/ProjectReadiness.tsx').ProjectReadiness, { compact: true });
  assert.equal(ready.html(), '', 'nothing is shown once every item is ready');
});

test('active tasks and approvals appear above the system view', async () => {
  const active = { id: 'running-task', kind: 'tool', state: 'running', title: '当前评测' };
  const approval = { id: 'approval-task', kind: 'tool', state: 'awaiting_approval', title: '路线确认' };
  const h = harness({ api: {
    request: async () => ({ active: [active], recent: [], baseline_progress: [] }),
    jobs: async () => ({ tasks: [active, approval] }),
  } });
  const page = await h.mount(h.load('pages/RunList.tsx').RunList, { runs: [], error: '' });
  const [running, pending, system] = page.tree.props.children.filter(Boolean);
  assert.equal(running.props.children[0].props.children, '正在运行的任务');
  assert.equal(pending.props.children[0].props.children, '等你处理的事');
  assert.equal(system.type.name, 'SystemView');
});

test('the structure remains visible while the run list loads and inbox titles omit the contract payload', async () => {
  const h = harness();
  const view = await h.mount(h.load('components/SystemView.tsx').SystemView, { runs: null });
  assert.match(view.html(), /iframe/);
  assert.match(view.html(), /正在读取/);
  assert.doesNotMatch(view.html(), /还没有研究运行/);
  const instruction = '按约定起草研究 ' + JSON.stringify({ title: '示例研究', constraints: ['x'.repeat(120)] });
  const task = { id: 'tool', kind: 'tool', state: 'interrupted', params: {}, title: instruction };
  const card = await h.mount(h.load('components/TaskBadge.tsx').TaskIdentity, { task, compact: true });
  assert.match(card.html(), /示例研究/);
  assert.doesNotMatch(card.html(), /constraints/);
});

test('budget controls stop the selected research and resume its requested finalization', async () => {
  const calls = [];
  const run = { id: 'selected-study', task_id: 'contract-name', state: 'stopped', task_state: 'interrupted',
    task_error: 'budget:hours', contract: { budget: {} }, routes: [],
    budget_status: { exhausted: ['hours'], used: { hours: 1 }, limits: { hours: 1 } } };
  const h = harness({ api: { stop: async (id) => calls.push(['stop', id]),
    researchControl: async (id, value) => calls.push([value.action, id]),
    run: async () => run, resume: async (id) => calls.push(['resume', id]) } });
  const view = await h.mount(h.load('components/ResearchPanel.tsx').ResearchPanel, { run, refresh() {} });
  await nodes(view.tree).find((node) => node.type === 'button' && node.props.children === '停止').props.onClick();
  assert.equal(calls[0][1], 'selected-study');
  await nodes(view.tree).find((node) => node.type === 'button' && node.props.children === '就此收尾').props.onClick();
  assert.deepEqual(calls.slice(1), [['stop', 'selected-study'], ['resume', 'selected-study']]);
});

test('new run navigation belongs to research and future research stages show not started', async () => {
  const h = harness();
  const { Sidebar } = h.load('App.tsx');
  for (const page of ['refine', 'verify-new', 'hpo-new']) {
    const view = await h.mount(Sidebar, { route: { page }, runs: [] });
    const research = nodes(view.tree).find((n) => n.type === 'a' && n.props.href === '#/research');
    assert.match(research.props.className, /active/);
  }
  const { Step1Card } = h.load('pages/RunView.tsx');
  const view = await h.mount(Step1Card, { runId: 'study', open: true, round: { round: 'r0', stages: [{ key: 'analysis', done: false }], directions: [], cards: { total: 0, verified: 0 }, handoff: [], ranking: [] } });
  const html = view.html();
  assert.match(html, /未开始/);
  assert.doesNotMatch(html, /0\/0|Step1/);
});
