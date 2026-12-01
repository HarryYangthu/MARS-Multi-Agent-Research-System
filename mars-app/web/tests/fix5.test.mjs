import assert from 'node:assert/strict';
import test from 'node:test';
import ReactMarkdown from 'react-markdown';
import remarkGfm from 'remark-gfm';
import { readFile } from 'node:fs/promises';
import postcss from 'postcss';
import { harness, nodes, visibleText } from './renderHarness.mjs';

const runId = '20260101-072121-research', jobId = 'job-20260101-072122-abcdef123456';
const goal = { key: 'score', label: 'Score', dataset: 'set-a', value: .001079, baseline: .03386,
  expected: .03386, acceptable: null, better: 'lower', baseline_only: true };
const candidate = { id: runId + '-F1-i1', family: 'F1', stage: 'confirm', details: { feasible: true },
  display: { label: 'F1 · 第 1 轮', objectives: [goal], constraints: [] } };
const run = { id: runId, title: 'Measured research', started: '2026-01-01 07:25:03', routes: [], alerts: [],
  state: 'finished', task_state: 'completed', task_id: 'study', kind: 'rsi', result_level: 'expected',
  goal_progress: [goal], frontier_view: [candidate], controls: {}, events: 3 };
const task = { id: jobId, kind: 'research', title: run.title, params: { run_id: runId }, state: 'interrupted',
  error: 'ValueError: missing key', error_message: 'missing key', result_level: 'not_reached',
  kind_label: { zh: '自主研究', en: 'Research' }, duration_seconds: 25, completed_steps: [] };
function clients(tasks = [task]) {
  return { api: { jobs: async () => ({ tasks }), declaration: async () => ({ metrics: {} }) },
    workbench: { experiments: async () => [], job: async () => tasks[0] } };
}

test('sidebar keeps the newest study first across draft and running states, ahead of older pins and approvals', async () => {
  const h = harness({ localValues: { 'mars.pins.copy': ['pinned'] } });
  const rows = [
    { ...run, id: 'old', started: '2026-01-01 08:00:00', state: 'waiting_approval' },
    { ...run, id: 'pinned', started: '2025-12-01 08:00:00' },
    { ...run, id: 'recent', started: '2026-01-02 08:00:00' },
  ];
  for (const draft of [true, false]) {
    const newest = { ...run, id: 'newest', started: '2026-01-03 08:00:00', draft, state: draft ? 'new' : 'running' };
    const mounted = await h.mount(h.load('App.tsx').Sidebar, { route: { page: 'list' }, runs: [...rows, newest] });
    const hrefs = nodes(mounted.tree).filter(n => n.type === 'a' && n.props.className === 'side-run').map(n => n.props.href);
    assert.deepEqual(hrefs, [draft ? '#/research/new/newest' : '#/runs/newest', '#/runs/pinned', '#/runs/recent', '#/runs/old']);
  }
});

test('interrupted research shows status, cause and one resume action without a result level', async () => {
  for (const lang of ['zh', 'en']) {
    const stopped = { ...run, state: 'stopped', task_state: 'interrupted', task_error: task.error, result_level: 'not_reached' };
    for (const [path, name, props] of [
      ['App.tsx', 'Sidebar', { route: { page: 'list' }, runs: [stopped] }],
      ['pages/RunList.tsx', 'ResearchList', { runs: [stopped], error: '' }],
    ]) {
      const h = harness({ lang, ...clients() }), mounted = await h.mount(h.load(path)[name], props);
      const text = visibleText(mounted.html());
      assert.ok(text.includes(h.t('已中断可继续')) && text.includes('missing key'), lang + '/' + name + ': ' + text);
      assert.ok(!text.includes(h.t('未达到')) && !text.includes('ValueError:'));
    }
  }
  const resumed = [], c = clients();
  c.api.resumeJob = async (id) => { resumed.push(id); return { ...task, state: 'running' }; };
  const h = harness(c), failure = await h.mount(h.load('components/TaskBadge.tsx').TaskFailure, { task });
  await nodes(failure.tree).find((node) => node.type === 'button').props.onClick();
  assert.deepEqual(resumed, [jobId]);
});

test('project progress selects feasible extrema across studies, directions and datasets with provenance', async () => {
  for (const lang of ['zh', 'en']) {
    const h = harness({ lang }), charts = h.load('researchCharts.ts');
    const earlier = { ...run, id: 'earlier-study', title: 'Earlier research', started: '2026-01-01 06:00:00',
      goal_progress: [{ ...goal, value: 1.011e-11 }, { ...goal, dataset: 'set-b', better: 'higher', value: 8 }],
      frontier_view: [{ ...candidate, id: 'earlier-candidate' }] };
    const invalid = { ...run, id: 'violated-study', goal_progress: [{ ...goal, value: -100 }],
      frontier_view: [{ ...candidate, details: { feasible: false } }] };
    const result = charts.projectProgress([invalid, run, earlier]);
    assert.equal(result.rows[0].value, 1.011e-11);
    assert.equal(result.rows[0].source.run_id, earlier.id);
    assert.equal(result.rows[1].value, 8);
    assert.equal(result.frontier.length, 2);
    const chart = charts.researchCharts(result.frontier, h.t, result.rows);
    assert.deepEqual(Array.from(chart.progress.series[0].x), [h.t('基线'), h.t('当前最好')]);
    assert.deepEqual(Array.from(chart.progress.series[0].y), [.03386, 1.011e-11]);
    const mounted = await h.mount(h.load('components/ResearchPanel.tsx').GoalTable, { rows: result.rows });
    const text = visibleText(mounted.html());
    assert.ok(text.includes('1.011e-11') && text.includes(h.t('不差于基线')) && text.includes('Earlier research'));
    assert.ok(mounted.html().includes('#/runs/earlier-study'));
    const overview = harness({ lang, ...clients([]) });
    const page = await overview.mount(overview.load('pages/RunList.tsx').RunList, { runs: [run, earlier], error: '' });
    assert.ok(visibleText(page.html()).includes('1.011e-11') && page.html().includes('#/runs/earlier-study'));
  }
});

