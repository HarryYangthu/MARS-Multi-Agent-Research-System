import { useHistoryReader } from '../historyReader';
import { useDatasetName } from '../useDatasetName';
import { ErrorBoundary } from '../components/ErrorBoundary';
import { normalizeRun, normalizeRound } from '../payload';
import { stageLabel, stageStatus } from '../vocabulary';
import { formatDuration } from '../format';
import { ActivityStream } from '../components/ActivityStream';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import ReactMarkdown from 'react-markdown';
import remarkGfm from 'remark-gfm';
import {
  api, type CodingSummary, type IterationDiff, type IterationRow,
  type RunDetail, type Step1Round,
} from '../api';
import {
  AlertList, ErrorNote, Splitter, num, scoreText, useSplit } from '../components/ui';
import { useT } from '../prefs';
import { ResearchPanel, TrainingTarget } from '../components/ResearchPanel';
import { ProposalExceptions } from '../components/ProposalExceptions';
import { PretestResult } from '../components/PretestResult';
import { ReviewDetails } from '../components/ReviewTrace';
import { TuningDetails } from '../components/TuningDetails';
import { ContextManifest } from '../components/ContextManifest';
import { useConfirm } from '../components/Confirm';
import { RunFlow } from '../components/RsiFlow';
import EvolutionStory from '../components/EvolutionStory';
import { FollowupExperiments } from '../components/FollowupExperiments';
import { ApprovalWorkbench } from './ApprovalWorkbench';
import { readLocal, useProjects, visitKey, writeLocal, type Visit } from '../projects';
import { markSeen } from '../activity';
import { TrainingLoss } from '../components/TrainingLoss';
import { MermaidView } from '../components/StructureView';
import { MetricTable } from '../components/Metrics';
import { checkLines, metricLabel, verificationLabel } from '../metrics';

type Tab = 'progress' | 'replay' | 'followups' | 'contract' | 'log';
const TABS: [Tab, string][] = [['progress', '进展'], ['followups', '补充实验'], ['contract', '研究约定'], ['log', '轨迹'], ['replay', '进化回放']];
type ViewerTab = 'eval' | 'code' | 'coding' | 'record';
const VIEWER_TABS: [ViewerTab, string][] = [['eval', '评测对比'], ['code', '代码改动'], ['coding', '编码过程'], ['record', '判断与记录']];
type Focus = { route: string; iteration: number };


