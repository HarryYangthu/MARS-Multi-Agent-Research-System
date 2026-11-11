import assert from 'node:assert/strict';
import { after, test } from 'node:test';
import { mkdtemp, mkdir, rm } from 'node:fs/promises';
import { join, resolve } from 'node:path';
import { pathToFileURL } from 'node:url';
import { build } from 'esbuild';

await mkdir('node_modules/.cache', { recursive: true });
const folder = await mkdtemp(resolve('node_modules/.cache/mars-memory-'));
after(async () => { await rm(folder, { recursive: true, force: true }); });
const output = join(folder, 'components.mjs');
await build({ stdin: { contents: `
  import React from 'react';
  import { renderToStaticMarkup } from 'react-dom/server';
  import { ContractCard, ResearchForm } from './src/components/ResearchContract';
  import { ContextManifest } from './src/components/ContextManifest';
  import { InsightEditor, Insights } from './src/components/Insights';
  import { PrefsProvider } from './src/prefs';
  import { ProjectProvider } from './src/projects';
  export const card = (contract) => renderToStaticMarkup(<PrefsProvider><ContractCard contract={contract} onChange={() => {}} /></PrefsProvider>);
  export const form = () => renderToStaticMarkup(<PrefsProvider><ProjectProvider><ResearchForm /></ProjectProvider></PrefsProvider>);
  export const manifest = () => renderToStaticMarkup(<PrefsProvider><ContextManifest runId="r" family="F" iteration={1} /></PrefsProvider>);
  export const insight = (item) => renderToStaticMarkup(<PrefsProvider><InsightEditor item={item} onSave={() => {}} /></PrefsProvider>);
  export const insights = () => renderToStaticMarkup(<PrefsProvider><Insights /></PrefsProvider>);
`, resolveDir: process.cwd(), loader: 'tsx' }, outfile: output, bundle: true, format: 'esm', platform: 'node',
  jsx: 'automatic', external: ['react', 'react-dom/server'], define: { 'import.meta.env.DEV': 'false' } });
const ui = await import(pathToFileURL(output).href);
let data = {};
globalThis.localStorage = { getItem: (key) => data[key] ?? null, setItem: (key, value) => { data[key] = value; } };
globalThis.window = { localStorage: globalThis.localStorage, innerWidth: 1440 };
const contract = { title: 'Editable goal', objective: 'Improve score', constraints: ['Only model.py'],
  targets: { gates: [{ metric: 'score', direction: 'higher', max_worse: -2, acceptable: -1.6 }], checks: [{ check: 'shape', field: 'count', max: 4, stop: true }] },
  budget: { hours: 24, evaluations: 9, tokens: 3000 }, approval_mode: 'key_nodes' };

test('draft card renders editable goals, acceptable values, checks, budgets and approval in both languages', () => {
  for (const [lang, labels] of [['zh', ['研究约定草稿', '可接受值', '审批方式']], ['en', ['Research contract draft', 'Acceptable value', 'Approval mode']]]) {
    data = { 'mars.lang': lang };
    const html = ui.card(contract);
    labels.forEach((label) => assert.ok(html.includes(label)));
    ['value="1.6"', 'value="24"', 'value="9"', 'value="3000"', 'value="count"', 'value="4"', 'key_nodes', 'stepwise', 'ai_takeover'].forEach((value) => assert.ok(html.includes(value), value));
    assert.ok(!html.includes('门槛由程序') && !html.includes('Step1 结束后'));
  }
});

test('new research begins with one paragraph and exposes confirm only after a draft exists', () => {
  data = { 'mars.lang': 'en' };
  const empty = ui.form();
  assert.ok(empty.includes('Generate contract draft') && !empty.includes('Confirm and start'));
  data['mars.director.draft.undefined'] = JSON.stringify({ text: 'Goal', contract, name: 'research-example' });
  const drafted = ui.form();
  assert.ok(drafted.includes('Confirm and start') && drafted.includes('research-example'));
});

test('every decision has a collapsible context receipt control', () => {
  data = { 'mars.lang': 'en' };
  const html = ui.manifest();
  assert.ok(html.includes('<details') && html.includes('Context manifest'));
});

test('insight editor exposes scope, disabling and evidence without displaying a scope code', () => {
  data = { 'mars.lang': 'en' };
  const html = ui.insight({ id: 'I1', body: 'Measured claim', scope: '*', evidence: ['e1'], status: 'pending_review', disabled: false, user_edited: true, conditions: 'condition', source: 'model' });
  for (const label of ['Whole project', 'Family', 'Pending review', 'View evidence', 'Disable']) assert.ok(html.includes(label));
  assert.ok(!html.includes('value="*"'));
  const list = ui.insights();
  assert.ok(list.includes('role="separator"') && list.includes('Select an insight'));
});
