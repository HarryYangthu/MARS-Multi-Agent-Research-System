import { useEffect, useRef, useState, type ReactNode } from 'react';
import { api, studyHref, type Artifact, type IterationRow } from '../api';
import { projectPageHref } from '../projects';
import { useDatasetName } from '../useDatasetName';
import { formatNumber } from '../format';
import { verificationLabel } from '../metrics';
import { useT } from '../prefs';
import { userStopped } from '../vocabulary';
import { ErrorNote } from '../components/ui';
import { MetricTable } from '../components/Metrics';
import { MermaidView, StructureView } from '../components/StructureView';
import { ResultLevel } from '../components/TaskBadge';
import {
  architectureSettings, evaluation, isSpectrum, isStructure, object, overviewCandidates, resources, studyKey,
  type OverviewCandidate, type OverviewRun, type StudyEvidence,
} from './overviewEvidence';
import './overview.css';

const hasFinalEvidence = (run: OverviewRun) => Number(run.state === 'finished' && !userStopped(run.stop_reason) && !run.task_error && run.result_level !== 'not_reached'
  && Boolean(run.frontier?.some(item => item.stage === 'confirm' && item.details?.feasible !== false)));

function useStudies(runs: OverviewRun[]) {
  const plan = JSON.stringify(runs.filter(run => !run.draft && (run.routes?.length || run.technical_points?.some(point => point.route)))
    .sort((a, b) => hasFinalEvidence(b) - hasFinalEvidence(a))
    .map(run => [studyKey(run), run.id, run.sourceProject?.id, run.events, run.state, run.routes?.map(route => route.id)]));
  const cached = useRef(new Map<string, string>());
  const [studies, setStudies] = useState(new Map<string, StudyEvidence>());
  const [errors, setErrors] = useState(new Map<string, string>());
  const [loading, setLoading] = useState(false);
  const [attempt, retry] = useState(0);

  useEffect(() => {
    let active = true;
    const entries = (JSON.parse(plan) as [string, string, string | null, number, string, string[] | null][])
      .filter(entry => cached.current.get(entry[0]) !== JSON.stringify(entry));
    setLoading(entries.length > 0);
    setErrors(new Map());
    let index = 0;
    async function worker() {
      while (active && index < entries.length) {
        const entry = entries[index++];
        const [key, id, project] = entry;
        const projectId = project ?? undefined;
        try {
          const detail = await api.run(id, projectId);
          if (!active) break;
          const records = new Map<IterationRow, Record<string, unknown>>();
          const recordErrors = new Map<IterationRow, string>();
          const publish = () => {
            const study = { detail, records: new Map(records), recordErrors: new Map(recordErrors) };
            setStudies(previous => new Map(previous).set(key, study));
          };
          publish();
          for (const route of detail.routes) {
            for (const row of route.iterations) {
              if (!active) break;
              if (!row.commit && !row.implemented && !Object.keys(row.verify ?? {}).length && !Object.keys(row.screen ?? {}).length) continue;
              try {
                records.set(row, await api.record(id, route.id, row.iteration, projectId));
              } catch (error) {
                recordErrors.set(row, (error as Error).message);
              }
              if (active) publish();
            }
          }
          if (active && !recordErrors.size) cached.current.set(key, JSON.stringify(entry));
        } catch (error) {
          if (active) setErrors(previous => new Map(previous).set(key, (error as Error).message));
        }
      }
    }
    void Promise.all([worker(), worker()]).then(() => { if (active) setLoading(false); });
    return () => { active = false; };
  }, [plan, attempt]);

  return { studies, errors, loading, retry: () => retry(value => value + 1) };
}

const percent = (value: number | null) => value === null ? '—' : `${(value * 100).toFixed(2)}%`;
const signed = (value: number, unit: string, showUnit = true) => `${value > 0 ? '+' : ''}${(
  unit === 'dB' && (value === 0 || Math.abs(value) >= .005) ? value.toFixed(2) : formatNumber(value, 3)
)}${showUnit && unit ? ' ' + unit : ''}`;