test('question renders actual Markdown and citations in command output and task details in both languages', async () => {
  const eid = 'a'.repeat(32), answer = { job_id: jobId, action: 'answer', args: {
    text: '**Measured answer**\n\n- First result\n- Second result\n\n| Key | Value |\n| --- | --- |\n| Score | 1 |', experiments: [eid] } };
  for (const lang of ['zh', 'en']) {
    const question = { ...task, kind: 'tool', state: 'completed', error: null, result_level: null,
      kind_label: { zh: '提问', en: 'Question' }, duration_seconds: 12.75, result: answer };
    const c = clients([question]); c.api.commands = { issue: async () => answer };
    const h = harness({ lang, ...c, markdown: ReactMarkdown, remark: remarkGfm });
    const mounted = await h.mount(h.load('components/CommandBar.tsx').CommandBar, { page: 'experiments' });
    nodes(mounted.tree).find((n) => n.type === 'input' && n.props.type !== 'range').props.onChange({ target: { value: 'Read evidence' } });
    await mounted.update();
    await nodes(mounted.tree).find((n) => n.type === 'form').props.onSubmit({ preventDefault() {} });
    await mounted.update();
    await mounted.update();
    const detailHarness = harness({ lang, ...c, markdown: ReactMarkdown, remark: remarkGfm });
    const nested = await detailHarness.mount(detailHarness.load('components/CommandBar.tsx').ToolOutput, { value: { action: 'task', output: answer } });
    for (const html of [mounted.html(), nested.html()]) {
      assert.ok(html.includes('<strong>Measured answer</strong>') && html.includes('<ul>') && html.includes('<li>First result</li>') && html.includes('<table>'));
      assert.ok(html.includes('#/experiments?id=' + eid));
    }
    const text = visibleText(mounted.html());
    assert.ok(text.includes(h.t('任务详情')) && text.includes(h.t('提问')) && text.includes('13 ' + h.t('秒')));
    assert.ok(!text.includes(h.t('项目工具')) && !text.includes('**'));
  }
});

test('800 to 1000 pixel windows stack panes while wide containers retain draggable columns', async () => {
  const sheet = postcss.parse(await readFile(new URL('../src/styles.css', import.meta.url), 'utf8'));
  function properties(selector, viewport, container) {
    const result = {};
    sheet.walkRules((rule) => {
      if (!rule.selectors.includes(selector)) return;
      for (let parent = rule.parent; parent; parent = parent.parent) {
        if (!['media', 'container'].includes(parent.name)) continue;
        const width = parent.name === 'container' ? container : viewport;
        for (const [, bound, limit] of parent.params.matchAll(/(min|max)-width:\s*(\d+)px/g)) {
          if (bound === 'max' ? width > Number(limit) : width < Number(limit)) return;
        }
      }
      rule.walkDecls((declaration) => { result[declaration.prop] = declaration.value; });
    });
    return result;
  }
  for (const viewport of [800, 900, 1000, 1440]) {
    // A wide saved sidebar can leave the same narrow content area in a large window.
    const container = Math.min(viewport - 254, 780);
    for (const pane of ['.workbench', '.task-frame', '.figures-layout']) {
      const style = properties(pane, viewport, container);
      assert.equal(style.display, 'flex', `${pane} at ${viewport}`);
      assert.equal(style['flex-direction'], 'column');
      assert.equal(properties(`${pane} > .splitter`, viewport, container).display, 'none');
    }
    assert.equal(properties('.table-wrap td', viewport, container)['white-space'], 'nowrap');
    assert.equal(properties('.table-wrap th', viewport, container)['overflow-wrap'], 'normal');
    assert.equal(properties('.table-wrap', viewport, container)['overflow-x'], 'auto');
    assert.equal(properties('.compare-table table', viewport, container)['table-layout'], 'auto');
  }
  assert.equal(properties('.workbench', 1600, 1346).display, 'grid');
  assert.equal(properties('.task-frame', 1600, 1346).display, 'grid');
  assert.equal(properties('.figures-layout', 1600, 1346).display, 'grid');
});

test('saved doctor reports without label metadata localize each standard model role', async () => {
  for (const lang of ['zh', 'en']) {
    const names = { strong: '强模型', fast: '快模型', coder: '编码模型', judge: '评审模型' };
    const checks = Object.keys(names).map((role) => ({ name: 'Model ' + role, ok: false, detail: 'Offline',
      fix: 'Repair connection', seconds: 1 }));
    const h = harness({ lang, api: { doctorReport: async () => ({ checked_at: 1, checks }) } });
    const mounted = await h.mount(h.load('components/Doctor.tsx').Doctor, {}), text = visibleText(mounted.html());
    for (const [role, name] of Object.entries(names)) {
      assert.ok(text.includes(h.t(name)));
      assert.ok(text.includes('mars models check --role ' + role + ' --yes'));
    }
  }
});