export function RunView({ id, sidebarWidth = 248 }: { id: string; sidebarWidth?: number }) {
  const confirm = useConfirm();
  const t = useT();
  const { current } = useProjects();
  const [run, setRun] = useState<RunDetail | null>(null);
  const [error, setError] = useState('');
  const [tab, setTab] = useState<Tab>('progress');
  const [step, setStep] = useState('');
  const [busy, setBusy] = useState(false);
  const [proposalRound, setProposalRound] = useState<string | null>(null);
  const [focus, setFocus] = useState<Focus | null>(null);
  const [step1Shown, setStep1Shown] = useState(false); // the replay is on its Step1 part: no round to show beside it
  const [viewerTab, setViewerTab] = useState<ViewerTab>('eval');
  const [stage, setStage] = useState<'verify' | 'screen' | null>(null);
  const pendingRequest = useRef<symbol | null>(null);
  const viewer = useSplit('mars.viewer', 520, 300, () => Math.max(300, window.innerWidth - sidebarWidth - 12 - (window.innerWidth < 1100 ? 300 : 420)), 'after');

  const refresh = useCallback(() => {
    if (pendingRequest.current) return;
    const request = Symbol();
    pendingRequest.current = request;
    api.run(id).then((r) => {
      if (pendingRequest.current === request) { setRun(normalizeRun(r)); setError(''); }
    }, (e: Error) => {
      if (pendingRequest.current === request) setError(e.message);
    }).finally(() => {
      if (pendingRequest.current === request) pendingRequest.current = null;
    });
  }, [id]);

  useEffect(() => {
    setRun(null);
    setError(''); setProposalRound(null);
    const params = new URLSearchParams(window.location.hash.split('?')[1] ?? '');
    const previous = readLocal<Visit | null>(visitKey(current?.id ?? 'current'), null);
    const route = params.get('route') ?? (previous?.id === id ? previous.route : null);
    const iteration = Number(params.get('iteration') ?? (previous?.id === id ? previous.iteration : 0));
    setFocus(route && iteration > 0 ? { route, iteration } : null);
    const nextViewer = params.get('viewer') ?? (previous?.id === id ? previous.viewer : null);
    if (VIEWER_TABS.some(([key]) => key === nextViewer)) setViewerTab(nextViewer as ViewerTab);
    refresh();
    let refreshTimer: number | undefined;
    const source = new EventSource(api.streamUrl(id));
    source.onmessage = () => {
      if (refreshTimer === undefined) {
        refreshTimer = window.setTimeout(() => {
          refreshTimer = undefined;
          refresh();
        }, 800);
      }
    };
    window.addEventListener('focus', refresh);
    const poll = window.setInterval(refresh, 30000); // process state (running/stopped) has no event of its own
    return () => {
      source.close();
      window.clearInterval(poll);
      window.clearTimeout(refreshTimer);
      window.removeEventListener('focus', refresh);
      pendingRequest.current = null;
    };
  }, [id, refresh]);

  // Keep the evidence viewer focused on a route before its first iteration completes.
  const goal = useMemo(() => (run ? run.recommended ?? (run.routes[0] ? { route: run.routes[0].id, iteration: 0 } : null) : null), [run]);
  useEffect(() => {
    if (!focus && goal) setFocus(goal);
  }, [focus, goal]);

  useEffect(() => {
    if (run?.id === id) markSeen(current?.id, id, run.events);
    if (run?.id === id) writeLocal(visitKey(current?.id ?? 'current'), {
      id, route: focus?.route, iteration: focus?.iteration, viewer: viewerTab, viewedAt: new Date().toISOString(), events: run.events,
    });
  }, [run?.id, run?.events, id, focus?.route, focus?.iteration, viewerTab, tab, current?.id]);

  const act = async (action: 'resume' | 'stop') => {
    const prompt = action === 'stop'
      ? t('停止研究 {id}？', { id })
      : t('从检查点续跑 {id}？', { id });
    if (!(await confirm(prompt))) return;
    setBusy(true);
    try {
      await (action === 'stop' ? (api.stop(id)) : api.resume(id));
      window.setTimeout(refresh, 1500);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  };

  if (!run) return <div className="page">{error ? <ErrorNote error={error} /> : <p className="muted">{t('正在读取 {id}…', { id })}</p>}</div>;
  if (proposalRound) return <ApprovalWorkbench key={`${run.id}:${proposalRound ?? 'pending'}`} run={run} sidebarWidth={sidebarWidth} round={proposalRound === 'pending' ? undefined : proposalRound ?? undefined} onDone={() => { setProposalRound(null); refresh(); }} />;

  const route = run.routes.find((r) => r.id === focus?.route) ?? null;
  const it = route?.iterations.find((x) => x.iteration === focus?.iteration) ?? null;
  const showViewer = Boolean(step) || run.kind !== 'implement' && run.routes.length > 0;
  const pick = (next: ViewerTab, nextStage?: 'verify' | 'screen') => {
    setStep(''); setViewerTab(next);
    if (nextStage) setStage(nextStage);
  };

  const main = (
    <div className="wb-main">
      {run.task_error && <ErrorNote error={run.task_error} />}
      <div className="actions">
          {run.state === 'waiting_approval' && (!run.pending_node || run.pending_node.kind === 'proposals') && <button className="primary" onClick={() => setProposalRound('pending')}>{t('选择方案')}</button>}
          {current?.connected && run.state === 'running' && <button disabled={busy} onClick={() => act('stop')}>{t('停止')}</button>}
          {current?.connected && run.state === 'stopped' && <button className="primary" disabled={busy} onClick={() => act('resume')}>{t('从检查点续跑')}</button>}
      </div>
      {error && <ErrorNote error={error} />}
      <AlertList alerts={run.alerts} />
      {tab !== 'contract' && run.pending_node?.kind === 'training_target' && <TrainingTarget run={run} refresh={refresh} />}
      <div className="tabs" role="tablist">
        {TABS.filter(([key]) => key !== 'followups' || Boolean(run.followups?.length)).map(([key, label]) => (
          <button key={key} role="tab" aria-selected={tab === key} className={tab === key ? 'tab active' : 'tab'} onClick={() => { setTab(key); setStep(''); }}>
            {t(label)}
          </button>
        ))}
      </div>
      <ErrorBoundary resetKey={`${id}:${tab}`}>
      {tab === 'progress' && (
        run.kind === 'implement' ? <ImplementationCard run={run} /> :
          <div className="stack"><RunFlow run={run} onSelect={value => {
            if (value === '复验') pick('eval', 'verify');
            else setStep(value);
          }} />
            {run.routes.filter(r => r.running_iteration && !r.iterations.some(it => it.iteration === r.running_iteration)).map(r =>
              <section className="card stack" key={r.id}><strong>{r.id} · {t('第 {k} 轮', { k: r.running_iteration! })}</strong>
                <div className="actions">{['implementation', 'checks', 'prequick', 'screen', 'verify', 'decision'].map(key =>
                  <span className="tag" key={key}>{t(stageLabel(key === 'implementation' ? 'implement' : key === 'decision' ? 'decide' : key))} · {t(stageStatus(r.step_status?.[key]))}</span>)}</div>
              </section>)}
          </div>
      )}
      {tab === 'replay' && <ReplayTab runId={id} focus={focus} onFocus={setFocus} onStep1={setStep1Shown} />}
      {tab === 'followups' && <FollowupExperiments experiments={run.followups ?? []} onSelect={(route, iteration) => {
        setFocus({ route, iteration }); setStage('verify'); setTab('progress');
      }} />}
      {tab === 'contract' && <ResearchPanel run={run} refresh={refresh} />}
      {tab === 'log' && <><ActivityStream objectId={id} active={run.state === 'running'} /><Log id={id} /></>}
      </ErrorBoundary>
    </div>
  );

  if (!showViewer) return main;
  return (
    <div className="workbench" style={{ gridTemplateColumns: `minmax(0, 1fr) 6px ${viewer.width}px` }}>
      {main}
      <Splitter dragging={viewer.dragging} handle={viewer.handle} label="查看器宽度" />
      <section className="viewer" aria-label={t('查看器')}><ErrorBoundary resetKey={`${id}:${viewerTab}:${focus?.route}:${focus?.iteration}`}>
        {step ? <div className="viewer-body">{step === '进化' ? <TrainingLoss key={id} runId={id} running={run.state === 'running'} /> : <StepEvidence run={run} step={step} />}</div> : <><div className="tabs" role="tablist">
          {VIEWER_TABS.map(([key, label]) => (
            <button key={key} role="tab" aria-selected={viewerTab === key} className={viewerTab === key ? 'tab active' : 'tab'} onClick={() => setViewerTab(key)}>
              {t(label)}
            </button>
          ))}
        </div>
        <div className="viewer-body">
          {tab === 'replay' && step1Shown ? (
            <p className="viewer-empty">{t('调研阶段')}</p>
          ) : !route || !it ? (
            <p className="viewer-empty">{t(route && !route.iterations.length ? '还没有完成的轮次' : '选择一轮')}</p>
          ) : (
            <>
              <div className="muted small"><span className="mono">{route.id}</span> · {t('第 {k} 轮', { k: it.iteration })}</div>
              {viewerTab === 'eval' && <EvalView runId={run.id} route={route.id} it={it} stage={stage} setStage={setStage} metrics={run.metrics} />}
              {viewerTab === 'code' && <CodeView runId={run.id} route={route.id} it={it} />}
              {viewerTab === 'coding' && <CodingView runId={run.id} route={route.id} it={it} />}
              {viewerTab === 'record' && <RecordView runId={run.id} route={route.id} it={it} metrics={run.metrics} />}
            </>
          )}
        </div>
      </>}</ErrorBoundary></section>
    </div>
  );
}

function ImplementationCard({ run }: { run: RunDetail }) {
  const t = useT();
  const impl = run.implementation;
  const job = run.id.startsWith('verify-') ? run.id.slice('verify-'.length) : null;
  return (
    <div className="card">
      <h2>{t('仿真验证的实现')}</h2>
      {job && <a href={`#/verify/${job}`}>{t('仿真验证页面')}</a>}
      {impl ? (
        <dl className="proposal-fields">
          <dt>{t('结果')}</dt><dd>{impl.ok ? t('通过检查') : t('未通过检查')}</dd>
          <dt>{t('分支')}</dt><dd className="mono">{impl.branch ?? '—'} {impl.commit ? `@ ${impl.commit.slice(0, 10)}` : ''}</dd>
          <dt>{t('候选目录')}</dt><dd className="mono">{impl.candidate_dir ?? '—'}</dd>
          <dt>{t('改动文件')}</dt><dd className="mono">{impl.changed_files?.join('\n') || '—'}</dd>
        </dl>
      ) : (
        <p className="muted">{t('暂无实现结果')}</p>
      )}
    </div>
  );
}


type Source = { id: string; title: string; url?: string; pdf_url?: string };
type ReadingCard = Partial<Source> & {
  source_id?: string; question_id?: string; question_ids?: string[]; reused?: boolean; error?: string;
  mechanism?: string; relevance_to_problem?: string; limitations?: string; full_text?: boolean; quote?: string; verified?: boolean;
};

function SurveySources({ sources, cards }: { sources: Source[]; cards: ReadingCard[] }) {
  const t = useT();
  const byId = new Map(sources.map(source => [source.id, source]));
  const successful = cards.filter(card => !card.error);
  const fresh = successful.filter(card => !card.reused);
  const reused = successful.filter(card => card.reused);
  const readIds = new Set(fresh.map(card => card.source_id));
  const others = sources.filter(source => !readIds.has(source.id));
  const title = (source: Partial<Source>) => {
    const url = [source.pdf_url, source.url].find(link => link && /^https?:\/\//i.test(link));
    return url ? <a href={url} target="_blank" rel="noreferrer">{source.title || url}</a> : source.title || source.id;
  };
  const group = (label: string, rows: ReadingCard[]) => rows.length > 0 && <section className="stack">
    <h3>{t(label)} · {rows.length}</h3>{rows.map((card, index) => {
      const source = !card.reused && card.source_id ? byId.get(card.source_id) : undefined;
      return <article className="card" key={card.id ?? index}><strong>{title(source ?? card)}</strong>
        <div className="muted small">{[card.id, ...(card.question_ids ?? [card.question_id]),
          typeof card.full_text === 'boolean' && t(card.full_text ? '基于全文' : '基于摘要'),
          card.verified && t('引文已核验')].filter(Boolean).join(' · ')}</div>
        {card.mechanism && <p>{card.mechanism}</p>}{card.relevance_to_problem && <p>{card.relevance_to_problem}</p>}
        {card.limitations && <p>{card.limitations}</p>}{card.quote && <blockquote>{card.quote}</blockquote>}</article>;
    })}</section>;
  return <>
    {group('精读', fresh)}
    {group('历史精读卡（本轮复用）', reused)}
    {others.length > 0 && <section><h3>{t('其他文献')} · {others.length}</h3>
      <ul>{others.map(source => <li key={source.id}>{title(source)}</li>)}</ul></section>}
    {!sources.length && !successful.length && <p className="muted">{t('暂无可展示的文献或精读卡')}</p>}
  </>;
}

export function StepEvidence({ run, step }: { run: RunDetail; step: string }) {
  const t = useT();
  const history = useHistoryReader();
  const reader = history ?? api;
  const [chosenRound, setRound] = useState('');
  const round = run.step1.some(r => r.round === chosenRound) ? chosenRound : run.step1.at(-1)?.round ?? 'r0';
  const stage = ({ '调研': 'sources', '分析': 'analysis', '提案与评审': 'debate', '结构化方案': 'proposals', '方案选定': 'ranking', '预检': 'proposals' } as Record<string,string>)[step];
  const selected = run.step1.find(r => r.round === round);
  const available = selected?.stages ?? [];
  const artifact = stage === 'debate' && !available.some(s => s.key === 'debate' && s.done) ? 'proposals' : stage;
  const hasArtifact = available.some(s => s.key === artifact && s.done);
  const evidence = useFetch(async () => artifact && hasArtifact ? reader.stageOutput(run.id, round, artifact) : null, [run.id, round, artifact, hasArtifact, run.events]);
  const hasCards = stage === 'sources' && available.some(s => s.key === 'cards' && s.done);
  const readings = useFetch(async () => hasCards ? reader.stageOutput(run.id, round, 'cards') : null, [run.id, round, hasCards]);
  if (step === '最终结论确认') return <Report id={run.id} available={run.has_report} />;
  if (step === '研究约定确认') return <pre className="code-block">{JSON.stringify(run.contract, null, 2)}</pre>;
  const data = evidence.data as { content?: unknown } | null;
  const partial = artifact === 'proposals' && !hasArtifact ? selected?.partial_proposals : undefined;
  const entries = Array.isArray(data?.content) ? data.content : partial;
  return <section className="stack"><div className="section-head"><h2>{t(step)}</h2>{run.step1.length > 1 && <select value={round} onChange={e => setRound(e.target.value)}>{run.step1.map(r => <option key={r.round}>{r.round}</option>)}</select>}</div>{evidence.error && <ErrorNote error={evidence.error} />}
    {step === '调研' && selected?.paper_quota?.minimum && <p>{t('外部论文全文精读')} · {hasCards ? selected.paper_quota.completed : selected.partial_cards?.filter(c => c.full_text && c.verified).length ?? 0} / {selected.paper_quota.minimum}</p>}
    {stage === 'debate' && <ProposalExceptions items={selected?.proposal_exceptions} />}
    {!!partial?.length && <p>{t('已保存的独立提案，等待本轮汇总')}</p>}
    {step === '调研' ? (readings.error ? <ErrorNote error={readings.error} /> :
      (hasCards && !readings.data || hasArtifact && !data && !evidence.error) ? <p>{t('正在读取…')}</p> :
      <SurveySources sources={Array.isArray(data?.content) ? data.content : []} cards={(readings.data as { content?: ReadingCard[] } | null)?.content ?? selected?.partial_cards ?? []} />)  : entries?.length && ['proposals','debate','ranking'].includes(artifact) ? entries.map((entry, index) => {
      const proposal = entry.proposal ?? entry;
      const diagram = run.technical_points?.find(p => p.round === round && p.id === proposal.id)?.diagram;
      return <article className="card stack" key={proposal.id ?? index}><h3>{proposal.title || proposal.id}</h3>
        {proposal.one_sentence && <p>{proposal.one_sentence}</p>}{proposal.mechanism_hypothesis && <p>{proposal.mechanism_hypothesis}</p>}
        {diagram && <details><summary>{t('提案结构图')}</summary><MermaidView text={diagram} /></details>}
        <details><summary>{t('详情')}</summary><pre className="code-block">{JSON.stringify(entry, null, 2)}</pre></details></article>;
    }) : <pre className="code-block">{data?.content ? JSON.stringify(data.content,null,2) : t('尚未产出')}</pre>}</section>;
}

function StageOutput({ runId, round, stage, label }: { runId: string; round: string; stage: string; label: import('../prefs').Label }) {
  const t = useT();
  const history = useHistoryReader();
  const reader = history ?? api;
  const [value, setValue] = useState<unknown>(null);
  const [error, setError] = useState('');
  return <details onToggle={(e) => { if (e.currentTarget.open && value === null) reader.stageOutput(runId, round, stage).then(setValue, (e: Error) => setError(e.message)); }}><summary>{t(label)} ✓</summary>{error && <ErrorNote error={error} />}<pre className="code-block">{value === null ? t('正在读取…') : JSON.stringify(value, null, 2)}</pre></details>;
}

export function Step1Card({ runId, round, open }: { runId: string; round: Step1Round; open: boolean }) {
  round = normalizeRound(round);
  const t = useT();
  return (
    <details className="card" open={open}>
      <summary>
        {t('调研')} · {Number(round.round.slice(1)) + 1} · {round.stages.some((s) => s.key === 'cards' && s.done) ? t('证据卡 {v}/{n} 核验通过', { v: round.cards.verified, n: round.cards.total }) : t('尚未开始精读')}
        {round.handoff.length > 0 && ` · ${t('交接 {ids}', { ids: round.handoff.join('、') })}`}
      </summary>
      <ol className="stages">
        {round.stages.map((s) => <li key={s.key} className={s.done ? 'done' : ''}>{s.done ? <><StageOutput runId={runId} round={round.round} stage={s.key} label={stageLabel(s.key)} />{s.status && s.status !== 'completed' && <span> · {t(stageStatus(s.status))}</span>}</> : <span>{t(stageLabel(s.key))} · {t(stageStatus(s.status))}</span>}</li>)}
      </ol>
      {round.stages.some((s) => s.key === 'cards' && s.done) && <p className="muted">{t('证据卡 {v}/{n} 原文引用核验通过 · 方向 {d} 个', { v: round.cards.verified, n: round.cards.total, d: round.directions.length })}</p>}
      {round.ranking.length > 0 && (
        <div className="table-wrap">
          <table>
            <thead><tr><th>{t('方案')}</th><th>{t('小测')}</th><th>{t('评分')}</th><th>{t('预检')}</th><th>{t('进入实施与评测')}</th></tr></thead>
            <tbody>
              {round.ranking.map((r) => (
                <tr key={r.id}>
                  <td>
                    <span className="mono">{r.id}</span> {r.title}
                    {r.one_sentence && <div className="muted small">{r.one_sentence}</div>}
                    {r.duplicate_of && <div className="muted small">{t('与 {id} 重复', { id: r.duplicate_of })}</div>}
                    <ReviewDetails item={r} />
                    {r.review_disagreement && <span className="small tone-warn-text">{t('评审分歧')}</span>}
                  </td>
                  <td><PretestResult test={r.pretest} /></td>
                  <td className="num">{scoreText(r.score)}</td>
                  <td>{r.precheck.length === 0 ? <span className="tone-good-text">{t('通过')}</span> : <span className="small">{r.precheck.join('；')}</span>}</td>
                  <td>{r.handed_off ? '✓' : ''}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </details>
  );
}

// ----- viewer -----
export function EvalView({ runId, route, it, stage, setStage, metrics }: {
  runId: string; route: string; it: IterationRow; stage: 'verify' | 'screen' | null; setStage: (s: 'verify' | 'screen') => void;
  metrics: RunDetail['metrics'];
}) {
  const t = useT();
  const history = useHistoryReader();
  const reader = history ?? api;
  const datasetName = useDatasetName();
  const plots = it.plots ?? {};
  // Datasets come from the recorded stages; images are the files the evaluation wrote ({stage}_{dataset}_{file}).
  const datasetsFor = (s: 'verify' | 'screen') => Object.keys((s === 'verify' ? it.verify : it.screen) ?? {});
  const stages = (['verify', 'screen'] as const).filter((s) => datasetsFor(s).length > 0);
  const [chosen, setDataset] = useState<string | null>(null);
  if (stages.length === 0) return <p className="viewer-empty">{t('这一轮没有评测结果')}</p>;
  const current = stage && stages.includes(stage) ? stage : stages[0];
  const available = datasetsFor(current);
  const dataset = chosen && available.includes(chosen) ? chosen : available[0];
  const entry = (current === 'verify' ? it.verify : it.screen)?.[dataset];
  // Some imported runs predate metric declarations. Keep the measurements, without assuming a preferred direction.
  const unlisted = history ? Object.keys(entry?.metrics ?? {}).filter(name => !Object.hasOwn(metrics?.fields ?? {}, name)) : [];
  const images = Object.keys(plots).filter((k) => k.startsWith(`${current}/${dataset}/`) || k.startsWith(`${current}_${dataset}_`)).sort();
  return (
    <>
      <div className="section-head">
        <div className="seg" role="group" aria-label={t('阶段')}>
          {stages.map((s) => (
            <button key={s} type="button" className={s === current ? 'on' : ''} onClick={() => setStage(s)}>
              {s === 'verify' ? verificationLabel(it.training, t) : t('筛选')}
            </button>
          ))}
        </div>
        <div className="seg" role="group" aria-label={t('数据集')}>
          {available.map((d) => (
            <button key={d} type="button" className={d === dataset ? 'on' : ''} onClick={() => setDataset(d)}>{datasetName(d)}</button>
          ))}
        </div>
      </div>
      {(!history || !unlisted.length || unlisted.length < Object.keys(entry?.metrics ?? {}).length || entry?.ok === false) &&
        <MetricTable entry={entry} metrics={metrics} />}
      {unlisted.length > 0 && <div className="table-wrap"><table>
        <thead><tr><th>{t('指标')}</th><th>{t('候选')}</th><th>{t('基线')}</th></tr></thead>
        <tbody>{unlisted.map(name => <tr key={name}>
          <th>{name}</th><td>{entry?.metrics?.[name] ?? '—'}</td><td>{entry?.baseline_metrics?.[name] ?? '—'}</td>
        </tr>)}</tbody>
      </table></div>}
      {history && entry && <details><summary>{t({zh: '完整评测记录', en: 'Full evaluation record'})}</summary>
        <pre>{JSON.stringify(entry, null, 2)}</pre></details>}
      {images.map((name) => {
        const baseline = it.baseline_plots?.[name];
        return (
          <div key={name} className="plots side-by-side">
            <figure className="eval-figure">
              <a href={reader.runPlotUrl(runId, route, name, it.iteration)} target="_blank" rel="noreferrer">
                <img src={reader.runPlotUrl(runId, route, name, it.iteration)} alt={t('{route} 第 {k} 轮 {d} 候选', { route, k: it.iteration, d: dataset })} />
              </a>
              <figcaption>{t('候选')} · {name.endsWith('model-structure.svg') ? t('验证批次模型结构') : name.slice(current.length + dataset.length + 2)}</figcaption>
            </figure>
            {baseline && <figure className="eval-figure">
              <img src={reader.runPlotUrl(runId, baseline.route, baseline.name, it.iteration)} alt={t('{d} 基线', { d: dataset })} />
              <figcaption>{t('基线')}</figcaption>
            </figure>}
          </div>
        );
      })}
    </>
  );
}

function useFetch<T>(load: () => Promise<T>, deps: unknown[]): { data: T | null; error: string } {
  const [state, setState] = useState<{ data: T | null; error: string }>({ data: null, error: '' });
  useEffect(() => {
    let alive = true;
    setState({ data: null, error: '' });
    load().then((data) => alive && setState({ data, error: '' }), (e: Error) => alive && setState({ data: null, error: e.message }));
    return () => {
      alive = false;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, deps);
  return state;
}

function DiffBody({ patch }: { patch: string }) {
  return (
    <pre className="diff">
      {patch.split('\n').map((line, i) => {
        const cls = line.startsWith('@@') ? 'hunk' : line.startsWith('+') && !line.startsWith('+++') ? 'add' : line.startsWith('-') && !line.startsWith('---') ? 'del' : '';
        return <span key={i} className={cls}>{line || ' '}</span>;
      })}
    </pre>
  );
}

const FILE_STATUS: Record<string, string> = { added: '新增', modified: '修改', deleted: '删除' };

export function CodeView({ runId, route, it }: { runId: string; route: string; it: { iteration: number; parent_iteration?: number | null } }) {
  const t = useT();
  const history = useHistoryReader();
  const reader = history ?? api;
  const { data, error } = useFetch<IterationDiff>(() => reader.diff(runId, route, it.iteration), [runId, route, it.iteration]);
  if (error) return <ErrorNote error={error} />;
  if (!data) return <p className="viewer-empty">{t('正在读取…')}</p>;
  const base = it.parent_iteration == null ? t('上一版本') : it.parent_iteration === 0 ? t('基线') : t('第 {k} 轮', { k: it.parent_iteration });
  return (
    <>
      <div className="muted small">
        {t('相对{base}改了 {n} 个文件', { base, n: data.files.length })} · <span className="mono">{data.base_commit?.slice(0, 8) ?? '—'} → {data.commit?.slice(0, 8) ?? '—'}</span>
      </div>
      {data.files.length === 0 && <p className="viewer-empty">{t('没有代码改动')}</p>}
      {data.files.map((f, i) => (
        <details key={f.path} className="diff-file" open={i === 0}>
          <summary>
            <span className="mono">{f.path}</span>
            <span className="badge tone-muted">{t(FILE_STATUS[f.status] ?? f.status)}</span>
            {f.truncated && <span className="badge tone-warn">{t('补丁过大，已截断')}</span>}
          </summary>
          <DiffBody patch={f.patch} />
        </details>
      ))}
    </>
  );
}

const OUTCOME: Record<string, [string, string]> = {
  ok: ['通过', 'good'], check_failed: ['检查未通过', 'bad'], smoke_failed: ['冒烟测试失败', 'bad'], error: ['出错', 'bad'],
};

export function CodingView({ runId, route, it }: { runId: string; route: string; it: Pick<IterationRow, 'iteration'> }) {
  const t = useT();
  const history = useHistoryReader();
  const reader = history ?? api;
  const { data, error } = useFetch<CodingSummary>(() => reader.coding(runId, route, it.iteration), [runId, route, it.iteration]);
  if (error) return <ErrorNote error={error} />;
  if (!data) return <p className="viewer-empty">{t('正在读取…')}</p>;
  const duration = data.started && data.ended ? formatDuration(data.ended - data.started, t) : '—';
  return (
    <>
      <dl className="kv">
        <dt>{t('用时')}</dt><dd>{duration}</dd>
        <dt>{t('修复回合')}</dt><dd>{data.turns.length}</dd>
        <dt>{t('工具调用')}</dt><dd>{Object.entries(data.tools).map(([k, n]) => `${k} ${n}`).join(' · ') || '—'}</dd>
        <dt>{t('工具出错')}</dt><dd>{data.tool_errors}</dd>
        <dt>{t('权限')}</dt><dd>{t('批准 {a} · 拒绝 {d}', { a: data.permissions.approved, d: data.permissions.denied })}</dd>
        <dt>{t('改过的文件')}</dt><dd className="mono">{data.files_touched.join('\n') || '—'}</dd>
      </dl>
      {data.turns.map((turn) => {
        const [label, tone] = OUTCOME[turn.outcome] ?? [turn.outcome, 'muted'];
        return (
          <div key={turn.turn} className="card" style={{ padding: 12 }}>
            <div className="run-card-head">
              <strong>{t('第 {n} 回合', { n: turn.turn + 1 })}</strong>
              <span className="chips">
                <span className={`badge tone-${tone}`}>{t(label)}</span>
                <span className="muted small">{turn.seconds == null ? '' : formatDuration(turn.seconds, t)}</span>
              </span>
            </div>
            {turn.violations && turn.violations.length > 0 && <p className="tone-bad-text small">{t('越界：{v}', { v: turn.violations.join('；') })}</p>}
            {turn.summary && <p className="prose">{turn.summary}</p>}
          </div>
        );
      })}
    </>
  );
}

export function RecordView({ runId, route, it, metrics }: { runId: string; route: string; it: IterationRow; metrics: RunDetail['metrics'] }) {
  const t = useT();
  const history = useHistoryReader();
  const reader = history ?? api;
  const { data, error } = useFetch<Record<string, unknown>>(() => reader.record(runId, route, it.iteration), [runId, route, it.iteration]);
  const decision = (data?.decision ?? {}) as Record<string, unknown>;
  const list = (value: unknown) => (Array.isArray(value) ? value.map(String) : []);
  return (
    <>
      <h3>{t('机制判断')}</h3>
      <p className="prose">{it.assessment || '—'}</p>
      {data && <TuningDetails record={data} />}
      {list(decision.evidence_for).length > 0 && (<><h3>{t('支持的证据')}</h3><ul className="prose">{list(decision.evidence_for).map((x) => <li key={x}>{x}</li>)}</ul></>)}
      {list(decision.evidence_against).length > 0 && (<><h3>{t('反对的证据')}</h3><ul className="prose">{list(decision.evidence_against).map((x) => <li key={x}>{x}</li>)}</ul></>)}
      <h3>{t('下一步')}</h3>
      <p className="prose">{it.next_change ?? '—'}</p>
      <dl className="kv">
        <dt>{t('分支')}</dt><dd className="mono">{it.branch ?? '—'}</dd>
        <dt>{t('提交')}</dt><dd className="mono">{it.commit?.slice(0, 10) ?? '—'}</dd>
        <dt>{t('起步检查')}</dt><dd>{it.prequick?.metrics ? Object.entries(it.prequick.metrics).map(([k, v]) => `${metricLabel(metrics, k)} ${num(v, 4)}`).join(' · ') : '—'}</dd>
      </dl>
      {checkLines(it.check_gates, metrics).length > 0 && (<><h3>{t('检查门槛')}</h3>
        <ul className="prose">{checkLines(it.check_gates, metrics).map((c) => <li key={c.text} className={c.ok ? '' : 'tone-bad-text'}>{c.text}</li>)}</ul></>)}
      {error && <ErrorNote error={error} />}
      {!history && <ContextManifest runId={runId} family={route} iteration={it.iteration} />}
      {data && (
        <details>
          <summary>{t('完整记录（实测证据与决策）')}</summary>
          <pre className="code-block">{JSON.stringify(history ? data : { task: data.task, evidence: data.evidence, decision: data.decision }, null, 2)}</pre>
        </details>
      )}
    </>
  );
}

/** Notes for a route's next decision (R6); each shows whether that decision adopted it. Not a chat. */
export function ReplayTab({ runId, focus, onFocus, onStep1 }: { runId: string; focus: Focus | null; onFocus: (f: Focus) => void; onStep1: (on: boolean) => void }) {
  const t = useT();
  const history = useHistoryReader();
  const reader = history ?? api;
  // anchored on the round chosen in the workbench; picking another route here moves the right-hand viewer too
  const [anchor, setAnchor] = useState<Focus | null>(focus);
  const route = anchor?.route ?? null, iteration = anchor?.iteration ?? null;
  const { data, error } = useFetch(() => reader.evolution(runId, route, iteration), [runId, route, iteration]);
  useEffect(() => {
    if (focus && data && (data.route !== focus.route || !data.rounds.some((r) => r.iteration === focus.iteration))) setAnchor(focus);
  }, [focus?.route, focus?.iteration, data]);
  if (error) return <ErrorNote error={error} />;
  if (!data) return <p className="muted">{t('正在读取…')}</p>;
  return <div className="stack">
    {data.routes.length > 1 && <div className="seg" role="group" aria-label={t('路线')} style={{ alignSelf: 'flex-start' }}>
      {data.routes.map((r) => <button key={r.route} type="button" className={r.route === data.route ? 'on' : ''}
        onClick={() => { if (r.iterations.length) { const next = { route: r.route, iteration: r.iterations[r.iterations.length - 1] }; setAnchor(next); onFocus(next); } }}>{r.route}</button>)}
    </div>}
    <EvolutionStory data={data} t={t} onStep1={onStep1} focus={focus?.route === data.route ? focus.iteration : null}
      onRound={(k) => { if (data.route && (focus?.route !== data.route || focus.iteration !== k)) onFocus({ route: data.route, iteration: k }); }} />
  </div>;
}

function Report({ id, available }: { id: string; available: boolean }) {
  const t = useT();
  const [text, setText] = useState<string | null>(null);
  const [error, setError] = useState('');
  useEffect(() => {
    if (available) api.report(id).then(setText, (e: Error) => setError(e.message));
  }, [id, available]);
  if (!available) return <p className="muted">{t('暂无报告')}</p>;
  if (error) return <ErrorNote error={error} />;
  return <article className="card markdown"><div className="actions">{(['docx','pptx','md','xlsx'] as const).map(format => <a key={format} href={api.exportUrl(id, format)} download>{format.toUpperCase()}</a>)}</div><ReactMarkdown remarkPlugins={[remarkGfm]}>{text ?? t('正在读取…')}</ReactMarkdown></article>;
}

function Log({ id }: { id: string }) {
  const t = useT();
  const [text, setText] = useState<string | null>(null);
  useEffect(() => {
    api.log(id).then(setText, () => setText(''));
  }, [id]);
  return <pre className="code-block">{text === null ? t('正在读取…') : text || t('还没有运行日志')}</pre>;
}