function candidateCopy(candidate: OverviewCandidate) {
  if (!candidate.row || candidate.row.iteration === 1 || candidate.title !== candidate.description) return candidate;
  const settings = architectureSettings(candidate);
  if (!settings.length) return candidate;
  return {
    title: candidate.title,
    description: settings.slice(0, 3).map(([key, value]) => `${key} = ${value}`).join(' · '),
  };
}

function CandidateStatus({ candidate }: { candidate: OverviewCandidate }) {
  const t = useT();
  return <span className={`badge ${candidate.status === '最终入选' ? 'overview-final-badge' : ''}`}>{t(candidate.status)}</span>;
}

function CandidateIdentity({ candidate }: { candidate: OverviewCandidate }) {
  const t = useT();
  return <span className="mono small muted">
    {candidate.row ? `${candidate.route} · ${t('第 {n} 轮', { n: candidate.row.iteration })}` : candidate.point?.id}
  </span>;
}

function CandidateSummary({ candidate }: { candidate: OverviewCandidate }) {
  const t = useT();
  const datasetName = useDatasetName();
  const name = (id: string) => candidate.run.sourceProject ? id : datasetName(id);
  const copy = candidateCopy(candidate);
  const result = evaluation(candidate);
  const estimate = resources(candidate);
  const negative = Math.abs(Math.min(0, ...result.gaps.map(row => row.value))) * 1.2;
  const positive = Math.max(0, result.limit ?? 0, ...result.gaps.map(row => row.value)) * 1.2;
  const min = -(negative >= 1 ? Math.ceil(negative) : negative);
  const max = positive >= 1 ? Math.ceil(positive * 2) / 2 : positive;
  const range = max - min || 1;
  const position = (value: number) => 100 * (value - min) / range;
  const zero = position(0);
  const ticks = min < 0 ? [min, min / 2, 0] : max > 0 ? [0, max / 2, max] : [0];
  const targets = [estimate.total.target, estimate.logic.target].filter(value => value !== null);
  const commonTarget = targets.length && targets.every(value => value === targets[0]) ? targets[0] : null;
  const hasResources = !estimate.baselineOnly && (estimate.total.value !== null || estimate.logic.value !== null);
  return <section className="stack overview-result" aria-label={t('方案总览')}>
    <div className="actions overview-result-heading">
      <CandidateStatus candidate={candidate} />
      <h2>{copy.title}</h2>
      {copy.description && copy.description !== copy.title && <p className="small muted overview-summary-line">{copy.description}</p>}
      {candidate.run.sourceProject && <span className="tag">{candidate.run.sourceProject.name}</span>}
    </div>
    <div className="overview-metric-panels">
      <section className="card stack overview-performance-panel">
        <div className="section-head"><h3><span aria-hidden="true">∿</span>{t(result.verify ? '性能复验' : result.entries.length ? '性能筛选' : '性能评测')}</h3>
          {result.limit !== null && <span className="muted small">{t('门槛')} ≤ {formatNumber(result.limit)} {result.unit}</span>}</div>
        {result.worst ? <>
          <div className="actions overview-readout"><strong>{signed(result.worst.value, result.unit, false)}{result.unit && <> <small>{result.unit}</small></>}</strong>
            <div><span className="small muted">{t('最差性能回退')}</span><b>{name(result.worst.data)}</b></div></div>
          <ul className="overview-sample-bars" aria-label={t('各样本相对基线')}>
            {result.gaps.map(row => <li key={row.data}>
              <span>{name(row.data)}</span><span className="overview-metric-track" aria-hidden="true">
                <i className={row.value < 0 ? 'improved' : 'regressed'} style={{ left: Math.min(zero, zero + 100 * row.value / range) + '%', width: 100 * Math.abs(row.value) / range + '%' }} />
                <b style={{ left: zero + '%' }} /></span>
              <strong>{signed(row.value, result.unit, false)}</strong></li>)}
            <li className="overview-axis muted" aria-hidden="true"><span /><span>{ticks.map(value =>
              <span key={value} style={{ left: position(value) + '%' }}>{formatNumber(value, 2)}</span>)}</span><span>{result.unit}</span></li>
          </ul>
          <div className="overview-legend small muted"><span><i className="improved" />{t('改善')}</span><span><i className="regressed" />{t('回退')}</span></div>
        </> : <p className="muted small">{t('暂无可比较的性能记录')}</p>}
      </section>
      <section className="card stack overview-resource-panel">
        <div className="section-head"><h3 title={estimate.nature || undefined}><span aria-hidden="true">▱</span>{t('资源估算')}</h3>
          {hasResources && commonTarget !== null && <span className="muted small">{t('门槛')} ≥ {formatNumber(commonTarget * 100)}%</span>}</div>
        {estimate.baselineOnly ? <p className="muted small">{t('仅有基线配置估算，尚无该改动的资源降幅')}</p>
          : !hasResources
          ? <p className="muted small">{t('暂无资源估算')}</p>
          : <div className="stack overview-resource-gauges">{([[t('总资源降幅'), estimate.total], [t('逻辑降幅'), estimate.logic]] as const).map(([label, entry]) =>
            entry.value === null ? null : <div className="stack overview-resource-metric" key={label}>
              <div className="section-head"><span className="muted">{label}</span><strong>{(entry.value * 100).toFixed(2)}<small>%</small></strong></div>
              <span className="overview-metric-track" aria-hidden="true">
                <i style={{ width: Math.max(0, Math.min(100, entry.value * 100)) + '%' }} />
                {entry.target !== null && entry.target >= 0 && entry.target <= 1 && <b style={{ left: entry.target * 100 + '%' }} />}</span>
              {commonTarget === null && entry.target !== null && <span className="muted small">{t('门槛')} ≥ {percent(entry.target)}</span>}
            </div>)}
            <div className="overview-resource-axis small muted" aria-hidden="true">
              <span>0%</span>{commonTarget !== null && commonTarget > 0 && commonTarget < 1 &&
                <span style={{ left: commonTarget * 100 + '%' }}>{formatNumber(commonTarget * 100)}%</span>}<span>100%</span>
            </div></div>}
        {hasResources && <p className="small muted overview-legend">{t('相对基线 · 各场景最低降幅')}</p>}
      </section>
    </div>
  </section>;
}

