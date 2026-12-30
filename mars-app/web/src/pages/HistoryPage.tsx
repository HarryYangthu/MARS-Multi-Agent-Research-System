import { useMemo, useState } from 'react';
import { api, type HistoryDetail, type HistoryPartial, type RunDetail } from '../api';
import { historyReader, HistoryContext, type HistoryReader } from '../historyReader';
import { stageLabel, stageStatus } from '../vocabulary';
import { useT, type Label } from '../prefs';
import { ErrorBoundary } from '../components/ErrorBoundary';
import { FollowupExperiments } from '../components/FollowupExperiments';
import { HistoricalStudy } from '../components/HistoryAccess';
import { HistoryCalls, HistoryFiles, PagedRows, ReadHistory, raw, sizeLabel } from '../components/HistoryEvidence';
import { Step1StoryView } from '../components/EvolutionStory';
import { RunFlow } from '../components/RsiFlow';
import { TrainingLoss } from '../components/TrainingLoss';
import { CodeView, CodingView, EvalView, RecordView, ReplayTab, Step1Card, StepEvidence } from './RunView';

type Focus = { route: string; iteration: number };
type Tab = 'progress' | 'system' | 'survey' | 'replay' | 'calls' | 'training' | 'followups' | 'contract' | 'log' | 'report' | 'files';
type Viewer = 'eval' | 'code' | 'coding' | 'record' | 'calls' | 'files';
const tabs: [Tab, Label][] = [
  ['progress', '进展'], ['system', '系统视图'], ['survey', { zh: '调研与评审', en: 'Research and review' }], ['replay', '进化回放'],
  ['calls', {zh: '模型调用', en: 'Model calls'}], ['training', '训练 Loss'], ['followups', '补充实验'],
  ['contract', '研究约定'], ['log', '轨迹'], ['report', {zh: '研究报告', en: 'Report'}], ['files', '产物'],
];
const viewers: [Viewer, Label][] = [
  ['eval', '评测对比'], ['code', '代码改动'], ['coding', '编码过程'], ['record', '判断与记录'],
  ['calls', {zh: '本轮模型调用', en: 'Round calls'}], ['files', {zh: '本轮产物', en: 'Round artifacts'}],
];

export function resolveRound(run: RunDetail, chosen?: Focus | null) {
  for (const focus of [chosen, run.recommended]) {
    if (!focus) continue;
    const route = run.routes.find(row => row.id === focus.route);
    const it = route?.iterations.find(row => row.iteration === focus.iteration);
    if (route && it) return { route, it };
  }
  const route = run.routes.find(row => row.iterations.length);
  const it = route?.iterations.at(-1);
  return route && it ? { route, it } : null;
}

/** A partial directory has source evidence but no official iteration record, score or decision. */
export function PartialRound({ item, runId, reader }: { item: HistoryPartial; runId: string; reader: HistoryReader }) {
  const t = useT();
  const [viewer, setViewer] = useState<Viewer>('files');
  const enabled = viewers.filter(([key]) => key === 'files' || key === 'calls' ||
    (key === 'code' && item.diff) || (key === 'coding' && item.coding));
  return <section className="history-doc">
    <h2>{item.route} · {t('第 {k} 轮', { k: item.iteration })} · {t({zh: '尚无完整记录', en: 'No complete record'})}</h2>
    {item.summary && <p>{item.summary}</p>}
    <div className="actions small">
      <span>{item.files} {t({zh: '个文件', en: 'files'})}</span>
      {item.stages.filter(stage => stage.trim()).map(stage => <span className="tag" key={stage}>{t(stageLabel(stage))}</span>)}
    </div>
    <div className="tabs" role="tablist">{enabled.map(([key, label]) => <button key={key} role="tab" type="button"
      className={viewer === key ? 'tab active' : 'tab'} aria-selected={viewer === key} onClick={() => setViewer(key)}>{t(label)}</button>)}</div>
    <ErrorBoundary resetKey={viewer}>
      {viewer === 'files' && <HistoryFiles reader={reader} prefix={`step2/${item.route}/i${item.iteration}/`} />}
      {viewer === 'calls' && <HistoryCalls reader={reader} family={item.route} iteration={item.iteration} />}
      {viewer === 'code' && item.diff && <CodeView runId={runId} route={item.route} it={item} />}
      {viewer === 'coding' && item.coding && <CodingView runId={runId} route={item.route} it={item} />}
    </ErrorBoundary>
  </section>;
}

