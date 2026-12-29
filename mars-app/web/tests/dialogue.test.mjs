import assert from 'node:assert/strict';
import test from 'node:test';
import { harness, nodes, visibleText } from './renderHarness.mjs';

const button = (view, label) => nodes(view.tree).find((n) => n.type === 'button' && [n.props.children].flat().includes(label));
const input = (view) => nodes(view.tree).find((n) => n.type === 'input' && n.props['aria-label'] === '输入指令');
const submit = (view) => nodes(view.tree).find((n) => n.type === 'form').props.onSubmit({ preventDefault() {} });

test('a research idea opens a discussion in the dialogue and its editable minutes request a start suggestion without confirmation', async () => {
  const calls = [];
  const state = (extra = {}) => ({ id: 'discussion-1', status: 'open', turns: [{ text: 'Reduce cost', response: { action: 'answer', args: { text: 'Which limit applies?' } } }], ...extra });
  const minutes = { goals_constraints: ['Regression within 1 dB'], hypotheses: [], directions: [], refuted_directions: [], search_space: [], ablation_plan: [], open_questions: [] };
  const contract = { job_id: 'job-1', action: 'research', args: { objective: 'Reduce cost', targets: { gates: [] } } };
  const h = harness({ api: {
    discussionCurrent: async () => null,
    leaveDiscussion: async (id) => { calls.push(['leave', id]); return state(); },
    discussionRead: async (id) => { calls.push(['read', id]); return state(); },
    discussionTurn: async (text, id) => { calls.push(['turn', text, id]); return state({ turns: [...state().turns, { text, response: { action: 'answer', args: { text: 'Understood.', ready: true } } }] }); },
    draftMinutes: async (id) => { calls.push(['draft', id]); return state({ minutes, status: 'draft' }); },
    confirmMinutes: async (id, value, sections) => { calls.push(['confirm', id, sections.length]); return state({ minutes: value, status: 'confirmed' }); },
    commands: { issue: async (text, context) => { calls.push(['issue', text, context.page, context.minutes_preview?.id]);
      return context.page === 'new-research' ? { ...contract, args: { ...contract.args, discussion_id: context.minutes_preview.id } } : { job_id: 'job-0', action: 'answer', args: { text: 'Which limit applies?', discuss: true, discussion_id: 'discussion-1' } }; }, history: async () => [] },
  }, workbench: { job: async () => ({ id: 'job-1', state: 'awaiting_approval', kind: 'tool', params: {}, completed_steps: [], current_step: 'confirm', error: null }) } });
  const view = await h.mount(h.load('components/CommandBar.tsx').CommandBar, { page: 'list' });
  assert.equal(button(view, '讨论新研究'), undefined, 'there is no mode to choose first');
  const say = async (text) => { input(view).props.onChange({ target: { value: text } }); await view.update(); await submit(view); await view.update(); await view.update(); };
  await say('Reduce cost');
  assert.deepEqual(calls, [['issue', 'Reduce cost', 'list', undefined], ['read', 'discussion-1']]);
  assert.ok(visibleText(view.html()).includes('Which limit applies?'));
  assert.equal(input(view).props.placeholder, '和主控讨论这次研究');
  await say('Within 1 dB, go ahead');
  assert.deepEqual(calls.slice(2), [['turn', 'Within 1 dB, go ahead', 'discussion-1'], ['draft', 'discussion-1']], 'saying it is clear drafts the minutes');
  calls.length = 1;
  assert.ok(visibleText(view.html()).includes('Regression within 1 dB'));
  const confirmButton = () => button(view, '生成启动建议');
  assert.equal(button(view, '全选'), undefined, 'there is nothing to tick');
  assert.equal(confirmButton().props.disabled, false);
  await confirmButton().props.onClick(); await view.update(); await view.update();
  assert.deepEqual(calls.slice(1), [['issue', '根据当前纪要建议研究起点和理由，等我点 Start。', 'new-research', 'discussion-1']]);
  const summary = () => nodes(view.tree).find((n) => n.type?.name === 'ContractSummary');
  assert.equal(summary().props.contract.discussion_id, 'discussion-1');
  assert.equal(nodes(view.tree).find((n) => n.type?.name === 'ContractCard'), undefined, 'the draft is a summary until the user asks to edit');
  button(view, '修改约定').props.onClick(); await view.update();
  assert.equal(nodes(view.tree).find((n) => n.type?.name === 'ContractCard').props.contract.discussion_id, 'discussion-1');
  assert.equal(input(view).props.placeholder, '和主控讨论这次研究');
  assert.ok(button(view, 'Start'));
});