function CandidateButton({ candidate, selected, open }: { candidate: OverviewCandidate; selected: boolean; open: () => void }) {
  const t = useT();
  const { title } = candidate;
  const result = evaluation(candidate);
  const estimate = resources(candidate);
  return <button type="button" className="card overview-candidate-button" aria-expanded={selected} aria-controls="overview-candidate-detail" onClick={open}>
    <span className="section-head"><CandidateIdentity candidate={candidate} /><CandidateStatus candidate={candidate} /></span>
    <strong className="overview-candidate-name">{title}</strong>
    <span className="overview-candidate-metrics">
      <span><small>{t('最差回退')}</small><b>{result.worst ? signed(result.worst.value, result.unit) : '—'}</b></span>
      <span><small>{t('总资源降幅')}</small><b>{percent(estimate.baselineOnly ? null : estimate.total.value)}</b></span>
      <span><small>{t('逻辑降幅')}</small><b>{percent(estimate.baselineOnly ? null : estimate.logic.value)}</b></span>
    </span>
    {estimate.baselineOnly && <span className="small muted">{t('仅有基线配置估算')}</span>}
    <span className="small muted overview-candidate-study">
      {[candidate.run.sourceProject?.name, candidate.run.title || candidate.run.id].filter(Boolean).join(' · ')}
    </span>
  </button>;
}

function EvidenceFigure({ src, label }: { src: string; label: string }) {
  const t = useT();
  const [failed, setFailed] = useState(false);
  return <figure className="eval-figure">
    {failed ? <p className="muted small">{t('图像无法载入')}</p>
      : <a href={src} target="_blank" rel="noreferrer"><img src={src} alt={label} loading="lazy" onError={() => setFailed(true)} /></a>}
    <figcaption>{label}</figcaption>
  </figure>;
}

