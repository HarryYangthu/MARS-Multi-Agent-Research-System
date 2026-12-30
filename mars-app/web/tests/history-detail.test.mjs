import test from 'node:test';
import assert from 'node:assert/strict';
import { harness, nodes } from './renderHarness.mjs';

const id = 'h'.repeat(64);
const entry = { id, project: 'Robotics', run_id: 'one', full: true, title: 'Analysis' };
const makeIteration = iteration => ({
  iteration, summary: 'Trial ' + iteration, screen: {}, verify: {}, check_gates: { gates: [] }, plots: {}, verdict: 'continue',
});
const run = {
  id: 'one', state: 'stopped', phase: 'step2', kind: 'rsi', step1: [], metrics: { fields: {} }, pending_node: {kind: 'training_target'},
  routes: [
    { id: 'P0', title: 'Idle', iterations: [] },
    { id: 'P1', title: 'Route A', iterations: [makeIteration(1), makeIteration(2)] },
    { id: 'P2', title: 'Route B', iterations: [makeIteration(5)] },
  ],
  recommended: {route: 'P1', iteration: 1},
};
const button = (view, text) => nodes(view.tree).find(n => n.type === 'button' && n.props.children === text);

test('the historical reader scopes every native GET and image to one snapshot, including runs sharing an id', async () => {
  const calls = [];
  const h = harness({transport: async (path, init) => {
    calls.push([path, init]);
    return new Response('{}', {headers: {'content-type': 'application/json'}});
  }});
  const {historyReader} = h.load('historyReader.ts');
  const reader = historyReader(id);
  await reader.run('one');
  await reader.coding('one', 'A', 1);
  await reader.diff('one', 'A', 1);
  await reader.record('one', 'A', 1);
  await reader.evolution('one', 'A', 1);
  await reader.stageOutput('one', 'r0', 'cards');
  await reader.step1Story('one', 'r0');
  await reader.events('one');
  await reader.report('one');
  await reader.log('one');
  assert.equal(calls.length, 10);
  for (const [path, opts] of calls) {
    assert.equal(new URL(path, 'http://localhost').searchParams.get('history'), id);
    assert.equal(opts.headers.get('X-Mars-Project'), 'none');
    assert.equal(opts.method ?? 'GET', 'GET');
  }
  assert.match(calls[4][0], /route=A&iteration=1&history=/);
  assert.match(reader.runPlotUrl('one', 'A', 'verify/data/chart.png', 1), /verify%2Fdata%2Fchart.png\?iteration=1&history=/);
  assert.throws(() => historyReader('../project'));
  assert.throws(() => reader.run('..'));
  for (const name of ['resume', 'stop', 'approve', 'start', 'streamUrl']) assert.equal(reader[name], undefined);
  await reader.files('step2/A/i1/');
  await reader.file('step2/A/i1/record.json', 1048576);
  await reader.calls();
  await reader.call(1851);
  assert.equal(calls[10][0], '/api/projects/history/' + id + '/files?prefix=step2%2FA%2Fi1%2F');
  assert.equal(calls[11][0], '/api/projects/history/' + id + '/file?path=step2%2FA%2Fi1%2Frecord.json&offset=1048576');
  assert.equal(calls[12][0], '/api/projects/history/' + id + '/calls');
  assert.equal(calls[13][0], '/api/projects/history/' + id + '/calls/1851');
  assert.match(reader.download('models/a & b.json'), /path=models%2Fa%20%26%20b.json&download=true/);
});

