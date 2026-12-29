import assert from 'node:assert/strict';
import test from 'node:test';
import { harness, nodes } from './renderHarness.mjs';

const verified = {
  capture: { metrics: { residual: 2.89, auxiliary: 3.5, cost: 210 }, baseline_metrics: { residual: 2.15 },
    worse_by: { residual: .74, auxiliary: .82, cost: 100 }, gates: { residual: true, auxiliary: true, cost: false } },
};
const first = { iteration: 1, summary: 'First method', commit: 'a111', implemented: true,
  verify: verified, verify_passed: true, result_level: 'acceptable', plots: { 'verify/capture/spectrum.png': 'stored.png' } };
const second = { ...first, iteration: 2, summary: 'Changed method', commit: 'b222', plots: {} };
const run = { id: 'historical', title: 'Study', state: 'finished', result_level: 'acceptable', events: 9,
  routes: [{ id: 'P01', iterations: 2 }],
  frontier: [{ id: 'historical-P01-i1', family: 'P01', stage: 'confirm', commit_hash: 'a111', details: { iteration: 1, feasible: true } },
    { id: 'mirror-old-commit', family: 'P01', stage: 'confirm', commit_hash: 'wrong', details: { iteration: 2, feasible: true } }],
  technical_points: [{ id: 'P01', route: 'P01', round: 'r0', title: 'Original title', iterations: 2, iteration: 2 },
    { id: 'P03', round: 'r0', title: 'Proposal only', diagram: '', iterations: 0 }],
};
const detail = { ...run, routes: [{ id: 'P01', title: 'Original title', iterations: [first, second] }],
  contract: { id: 'reference_v2', targets: { gates: [{ metric: 'residual', max_worse: 1 }], checks: [{ check: 'resource', field: 'min_logic_reduction', min: .3 }] } },
  metrics: { primary: 'residual', fields: {
    residual: { unit: 'dB', better: 'lower' }, auxiliary: { unit: 'dB', better: 'lower' }, cost: { unit: 's', better: 'lower' },
  } },
};
const record = (width, logic) => ({
  evidence: { checks: { scope: { candidate: { width } }, resource: { min_total_reduction: .4825, min_logic_reduction: logic } } },
});

test('overview hides failed candidates and keeps exact screening zeros distinct from baseline-only estimates', async () => {
  const screened = { ...first, plots: {}, verify: {}, verify_passed: null, result_level: 'not_reached', screen_passed: true,
    screen: { capture: { primary: 'residual', metrics: { residual: 2 }, baseline_metrics: { residual: 2 }, worse_by: { residual: 0 } } } };
  const failed = { ...screened, iteration: 2, screen_passed: false,
    screen: { capture: { ok: false, error: 'Evaluation crashed' } } };
  const current = { ...run, state: 'running', frontier: [] };
  const archive = { ...detail, ...current, routes: [{ id: 'P01', title: 'Original title', iterations: [screened, failed] }] };
  const baseline = { evidence: { checks: { resource: { candidate: {}, scenarios: { reference: {} }, min_total_reduction: 0, min_logic_reduction: 0 } } } };
  const h = harness({ api: { run: async () => archive, record: async () => baseline, artifacts: async () => [] } });
  const { OverviewCandidates } = h.load('pages/OverviewCandidates.tsx');
  const view = await h.mount(OverviewCandidates, { runs: [current] });
  assert.match(view.html(), /暂无复验达标方案/);
  assert.match(view.html(), /筛选通过/);
  assert.doesNotMatch(view.html(), /评测失败|Evaluation crashed/);
  assert.equal(nodes(view.tree).filter(node => node.props.open && node.props.candidate?.row?.iteration === 2).length, 0);
  assert.doesNotMatch(view.html(), /0\.00%/);
  nodes(view.tree).find(node => node.props.candidate?.row?.iteration === 1 && node.props.open).props.open();
  await view.update();
  assert.match(view.html(), /0\.00 dB/);
  assert.match(view.html(), /仅有基线配置估算/);
  view.unmount();
});

test('overview attaches final status, compatible gaps, resource estimates and saved configuration to the exact revision', () => {
  const h = harness();
  const { overviewCandidates, evaluation, resources, architectureSettings } = h.load('pages/overviewEvidence.ts');
  const items = overviewCandidates([run], new Map([[run.id, { detail, records: new Map([[first, record(16, .3625)], [second, record(32, .3125)]]) }]]));
  assert.deepEqual(Array.from(items, row => row.status), ['最终入选', '达标候选', '仅提案']);
  assert.equal(items[1].title, 'Changed method');
  assert.equal(evaluation(items[0]).worst.value, .82);
  assert.equal(evaluation(items[0]).limit, 1);
  assert.equal(resources(items[0]).logic.value, .3625);
  assert.equal(resources(items[1]).logic.target, .3);
  assert.equal(architectureSettings(items[0])[0][1], 16);
  assert.equal(architectureSettings(items[1])[0][1], 32);
});

