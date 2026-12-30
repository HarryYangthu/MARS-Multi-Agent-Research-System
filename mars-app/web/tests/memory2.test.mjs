import assert from "node:assert/strict";
import test from "node:test";
import { harness, nodes } from "./renderHarness.mjs";

test("memory scope includes the selected context project", () => {
  const { memoryScope } = harness().load("projectSetup.ts");
  assert.equal(memoryScope({ format: "context", path: "topic", project: "study" }), "topic / study");
  assert.equal(memoryScope({ path: "bank/export" }), "bank/export");
  assert.equal(memoryScope(null), undefined);
});

const item = {
  id: "R1",
  object_id: "E1",
  direction: "encoder",
  card: "Synthetic card",
  card_en: "Synthetic card",
  evaluation_count: 1,
  completion: { status: "completed" },
  conclusion: { category: "inconclusive", text: "", scope: "", caveats: [] },
};
const field = (view, type, value) =>
  nodes(view.tree).find(
    (node) => node.type === type && node.props.value === value,
  );

test("conclusion editor requires a scoped negative and saves actor reason and caveats", async () => {
  for (const lang of ["zh", "en"]) {
    const calls = [];
    const h = harness({
      lang,
      workbench: {
        correctMemory: async (...args) => {
          calls.push(args);
          return { ...item, id: "R2" };
        },
      },
    });
    const view = await h.mount(
      h.load("components/ExperimentMemory.tsx").ConclusionEditor,
      { item, onSaved: () => {} },
    );
    field(view, "select", "inconclusive").props.onChange({
      target: { value: "refuted" },
    });
    await view.update();
    assert.ok(
      nodes(view.tree).some(
        (node) => node.type === "textarea" && node.props.required,
      ),
    );
    const reason = nodes(view.tree).find((node) => node.type === "input");
    reason.props.onChange({ target: { value: "Human review" } });
    const textareas = nodes(view.tree).filter(
      (node) => node.type === "textarea",
    );
    textareas[0].props.onChange({ target: { value: "Fails here" } });
    textareas[1].props.onChange({ target: { value: "50 steps, set-a" } });
    textareas[2].props.onChange({
      target: { value: "One seed\nPartial window" },
    });
    await view.update();
    const form = nodes(view.tree).find((node) => node.type === "form");
    await form.props.onSubmit({ preventDefault() {} });
    await view.update();
    assert.equal(calls.length, 1);
    assert.equal(calls[0][0], "E1");
    assert.equal(calls[0][1].scope, "50 steps, set-a");
    assert.equal(calls[0][1].caveats.join("|"), "One seed|Partial window");
    assert.equal(calls[0][2], "Human review");
    view.unmount();
  }
});

test("manifest import previews before applying and invalidates preview after edits", async () => {
  const calls = [];
  let finishPreview;
  const h = harness({
    lang: "en",
    workbench: {
      importMemory: async (manifest, dry) => {
        calls.push({ manifest, dry });
        if (dry)
          return new Promise((resolve) => {
            finishPreview = () =>
              resolve({ added: 20, skipped: 0, conflicts: 0 });
          });
        return { added: 20, skipped: 0, conflicts: 0 };
      },
    },
  });
  const view = await h.mount(h.load("components/MemoryView.tsx").MemoryImport, {
    onImported() {},
  });
  const textarea = nodes(view.tree).find((node) => node.type === "textarea");
  textarea.props.onChange({ target: { value: "version: 1\nexperiments: []" } });
  await view.update();
  let buttons = nodes(view.tree).filter((node) => node.type === "button");
  assert.equal(buttons[1].props.disabled, true);
  await buttons[0].props.onClick();
  await view.update();
  assert.ok(view.html().includes("Previewing"));
  assert.ok(
    nodes(view.tree).find((node) => node.type === "section").props["aria-busy"],
  );
  finishPreview();
  await view.update();
  buttons = nodes(view.tree).filter((node) => node.type === "button");
  assert.equal(buttons[1].props.disabled, false);
  await buttons[1].props.onClick();
  await view.update();
  assert.deepEqual(
    calls.map((call) => call.dry),
    [true, false],
  );
  assert.ok(view.html().includes("20") && view.html().includes("Added"));
  view.unmount();
});

