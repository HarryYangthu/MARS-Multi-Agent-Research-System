import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import test from 'node:test';
import ts from 'typescript';
async function moduleFrom(name) {
  const source = await readFile(new URL(`../src/${name}.ts`, import.meta.url), 'utf8');
  const code = ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022 } }).outputText;
  return import('data:text/javascript;base64,' + Buffer.from(code).toString('base64'));
}
const tables = await moduleFrom('experimentTable');
const { chartOptions } = await moduleFrom('chartOptions');

test('500 measured rows keep arbitrary columns, filters, pinning, numeric sort and groups', () => {
  const data = Array.from({ length: 500 }, (_, i) => ({ id: `e${i}`, candidate_id: `c${i}`, dataset: i % 2 ? '任意 set-a' : '80M', metrics: { 'arbitrary metric': i }, checks: { resources: { count: 500 - i } }, external_import: i === 3 ? 1 : 0 }));
  const rows = tables.tableRows(data, [{ id: 'c499', frontier: 1, family: 'Family X' }]);
  assert.equal(rows.length, 500);
  assert.equal(rows[499].frontier, true);
  assert.ok(tables.tableColumns(rows).includes('checks.resources.count'));
  const selected = tables.selectRows(rows, [{ column: 'metrics.arbitrary metric', value: '250', op: 'min' }], 'metrics.arbitrary metric', true, ['e255']);
  assert.equal(selected.length, 250);
  assert.equal(selected[0].id, 'e255');
  assert.equal(selected[1].id, 'e499');
  const grouped = tables.groupedRows(rows, 'dataset');
  assert.equal(grouped.length, 502);
  assert.equal(grouped[0].count, 250);
  assert.equal(tables.selectRows(rows, [{ column: 'dataset', value: '任意 set-a', op: 'eq' }], 'id', false, []).length, 250);
});
test('the virtual viewport mounts a bounded slice at the start and end', () => {
  for (const scroll of [0, 4000, 18468]) {
    const window = tables.virtualWindow(500, scroll, 532);
    assert.ok(window.end - window.start <= 25);
    assert.equal(window.before + (window.end - window.start) * 38 + window.after, 500 * 38);
  }
});
test('task completion shows all results, and a cell shows only its measurements', () => {
  const rows = [{ details: { stage: 'cell/0' } }, { details: { stage: 'cell/1' } }];
  assert.equal(tables.taskStepRows(rows, 'finish').length, 2);
  assert.equal(tables.taskStepRows(rows, 'cell/1').length, 1);
  assert.equal(tables.taskStepLabel('finish', (key) => key), '结果');
  assert.equal(tables.taskStepLabel('cell/0', (key, params) => key.replace('{n}', params.n)), '评测 1');
});
test('all six chart options use prepared data with zoom, null gaps and frontier markers', () => {
  const data = { title: 'Measured', type: 'scatter', series: [{ label: 'A', x: [1, 2], y: [3, null], ids: ['e1', 'e2'], frontier: [false, true], source: { table: 'quality' } }] };
  let options = chartOptions(data);
  assert.equal(options.series[0].data[1].itemStyle.color, '#139c70');
  assert.equal(options.series[0].data[1].value[1], null);
  assert.equal(options.series[0].data[0].experiment, 'e1');
  assert.equal(options.dataZoom.length, 2);
  for (const kind of ['line', 'bar', 'box']) {
    options = chartOptions({ ...data, type: kind, series: [{ ...data.series[0], box: [1, 2, 3, 4, 5] }] });
    assert.equal(options.series[0].type, kind === 'box' ? 'boxplot' : kind);
  }
  options = chartOptions({ ...data, type: 'heatmap', series: [{ label: 'matrix', x: ['x', 'y'], y: ['x', 'y'], z: [[1, null], [null, 1]] }] });
  assert.equal(options.series[0].data.length, 2);
  options = chartOptions({ ...data, type: 'lineage', nodes: [{ id: 'c', label: 'c', frontier: true }], links: [] });
  assert.equal(options.series[0].type, 'graph');
  assert.equal(options.series[0].roam, true);
});