function CandidateDetails({ candidate, artifacts, artifactError, retryArtifacts, retryRecords, close }: {
  candidate: OverviewCandidate; artifacts: Artifact[] | null; artifactError: string;
  retryArtifacts: () => void; retryRecords: () => void; close: () => void;
}) {
  const t = useT();
  const datasetName = useDatasetName();
  const copy = candidateCopy(candidate);
  const { run, row, route, point } = candidate;
  const projectId = run.sourceProject?.id;
  const detailPanel = useRef<HTMLElement>(null);
  useEffect(() => { if (projectId) detailPanel.current?.scrollIntoView({ block: 'start' }); }, [projectId]);
  const name = (id: string) => projectId ? id : datasetName(id);
  const assessment = row?.assessment || point?.conclusion;
  const result = evaluation(candidate);
  const metrics = candidate.detail?.metrics;
  const confirmation = object(object(candidate.record?.evidence).confirm);
  const files = row && route ? (artifacts ?? []).filter(item => item.run_id === run.id && item.route === route
    && item.iteration === row.iteration && (!item.commit || item.commit === row.commit)) : [];
  const patch = files.find(item => item.kind === 'code' && item.extension === '.patch');
  const imageNames = Object.keys(row?.plots ?? {}).sort();
  const figures = route && row ? imageNames.map(path => ({ path, url: api.runPlotUrl(run.id, route, path, row.iteration, projectId) })) : [];
  const localFigures = files.filter(item => item.kind === 'fig' && !imageNames.some(path => item.relative_path.endsWith('/plots/' + path)));
  const diagramArtifact = (item: Artifact) => isStructure(item.relative_path) || isStructure(item.title);
  const diagrams = localFigures.filter(diagramArtifact);
  const structureFiles = files.filter(item => ['.mmd', '.mermaid', '.drawio'].includes(item.extension));
  const structurePlots = figures.filter(item => isStructure(item.path));
  const recordedParams = architectureSettings(candidate);
  const plots = figures.filter(item => !isStructure(item.path));
  const otherFigures = localFigures.filter(item => !diagramArtifact(item));
  const hasSpectrum = plots.some(item => isSpectrum(item.path))
    || otherFigures.some(item => isSpectrum(item.title) || isSpectrum(item.relative_path));
  const runHref = studyHref(run) + (row && route ? `?route=${encodeURIComponent(route)}&iteration=${row.iteration}` : '');
  const researchUrl = projectId ? projectPageHref(runHref, projectId) : runHref;
  return <article id="overview-candidate-detail" className="card stack overview-candidate-detail" ref={detailPanel}>
    <header className="section-head overview-detail-header">
      <div className="stack"><CandidateIdentity candidate={candidate} /><h3>{copy.title}</h3>
        {run.sourceProject && <span className="small muted">{run.sourceProject.name}</span>}</div>
      <div className="actions">
        {patch && <a className="button primary" href={api.artifactUrl(patch.id, true, projectId)} download>{t('导出代码改动')}</a>}
        <a className="button" href={researchUrl}>{t('打开研究')}</a>
        <button type="button" onClick={close}>{t('收起')}</button>
      </div>
    </header>
    {artifactError && <div className="actions"><ErrorNote error={artifactError} /><button type="button" onClick={retryArtifacts}>{t('重试')}</button></div>}
    {candidate.recordError && <div className="actions"><ErrorNote error={candidate.recordError} /><button type="button" onClick={retryRecords}>{t('重试')}</button></div>}
    <section className="stack">
      <h4>{t('方案说明')}</h4>
      <div className="actions"><CandidateStatus candidate={candidate} /><ResultLevel level={result.verify ? row?.result_level : null} />
        {row?.commit && <span className="mono small muted">{row.commit.slice(0, 12)}{row.base_commit && ` ← ${row.base_commit.slice(0, 12)}`}</span>}
      </div>
      <p>{copy.description || t('暂无方案描述')}</p>
      {candidate.description && copy.description !== candidate.description && <details>
        <summary>{t('原始方案记录')}</summary><p>{candidate.description}</p>
      </details>}
      {assessment && assessment !== candidate.description && <p>{assessment}</p>}
      {row && !patch && !artifactError && <p className="small muted">{t(artifacts ? '暂无可下载的代码补丁' : '正在读取产物…')}</p>}
    </section>
    <section className="stack">
      <h4>{t('架构图')}</h4>
      {point?.diagram && <><span className="muted small">{t('提案结构图')}</span><MermaidView text={point.diagram} /></>}
      {structureFiles.map(item => <StructureView key={item.id} item={item} projectId={projectId} />)}
      {(structurePlots.length > 0 || diagrams.length > 0) && <div className="overview-evidence-grid">
        {structurePlots.map(item => <EvidenceFigure key={item.url} src={item.url} label={item.path} />)}
        {diagrams.map(item => <EvidenceFigure key={item.id} src={api.artifactUrl(item.id, false, projectId)} label={item.title} />)}
      </div>}
      {recordedParams.length > 0 && <figure className="overview-architecture">
        <figcaption>{t('本轮归档的模块配置')}</figcaption>
        <dl>{recordedParams.map(([key, value]) => <div key={key}><dt>{key}</dt>
          <dd>{String(value)}</dd></div>)}</dl>
      </figure>}
      {!point?.diagram && !structureFiles.length && !structurePlots.length && !diagrams.length && !recordedParams.length
        && <p className="small muted">{t('暂无架构图或模块配置')}</p>}
    </section>
    <section className="stack">
      <h4>{t('仿真结果')}</h4>
      {typeof confirmation.passed === 'boolean' && <div className="actions small">
        <span className={confirmation.passed ? 'tone-good-text' : 'tone-bad-text'}>
          {t(confirmation.passed ? '多种子确认通过' : '多种子确认未通过')}</span>
        {Array.isArray(confirmation.seeds) && confirmation.seeds.length > 0 && <span className="muted">{t('种子')} · {confirmation.seeds.join(' / ')}</span>}
      </div>}
      {result.entries.length > 0 && metrics ? <>
        <span className="muted small">{result.verify ? verificationLabel(row?.training, t) : t('筛选')}</span>
        {result.entries.map(([dataset, entry]) => <div key={dataset}><strong>{name(dataset)}</strong><MetricTable entry={entry} metrics={metrics} /></div>)}
      </> : <p className="small muted">{t('暂无仿真结果')}</p>}
    </section>
    <section className="stack">
      <h4>{t('频谱与仿真图')}</h4>
      {!hasSpectrum && <p className="small muted">{t(row && !artifacts && !artifactError ? '正在读取产物…' : '本轮暂无归档频谱')}</p>}
      {(plots.length > 0 || otherFigures.length > 0) && <div className="overview-evidence-grid">
        {plots.map(item => <EvidenceFigure key={item.url} src={item.url} label={item.path} />)}
        {otherFigures.map(item => <EvidenceFigure key={item.id} src={api.artifactUrl(item.id, false, projectId)} label={item.title} />)}
      </div>}
    </section>
  </article>;
}

