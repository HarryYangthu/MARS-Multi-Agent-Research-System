import assert from 'node:assert/strict';
import { readFile, readdir } from 'node:fs/promises';
import test from 'node:test';
import ts from 'typescript';

const root = new URL('../src/', import.meta.url);
async function files(directory) {
  const rows = await readdir(directory, { withFileTypes: true });
  const values = await Promise.all(rows.map((row) => row.isDirectory() ? files(new URL(row.name + '/', directory))
    : /\.(ts|tsx|css)$/.test(row.name) ? readFile(new URL(row.name, directory), 'utf8') : ''));
  return values.flat();
}

test('interface and both languages contain labels, states and values without explanatory hints', async () => {
  const source = (await files(root)).join('\n');
  for (const text of ['<Hint', 'hint-body', '说明（新建时生成骨架）', '短预算排名可能',
    '确认后内核会开始真实', '按默认配置折算', '下载后可用系统应用打开', '留空则按对象',
    '实际步数会随之变化', '不满足不训练', 'Without waiting for approval']) assert.ok(!source.includes(text), text);
  const english = await readFile(new URL('en.ts', root), 'utf8');
  const code = ts.transpileModule(english, { compilerOptions: { module: ts.ModuleKind.ESNext } }).outputText;
  const { EN } = await import('data:text/javascript;base64,' + Buffer.from(code).toString('base64'));
  for (const text of ['侧边栏宽度', '方案审批', '步骤 {n}', '相对基线', '复制代码仓', '模型配置缺失 {p}', '启用通知', '预览已截断', '暂无报告', '项目没有声明 diagnostics.steps_per_epoch']) {
    assert.equal(typeof EN[text], 'string', text);
  }
  const command = await readFile(new URL('components/CommandBar.tsx', root), 'utf8');
  assert.ok(command.includes('AnalysisArtifacts') && command.includes('api.artifactUrl(item.id)'));
  const materials = await readFile(new URL('pages/Files.tsx', root), 'utf8');
  assert.ok(materials.includes("item.relative_path.startsWith('runs/jobs/')"));
  assert.ok(materials.includes('`#/jobs/${encodeURIComponent(item.run_id)}`'));
  assert.ok(materials.includes("!item.relative_path.startsWith('runs/analysis/artifacts/')"));
});