test('overview switches to a list and keeps each candidate’s description, architecture, results, images and patch together', async () => {
  const h = harness({ api: {
    run: async () => detail,
    record: async (_run, _route, round) => round === 1 ? record(16, .3625) : record(32, .3125),
    artifacts: async () => [
      { id: 'first-patch', run_id: run.id, route: 'P01', iteration: 1, commit: 'a111', kind: 'code', extension: '.patch' },
      { id: 'wrong-revision', run_id: run.id, route: 'P01', iteration: 2, commit: 'old', kind: 'code', extension: '.patch' },
      { id: 'second-patch', run_id: run.id, route: 'P01', iteration: 2, commit: 'b222', kind: 'code', extension: '.patch' },
    ],
    artifactUrl: id => '/download/' + id,
    runPlotUrl: (_id, _route, path, round) => '/plot/' + round + '/' + path,
  } });
  const { OverviewCandidates } = h.load('pages/OverviewCandidates.tsx');
  const { normalizePayload } = h.load('payload.ts');
  const view = await h.mount(OverviewCandidates, { runs: normalizePayload('/api/runs', [run]) });
  assert.match(view.html(), /最终入选/);
  for (const term of ['V2 约定', '1 份样本', '性能复验', '资源估算', '48.25', '36.25', '改善', '回退']) assert.ok(view.html().includes(term), term);
  nodes(view.tree).find(node => node.type === 'button' && node.props.children === '列表').props.onClick();
  await view.update();
  assert.match(view.html(), /overview-candidate-grid list/);
  nodes(view.tree).find(node => node.props.candidate?.row?.iteration === 2 && node.props.open).props.open();
  await view.update();
  const html = view.html();
  for (const term of ['方案说明', '架构图', '仿真结果', '本轮暂无归档频谱', 'Changed method', '/download/second-patch']) assert.ok(html.includes(term), term);
  assert.match(html, /<h3>Changed method<\/h3>/);
  assert.match(html, /width = 32/);
  assert.doesNotMatch(html, /width = 16/);
  assert.match(html, /<summary>原始方案记录<\/summary>/);
  assert.doesNotMatch(html, /\/download\/(first-patch|wrong-revision)|\/plot\/1\//);
  nodes(view.tree).find(node => node.props.candidate?.row?.iteration === 1 && node.props.open).props.open();
  await view.update();
  assert.match(view.html(), /\/plot\/1\/verify\/capture\/spectrum.png/);
  assert.match(view.html(), /\/download\/first-patch/);
});

test('project overview scopes identical run IDs, details, figures and exports to their source project', async () => {
  const calls = [];
  const projects = [
    { id: 'a', name: 'First project' },
    { id: 'b', name: 'Architecture project' },
  ];
  const h = harness({ api: {
    run: async (id, project) => {
      calls.push(['run', id, project]);
      return detail;
    },
    record: async (id, _route, _iteration, project) => {
      calls.push(['record', id, project]);
      return record(project === 'a' ? 16 : 32, .32);
    },
    artifacts: async project => [{ id: 'patch-' + project, run_id: run.id, route: 'P01', iteration: 1, commit: 'a111', kind: 'code', extension: '.patch' }],
    artifactUrl: (id, _download, project) => '/download/' + id + '?project=' + project,
    runPlotUrl: (_id, _route, path, _round, project) => '/plot/' + path + '?project=' + project,
  } });
  const view = await h.mount(h.load('pages/OverviewCandidates.tsx').OverviewCandidates,
    { runs: projects.map(sourceProject => ({ ...run, sourceProject })) });
  const cards = nodes(view.tree).filter(node => node.props.open && node.props.candidate?.row?.iteration === 1);
  assert.equal(cards.length, 2);
  assert.notEqual(cards[0].key, cards[1].key);
  assert.deepEqual(calls.filter(([kind]) => kind === 'run'), [['run', run.id, 'a'], ['run', run.id, 'b']]);
  assert.deepEqual(new Set(calls.filter(([kind]) => kind === 'record').map(row => row[2])), new Set(['a', 'b']));
  cards.find(node => node.props.candidate.run.sourceProject.id === 'b').props.open();
  await view.update();
  const html = view.html();
  assert.match(html, /Architecture project/);
  assert.match(html, /#\/runs\/historical\?route=P01&amp;iteration=1&amp;project=b/);
  assert.match(html, /\/download\/patch-b\?project=b/);
  assert.match(html, /\/plot\/verify\/capture\/spectrum.png\?project=b/);
  assert.doesNotMatch(html, /patch-a\?project=a/);
  view.unmount();
});

test('explicit project reads leave the active project header in place for ordinary calls', async () => {
  const seen = [];
  const h = harness({ transport: async (path, init) => {
    seen.push([path, init.headers.get('X-Mars-Project')]);
    return new Response(path.startsWith('/api/runs?') || path === '/api/runs' ? '[]' : '{}', {
      headers: { 'content-type': 'application/json' },
    });
  } });
  const { api, setApiProject } = h.load('api.ts');
  const { workbench } = h.load('workbench.ts');
  setApiProject('active');
  await Promise.all([api.runs(false, 'source'), workbench.memoryQuery({ limit: 1 }, 'source'), api.runs()]);
  assert.deepEqual(seen, [
    ['/api/runs', 'source'],
    ['/api/memory/experiments?limit=1', 'source'],
    ['/api/runs', 'active'],
  ]);
  assert.match(api.runPlotUrl('r', 'P00', 'plot.png', 2, 'source'), /iteration=2&project=source$/);
});

test('a saved group is shown inside Overview and keeps the standard sidebar navigation', async () => {
  const projects = [
    { id: 'a', name: 'First project', connected: true },
    { id: 'b', name: 'Second project', connected: true },
  ];
  const group = { name: 'Shared project scope', ids: ['a', 'b'] };
  const h = harness({ projects, group, current: projects[0] });
  const overview = await h.mount(h.load('pages/RunList.tsx').RunList, { runs: [], error: '' });
  assert.match(overview.html(), /<h1>方案总览<\/h1>/);
  assert.match(overview.html(), /aria-label="来源项目"/);
  assert.match(overview.html(), /Shared project scope · 全部项目/);
  const sidebar = await h.mount(h.load('App.tsx').Sidebar, { route: { page: 'list' }, runs: [] });
  assert.match(sidebar.html(), /href="#\/" class="active" aria-current="page"/);
  assert.doesNotMatch(sidebar.html(), /Shared project scope|#\/project-overview/);
});

test('older project group links retain their source scope in the Overview route', () => {
  const { overviewHash, linkedProjectGroup, groupHref } = harness().load('projects.tsx');
  const legacy = '#/project-overview?name=Demo+A%2BB&members=one%2Ctwo';
  const canonical = '#/?name=Demo+A%2BB&members=one%2Ctwo';
  assert.equal(overviewHash(legacy), canonical);
  const group = linkedProjectGroup(canonical);
  assert.equal(group.name, 'Demo A+B');
  assert.deepEqual(Array.from(group.ids), ['one', 'two']);
  assert.equal(groupHref(group), canonical);
  assert.equal(overviewHash('#/runs/run-1?project=two'), '#/runs/run-1?project=two');
});

test('grouped Overview reuses current research and filters the selected source', async () => {
  const projects = [
    { id: 'a', name: 'First project', connected: true },
    { id: 'b', name: 'Second project', connected: true },
  ];
  const reads = [];
  const h = harness({
    projects,
    api: { runs: async (_drafts, id) => { reads.push(id); return [{ ...run, id: 'b-run', title: 'Second study' }]; } },
    workbench: { memoryQuery: async (options, id) => ({ total: id === 'a' ? 2 : options.include_archived ? 11 : 3 }) },
  });
  const view = await h.mount(h.load('pages/ProjectGroup.tsx').GroupOverview, {
    group: { name: 'Shared scope', ids: ['a', 'b'] }, projects, edit() {}, currentId: 'a',
    currentRuns: [{ ...run, id: 'a-run', title: 'First study' }], currentError: '',
    tools: null, currentProgress: null,
  });
  assert.deepEqual(reads, ['b']);
  const overview = () => nodes(view.tree).find(node => node.type?.name === 'OverviewCandidates');
  const researchTab = nodes(overview().props.navigation).find(node => node.type === 'button' && node.props.children === '研究');
  researchTab.props.onClick();
  await view.update();
  assert.match(view.html(), /#\/runs\/a-run\?project=a/);
  assert.match(view.html(), /#\/runs\/b-run\?project=b/);
  nodes(overview().props.tools).find(node => node.type === 'select' && node.props['aria-label'] === '来源项目')
    .props.onChange({ target: { value: 'b' } });
  await view.update();
  assert.doesNotMatch(view.html(), /First study/);
  assert.match(view.html(), /Second study/);
  assert.match(view.html(), /<dd>11<\/dd>/);
});