test("parameter response values and both statistics open the originating experiment", async () => {
  const calls = [];
  const h = harness({
    lang: "en",
    workbench: {
      memorySettings: async () => ({ quotas: {} }),
      memoryRead: async (layer, options) => {
        calls.push({ layer, options });
        if (layer === "directions")
          return {
            items: [{ direction: "encoder", count: 20 }],
            next_offset: null,
          };
        if (layer === "parameters")
          return {
            rows: [
              {
                parameter: "width",
                next_value_offset: null,
                values: [
                  {
                    value: 4,
                    metric: "quality",
                    median_worse_by: -2,
                    worst_worse_by: -1,
                    experiment: "R1",
                    median_experiments: ["R2", "R3"],
                    external: true,
                  },
                ],
              },
            ],
            next_offset: null,
          };
        if (layer === "record")
          return { ...item, results: { evaluation_count: 1 } };
        if (layer === "objects")
          return { items: [], total: 0, next_offset: null };
        return { text: "Synthetic summary" };
      },
    },
  });
  const view = await h.mount(h.load("components/MemoryView.tsx").MemoryView);
  assert.ok(
    view.html().includes("Parameter responses") &&
      view.html().includes("External") &&
      view.html().includes("Direction summary"),
  );
  const row = nodes(view.tree).find(
    (node) =>
      node.type === "tr" && nodes(node).some((child) => child.type === "td"),
  );
  const buttons = nodes(row).filter((node) => node.type === "button");
  for (const button of buttons) {
    await button.props.onClick();
    await view.update();
  }
  assert.deepEqual(
    calls
      .filter((call) => call.layer === "record")
      .map((call) => call.options.id),
    ["R1", "R2", "R3", "R1"],
  );
  assert.ok(view.html().includes("Experiment preview"));
  nodes(view.tree).find(node => node.type === "button" && node.props.children === "Close preview").props.onClick();
  await view.update();
  assert.ok(!view.html().includes("Experiment preview"));
  view.unmount();
});

test("entry search starts at the beginning and queries the whole selected category", async () => {
  const calls = [];
  const h = harness({
    lang: "en",
    workbench: {
      memoryRead: async (layer, options) => {
        calls.push({ layer, ...options });
        return {
          items: options.text ? [{ object_id: "M2", content: "Matched entry", source: "manual" }] : [],
          total: options.text ? 1 : 25,
          offset: options.offset,
          next_offset: !options.text && options.offset === 0 ? 24 : null,
        };
      },
    },
  });
  const view = await h.mount(h.load("components/MemoryView.tsx").MemoryObjects, { onChanged() {} });
  nodes(view.tree).find(node => node.type === "button" && node.props.children === "Next page").props.onClick();
  await view.update();
  assert.equal(calls.at(-1).offset, 24);
  nodes(view.tree).find(node => node.type === "input" && node.props.type === "search").props.onChange({ target: { value: "  gain  " } });
  await view.update();
  nodes(view.tree).find(node => node.type === "form").props.onSubmit({ preventDefault() {} });
  await view.update();
  assert.deepEqual(calls.at(-1), { layer: "objects", kind: "hypothesis", offset: 0, text: "gain" });
  assert.ok(view.html().includes("Matched entry"));
  view.unmount();
});

test("hypothesis state overrides retain their reason and can return to automatic derivation", async () => {
  const calls = [];
  let hypothesis = {
    object_id: "M1",
    kind: "hypothesis",
    content: "Synthetic hypothesis",
    source: "discussion",
    status: "supported",
    status_override: null,
  };
  const h = harness({
    lang: "en",
    workbench: {
      memoryRead: async () => ({
        items: [hypothesis],
        total: 1,
        next_offset: null,
      }),
      writeMemoryObject: async (kind, payload, reason, id) => {
        calls.push({ kind, payload, reason, id });
        hypothesis = {
          ...hypothesis,
          ...payload,
          status: payload.status_override ?? "supported",
        };
        return hypothesis;
      },
    },
  });
  const view = await h.mount(
    h.load("components/MemoryView.tsx").MemoryObjects,
    { onChanged() {} },
  );
  let override = nodes(view.tree).find(
    (node) => node.props?.["aria-label"] === "Override hypothesis status",
  );
  assert.equal(override.props.value, "");
  assert.equal(override.props.disabled, true);
  nodes(view.tree)
    .filter((node) => node.type === "input")
    .at(-1)
    .props.onChange({ target: { value: "Human evidence review" } });
  await view.update();
  override = nodes(view.tree).find(
    (node) => node.props?.["aria-label"] === "Override hypothesis status",
  );
  await override.props.onChange({ target: { value: "refuted" } });
  await view.update();
  assert.ok(view.html().includes("Manually overridden"));
  assert.equal(calls[0].id, "M1");
  assert.equal(calls[0].reason, "Human evidence review");
  override = nodes(view.tree).find(
    (node) => node.props?.["aria-label"] === "Override hypothesis status",
  );
  await override.props.onChange({ target: { value: "" } });
  await view.update();
  assert.equal(calls[1].payload.status_override, null);
  assert.ok(!view.html().includes("Manually overridden"));
  view.unmount();
});