test('overview commands default to research and can switch research without a pending-task banner', async () => {
  const runs = [{ id: 'study-1', state: 'waiting_approval' }, { id: 'study-2', state: 'running' }];
  const contexts = [];
  const h = harness({ api: { commands: { history: async () => [], issue: async (_, ctx) => {
    contexts.push(ctx); return { job_id: 'j', action: 'answer', args: { text: 'ok' } };
  } } } });
  const view = await h.mount(h.load('components/CommandBar.tsx').CommandBar, { page: 'list', runs });
  const target = () => nodes(view.tree).find(n => n.props?.className === 'dialogue-target');
  assert.equal(target().props.value, 'study-2');
  assert.ok(!view.html().includes('件待你处理'));
  target().props.onChange({ target: { value: 'study-1' } }); await view.update();
  input(view).props.onChange({ target: { value: 'Progress?' } }); await view.update(); await submit(view); await view.update();
  assert.deepEqual(contexts.map(c => [c.page, c.object]), [['run', 'study-1']]);
});

test('earlier instructions are shown as a conversation and the target follows the page until switched to the project', async () => {
  const contexts = [];
  const earlier = { id: 'job-0', state: 'completed', kind: 'tool', params: {}, error: null, completed_steps: [], current_step: null,
    command: { text: 'Earlier question', confirmed: true }, result: { action: 'answer', args: { text: 'Earlier answer', experiments: [] } } };
  const h = harness({ api: { commands: { history: async () => [earlier], issue: async (_text, context) => { contexts.push(context); return { job_id: 'job-1', action: 'answer', args: { text: 'Now', experiments: [] } }; } } },
    workbench: { job: async () => ({ id: 'job-1', state: 'completed', kind: 'tool', params: {}, completed_steps: [], current_step: null, error: null }) } });
  const view = await h.mount(h.load('components/CommandBar.tsx').CommandBar, { page: 'run', objectId: 'study-1' });
  const ask = async () => { input(view).props.onChange({ target: { value: 'Where is it' } }); await view.update(); await submit(view); await view.update(); await view.update(); };
  await ask();
  const text = visibleText(view.html());
  assert.ok(text.indexOf('Earlier question') < text.indexOf('Earlier answer') && text.indexOf('Earlier answer') < text.indexOf('Now'));
  nodes(view.tree).find((n) => n.props?.className === 'dialogue-target').props.onChange({ target: { value: '' } }); await view.update();
  await ask();
  assert.deepEqual(contexts.map((c) => [c.page, c.object]), [['run', 'study-1'], ['list', undefined]]);
});

test('dialogue history reads the discussion frozen in the selected study', async () => {
  const runs = ['a', 'b'].map(id => ({ id, title: id, state: 'finished', discussion_id: 'discussion-' + id }));
  const h = harness({ api: { commands: { history: async () => [] } } });
  const view = await h.mount(h.load('components/CommandBar.tsx').CommandBar, { page: 'run', objectId: 'a', run: runs[0], runs });
  button(view, '对话记录').props.onClick(); await view.update();
  const original = () => nodes(view.tree).find(node => node.type?.name === 'Discussion' && node.props.readOnly);
  assert.equal(original().props.id, 'discussion-a');
  nodes(view.tree).find(node => node.props?.className === 'dialogue-target').props.onChange({ target: { value: 'b' } });
  await view.update();
  assert.equal(original().props.id, 'discussion-b');
});

test('a stop instruction shows what, which research and the consequence, and runs only on confirmation', async () => {
  const confirmedJobs = [];
  const control = { job_id: 'job-9', action: 'control', args: { operation: 'pause_route', run_id: 'study-1', route: 'B' },
    control: { operation: 'pause_route', run_id: 'study-1', run_title: 'Study one', route: 'B' } };
  const h = harness({ api: { commands: { history: async () => [], issue: async () => control, confirm: async (id, body) => { confirmedJobs.push([id, body]); return {}; } } },
    workbench: { job: async () => ({ id: 'job-9', state: 'awaiting_approval', kind: 'tool', params: {}, completed_steps: [], current_step: 'confirm', error: null }) } });
  const view = await h.mount(h.load('components/CommandBar.tsx').CommandBar, { page: 'run', objectId: 'study-1' });
  input(view).props.onChange({ target: { value: 'Pause route B' } }); await view.update(); await submit(view); await view.update(); await view.update();
  const text = visibleText(view.html());
  assert.ok(text.includes('暂停路线 B') && text.includes('Study one') && text.includes('其他路线继续'));
  assert.deepEqual(confirmedJobs, []);
  const card = () => nodes(view.tree).find((n) => n.type?.name === 'ControlConfirmation');
  await card().props.onConfirm(); await view.update(); await view.update();
  assert.equal(JSON.stringify(confirmedJobs), JSON.stringify([['job-9', {}]]));
  assert.ok(visibleText(view.html()).includes('已执行') && !card());
});

