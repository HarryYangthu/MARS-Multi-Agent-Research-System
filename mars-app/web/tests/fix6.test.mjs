import assert from 'node:assert/strict';
import test from 'node:test';
import { readFile } from 'node:fs/promises';
import vm from 'node:vm';
import ts from 'typescript';
import * as echarts from 'echarts';
import { harness, nodes, visibleText } from './renderHarness.mjs';

const id = 'job-20260101-010101-abcdef123456';
const final = { job_id: id, action: 'answer', args: { text: 'Measured result', experiments: [] } };
const running = { id, state: 'running', kind: 'tool', params: {}, current_step: 'interpret', completed_steps: [], command: { text: 'Plot observations', confirmed: false } };

test('a slow instruction shows its text, real stage, elapsed time and cancellation then becomes its result', async () => {
  for (const lang of ['zh', 'en']) {
    let finish, progress;
    const h = harness({ lang, api: { commands: { issue: (_text, _context, update) => {
      progress = update; update.onTask(running); return new Promise((resolve) => { finish = resolve; });
    } } }, workbench: { job: async () => ({ ...running, state: 'completed', result: final }) } });
    const mounted = await h.mount(h.load('components/CommandBar.tsx').CommandBar, { page: 'experiments' });
    nodes(mounted.tree).find((n) => n.type === 'input' && n.props.type !== 'range').props.onChange({ target: { value: 'Plot observations' } });
    await mounted.update();
    nodes(mounted.tree).find((n) => n.type === 'form').props.onSubmit({ preventDefault() {} });
    await mounted.update();
    assert.ok(!mounted.html().includes('operation-progress'), 'subsecond operations do not flash a progress card');
    await new Promise((resolve) => setTimeout(resolve, 1050));
    progress.onTask({ ...running, current_step: 'fetch_data' }); await mounted.update();
    const text = visibleText(mounted.html());
    assert.ok(text.includes('Plot observations') && text.includes(h.t('取数')) && text.includes(h.t('已用时')) && text.includes(h.t('取消')));
    finish(final); await mounted.update(); await mounted.update();
    assert.ok(!mounted.html().includes('operation-progress') && mounted.html().includes('Measured result'));
    assert.ok(mounted.html().includes('Plot observations'));
  }
});

test('cancel in the result panel stops its own background job', async () => {
  const stopped = []; let reject;
  const h = harness({ api: { commands: { issue: (_text, _context, update) => {
    update.onTask(running); return new Promise((_resolve, fail) => { reject = fail; });
  } } }, workbench: { stop: async (job) => { stopped.push(job); reject(new Error('已取消')); } } });
  const mounted = await h.mount(h.load('components/CommandBar.tsx').CommandBar, { page: 'experiments' });
  nodes(mounted.tree).find((n) => n.type === 'input' && n.props.type !== 'range').props.onChange({ target: { value: 'Plot observations' } }); await mounted.update();
  nodes(mounted.tree).find((n) => n.type === 'form').props.onSubmit({ preventDefault() {} }); await mounted.update();
  const progress = nodes(mounted.tree).find((n) => n.type?.name === 'OperationProgress');
  await progress.props.onCancel(); await mounted.update();
  assert.deepEqual(stopped, [id]);
  assert.ok(mounted.html().includes('已取消') && !mounted.html().includes('Measured result'));
});

test('command client requests a background receipt and polls until a result or interruption', async () => {
  const source = await readFile(new URL('../src/commandClient.ts', import.meta.url), 'utf8');
  const code = ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.CommonJS } }).outputText;
  const calls = [], updates = [], responses = [{ job_id: id }, running, { ...running, state: 'completed', result: final }];
  const exports = {};
  vm.runInNewContext(code, { exports, setTimeout: (fn) => fn(), require: () => ({ projectUrl: (p) => p + '?project=copy',
    request: async (path, init) => { calls.push({ path, init }); return responses.shift(); } }) });
  const result = await exports.issueCommand('Plot observations', {}, { onTask: (v) => updates.push(v), cancelled: () => false });
  assert.equal(result.args.text, final.args.text);
  assert.equal(JSON.parse(calls[0].init.body).background, true);
  assert.equal(calls[1].path, '/api/jobs/' + id + '?project=copy');
  assert.deepEqual(updates.map((v) => v.state), ['running', 'completed']);
  responses.push({ job_id: id }, { ...running, state: 'interrupted', error: 'Stopped model' });
  await assert.rejects(exports.issueCommand('Plot observations', {}), /Stopped model/);
});

test('axis controls honor the kernel policy, disable unsafe log and persist a user override under the same figure id', async () => {
  for (const lang of ['zh', 'en']) {
    const saved = [], spec = { title: 'Measured', type: 'scatter', series: [{ source: { table: 'metrics.score' } }], y: {} };
    const data = { ...spec, x: { numeric: true, log_allowed: false, scale: 'linear' }, y: { numeric: true, log_allowed: true, scale: 'log' },
      series: [{ label: 'Score', source: spec.series[0].source, x: [0, 1], y: [1e-11, .3] }] };
    const h = harness({ lang, workbench: { figure: async () => spec, axes: async () => ({ x: data.x, y: data.y }),
      saveScale: async (figureId, axis, scale) => { saved.push({ axis, scale, figureId }); } } });
    const view = await h.mount(h.load('components/ChartView.tsx').ChartView, { data, figureId: 'existing' });
    const selects = nodes(view.tree).filter((n) => n.type === 'select');
    assert.equal(selects[1].props.value, 'log');
    assert.equal(nodes(selects[0]).find((n) => n.type === 'option' && n.props.value === 'log').props.disabled, true);
    selects[1].props.onChange({ target: { value: 'linear' } }); await view.update(); await view.update();
    assert.equal(saved[0].figureId, 'existing');
    assert.equal(saved[0].axis, 'y');
    assert.equal(saved[0].scale, 'linear');
    assert.equal(spec.series[0].source.table, 'metrics.score');
    assert.ok(visibleText(view.html()).includes(h.t('线性')));
    const options = h.load('chartOptions.ts').chartOptions({ ...data, y: { scale: 'log' } });
    assert.equal(options.yAxis.type, 'log'); assert.equal(options.xAxis.type, 'value');
  }
});

