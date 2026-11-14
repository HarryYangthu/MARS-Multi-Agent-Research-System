import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import test from 'node:test';
import ts from 'typescript';

const labels = ts.transpileModule(await readFile(new URL('../src/datasetNames.ts', import.meta.url), 'utf8'), { compilerOptions: { module: ts.ModuleKind.ESNext } }).outputText;
const labelModule = 'data:text/javascript;base64,' + Buffer.from(labels).toString('base64');
const source = (await readFile(new URL('../src/researchCharts.ts', import.meta.url), 'utf8')).replace("'./datasetNames'", JSON.stringify(labelModule));
const code = ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.ESNext } }).outputText;
const { researchCharts } = await import('data:text/javascript;base64,' + Buffer.from(code).toString('base64'));
const candidate = (id, loss, size) => ({ id, details: { gates: [
  { metric: 'arbitrary quality', max: 0, acceptable: 2, values: loss },
  { check: 'resources', field: 'nested.count', max: 1, acceptable: 5, values: [size] },
  { metric: 'hard constraint', max: 100, values: [50] },
] } });

test('overview charts use saved frontier objective values and exclude hard gates', () => {
  const data = researchCharts([candidate('a', [.4, .8], 4), candidate('b', [.9, 1.2], 2)], (s) => s);
  assert.equal(data.progress.series.length, 2);
  assert.deepEqual(data.progress.series[0].y, [0, 2, .8]);
  assert.deepEqual(data.frontier.series[0].x, [.8, 1.2]);
  assert.deepEqual(data.frontier.series[0].y, [4, 2]);
  assert.deepEqual(data.frontier.series[0].frontier, [true, true]);
  assert.equal(data.frontier.y.label, 'resources.nested.count');
  assert.deepEqual(researchCharts([], (s) => s), { progress: null, frontier: null });
});

test('higher-is-better goals use the worst dataset and retain unknown measurements', () => {
  const a = { id: 'a', details: { gates: [{ metric: 'score', min: 8, acceptable: 6, values: [9, 7] }] } };
  const b = { id: 'b', details: { gates: [{ metric: 'score', min: 8, acceptable: 6, values: [] }] } };
  const data = researchCharts([a, b], (s) => s);
  assert.deepEqual(data.progress.series[0].y, [8, 6, 7]);
  assert.deepEqual(data.frontier.series[0].x, ['a', 'b']);
  assert.deepEqual(data.frontier.series[0].y, [7, null]);
});

test('research controls and measured-frontier labels have English translations', async () => {
  const source = await readFile(new URL('../src/en.ts', import.meta.url), 'utf8');
  const code = ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.ESNext } }).outputText;
  const { EN } = await import('data:text/javascript;base64,' + Buffer.from(code).toString('base64'));
  for (const key of ['操作', '实测', '研究约定确认', '最终结论确认', '全预算复验确认', '预算剩余不足 10%']) {
    assert.ok(EN[key], key);
    assert.notEqual(EN[key], key);
  }
});