test('all routes, rounds and viewer tabs can be selected, including non-contiguous and incomplete rounds', async () => {
  const h = harness();
  const { RoundExplorer, resolveRound } = h.load('pages/HistoryPage.tsx');
  const reader = h.load('historyReader.ts').historyReader(id);
  assert.equal(resolveRound(run).it.iteration, 1);
  assert.equal(resolveRound({...run, recommended: null}).it.iteration, 2);
  assert.equal(resolveRound({...run, routes: []}), null);
  let selection;
  const props = {reader, run, focus: null, onFocus: value => {selection = value;}, replay: false};
  const view = await h.mount(RoundExplorer, props);
  assert.ok(view.html().includes('Route B') && view.html().includes('Idle'));
  const roundButtons = nodes(view.tree).filter(node => node.type === 'button' && node.props['aria-pressed'] !== undefined);
  assert.equal(roundButtons.length, 3);
  roundButtons[2].props.onClick();
  assert.equal(selection.route, 'P2'); assert.equal(selection.iteration, 5);
  await view.update({...props, focus: selection});
  assert.match(view.html(), /Trial 5/);
  for (const title of ['评测对比', '代码改动', '编码过程', '判断与记录', '本轮模型调用', '本轮产物']) {
    button(view, title).props.onClick();
    await view.update();
    assert.equal(button(view, title).props['aria-selected'], true);
  }
  assert.ok(nodes(view.tree).some(n => n.props?.prefix === 'step2/P2/i5/'));
  assert.doesNotMatch(view.html(), /从检查点续跑|停止研究|审批方式|选择方案/);
});

test('the archive has independent access to survey, round replay, calls, training, contract, events and files', async () => {
  const h = harness();
  const {HistoryWorkbench} = h.load('pages/HistoryPage.tsx');
  const reader = h.load('historyReader.ts').historyReader(id);
  const view = await h.mount(HistoryWorkbench, {reader, run, study:entry});
  for (const label of ['进展','调研与评审','进化回放','模型调用','训练 Loss','研究约定','轨迹','研究报告','产物']) {
    button(view, label).props.onClick();
    await view.update();
    assert.equal(button(view, label).props['aria-selected'], true);
    assert.doesNotMatch(view.html(), /从检查点续跑|停止研究|审批方式/);
  }
});

test('model search can narrow to a route and round without dropping untagged calls from all results', () => {
  const h = harness();
  const {filterCalls} = h.load('components/HistoryEvidence.tsx');
  const items = [
    {tag: 'step1.paper', model:'alpha', role:'reader'}, {tag:'step2.validate', model:'beta', family:'P2', iteration:4},
    {tag:'step2.score', model:'beta', family:'P2', iteration:5}, {tag:'event', model:''},
  ];
  assert.equal(filterCalls(items, '', '').length, 4);
  assert.equal(filterCalls(items, 'READ', '')[0].model, 'alpha');
  assert.equal(filterCalls(items, 'step2', 'beta').length, 2);
  assert.equal(filterCalls(items, '', '', 'P2', 5)[0].tag, 'step2.score');
});

test('full study entries open the standalone viewer, while old summaries remain inline', async () => {
  const h = harness({ api: {history: async () => [entry], historyDetail: async () => { throw new Error('no inline request'); }}});
  const view = await h.mount(h.load('components/HistoryAccess.tsx').HistoryAccess, {
    folder:{ root:'/runs', available:1, connected:1, invalid:0 },
  });
  assert.doesNotMatch(view.html(), /项目原始资料/);
  await button(view, '查看历史').props.onClick();
  await view.update();
  assert.match(view.html(), /查看完整研究/);
  assert.match(view.html(), /项目原始资料/);
  await nodes(view.tree).find(n => n.type === 'button' && n.props['aria-pressed'] === false).props.onClick();
  await view.update();
  assert.doesNotMatch(view.html(), /no inline request/);
});

test('archived measurements remain visible if metric declarations are absent, including candidates, baselines and plots', async () => {
  const h = harness();
  const {HistoryContext, historyReader} = h.load('historyReader.ts');
  HistoryContext._currentValue = historyReader(id);
  const it = {...makeIteration(1), verify: {Sensor: {metrics:{accuracy:0.923},baseline_metrics:{accuracy:0.841}}},
    plots:{'verify/Sensor/result.png':'result.png'}};
  const view = await h.mount(h.load('pages/RunView.tsx').EvalView, {
    runId: 'one', route:'P1', it, metrics:{fields:{}}, stage:null, setStage() {},
  });
  const text = view.html();
  assert.match(text, /<th>accuracy<\/th><td>0.923<\/td><td>0.841<\/td>/);
  assert.match(text, /iteration=1&amp;history=/);
  assert.match(text, /完整评测记录/);
});