test('a new conversation draws a divider at the point where earlier turns stop being sent', async () => {
  const turn = (id, at) => ({ id, created_at: at, state: 'completed', kind: 'tool', params: {}, error: null, completed_steps: [], current_step: null,
    command: { text: `Question ${id}`, confirmed: true }, result: { action: 'answer', args: { text: `Answer ${id}`, experiments: [] } } });
  let started = 20; let fresh = 0;
  const h = harness({ api: { commands: { history: async () => [turn('b', 30), turn('a', 10)], conversation: async () => ({ started }), newConversation: async () => { fresh += 1; started = 40; return { started }; } } } });
  const view = await h.mount(h.load('components/CommandBar.tsx').CommandBar, { page: 'list' });
  button(view, '对话记录').props.onClick(); await view.update(); await view.update();
  const order = () => { const text = visibleText(view.html()); return ['Answer a', '以上内容不再带给主控', 'Answer b'].map((part) => text.indexOf(part)); };
  let [a, line, b] = order();
  assert.ok(a >= 0 && a < line && line < b, 'the divider sits between the two conversations');
  button(view, '新对话').props.onClick(); await view.update(); await view.update();
  [a, line, b] = order();
  assert.equal(fresh, 1);
  assert.ok(b < line, 'after starting again both earlier turns are above the divider');
});

test('drafted minutes can be changed and trimmed line by line before one confirmation', async () => {
  const h = harness({});
  const { MinutesReview, useMinutes } = h.load('components/Discussion.tsx');
  const source = { goals_constraints: ['Within 1 dB'], hypotheses: [{ content: 'Two paths add up', basis: 'measured' }], directions: [{ content: 'Search P and J', basis: 'P=2 passed' }, { content: 'Drop me', basis: '' }], refuted_directions: [], search_space: [], ablation_plan: [], open_questions: [] };
  let review;
  const Host = () => { review = useMinutes(source); return MinutesReview({ minutes: review.value, editing: review.editing, onEditing: review.setEditing, onChange: review.setValue, busy: false, confirmed: false }); };
  const view = await h.mount(Host, {});
  const text = () => visibleText(view.html());
  assert.ok(text().includes('确认后作为提案进入辩论') && text().includes('确认后写进实验记忆'));
  assert.equal(nodes(view.tree).filter((n) => n.type === 'input' && n.props.type === 'checkbox').length, 0);
  const row = (label) => nodes(view.tree).filter((n) => n.type === 'button' && [n.props.children].flat().includes(label));
  row('删')[2].props.onClick(); await view.update();
  assert.ok(!text().includes('Drop me'));
  row('改')[1].props.onClick(); await view.update();
  nodes(view.tree).find((n) => n.type === 'textarea').props.onChange({ target: { value: 'Search P only' } }); await view.update();
  assert.equal(JSON.stringify(review.cleaned().directions), JSON.stringify([{ content: 'Search P only', basis: 'P=2 passed' }]));
  assert.equal(JSON.stringify(review.cleaned().hypotheses), JSON.stringify(source.hypotheses));
  assert.equal(review.sections.length, 7);
});

test('one Start submits the visible draft minutes and paper count without asking for a suggestion', async () => {
  const id = 'research-test', calls = [];
  const h = harness({ localValues: { ['mars.external-papers.copy.' + id]: 5 }, api: {
    declaration: async () => ({ datasets: [], external_research: true }),
    executionEnvironments: async () => ({ options: [{ id: 'local', configured: true }] }),
    discussionCurrent: async () => ({ id: 'discussion-test', status: 'draft', turns: [],
      transcript_digest: 'latest', minutes: { goals_constraints: ['Keep throughput fixed'], open_questions: [] } }),
    startStudyDraft: async (name, data) => { calls.push([name, data]); return { run_id: name }; },
    commands: { history: async () => [], conversation: async () => ({started: 0}),
      issue: async () => assert.fail('Starting should not issue a director instruction') },
  }});
  const view = await h.mount(h.load('components/CommandBar.tsx').CommandBar, { page: 'research-new', objectId: id, runs: [] });
  const start = button(view, 'Start · 启动研究');
  assert.equal(start.props.disabled, false);
  await start.props.onClick(); await view.update();
  assert.equal(calls.length, 1);
  const [name, data] = calls[0];
  assert.equal(name, id);
  assert.equal(data.external_papers, 5);
  assert.equal(data.transcript_digest, 'latest');
  assert.deepEqual(Array.from(data.minutes.goals_constraints), ['Keep throughput fixed']);
});