export function OverviewCandidates({ runs, title, tools, navigation, children }: {
  runs: OverviewRun[] | null; title?: string; tools?: ReactNode; navigation?: ReactNode; children?: ReactNode;
}) {
  const t = useT();
  const [layout, setLayout] = useState<'cards' | 'list'>('cards');
  const [chosen, setChosen] = useState<string | null>(null);
  const [artifactResult, setArtifactResult] = useState<{ key: string; items: Artifact[] | null; error: string } | null>(null);
  const [artifactAttempt, retryArtifacts] = useState(0);
  const { studies, errors, loading, retry } = useStudies(runs ?? []);
  const allCandidates = overviewCandidates(runs ?? [], studies);
  const candidates = allCandidates.filter(candidate => !['未达标', '实现失败', '评测失败', '筛选未通过'].includes(candidate.status));
  const selected = candidates.find(candidate => candidate.key === chosen);
  const featured = (selected?.row ? selected : null)
    ?? candidates.find(candidate => candidate.status === '最终入选')
    ?? candidates.find(candidate => candidate.status === '达标候选');
  const artifactKey = selected?.row ? JSON.stringify([studyKey(selected.run), selected.run.events]) : '';
  const artifactProject = selected?.run.sourceProject?.id;
  const artifacts = artifactResult?.key === artifactKey ? artifactResult.items : null;
  const artifactError = artifactResult?.key === artifactKey ? artifactResult.error : '';
  useEffect(() => {
    if (!artifactKey || artifacts) return;
    let active = true;
    api.artifacts(artifactProject).then(items => { if (active) setArtifactResult({ key: artifactKey, items, error: '' }); },
      error => { if (active) setArtifactResult({ key: artifactKey, items: null, error: (error as Error).message }); });
    return () => { active = false; };
  }, [artifactKey, artifactProject, artifacts, artifactAttempt]);

  const proposals = candidates.filter(candidate => candidate.status === '仅提案');
  const evaluated = candidates.filter(candidate => candidate.status !== '仅提案');
  const contractId = featured?.detail?.contract.id;
  const version = typeof contractId === 'string' ? /(?:^|[-_])v(\d+)(?=$|[-_])/i.exec(contractId)?.[1] : undefined;
  const samples = featured ? evaluation(featured).gaps.length : 0;
  const contractLabel = samples ? [
    version ? t('V{n} 约定', { n: version }) : t('评测约定'),
    t('{n} 份样本', { n: samples }),
  ].join(' · ') : '';
  const list = (rows: OverviewCandidate[]) => <div className={`overview-candidate-grid ${layout === 'list' ? 'list' : ''}`}>
    {rows.map(candidate => <CandidateButton key={candidate.key} candidate={candidate} selected={candidate.key === chosen}
      open={() => setChosen(candidate.key === chosen ? null : candidate.key)} />)}
  </div>;

  return <div className="stack overview-candidates">
    {(title || featured) && <header className="section-head overview-page-title">
      {title ? <h1>{title}</h1> : <h2>{t('方案总览')}</h2>}
      <div className="actions">{!children && contractLabel && <span className="small muted">{contractLabel}</span>}{tools}</div>
    </header>}
    {!children && featured && <CandidateSummary candidate={featured} />}
    {!children && !featured && !loading && !errors.size && allCandidates.some(candidate => candidate.row) &&
      <p className="card small muted">{t('暂无复验达标方案')}</p>}
    {navigation}
    {children ?? <>
    <div className="section-head">
      <h2>{t('候选方案')}</h2>
      {!!candidates.length && <div className="seg" role="group" aria-label={t('候选方案布局')}>
        <button type="button" className={layout === 'cards' ? 'on' : ''} aria-pressed={layout === 'cards'} onClick={() => setLayout('cards')}>{t('卡片')}</button>
        <button type="button" className={layout === 'list' ? 'on' : ''} aria-pressed={layout === 'list'} onClick={() => setLayout('list')}>{t('列表')}</button>
      </div>}
    </div>
    {loading && <p className="small muted" role="status">{t('正在读取候选记录…')}</p>}
    {[...errors].map(([key, error]) => {
      const run = runs?.find(item => studyKey(item) === key);
      return <ErrorNote key={key} error={[run?.sourceProject?.name, run?.title || run?.id || key, error].filter(Boolean).join(' · ')} />;
    })}
    {errors.size > 0 && <div><button type="button" onClick={retry}>{t('重试')}</button></div>}
    {!candidates.length && !loading && !errors.size && <p className="small muted">{t(!runs ? '正在读取…'
      : allCandidates.length ? '暂无可展示的候选方案' : '暂无提案或仿真记录')}</p>}
    {evaluated.length ? list(evaluated) : list(proposals)}
    {evaluated.length > 0 && proposals.length > 0 && <details className="overview-proposals">
      <summary>{t('仅提案')} · {proposals.length}</summary>
      {list(proposals)}
    </details>}
    {selected && <CandidateDetails key={selected.key} candidate={selected} artifacts={artifacts} artifactError={artifactError}
      retryRecords={retry} retryArtifacts={() => retryArtifacts(value => value + 1)} close={() => setChosen(null)} />}
    </>}
  </div>;
}
