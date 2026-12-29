import assert from 'node:assert/strict';
import { after, test } from 'node:test';
import { mkdtemp, mkdir, rm } from 'node:fs/promises';
import { join, resolve } from 'node:path';
import { pathToFileURL } from 'node:url';
import { build } from 'esbuild';

await mkdir('node_modules/.cache', { recursive: true });
const folder = await mkdtemp(resolve('node_modules/.cache/mars-merge-'));
after(async () => { await rm(folder, { recursive: true, force: true }); });
const output = join(folder, 'merged.mjs');
await build({ stdin: { contents: `
  import { renderToStaticMarkup } from 'react-dom/server';
  import { Files } from './src/pages/Files';
  import { PrefsProvider } from './src/prefs';
  export { api } from './src/api';
  export const files = () => renderToStaticMarkup(<PrefsProvider><Files /></PrefsProvider>);
`, resolveDir: process.cwd(), loader: 'tsx' }, outfile: output, bundle: true, format: 'esm', platform: 'node',
  jsx: 'automatic', external: ['react', 'react-dom/server'], define: { 'import.meta.env.DEV': 'false' } });
const ui = await import(pathToFileURL(output).href);
let preferences = {};
globalThis.localStorage = { getItem: (key) => preferences[key] ?? null, setItem: (key, value) => { preferences[key] = value; } };
globalThis.window = { localStorage: globalThis.localStorage, innerWidth: 1440 };

test('merged materials page retains skills and insight navigation in both languages', () => {
  for (const [lang, labels] of [['zh', ['Memory', '项目资料', '经验']], ['en', ['Memory', 'Project materials', 'Insights']]]) {
    preferences = { 'mars.lang': lang };
    const html = ui.files();
    for (const label of labels) assert.ok(html.includes(label), label);
    assert.ok(html.includes(lang === 'zh' ? '知识库' : 'Knowledge library'));
    assert.doesNotMatch(html, /<button[^>]*>(数据集|Datasets)<\/button>/);
  }
});

test('merged client retains tool skill and memory API entry points', () => {
  for (const method of ['skills', 'setSkillEnabled', 'ask', 'confirmResearch', 'insights', 'editInsight', 'insightEvidence', 'contextCalls', 'callContext']) {
    assert.equal(typeof ui.api[method], 'function', method);
  }
});