test('native archive code tabs fetch the selected iteration with no active project and never request live context', async () => {
  for (const [component,suffix] of [['CodeView','/diff'],['CodingView','/coding'],['RecordView','']]) {
    const calls = [];
    const h = harness({transport: async (path, opts) => {
      calls.push([path, opts]);
      return new Response('{}',{headers:{'content-type':'application/json'}});
    }});
    const {HistoryContext,historyReader} = h.load('historyReader.ts');
    HistoryContext._currentValue = historyReader(id);
    const view = await h.mount(h.load('pages/RunView.tsx')[component],{
      runId:'one', route:'P1', it:makeIteration(2), metrics:{fields:{}},
    });
    assert.ok(view.html());
    assert.equal(calls.length,1);
    assert.equal(calls[0][0], '/api/runs/one/routes/P1/iterations/2' + suffix + '?history=' + id);
    assert.equal(calls[0][1].headers.get('X-Mars-Project'), 'none');
  }
});

const partial = [
  {route:'P1', iteration:3, files:15, stages:['implementation', ''], summary:'Unfinished work', coding:true, diff:true},
  {route:'P8', iteration:2, files:3, stages:['checks'], summary:'P8 artifacts', coding:false, diff:false},
];

test('raw iteration folders stay separate, reset state on selection, and are never passed to replay', async () => {
  const h = harness();
  const { RoundExplorer, PartialRound } = h.load('pages/HistoryPage.tsx');
  const reader = h.load('historyReader.ts').historyReader(id);
  const rows = structuredClone(run);
  rows.history_partial = partial;
  rows.routes[1].iterations[0].step_status = {'': 'completed', ' ': 'completed', checks:'completed'};
  const choices = [];
  const props = {reader, run:rows, focus:null, onFocus: value => choices.push(value), replay:false};
  const view = await h.mount(RoundExplorer, props);
  assert.match(view.html(), /完整记录/);
  assert.match(view.html(), /未完整结轮/);
  assert.ok(view.html().includes('P8 artifacts'));
  assert.doesNotMatch(view.html(), />\s*· completed|>\s*· 完成/);
  const rounds = () => nodes(view.tree).filter(n => n.type === 'button' && n.props['aria-pressed'] !== undefined);
  assert.equal(rounds().length, 5);
  button(view, '编码过程').props.onClick(); await view.update();
  rounds()[2].props.onClick(); await view.update();
  assert.match(view.html(), /尚无完整记录/);
  const current = () => nodes(view.tree).find(n => n.type === PartialRound);
  const firstKey = current().key;
  const partialHarness = harness();
  const panel = await partialHarness.mount(partialHarness.load('pages/HistoryPage.tsx').PartialRound, current().props);
  assert.ok(nodes(panel.tree).some(n => n.props?.prefix === 'step2/P1/i3/'));
  assert.equal(button(panel, '本轮产物').props['aria-selected'], true);
  assert.equal(button(panel, '评测对比'), undefined);
  assert.equal(button(panel, '判断与记录'), undefined);
  assert.ok(button(panel, '编码过程') && button(panel, '代码改动'));
  button(panel, '本轮模型调用').props.onClick(); await panel.update();
  assert.ok(nodes(panel.tree).some(n => n.props?.family === 'P1' && n.props?.iteration === 3));
  rounds().at(-1).props.onClick(); await view.update();
  assert.notEqual(current().key, firstKey);
  assert.match(view.html(), /P8 · 第 2 轮 · 尚无完整记录/);
  assert.doesNotMatch(view.html(), /编码过程|代码改动|评测对比/);
  assert.equal(choices.length,0);
  rounds()[0].props.onClick(); await view.update();
  assert.equal(button(view, '评测对比').props['aria-selected'], true);
  assert.equal(choices.length,1);
  await view.update({...props, replay:true});
  assert.equal(rounds().length,3);
  assert.doesNotMatch(view.html(), /P8 artifacts|尚无完整记录|未完整结轮/);
});