test('presets with no project data are absent and available presets enable after checking an experiment', async () => {
  for (const lang of ['zh', 'en']) {
    const row = { id: 'e1', created: 1, dataset: 'set-a', metrics: { score: 1, size: 2 }, checks: {}, budget: {}, details: {} };
    const h = harness({ lang, api: { declaration: async () => ({ metrics: {} }) }, workbench: {
      experiments: async () => [row], candidates: async () => [], presets: async () => ['metrics', 'performance_resource'],
    } });
    const view = await h.mount(h.load('pages/Experiments.tsx').Experiments);
    const preset = () => nodes(view.tree).find((n) => n.type === 'button' && n.props.children === h.t('多实验指标对比'));
    assert.equal(preset().props.disabled, true);
    assert.ok(!visibleText(view.html()).includes(h.t('频谱')) && !visibleText(view.html()).includes(h.t('训练曲线叠图')));
    nodes(view.tree).find((n) => n.type === 'input' && n.props['aria-label'] === h.t('选择 {id}', { id: 'e1' })).props.onChange();
    await view.update(); assert.equal(Boolean(preset().props.disabled), false);
  }
});

test('tiny and extreme positive log values render finite SVG coordinates with original labels and tooltip values', () => {
  const optionsFor = harness().load('chartOptions.ts').chartOptions;
  for (const type of ['line', 'scatter', 'bar', 'box']) {
    for (const values of [[1e-11, .001, .3], [1e-300, 1, 1e300], [3, 3, 3], [1e-11, 1e-11, 1e-11]]) {
      const data = { title: 'Measured', type, x: { scale: type === 'scatter' ? 'log' : 'linear' }, y: { scale: 'log' },
        series: [{ label: 'Observed', x: [1e-11, .001, .3], y: values, box: [values[0], values[0], values[1], values[2], values[2]], source: { table: 'metrics.score' } }] };
      const options = optionsFor(data), chart = echarts.init(null, null, { renderer: 'svg', ssr: true, width: 900, height: 430 });
      try {
        chart.setOption(options);
        const svg = chart.renderToSVGString();
        assert.ok(!/NaN|Infinity/.test(svg), type + '/' + values);
        assert.ok(svg.includes('<svg'));
        assert.ok(Number.isFinite(options.series[0].data[0]?.value?.[1] ?? 1));
        if (type === 'scatter') {
          const item = options.series[0].data[0];
          const tooltip = options.tooltip.formatter({ data: item, dataIndex: 0, value: item.value, seriesName: 'Observed' });
          assert.ok(tooltip.includes('1e-11') && tooltip.includes(String(values[0])));
        }
      } finally { chart.dispose(); }
    }
  }
});

test('slow remote reads show the same progress feedback and clear it when the response arrives', async () => {
  const jobs = { core: [], app: [], tasks: [], recent: [], max_parallel: 1 };
  let finish;
  const h = harness({ api: { jobs: (remote) => remote ? new Promise((resolve) => { finish = resolve; }) : Promise.resolve(jobs) } });
  const mounted = await h.mount(h.load('pages/Compute.tsx').Compute);
  nodes(mounted.tree).find((n) => n.type === 'button' && n.props.title === h.t('刷新远程进度')).props.onClick();
  await mounted.update();
  const progress = nodes(mounted.tree).find((n) => n.type?.name === 'OperationProgress');
  assert.equal(progress.props.title, h.t('读取远程训练进度'));
  assert.equal(progress.props.stage, '取数');
  finish(jobs); await mounted.update(); await mounted.update();
  assert.ok(!nodes(mounted.tree).some((n) => n.type?.name === 'OperationProgress'));
});

test('read-only charts can switch scale locally without attempting to save', async () => {
  const data = { title: 'Read only', type: 'line', x: { numeric: true, log_allowed: true, scale: 'linear' },
    y: { numeric: true, log_allowed: true, scale: 'log' }, series: [{ label: 'Observed', x: [1, 2], y: [1e-11, .3], source: { table: 'score' } }] };
  const h = harness({ current: { demo: true }, workbench: { figure: async () => data, axes: async () => ({ x: data.x, y: data.y }),
    saveScale: async () => assert.fail('A demo chart must not write its scale') } });
  const mounted = await h.mount(h.load('components/ChartView.tsx').ChartView, { data, figureId: 'saved' });
  nodes(mounted.tree).find((n) => n.type === 'select' && n.props['aria-label'] === h.t('纵轴刻度')).props.onChange({ target: { value: 'linear' } });
  await mounted.update();
  assert.equal(nodes(mounted.tree).find((n) => n.type === 'select' && n.props['aria-label'] === h.t('纵轴刻度')).props.value, 'linear');
});