export function RoundExplorer({ reader, run, focus, onFocus, replay }: {
  reader: HistoryReader; run: RunDetail; focus: Focus | null; onFocus: (focus: Focus) => void; replay: boolean;
}) {
  const t = useT();
  const [viewer, setViewer] = useState<Viewer>('eval');
  const [stage, setStage] = useState<'screen' | 'verify' | null>(null);
  const [step1, setStep1] = useState(false);
  const selected = resolveRound(run, focus);
  const partials = replay ? [] : run.history_partial ?? [];
  const [partialFocus, setPartialFocus] = useState<Focus | null>(null);
  const partial = partials.find(item => item.route === partialFocus?.route && item.iteration === partialFocus?.iteration)
    ?? (!selected ? partials[0] : undefined);
  const routeIds = [...new Set([...run.routes.filter(route => !replay || route.iterations.length).map(r => r.id),
    ...partials.map(item => item.route)])];
  const choose = (next: Focus, unfinished = false) => {
    if (!unfinished) onFocus(next);
    setPartialFocus(unfinished ? next : null);
    setViewer('eval'); setStep1(false); setStage(null);
  };
  return <div className="history-rounds">
    <aside className="history-browser" aria-label={t({zh: '路线与轮次', en: 'Routes and rounds'})}>
      <h2>{t('路线')} · {routeIds.length}</h2>
      {routeIds.map(id => {
        const route = run.routes.find(r => r.id === id);
        const complete = route?.iterations ?? [];
        const unfinished = partials.filter(item => item.route === id).sort((a,b) => a.iteration - b.iteration);
        return <div key={id} className="history-route">
          <strong>{[id, route?.title || route?.status].filter(Boolean).join(' · ')}</strong>
          {!complete.length && !unfinished.length && <span className="small muted">{t('还没有完成的轮次')}</span>}
          {complete.length > 0 && unfinished.length > 0 && <span className="small muted">{t({zh: '完整记录', en: 'Complete records'})} · {complete.length}</span>}
          {complete.map(it => <button type="button" key={it.iteration}
            aria-pressed={!partial && id === selected?.route.id && it.iteration === selected.it.iteration}
            onClick={() => choose({ route: id, iteration: it.iteration })}>
            <strong>{t('第 {k} 轮', { k: it.iteration })} · {it.verdict || it.stopped_at || '—'}</strong>
            {it.summary && <small>{it.summary}</small>}
          </button>)}
          {unfinished.length > 0 && <span className="small tone-warn-text">{t({zh: '未完整结轮', en: 'Partial rounds'})} · {unfinished.length}</span>}
          {unfinished.map(item => <button type="button" key={'partial-' + item.iteration}
            aria-pressed={id === partial?.route && item.iteration === partial.iteration}
            onClick={() => choose({route: id, iteration: item.iteration}, true)}>
            <strong>{t('第 {k} 轮', { k: item.iteration })} · {item.files} {t({zh: '个文件', en: 'files'})}</strong>
            {item.summary && <small>{item.summary}</small>}
          </button>)}
        </div>;
      })}
    </aside>
    <div className="history-round">
      {replay && <ErrorBoundary resetKey={run.id}><ReplayTab runId={run.id} focus={focus} onFocus={choose} onStep1={setStep1} /></ErrorBoundary>}
      {partial ? <PartialRound key={JSON.stringify([partial.route, partial.iteration])} item={partial} runId={run.id} reader={reader} />
        : replay && step1 ? <p>{t('调研阶段')}</p> : !selected ? <p className="muted">{t('还没有完成的轮次')}</p> :
        <section className="history-doc">
          <h2>{selected.route.id} · {t('第 {k} 轮', { k: selected.it.iteration })} · {selected.route.title}</h2>
          {selected.it.summary && <p>{selected.it.summary}</p>}
          <div className="actions small">
            {selected.it.commit && <span className="mono">{selected.it.commit.slice(0, 12)}</span>}
            {selected.it.training && <span>{t({zh: '训练步数', en: 'Training steps'})} {selected.it.training.steps} / {selected.it.training.limit}</span>}
            {Object.entries(selected.it.step_status ?? {}).filter(([name]) => name.trim()).map(([name, status]) =>
              <span className="tag" key={name}>{t(stageLabel(name))} · {t(stageStatus(status))}</span>)}
          </div>
          <div className="tabs" role="tablist">{viewers.map(([key, label]) => <button key={key} role="tab" type="button"
            className={viewer === key ? 'tab active' : 'tab'} aria-selected={viewer === key} onClick={() => setViewer(key)}>{t(label)}</button>)}</div>
          <ErrorBoundary resetKey={JSON.stringify([selected.route.id, selected.it.iteration, viewer])}>
            <div className="history-doc" key={JSON.stringify([selected.route.id, selected.it.iteration, viewer])}>
              {viewer === 'eval' && <EvalView runId={run.id} route={selected.route.id} it={selected.it} stage={stage} setStage={setStage} metrics={run.metrics} />}
              {viewer === 'code' && <CodeView runId={run.id} route={selected.route.id} it={selected.it} />}
              {viewer === 'coding' && <CodingView runId={run.id} route={selected.route.id} it={selected.it} />}
              {viewer === 'record' && <RecordView runId={run.id} route={selected.route.id} it={selected.it} metrics={run.metrics} />}
              {viewer === 'calls' && <HistoryCalls reader={reader} family={selected.route.id} iteration={selected.it.iteration} />}
              {viewer === 'files' && <HistoryFiles reader={reader} prefix={`step2/${selected.route.id}/i${selected.it.iteration}/`} />}
            </div>
          </ErrorBoundary>
        </section>}
    </div>
  </div>;
}

