import assert from 'node:assert/strict';
import { after, test } from 'node:test';
import { mkdtemp, mkdir, rm, readFile } from 'node:fs/promises';
import { join, resolve } from 'node:path';
import { pathToFileURL } from 'node:url';
import { build } from 'esbuild';
await mkdir('node_modules/.cache', { recursive: true });
const folder = await mkdtemp(resolve('node_modules/.cache/mars-merge4-'));
after(() => rm(folder, { recursive: true, force: true }));
const output = join(folder, 'components.mjs');
await build({ stdin: { contents: `
  import { renderToStaticMarkup } from 'react-dom/server';
  import { CommandProvider, CommandBar, TaskConfirmation, EstimateValue } from './src/components/CommandBar';
  import { ReportPreview } from './src/pages/Reports';
  import { PrefsProvider } from './src/prefs';
  import { ProjectProvider } from './src/projects';
  export const bar = () => renderToStaticMarkup(<PrefsProvider><ProjectProvider><CommandProvider><CommandBar page="experiments" /></CommandProvider></ProjectProvider></PrefsProvider>);
  export const task = (plan) => renderToStaticMarkup(<PrefsProvider><TaskConfirmation plan={plan} onConfirm={() => {}} /></PrefsProvider>);
  export const report = (report) => renderToStaticMarkup(<PrefsProvider><ReportPreview report={report} /></PrefsProvider>);
  export const estimate = (value) => renderToStaticMarkup(<PrefsProvider><EstimateValue value={value} /></PrefsProvider>);
`, resolveDir: process.cwd(), loader: 'tsx' }, outfile: output, bundle: true, format: 'esm', platform: 'node', jsx: 'automatic', external: ['react', 'react-dom/server'], define: { 'import.meta.env.DEV': 'false' } });
const ui = await import(pathToFileURL(output).href);
let preferences = {};
globalThis.localStorage = { getItem: (key) => preferences[key] ?? null, setItem: (key, value) => { preferences[key] = value; } };
globalThis.window = { localStorage: globalThis.localStorage, innerWidth: 1440 };
globalThis.matchMedia = () => ({ matches: false });
const estimate = { value: 5, basis: 'counted fixture', assumptions: ['fixed length'], range: [4, 6] };
test('command bar, compute confirmation and estimates have both languages and preserve unknown duration', () => {
  for (const lang of ['zh', 'en']) {
    preferences = { 'mars.lang': lang };
    const bar = ui.bar();
    assert.ok(bar.includes(lang === 'zh' ? '输入指令' : 'Enter a command'));
    assert.ok(bar.includes(lang === 'zh' ? '指令记录' : 'Command history'));
    const task = ui.task({ kind: 'batch', operation: 'batch', params: {}, consumes_compute: true, evaluations: 6, datasets: ['80M', 'set-a', 'c-3'], estimated_seconds: null });
    assert.ok(task.includes('>6<') && task.includes('80M') && task.includes('>—<'));
    assert.ok(task.includes(lang === 'zh' ? '确认并运行' : 'Confirm and run'));
    const number = ui.estimate(estimate);
    for (const text of ['counted fixture', 'fixed length', '[4,6]']) assert.ok(number.includes(text));
  }
});
test('report numbers and tables carry experiment deep links and configuration pointers', () => {
  preferences = { 'mars.lang': 'en' };
  const html = ui.report({ title: 'Traceable', blocks: [{ type: 'number', value: estimate,
    sources: [{ experiment: 'e-id', config: 'runs/reports/sources/e-id.json', external_import: 1 }] },
    { type: 'table', columns: ['arbitrary.metric'], rows: [[2]], sources: [] }] });
  assert.ok(html.includes('#/experiments?id=e-id') && html.includes('runs/reports/sources/e-id.json'));
  assert.ok(html.includes('External') && html.includes('arbitrary.metric'));
});
test('six navigation items retain research draft, editable insights, skills and a global command bar', async () => {
  const app = await readFile('src/App.tsx', 'utf8');
  const materials = await readFile('src/pages/Files.tsx', 'utf8');
  assert.ok(app.includes('<CommandBar') && app.includes('<CommandProvider'));
  for (const title of ['概览', '实验', '研究', '资料', '图表与报告', '设置']) assert.ok(app.includes(title));
  assert.ok(materials.includes('<Insights') && materials.includes('<Skills'));
});

test('time-series display converts saved seconds to chart milliseconds without a zero origin', async () => {
  const ts = (await import('typescript')).default;
  const source = await readFile('src/chartOptions.ts', 'utf8');
  const code = ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.ESNext } }).outputText;
  const { chartOptions } = await import('data:text/javascript;base64,' + Buffer.from(code).toString('base64'));
  const options = chartOptions({ type: 'line', x: { type: 'time' }, series: [{ x: [1700000000, 1700000060], y: [2, 1], source: { table: 'metrics.score' } }] });
  assert.equal(options.xAxis.type, 'time');
  assert.equal(options.xAxis.min, 'dataMin');
  assert.equal(options.series[0].data[0].value[0], 1700000000000);
});
