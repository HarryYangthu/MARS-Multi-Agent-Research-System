import type { Candidate, IterationRow, MetricsDecl, RunDetail, RunSummary, TechnicalPoint } from '../api';

type Fields = Record<string, unknown>;

export interface StudyEvidence {
  detail: RunDetail;
  records: ReadonlyMap<IterationRow, Fields>;
  recordErrors?: ReadonlyMap<IterationRow, string>;
}

export interface OverviewRun extends RunSummary {
  sourceProject?: { id: string; name: string };
}

export const studyKey = (run: OverviewRun) => run.sourceProject ? JSON.stringify([run.sourceProject.id, run.id]) : run.id;

export interface OverviewCandidate {
  key: string;
  run: OverviewRun;
  detail?: RunDetail;
  point?: TechnicalPoint;
  route?: string;
  row?: IterationRow;
  record?: Fields;
  recordError?: string;
  frontier?: Candidate;
  status: '最终入选' | '达标候选' | '未达标' | '筛选通过' | '筛选未通过' | '实现失败' | '评测失败' | '已评测' | '待评测' | '仅提案';
  title: string;
  description?: string;
}

export const object = (value: unknown): Fields =>
  value && typeof value === 'object' && !Array.isArray(value) ? value as Fields : {};
const number = (value: unknown): value is number => typeof value === 'number' && Number.isFinite(value);
const fieldNumber = (value: unknown) => number(value) ? value : null;

function iterationStatus(row: IterationRow, final: boolean): OverviewCandidate['status'] {
  if (final) return '最终入选';
  if (row.implemented === false) return '实现失败';
  const verified = Object.values(row.verify ?? {});
  const screened = Object.values(row.screen ?? {});
  const entries = verified.length ? verified : screened;
  if (entries.length && entries.every(entry => entry.ok === false)) return '评测失败';
  if (row.verify_passed === true) return '达标候选';
  if (row.verify_passed === false || (verified.length && row.result_level === 'not_reached')) return '未达标';
  if (row.screen_passed === true) return '筛选通过';
  if (row.screen_passed === false) return '筛选未通过';
  if (row.result_level === 'not_reached') return '未达标';
  return entries.length ? '已评测' : '待评测';
}

export function overviewCandidates(runs: OverviewRun[], studies: ReadonlyMap<string, StudyEvidence>) {
  const candidates: OverviewCandidate[] = [];
  for (const run of runs) {
    if (run.draft) continue;
    const key = studyKey(run);
    const study = studies.get(key);
    const detail = study?.detail;
    const points = run.technical_points ?? detail?.technical_points ?? [];
    for (const route of detail?.routes ?? []) {
      const point = points.find(item => item.route === route.id && item.title === route.title);
      for (const row of route.iterations) {
        const frontier = (run.frontier ?? detail?.frontier ?? []).find(item =>
          item.family === route.id && (
            item.details?.iteration === row.iteration || (
              item.details?.iteration == null && item.id === `${run.id}-${route.id}-i${row.iteration}`
            )
          ) && (!item.commit_hash || item.commit_hash === row.commit));
        const final = run.state === 'finished' && !run.task_error && run.result_level !== 'not_reached'
          && frontier?.stage === 'confirm' && frontier.details?.feasible !== false;
        candidates.push({
          key: JSON.stringify([key, route.id, row.iteration]),
          run, detail, route: route.id, row, point: row.iteration === 1 ? point : undefined,
          record: study?.records.get(row), recordError: study?.recordErrors?.get(row), frontier, status: iterationStatus(row, final),
          title: row.iteration > 1 && row.summary ? row.summary.split('。')[0] : (point?.title || route.title || route.id),
          description: row.summary || (row.iteration === 1 ? point?.description : undefined),
        });
      }
    }
    for (const point of points) {
      if (point.route && (point.iterations || detail?.routes.some(route => route.id === point.route && route.iterations.length))) continue;
      candidates.push({
        key: JSON.stringify([key, point.round, point.id, 'proposal']),
        run, detail, point, title: point.title, description: point.description, status: '仅提案',
      });
    }
  }
  return candidates.sort((a, b) => Number(b.status === '最终入选') - Number(a.status === '最终入选')
    || Number(a.status === '仅提案') - Number(b.status === '仅提案'));
}