function Survey({ run, reader, step }: { run: RunDetail; reader: HistoryReader; step: string }) {
  const t = useT();
  const [round, choose] = useState(run.step1.at(-1)?.round);
  const [selected, setSelected] = useState(step);
  const found = run.step1.find(item => item.round === round);
  if (!found) return <p>{t('尚未产出')}</p>;
  return <div className="history-doc">
    <div className="actions">{run.step1.map(item => <button type="button" key={item.round}
      aria-pressed={item.round === round} onClick={() => choose(item.round)}>{item.round}</button>)}</div>
    <div className="actions">
      {['分析', '调研', '结构化方案', '提案与评审', '方案选定', '进化回放', '产物'].map(name =>
        <button type="button" key={name} aria-pressed={name === selected} onClick={() => setSelected(name)}>{t(name)}</button>)}
    </div>
    <Step1Card key={round} runId={run.id} round={found} open />
    {selected === '进化回放' ? <ReadHistory query={found.round} load={() => reader.step1Story(run.id, found.round)}>{story =>
      story ? <Step1StoryView story={story} t={t} /> : <p>{t('暂无进化记录')}</p>
    }</ReadHistory> : selected === '产物' ? <HistoryFiles key={round} reader={reader} prefix={'step1/' + round + '/'} /> :
      <StepEvidence key={round + selected} run={{...run, step1: [found]}} step={selected} />}
  </div>;
}

function HistoryLog({ reader, run }: { reader: HistoryReader; run: RunDetail }) {
  const t = useT();
  const [log, setLog] = useState(false);
  return <div className="history-doc">
    <div className="actions">
      <button type="button" aria-pressed={!log} onClick={() => setLog(false)}>{t({zh: '研究事件', en: 'Events'})}</button>
      <button type="button" aria-pressed={log} onClick={() => setLog(true)}>{t({zh: '运行日志', en: 'Run log'})}</button>
    </div>
    {log ? <ReadHistory query="log" load={() => reader.log(run.id)}>{text => <pre>{raw(text)}</pre>}</ReadHistory> :
      <ReadHistory query="events" load={() => reader.events(run.id)}>{events =>
        <PagedRows rows={events} render={(event, i) => <details key={i} className="card">
          <summary>{event.ts} · {event.stage} · {event.message}</summary><pre>{raw(event)}</pre>
        </details>} />}</ReadHistory>}
  </div>;
}

