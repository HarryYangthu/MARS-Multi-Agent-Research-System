import assert from 'node:assert/strict';
import test from 'node:test';
import { harness, visibleText } from './renderHarness.mjs';

test('historical verification without a recorded verdict displays an unknown verdict', async () => {
  for (const lang of ['zh', 'en']) {
    const job = {
      id: 'legacy', title: 'Saved verification', stage: 'done', state: 'completed', running: false,
      datasets: [], steps: 0, seed: 1, parent: 'mars/base', implementation: null,
      results: {}, comparison: {
        metrics: { primary: 'score', fields: {} }, datasets: {}, check_gates: {}, all_ok: null, full_budget: true,
      },
    };
    const h = harness({ lang, api: { verify: async () => job } });
    const view = await h.mount(h.load('pages/Verify.tsx').VerifyView, { id: 'legacy' });
    const text = visibleText(view.html());
    assert.ok(!text.includes(h.t('有门槛未满足')));
    assert.ok(!text.includes(h.t('所有门槛都满足')));
    assert.ok(text.includes('—'));
  }
});

test('incomparable measurements show the comparison error in both languages', async () => {
  for (const lang of ['zh', 'en']) {
    const job = {
      id: 'legacy', title: 'Saved verification', stage: 'done', state: 'completed', running: false,
      datasets: [], steps: 0, seed: 1, parent: 'mars/base', implementation: null,
      results: {}, comparison: {
        metrics: { primary: 'score', fields: {} }, datasets: {}, check_gates: {}, all_ok: null,
        full_budget: true, error: 'Conditions differ',
      },
    };
    const h = harness({ lang, api: { verify: async () => job } });
    const view = await h.mount(h.load('pages/Verify.tsx').VerifyView, { id: 'legacy' });
    assert.ok(visibleText(view.html()).includes(h.t('评测条件尚未核对一致')));
  }
});
