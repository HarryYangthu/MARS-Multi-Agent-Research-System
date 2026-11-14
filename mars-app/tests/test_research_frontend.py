"""The installed TypeScript compiler checks approval placement in the existing research flow."""
import subprocess
from pathlib import Path

import pytest


def test_all_approval_nodes_and_legacy_runs_have_the_correct_flow_step():
    web = Path(__file__).resolve().parents[1] / 'web'
    if not (web / 'node_modules/typescript').is_dir():
        pytest.skip('npm ci is needed for the TypeScript flow test')
    script = r'''
const fs = require('fs');
const ts = require('typescript');
const vm = require('vm');
const assert = require('node:assert/strict');
const source = fs.readFileSync('src/components/RsiFlow.tsx', 'utf8');
const output = ts.transpileModule(source, {compilerOptions: {module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX}}).outputText;
const payload = {exports: {}};
vm.runInNewContext(ts.transpileModule(fs.readFileSync('src/payload.ts', 'utf8'), {compilerOptions: {module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022}}).outputText, payload);
const context = {exports: {}, require: (name) => name === '../payload' ? payload.exports : name === '../prefs' ? {useT: () => (value) => value} : require(name)};
vm.runInNewContext(output, context);
const current = context.exports.currentStep;
for (const kind of ['rsi', 'refine']) {
 const run = {kind, phase: 'awaiting_approval', step1: [], routes: []};
 const expected = kind === 'rsi' ? {contract: 0, proposals: 4, verify: 6, conclusion: 7} : {contract: 0, proposals: 3, verify: 5, conclusion: 6};
 for (const [node, index] of Object.entries(expected)) {
  assert.equal(current({...run, pending_node: {kind: node}}).index, index);
 }
 assert.equal(current(run).index, expected.proposals);
 assert.equal(current({...run, phase: 'finished'}).finished, true);
}
const panel = ts.transpileModule(fs.readFileSync('src/components/ResearchPanel.tsx', 'utf8'),
 {compilerOptions: {module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX}}).outputText;
const panelContext = {exports: {}, require: (name) => name.startsWith('.') ? {} : require(name)};
vm.runInNewContext(panel, panelContext);
const parseBudget = panelContext.exports.parseResearchBudget;
assert.deepEqual(JSON.parse(JSON.stringify(parseBudget('hours = 24, tokens=null'))), {hours: 24, tokens: null});
for (const invalid of ['tokens=oops', 'hours=', 'tokens=100=oops', 'hours=Infinity', '']) {
 assert.throws(() => parseBudget(invalid));
}
const form = ts.transpileModule(fs.readFileSync('src/components/ResearchContract.tsx', 'utf8'),
 {compilerOptions: {module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX}}).outputText;
const formContext = {exports: {}, require: panelContext.require};
vm.runInNewContext(form, formContext);
const budgetValue = formContext.exports.researchBudgetValue;
assert.equal(budgetValue({max_iterations_per_route: 6}, 'max_rounds'), 6);
assert.equal(budgetValue({max_rounds: 4, max_iterations_per_route: 6}, 'max_rounds'), 4);
assert.equal(budgetValue({}, 'max_families'), 8);
assert.equal(budgetValue({max_families: 11}, 'max_families'), 11);
'''
    result = subprocess.run(['node', '-e', script], cwd=web, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
