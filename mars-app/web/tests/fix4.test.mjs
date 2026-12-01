import assert from 'node:assert/strict';
import test from 'node:test';
import { readFile, writeFile, mkdir } from 'node:fs/promises';
import { harness, nodes, visibleText } from './renderHarness.mjs';
const runId='20260101-123456-research', jobId='job-20260101-123457-abcdef123456', eid='a123456789abcdef0123456789abcdef';
const goal={key:'loss',label:'误差',dataset:'set-a',baseline:.03386,value:.001079,acceptable:.008,expected:.002,better:'lower',change_percent:-96.81};
const candidate={id:runId+'-F2-i1',family:'F2',stage:'confirm',card:'Measured result',details:{},display:{label:'F2 · 第 1 轮',label_en:'F2 · Round 1',objectives:[goal],constraints:[{key:'build.size',label:'规模',values:[4],max:4}]}};
const run={id:runId,title:'Measured research',started:'2026-01-01 12:34:56',kind:'rsi',task_id:jobId,task_state:'completed',state:'finished',alerts:[],routes:[],frontier_view:[candidate],frontier:[candidate],goal_progress:[goal],result_summary:'误差(set-a) 0.03386 → 0.001079，↓97%',result_level:'expected',contract:{title:'Measured research',targets:{gates:[]},budget:{}},metrics:{primary:'loss',fields:{loss:{label:'误差'}}},step1:[],datasets:['set-a'],controls:{},has_report:true};
const columns=Object.fromEntries([['id','实验','Experiment'],['source','来源','Source'],['dataset','数据集','Dataset'],['seed','种子','Seed'],['budget.steps','评测步数','Evaluation steps'],['metrics.loss','误差','Error'],['status','状态','Status'],['created','时间','Time']].map(([key,zh,en])=>[key,{zh,en}]));
const row={id:eid,source:'research',dataset:'set-a',seed:1,budget:{steps:2000},metrics:{loss:.0010789661306},status:'completed',created:12345,task_id:jobId,candidate_id:candidate.id,details:{},checks:{},display:{short_id:eid.slice(0,8),label:eid.slice(0,8)+' · set-a',candidate:{zh:'F2 · 第 1 轮',en:'F2 · Round 1'},metrics:'误差 0.001079',columns,cells:{status:{zh:'完成',en:'Completed'},source:{zh:'自主研究',en:'Research'},'metrics.loss':'0.001079'}}};
const task={id:jobId,kind:'research',title:run.title,kind_label:{zh:'自主研究',en:'Research'},duration_seconds:2800,result_summary:run.result_summary,result_level:'expected',state:'completed',params:{run_id:runId},completed_steps:['step1','finish'],current_step:'finish',error:null};
const fixture={runs:[run],jobs:{tasks:[task],core:[],app:[],recent:[],usage:{},max_parallel:1},experiments:[row],declaration:{metrics:run.metrics,columns},figures:[],artifacts:[],candidates:[],detail:run};
const failedStudy={spec:{title:'',target:{label:'Measured candidate'},datasets:['set-a'],steps:2000,seed:1,n_trials:1,metric:'loss',direction:'minimize'},state:'interrupted',running:false,error:'RuntimeError: study failed',reference:{value:null,error:'ValueError: reference failed'},best:null,best_gain:null,counts:{complete:0,fail:1,running:0},trials:[{number:0,state:'fail',params:{learning_rate:.0123456789},value:null,error:'ValueError: learning_rate invalid',seconds:1,datasets:{'set-a':{executed_on:'local'}}}]};
const failedVerify={id:jobId,run_id:runId,title:'Measured verification',state:'interrupted',stage:'interrupted',running:false,error:'RuntimeError: ValueError: learning_rate missing',datasets:['set-a'],steps:2000,seed:1,parent:'candidate-'+eid,implementation:{ok:true,branch:jobId+'-branch',commit:'c'.repeat(40),changed_files:[],checks:{},gates:[],turns:[{turn:0,status:'completed'},{turn:1,status:'timeout'}]},comparison:{datasets:{},metrics:{fields:{}}}};
async function data(){
 if(!process.env.MARS_UI_EVIDENCE)return fixture;
 const get=(name)=>readFile(process.env.MARS_UI_EVIDENCE+'/'+name+'.json','utf8').then(JSON.parse);
 const [runs,jobs,experiments,declaration,figures,artifacts,candidates]=await Promise.all(['runs','jobs','experiments','declaration','figures','artifacts','archive-candidates'].map(get));
 const target=runs.find(r=>r.result_level==='expected'&&r.goal_progress?.length)??runs[0];
 return {runs,jobs,experiments,declaration,figures,artifacts,candidates,detail:await get('run-'+target.id)};
}
function clients(d){
 const api={runs:async()=>d.runs,run:async()=>d.detail,jobs:async()=>d.jobs,declaration:async()=>d.declaration,jobSettings:async()=>({auto_resume:false}),doctorReport:async()=>null,artifacts:async()=>d.artifacts,skills:async()=>[],insights:async()=>[],hpoList:async()=>[],hpo:async()=>failedStudy,verifyList:async()=>[failedVerify],verify:async()=>failedVerify,templates:async()=>[],hpoMeta:async()=>({search_space:{datasets:['set-a'],keys:[]},baseline_dir:'/baseline',candidates:[]}),artifactUrl:()=>'',exportUrl:()=>'',report:async()=>'',streamUrl:()=>'',calls:async()=>[]};
 const workbench={experiments:async()=>d.experiments,candidates:async()=>d.candidates,figures:async()=>d.figures,job:async()=>d.jobs.tasks[0],manifest:async()=>({series:[]}),prepare:async()=>({title:'Measured',series:[]})};
 return {api,workbench,reports:{list:async()=>[],templates:async()=>[]}};
}
test('changed pages render human-facing text in both languages',async()=>{
 const d=await data();
 const cases=[['pages/RunList.tsx','RunList',{runs:d.runs,error:''}],['pages/RunList.tsx','ResearchList',{runs:d.runs,error:''}],['pages/Experiments.tsx','Experiments',{}],['pages/Figures.tsx','Figures',{runs:d.runs}],['pages/Figures.tsx','FigureForm',{onSave(){}}],['components/ResearchPanel.tsx','ResearchPanel',{run:d.detail,refresh(){}}],['pages/RunView.tsx','RunView',{id:d.detail.id}],['App.tsx','Sidebar',{route:{page:'list'},runs:d.runs}],['App.tsx','SettingsHome',{}],['components/TaskFrame.tsx','TaskFrame',{id:d.jobs.tasks[0].id}],['components/Insights.tsx','InsightEditor',{item:{id:'I1',body:'Measured evidence',scope:'*',status:'valid',conditions:'b'.repeat(64),source:'model',evidence:[]},onSave(){}}],['pages/Reports.tsx','Reports',{}],['pages/Files.tsx','Files',{}],['pages/Compute.tsx','Compute',{}],['pages/Batch.tsx','Batch',{}],['pages/Hpo.tsx','HpoList',{}],['pages/Verify.tsx','VerifyList',{}]];
 cases.push(['pages/Hpo.tsx','HpoView',{id:jobId}],['pages/Verify.tsx','VerifyView',{id:jobId}]);
 for(const lang of ['zh','en'])for(const [path,name,props]of cases){
  const h=harness({lang,...clients(d)}), mounted=await h.mount(h.load(path)[name],props),html=mounted.html(),text=visibleText(html),context=lang+'/'+name;
  assert.ok(html.length>20,context);
  assert.doesNotMatch(text,/job-\d{8}-\d{6}-[a-f0-9]+|\d{8}-\d{6}-research|\b[a-f0-9]{32,64}\b|\bmetrics\.[\w.]+|\b(?:true|false|not_reached|awaiting_approval)\b|\b(?:RuntimeError|ValueError):|\d+\.\d{7,}/,context+': '+text.slice(0,900));
  if(name==='HpoView')assert.doesNotMatch(text,/\b(?:local|remote)\b/,context);
  if(name==='VerifyView')assert.doesNotMatch(text,/\b(?:completed|timeout)\b/,context);
  if(name==='ResearchPanel'){assert.ok(!text.includes(h.t('关键节点审批')),context);assert.ok(text.includes('≤'),context);}
  if(name==='FigureForm'){assert.ok(text.includes(d.experiments[0].id.slice(0,8)),context);assert.ok(text.includes(d.experiments[0].dataset),context);}
  if(process.env.MARS_UI_EVIDENCE){const root=process.env.MARS_UI_EVIDENCE+'/html';await mkdir(root,{recursive:true});await writeFile(`${root}/${lang}-${name}.html`,html);await writeFile(`${root}/${lang}-${name}.txt`,text);}
 }
});
test('nested command failures remove exception classes and retain variable names',async()=>{
 for(const lang of ['zh','en']){
  const h=harness({lang,...clients(fixture)}),mounted=await h.mount(h.load('components/CommandBar.tsx').ToolOutput,{value:{result:[{error:'RuntimeError: ValueError: learning_rate missing'},true,false]}});
  const text=visibleText(mounted.html());assert.ok(text.includes('learning_rate missing'));assert.doesNotMatch(text,/RuntimeError:|ValueError:|\btrue\b|\bfalse\b/);
 }
});
test('correlation output has one formatted summary and saved figures without raw keys',async()=>{
 for(const lang of ['zh','en']){
  const h=harness({lang,...clients(fixture)}),mounted=await h.mount(h.load('components/CommandBar.tsx').ToolOutput,{value:{statistics:{n:14,pearson:.999999,spearman:1},display:{summary:{zh:'14 对样本 · Pearson 1.000 · Spearman 1.000',en:'14 paired samples · Pearson 1.000 · Spearman 1.000'}},saved_figures:[{id:'plot-id',spec:{title:'Error(set-a) × Error(set-b)',type:'scatter',series:[]}}]}});
  const text=visibleText(mounted.html());assert.ok(text.includes('Pearson 1.000')&&text.includes('Spearman 1.000')&&text.includes('×'));assert.doesNotMatch(text,/statistics|saved_figures|0\.999999/);
 }
});
test('the dialogue stays open across navigation, collapses on request and can reopen',async()=>{
 const command={job_id:jobId,action:'answer',args:{text:'Measured answer',experiments:[eid]}},c=clients(fixture);c.api.commands={issue:async()=>command};
 const h=harness(c),mounted=await h.mount(h.load('components/CommandBar.tsx').CommandBar,{page:'experiments'});
 nodes(mounted.tree).find(n=>n.type==='input' && n.props.type !== 'range').props.onChange({target:{value:'Read evidence'}});await mounted.update();
 await nodes(mounted.tree).find(n=>n.type==='form').props.onSubmit({preventDefault(){}});await mounted.update();assert.ok(visibleText(mounted.html()).includes('Measured answer'));
 assert.ok(visibleText(mounted.html()).includes(eid.slice(0,8)));assert.ok(!visibleText(mounted.html()).includes(eid));
 await mounted.update({page:'figures'});assert.ok(mounted.html().includes('command-output')&&visibleText(mounted.html()).includes('Measured answer'));
 nodes(mounted.tree).find(n=>n.type==='button'&&n.props.title==='Esc').props.onClick();await mounted.update();assert.ok(!mounted.html().includes('command-output')&&mounted.html().includes('command-collapsed'));
 nodes(mounted.tree).find(n=>n.props?.className==='command-collapsed').props.onClick();await mounted.update();assert.ok(visibleText(mounted.html()).includes('Measured answer'));
});
test('estimate values and bounds use labels and four significant figures',async()=>{
 for(const lang of ['zh','en']){
  const h=harness({lang,...clients(fixture)}), mounted=await h.mount(h.load('components/CommandBar.tsx').EstimateValue,{value:{value:.0123456789,basis:'Measured history',assumptions:[],range:[.0123456789,.023456789]}});
  const text=visibleText(mounted.html());assert.ok(text.includes('0.01235')&&text.includes('0.02346'));assert.doesNotMatch(text,/\bvalue\b|0\.0123456789/);
 }
});
test('research approval renders a labelled contract and keeps candidate identifiers in details',async()=>{
 for(const lang of ['zh','en'])for(const kind of ['contract','verify']){
  const h=harness({lang,...clients(fixture)}),pending={id:'node',kind,payload:{contract:{...run.contract,objective:'Measured goal',constraints:[],approval_mode:'ai'},candidate:candidate.id}};
  const mounted=await h.mount(h.load('components/ResearchPanel.tsx').ResearchPanel,{run:{...run,state:'waiting_approval',task_state:'awaiting_approval',pending_node:pending},refresh(){}});
  assert.doesNotMatch(visibleText(mounted.html()),/approval_mode|"targets"|"budget"|20260101-123456-research/);
  if(kind==='contract')assert.ok(mounted.html().includes('fieldset')&&mounted.html().includes('disabled'));
 }
});
test('measured progress and multi-objective frontier use actual values per dataset',()=>{
 const h=harness(),charts=h.load('researchCharts.ts');
 const second={...goal,key:'cost',label:'规模',value:4,baseline:2,expected:4,acceptable:5};
 const c={...candidate,display:{...candidate.display,objectives:[goal,second]}};
 const result=charts.researchCharts([c],h.t,[goal,second]);
 assert.deepEqual(Array.from(result.progress.series[0].y),[.03386,.001079,.008,.002]);
 assert.equal(result.frontier.x.type,'value');assert.equal(result.frontier.series[0].x[0],.001079);assert.equal(result.frontier.series[0].y[0],4);
 assert.ok(!JSON.stringify(result.frontier.series[0].x).includes(runId));
});
test('experiment table defaults to newest first and carries checked rows into plotting',async()=>{
 const newer={...row,id:'b'.repeat(32),created:20000,display:{...row.display,short_id:'b'.repeat(8)}};
 for(const lang of ['zh','en']){
  const d={...fixture,experiments:[row,newer]},h=harness({lang,...clients(d)});
  const mounted=await h.mount(h.load('pages/Experiments.tsx').Experiments,{}),text=visibleText(mounted.html());
  assert.ok(text.indexOf(newer.id.slice(0,8))<text.indexOf(eid.slice(0,8)));
  assert.ok(text.includes(lang==='zh'?'误差':'Error')&&text.includes('0.00108'));
  const checkbox=nodes(mounted.tree).find(n=>n.type==='input'&&n.props['aria-label']===h.t('选择 {id}',{id:newer.id.slice(0,8)}));
  checkbox.props.onChange();await mounted.update();
  assert.ok(nodes(mounted.tree).some(n=>n.type==='a'&&n.props.href==='#/figures?experiments='+newer.id));
 }
});