test("global and direction summaries show human labels, scope and source-linked values", async () => {
  const calls = [];
  const h = harness({ lang: "en" });
  const summary = {
    text: "Internal R01234567890123456789012345678901",
    count: 20,
    direction_count: 2,
    external_count: 5,
    counts: { category: { refuted: 1, supported: 19 } },
    best: [
      {
        metric: "quality",
        value: 2,
        experiment: "Rbest",
        external: true,
        conditions_text_en: "50 steps",
      },
    ],
    metrics: [
      {
        metric: "quality",
        median: 3,
        conditions_text_en: "50 steps",
        min: { value: 2, experiment: "Rmin" },
        max: { value: 4, experiment: "Rmax" },
      },
    ],
    conclusions: [
      {
        experiment: "Rnegative",
        external: true,
        conclusion: {
          category: "refuted",
          text: "Fails in this scope",
          scope: "50 steps, set-a",
          caveats: "One seed only",
        },
      },
    ],
  };
  const view = await h.mount(
    h.load("components/MemoryView.tsx").MemorySummary,
    { summary, onOpen: (id) => calls.push(id) },
  );
  assert.ok(
    view.html().includes("Best observation") &&
      view.html().includes("External"),
  );
  assert.ok(
    view.html().includes("50 steps, set-a") &&
      view.html().includes("One seed only"),
  );
  assert.ok(!view.html().includes("R01234567890123456789012345678901"));
  for (const button of nodes(view.tree).filter(
    (node) => node.type === "button",
  ))
    await button.props.onClick();
  assert.deepEqual(calls, ["Rbest", "Rmin", "Rmax", "Rnegative"]);
  view.unmount();
});

test("the library refresh control reloads the memory view", async () => {
  const h = harness({ lang: "en", api: { artifacts: async () => [] } });
  const view = await h.mount(h.load("pages/Files.tsx").Files);
  const memoryTab = nodes(view.tree).find(
    (node) => node.type === "button" && node.props.children === "Memory",
  );
  assert.ok(memoryTab);
  memoryTab.props.onClick();
  await view.update();
  const before = nodes(view.tree).find(
    (node) => node.type?.name === "MemoryView",
  );
  assert.ok(before);
  const refresh = nodes(view.tree).find(
    (node) => node.type === "button" && node.props.children === "Refresh",
  );
  refresh.props.onClick();
  await view.update();
  const after = nodes(view.tree).find(
    (node) => node.type?.name === "MemoryView",
  );
  assert.notEqual(after.key, before.key);
  view.unmount();
});

test("an empty memory library finishes loading without an empty direction placeholder", async () => {
  const h = harness({
    lang: "en",
    workbench: {
      memorySettings: async () => ({ quotas: {} }),
      memoryObjects: async () => ({ items: [], total: 0, next_offset: null }),
      memoryRead: async (layer) =>
        layer === "directions"
          ? { items: [], total: 0, next_offset: null }
          : { text: "", count: 0, counts: { category: {} } },
    },
  });
  const view = await h.mount(h.load("components/MemoryView.tsx").MemoryView);
  const html = view.html();
  const [summary] = html.match(/<section class="card stack memory-summary-panel">.*?<\/section>/s);
  assert.ok(summary.includes("Global summary"));
  assert.ok(!summary.includes("Loading"));
  assert.ok(html.includes("No research directions available"));
  assert.ok(!html.includes("Direction summary"));
  view.unmount();
});
