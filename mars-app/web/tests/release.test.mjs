import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import vm from 'node:vm';
import test from 'node:test';
import * as React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import ts from 'typescript';

const require = createRequire(import.meta.url);

test('a fresh installation can open model settings before creating its first project', () => {
  const source = readFileSync('src/App.tsx', 'utf8');
  const code = ts.transpileModule(source, { compilerOptions: {
    module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX, target: ts.ScriptTarget.ES2022,
  } }).outputText;
  const passthrough = ({ children }) => children;
  const exports = {};
  vm.runInNewContext(code, {
    exports,
    require(name) {
      if (!name.startsWith('.')) return require(name);
      if (name === './prefs') return { useT: () => (key) => key, useSplit: () => ({ width: 248 }) };
      if (name === './projects') return { readLocal: (_key, fallback) => fallback, useProjects: () => ({ current: null, projects: [], loading: false }) };
      if (name.endsWith('/Models')) return { Models: () => React.createElement('div', null, 'MODEL_SETTINGS') };
      return new Proxy({}, { get: () => passthrough });
    },
    window: { location: { hash: '#/models' } },
  });
  const html = renderToStaticMarkup(React.createElement(exports.App));
  assert.match(html, /MODEL_SETTINGS/);
  assert.match(html, /href="#\/models"/);
  assert.match(html, /href="#\/projects\/new"/);
});

test('system view labels keep the useful part of paths without depending on a checkout name', () => {
  const html = readFileSync(new URL('../../server/mars_app/sysview/flow.html', import.meta.url), 'utf8');
  const script = html.match(/<script>([\s\S]+?)<\/script>/)[1];
  new vm.Script(script);
  const label = vm.runInNewContext('(' + script.match(/function short\(path\)\{[\s\S]+?\n\}/)[0] + ')');
  assert.equal(label('/tmp/my project/runs/r1/step1/input.json'), '…/runs/r1/step1/input.json');
  assert.equal(label('D:\\work\\lab\\context\\notes.md'), '…/context/notes.md');
  assert.equal(label('\\\\host\\share\\topic\\evidence.csv'), '…/evidence.csv');
  assert.equal(label('/tmp/new checkout/mars-core/prompts/card.md'), '…/mars-core/prompts/card.md');
  assert.equal(label('context/notes.md'), 'context/notes.md');
  assert.equal(label('https://example.org/paper'), 'https://example.org/paper');
  assert.equal(label(''), '');
});