export function evaluation(candidate: OverviewCandidate) {
  const row = candidate.row;
  const verify = Object.keys(row?.verify ?? {}).length > 0;
  const entries = Object.entries((verify ? row?.verify : row?.screen) ?? {});
  const metrics: MetricsDecl | undefined = candidate.detail?.metrics;
  const primary = metrics?.primary ?? entries.find(([, entry]) => entry.primary)?.[1].primary;
  const unit = primary ? metrics?.fields?.[primary]?.unit ?? '' : '';
  const gates = object(candidate.detail?.contract.targets).gates;
  const compatible = Array.isArray(gates) ? gates.map(object).filter(gate =>
    typeof gate.metric === 'string' && (metrics?.fields?.[gate.metric]?.unit ?? '') === unit) : [];
  const limit = verify && compatible.length > 0 && compatible.every(gate =>
    gate.relative !== true && number(gate.max_worse) && gate.max_worse === compatible[0].max_worse)
    ? fieldNumber(compatible[0].max_worse) : null;
  const gaps = entries.flatMap(([data, entry]) => {
    const gated = Object.keys(entry.gates ?? {}).filter(key => (metrics?.fields?.[key]?.unit ?? '') === unit);
    const applicable = gated.length ? gated : [entry.primary ?? primary];
    const values = applicable.flatMap(key => key && number(entry.worse_by?.[key]) ? [entry.worse_by[key]] : []);
    return !values.length || entry.ok === false ? [] : [{ data, value: Math.max(...values) }];
  });
  return { entries, gaps, verify, unit, limit,
    worst: gaps.reduce<typeof gaps[number] | null>((max, row) =>
    !max || row.value > max.value ? row : max, null) };
}

function checks(candidate: OverviewCandidate) {
  return object(object(candidate.record?.evidence).checks);
}

export function resources(candidate: OverviewCandidate) {
  const resource = object(checks(candidate).resource);
  const gates = [...(candidate.frontier?.details?.gates ?? []), ...(candidate.row?.check_gates?.gates ?? [])];
  const contractChecks = object(candidate.detail?.contract.targets).checks;
  const get = (field: string) => {
    const gate = gates.find(item => item.check === 'resource' && item.field === field);
    const contract = Array.isArray(contractChecks) ? contractChecks.map(object).find(item => item.check === 'resource' && item.field === field) : undefined;
    const values = gate?.values ?? [];
    return {
      value: fieldNumber(resource[field]) ?? (values.length && values.every(number) ? Math.min(...values) : null),
      target: fieldNumber(gate?.min ?? contract?.min),
    };
  };
  const total = get('min_total_reduction'), logic = get('min_logic_reduction');
  const config = resource.candidate;
  const baselineOnly = config != null && typeof config === 'object' && !Array.isArray(config) && !Object.keys(config).length
    && Object.keys(object(resource.scenarios)).length > 0
    && resource.min_total_reduction === 0 && resource.min_logic_reduction === 0;
  return { total, logic, baselineOnly, nature: typeof resource.nature === 'string' ? resource.nature : '' };
}

export function architectureSettings(candidate: OverviewCandidate) {
  const evidence = checks(candidate);
  const scope = object(object(evidence.scope).candidate);
  const resource = object(object(evidence.resource).candidate);
  const params = Object.keys(scope).length ? scope : resource;
  return Object.entries(params).flatMap(([key, value]) =>
    typeof value === 'string' || typeof value === 'boolean' || number(value) ? [[key, value] as const] : []);
}

export const isStructure = (name: string) =>
  /architecture|model[-_ ]structure|架构|结构图|\.(?:mmd|mermaid|drawio)$/i.test(name);

export const isSpectrum = (name: string) => /spec(?:trum|tra)|psd|频谱|功率谱/i.test(name);