test('studies with only partial evidence open directly on the first raw round with no formal score', async () => {
  const h = harness();
  const {HistoryWorkbench, resolveRound} = h.load('pages/HistoryPage.tsx');
  const reader = h.load('historyReader.ts').historyReader(id);
  const incomplete = {...run, routes:[], history_partial:partial};
  assert.equal(resolveRound(incomplete),null);
  const view = await h.mount(HistoryWorkbench, {reader, run:incomplete, study:entry});
  assert.equal(button(view,'进展').props['aria-selected'],true);
  assert.match(view.html(), /P1 · 第 3 轮 · 尚无完整记录/);
  assert.match(view.html(), /本轮产物/);
  assert.doesNotMatch(view.html(), /评测对比|判断与记录/);
});

test('project materials load only when expanded and use a separate read-only data endpoint per project', async () => {
  const calls = [];
  const projects = [{id:'one', project:'Robotics', files:65000}, {id:'two', project:'Vision', files:250}];
  const h = harness({transport: async (path, init) => {
    assert.equal(init.method ?? 'GET', 'GET');
    calls.push(path);
    return new Response(JSON.stringify(path.endsWith('history-data') ? projects : {}),{headers:{'content-type':'application/json'}});
  }});
  const view = await h.mount(h.load('components/HistoryAccess.tsx').ProjectMaterials);
  assert.match(view.html(), /独立研究及旧版实验/);
  assert.equal(calls.length, 0);
  assert.equal(view.tree.props.children[1], false);
  view.tree.props.onToggle({currentTarget:{open:true}});
  await view.update();
  const get = () => view.tree.props.children[1].props;
  const sources = await get().load();
  assert.deepEqual(calls,['/api/projects/history-data']);
  const first = get().children(sources);
  const reader = first.props.children[1].props.reader;
  assert.equal(Object.keys(reader).sort().join(','), 'download,file,files');
  await reader.files('.research/');
  await reader.file('.research/lab/rounds/note.md', 1024);
  assert.equal(calls[1], '/api/projects/history-data/one/files?prefix=.research%2F');
  assert.equal(calls[2], '/api/projects/history-data/one/file?path=.research%2Flab%2Frounds%2Fnote.md&offset=1024');
  nodes(first).find(n => n.type === 'select').props.onChange({target:{value:'two'}});
  await view.update();
  const second = get().children(sources);
  assert.notEqual(first.props.children[1].key, second.props.children[1].key);
  assert.equal(second.props.children[1].props.reader.download('runs/legacy/chart 2.png'),
    '/api/projects/history-data/two/file?path=runs%2Flegacy%2Fchart%202.png&download=true');
  view.tree.props.onToggle({currentTarget:{open:false}});
  await view.update();
  assert.equal(view.tree.props.children[1],false);
});

test('a 65,000-item archive mounts 40 rows and supports jumping directly to the final page', async () => {
  const h = harness();
  const rows = Array.from({length:65000}, (_, i) => i);
  const view = await h.mount(h.load('components/HistoryEvidence.tsx').PagedRows, {rows, render: n => String(n)});
  assert.equal(view.tree.props.children[1].length,40);
  const page = nodes(view.tree).find(n => n.type === 'input' && n.props.type === 'number');
  assert.equal(page.props.max,1625);
  page.props.onBlur({target:{valueAsNumber:1625}});
  await view.update();
  assert.equal(view.tree.props.children[1].length,40);
  assert.equal(view.tree.props.children[1].at(-1),'64999');
});
