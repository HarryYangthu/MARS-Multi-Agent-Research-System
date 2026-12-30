import test from 'node:test';
import assert from 'node:assert/strict';
import { harness, nodes } from './renderHarness.mjs';

const research = {root:'/lab', configured:true, exists:true,
  topics:[{name:'Audio', scopes:['Fixed','Other']}, {name:'Optics', scopes:['Fixed']}]};
const project = (id, topic='Audio') => ({
  id, name:'Project ' + id, path:'/lab/' + topic + '/projects/' + id,
  config:{datasets:[]}, placement:{root:'/lab',topic,scope:'Fixed'},
});
const projects = [project('a'), project('b'), project('c','Optics'),
  {...project('demo'), demo:true}, {...project('unknown'), missing:true}, {...project('loose'),placement:undefined}];

test('topic navigation keeps two projects with one knowledge layer separate and scopes new drafts', async () => {
  const h = harness({research,projects});
  const {ResearchOverview, topicProjects, topicHref} = h.load('pages/ResearchOverview.tsx');
  assert.equal(topicProjects(projects, research, 'Audio','Common').length,2);
  assert.equal(topicProjects(projects, research, 'Audio','Other').length,0);
  assert.equal(topicHref('Space & time','Common',true),'#/topics/Space%20%26%20time?scope=Common&start=1');
  const view = await h.mount(ResearchOverview,{topic:'Audio', start:true});
  assert.match(view.html(),/Project a/);
  assert.match(view.html(),/Project b/);
  assert.doesNotMatch(view.html(),/Project (c|demo|unknown|loose)/);
  assert.match(view.html(),/research\/new\?project=b/);
  assert.match(view.html(),/未关联项目/);
  assert.equal(h.load('api.ts').studyHref({id:'a/b',draft:true},'new project'),'#/research/new/a%2Fb?project=new%20project');
});

test('history follows unique original folders only, never duplicate display titles or shared layer names', async () => {
  const entries = [{id:'snapshot',project:'a',run_id:'run',title:'Existing task',status:'已结题',updated:'2026-01-03'}];
  const h = harness({projects, current:projects[0], research:{...research,history:{connected:1}}, api:{history:async()=>entries}});
  const {ProjectHistory,historyByProject} = h.load('components/ProjectHistory.tsx');
  assert.equal(historyByProject([...projects,project('a','Optics')],entries).size,0);
  assert.equal(historyByProject(projects,[{project:'Project a'},{project:'Fixed'}]).size,0);
  const page = await h.mount(ProjectHistory,{});
  assert.match(page.html(),/#\/history\/snapshot\?from=a/);
  assert.doesNotMatch(page.html(),/删除|审批|启动/);
});

test('review details separate final objections from pre-revision issues and preserve absent scores', async () => {
  const h = harness();
  const {ReviewDetails} = h.load('components/ReviewTrace.tsx');
  const page = await h.mount(ReviewDetails,{item:{revision_status:'revised',fatal_verdicts:['resolved','test'],
    ranking_status:'default_order',evidence_ids:['ref.2']}});
  assert.match(page.html(),/已修订/);
  assert.match(page.html(),/已解决.*待实验验证/);
  assert.match(page.html(),/缺少有效评分/);
  assert.match(page.html(),/ref.2/);
  await page.update({item:{}});
  assert.equal(page.html(),'');
});

test('recorded tuning distinguishes proposed and rejected changes, actual selection and measurements', async () => {
  const h = harness();
  const {TuningDetails} = h.load('components/TuningDetails.tsx');
  const impl = {context:{mode:'optimize', optimizable:{planned:[{name:'rate',initial:0,values:[0.1]}], after_step:0},
    discovery:{rejected:{rate:'no verified assignment'}}}, selection:{variable:'weight',phase:'after_probe',value:0}, ok:true};
  const view = await h.mount(TuningDetails,{record:{implementation:impl,evidence:{training:{attempts:[
    {steps:100,datasets:{A:{metrics:{loss:0.031}}}}]}}}});
  assert.match(view.html(),/模型提出的变量/);
  assert.match(view.html(),/rate.*核验未通过.*no verified assignment/);
  assert.match(view.html(),/weight = 0.*短测后生效/);
  assert.match(view.html(),/loss = 0.031/);
  await view.update({record:{}});
  assert.equal(view.html(),'');
});

test('archive diagram is tied to the same snapshot and offers no live control', async () => {
  const h = harness();
  const reader = h.load('historyReader.ts').historyReader('snapshot');
  const {HistoryWorkbench} = h.load('pages/HistoryPage.tsx');
  const view = await h.mount(HistoryWorkbench,{reader,study:{},run:{id:'one',step1:[],routes:[],kind:'rsi',state:'stopped'}});
  const tab = nodes(view.tree).find(n=>n.type==='button' && n.props.children==='系统视图');
  tab.props.onClick();
  await view.update();
  const iframe = nodes(view.tree).find(n=>n.type==='iframe');
  assert.equal(iframe.props.src,'/api/sysview/page?run=one&project=snapshot&history=snapshot');
  assert.doesNotMatch(view.html(),/中断运行|Debug/);
});