export function HistoryWorkbench({ reader, run, study }: { reader: HistoryReader; run: RunDetail; study: HistoryDetail }) {
  const t = useT();
  const system = reader.scoped('/api/sysview/page?' + new URLSearchParams({run: run.id, project: reader.ident}));
  const [tab, setTab] = useState<Tab>(() => {
    const view = new URLSearchParams(window.location.hash.split('?')[1]).get('view');
    if (view === 'system') return 'system';
    return run.history_partial?.length || run.routes.some(r => r.iterations.length) ? 'progress' : run.step1.length ? 'survey' : 'files';
  });
  const [step, setStep] = useState('调研');
  const [focus, setFocus] = useState<Focus | null>(() => {
    const row = resolveRound(run);
    return row ? {route: row.route.id, iteration: row.it.iteration} : null;
  });
  const pickStep = (name: string) => {
    if (name === '研究约定确认') setTab('contract');
    else if (name === '进化') setTab('replay');
    else if (name === '复验') setTab('progress');
    else if (name === '最终结论确认') setTab('report');
    else { setStep(name); setTab('survey'); }
  };
  return <div className="history-doc">
    <RunFlow run={run} onSelect={pickStep} />
    <div className="history-tabs">
    <div className="tabs" role="tablist">{tabs.filter(([key]) => key !== 'followups' || run.followups?.length).map(([key, label]) =>
      <button role="tab" type="button" key={key} aria-selected={tab === key} className={tab === key ? 'tab active' : 'tab'}
        onClick={() => setTab(key)}>{t(label)}</button>)}</div>
      {tab === 'system' && <a href={system} target="_blank" rel="noreferrer">{t('全屏')}</a>}
    </div>
    <ErrorBoundary resetKey={tab}>
      {(tab === 'progress' || tab === 'replay') && <RoundExplorer key={tab} reader={reader} run={run} replay={tab === 'replay'} focus={focus} onFocus={setFocus} />}
      {tab === 'system' && <section className="history-system">
        <iframe title={t('系统视图')} src={system} />
      </section>}
      {tab === 'survey' && <Survey key={step} run={run} reader={reader} step={step} />}
      {tab === 'calls' && <HistoryCalls reader={reader} />}
      {tab === 'training' && <TrainingLoss runId={run.id} running={false} />}
      {tab === 'contract' && <div className="history-doc">
        <h2>{t('研究约定')}</h2><pre>{raw(run.contract)}</pre>
        {run.budget_status && <pre>{raw(run.budget_status)}</pre>}
        {run.user_proposal && <pre>{run.user_proposal}</pre>}
      </div>}
      {tab === 'log' && <HistoryLog run={run} reader={reader} />}
      {tab === 'followups' && <><FollowupExperiments
        experiments={(run.followups ?? []).map(row => ({...row, figures: [], files: []}))}
        onSelect={(route, iteration) => { setFocus({route, iteration}); setTab('progress'); }} />
        <HistoryFiles key="followup-files" reader={reader} prefix="@reports/" /></>}
      {tab === 'report' && <>
        {run.has_report ? <ReadHistory query="report" load={() => reader.report(run.id)}>{text => <pre>{raw(text)}</pre>}</ReadHistory>
          : study.report && <pre>{study.report}</pre>}
        <HistoryFiles key="reports" reader={reader} prefix="@reports/" />
      </>}
      {tab === 'files' && <HistoryFiles key="all" reader={reader} />}
    </ErrorBoundary>
  </div>;
}

export function HistoryPage({ ident }: { ident: string }) {
  const t = useT();
  const reader = useMemo(() => historyReader(ident), [ident]);
  const from = new URLSearchParams(window.location.hash.split('?')[1]).get('from');
  return <HistoryContext.Provider value={reader}>
    <main className="history-page">
      <nav className="actions">
        {from ? <a href={'#/research?project=' + encodeURIComponent(from)}>‹ {t('研究任务')}</a>
          : <a href="#/archive?history=1">‹ {t({zh: '历史研究', en: 'Research history'})}</a>}
        <span className="tag">{t({zh: '只读', en: 'Read only'})}</span>
      </nav>
      <ReadHistory query={ident} load={() => api.historyDetail(ident)}>{study => <>
        <header><h1>{study.title || study.run_id}</h1>
          <span className="small muted">{study.project} · {study.run_id} · {study.status} · {study.updated}</span>
          {study.files != null && <span className="small muted"> · {study.files} {t({zh: '个文件', en: 'files'})}
            {study.bytes != null && ' · ' + sizeLabel(study.bytes)}</span>}
        </header>
        {study.full ? <ReadHistory query={study.run_id} load={() => reader.run(study.run_id)}>{run =>
          <HistoryWorkbench reader={reader} run={run} study={study} />
        }</ReadHistory> : <HistoricalStudy study={study} />}
      </>}</ReadHistory>
    </main>
  </HistoryContext.Provider>;
}
