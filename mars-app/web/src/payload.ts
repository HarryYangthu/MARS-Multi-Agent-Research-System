/** Read defaults for incomplete/older artifacts. Missing measurements remain null. */
type Shape = null | string | number | boolean | Shape[] | { [key: string]: Shape };
export function shape(value: unknown, schema: Shape): unknown {
  if (Array.isArray(schema)) return Array.isArray(value) ? value.filter((item) => item != null).map((item) => schema.length ? shape(item, schema[0]) : item) : [];
  if (schema && typeof schema === 'object') {
    const row = value && typeof value === 'object' && !Array.isArray(value) ? value as Record<string, unknown> : {};
    if ('$entry' in schema) return Object.fromEntries(Object.entries(row).filter(([, item]) => item != null).map(([key, item]) => [key, shape(item, schema.$entry)]));
    return { ...row, ...Object.fromEntries(Object.entries(schema).map(([key, field]) => [key, Array.isArray(field) && !field.length && ['x', 'y', 'box', 'values', 'range', 'vector'].includes(key) ? (Array.isArray(row[key]) ? row[key] : []) : shape(row[key], field)])) };
  }
  return value ?? schema;
}
const metrics = { primary: null, fields: {} }, checks = { gates: [{ values: [], field: '', check: '' }] };
const contract = { title: '', objective: '', constraints: [], targets: { gates: [{}], checks: [{}] }, budget: {}, skills: [] };
const contractFields = new Set(['id', 'title', 'objective', 'constraints', 'targets', 'budget', 'approval_mode', 'human_approval', 'approval_timeout_hours', 'skills', 'context', 'memory', 'execution', 'external_research', 'external_papers', 'task_type', 'strategy', 'inheritance', 'discussion_id', 'editable_files', 'max_parallel']);
export function reviewContract(value: unknown, projectExternalResearch = true) {
  const spec = (value ?? {}) as { external_research?: boolean; external_papers?: number | 'model'; budget?: { research_sources?: number } };
  const enabled = spec.external_papers === undefined ? spec.budget?.research_sources !== 0 : spec.external_papers !== 0;
  return { external_research: projectExternalResearch && spec.external_research !== false && enabled,
    project_external_research: projectExternalResearch, requested_external_research: spec.external_papers !== 0 && (spec.external_research === true || (spec.external_research !== false && enabled)), unrecognized_fields: Object.keys(spec).filter((key) => !contractFields.has(key)).sort() };
}
const iteration = { screen: {}, verify: {}, screen_gap: {}, check_gates: checks, implementation: { files: [] } };
const round = { round: 'r0', stages: [{ key: '', label: '', done: false }], directions: [], cards: { total: 0, verified: 0 }, ranking: [{ precheck: [] }], handoff: [] };
const run = { id: '', title: '', state: 'new', kind: 'rsi', contract, metrics, routes: [{ id: '', iterations: [iteration] }], step1: [round], datasets: [], alerts: [] };
const task = { id: '', params: {}, completed_steps: [], command: { text: '' } };
const experiment = { id: '', metrics: {}, checks: {}, details: {}, budget: {}, derived: {} };
const project = { id: '', name: '', path: '', config: {} };
const models = { providers: { $entry: {} }, roles: { $entry: {} }, fallbacks: {}, profiles: { $entry: {} }, keys: { $entry: {} }, checks: { $entry: { report: null } }, env_files: [], roles_required: [] };
const search = { keys: [], datasets: [], metrics };
const hpo = { id: '', spec: { title: '', datasets: [], target: {}, params: [] }, counts: {}, trials: [{ params: {}, datasets: {} }] };
const verify = { id: '', run_id: '', title: '', datasets: [], results: {}, targets: {}, comparison: { metrics, datasets: { $entry: { metrics: {}, plots: { candidate: [], baseline: [] } } }, check_gates: checks } };
const chartSpec = { title: '', type: 'line', series: [{ source: {} }] };
const chart = { title: '', type: 'line', series: [{ x: [], y: [], source: {} }], nodes: [], links: [] };
const report = { title: '', blocks: [{ type: 'text' }] };
const story = { round: 'r0', directions: [], questions: [{ paper_queries: [], web_queries: [], question: '' }], engines: [], queries: [], hits: { $entry: [] }, web_queries: [], lanes: [{ titles: [] }], picks: [], cards: [], proposals: [{ precheck: [], critiques: [{ issues: [] }], rebuttals: [], judge_scores: [] }], approved: [] };
const evolution = { routes: [{ iterations: [] }], rounds: [{ modules: { $entry: [] }, checks, tensors: [{ shape: [] }], ladder: { screen: {}, verify: {} }, screen_gap: {}, verify_gap: {} }], researcher: [{ approve: [] }] };
export const normalizeChart = <T,>(value: T): T => shape(value, chart) as T;
export const normalizeEvolution = <T,>(value: T): T => {
  const row = shape(value, evolution) as Record<string, unknown>;
  if (row.step1) row.step1 = shape(row.step1, story);
  return row as T;
};
export const normalizeContract = <T,>(value: T): T => shape(value, contract) as T;
export const normalizeRun = <T,>(value: T): T => {
  const row = shape(value, run) as Record<string, unknown>;
  for (const key of ['frontier', 'frontier_view', 'closest']) if (Array.isArray(row[key])) row[key] = (row[key] as unknown[]).filter((item) => item != null).map((item) => {
    const candidate = shape(item, { details: {} }) as Record<string, unknown>;
    if (candidate.display) candidate.display = shape(candidate.display, { objectives: [{}], constraints: [{ values: [] }] });
    return candidate;
  });
  if (row.followups) row.followups = shape(row.followups, [{ rows: [{ metrics: {} }], source: {} }]);
  if (row.controls) row.controls = shape(row.controls, { suggestions: [{ text: '' }] });
  if (row.pending_node) row.pending_node = shape(row.pending_node, { id: '', kind: '', payload: {} });
  return row as T;
};
export const normalizeRound = <T,>(value: T): T => shape(value, round) as T;

/** The transport owns collection/object shape; components own optional display decisions. */
export function normalizePayload(path: string, value: unknown, method = 'GET'): unknown {
  const p = path.split('?')[0];
  if (method === 'POST' && ['/api/runs', '/api/commands', '/api/figures', '/api/reports', '/api/verify', '/api/hpo'].includes(p)) return shape(value, {});
  let schema: Shape | undefined;
  if (p === '/api/health') schema = {};
  else if (p === '/api/runs') return (Array.isArray(value) ? value : []).filter((item) => item != null).map(normalizeRun);
  else if (/^\/api\/runs\/[^/]+$/.test(p)) return normalizeRun(value);
  else if (/\/events$|\/notes$/.test(p)) schema = [];
  else if (/\/diff$/.test(p)) schema = { files: [{ path: '', patch: '' }] };
  else if (/\/coding$/.test(p)) schema = { tools: {}, permissions: {}, files_touched: [], turns: [] };
  else if (/\/evolution$/.test(p)) return normalizeEvolution(value);
  else if (/\/story$/.test(p)) schema = story;
  else if (/\/(approval|proposals\/[^/]+)$/.test(p)) schema = { candidates: [{ precheck: [], judge_scores: [], evidence: [], critiques: { verdicts: [] } }], default_selection: [] };
  else if (p === '/api/projects') schema = { projects: [project], default_parent: '' };
  else if (p === '/api/filesystem') schema = { path: '', parent: '', entries: [] };
  else if (p === '/api/models') schema = models;
  else if (p === '/api/declaration') schema = { metrics, datasets: [], checks: [], problems: [] };
  else if (p === '/api/dashboard') schema = { active: [task], recent: [task], baseline_progress: [] };
  else if (p === '/api/project/readiness') schema = { checks: [], baseline: [], problems: [] };
  else if (p === '/api/jobs') schema = { tasks: [task], core: [], app: [], recent: [] };
  else if (/^\/api\/jobs\/[^/]+(?:\/resume|\/stop)?$/.test(p)) schema = task;
  else if (p === '/api/doctor') schema = { checks: [] };
  else if (p === '/api/execution-environments') schema = { options: [] };
  else if (p === '/api/hpo/meta') schema = { search_space: search, candidates: [], baseline_dir: '' };
  else if (/^\/api\/hpo(?:\/[^/]+)?$/.test(p)) schema = p === '/api/hpo' ? [hpo] : hpo;
  else if (p === '/api/verify/meta') schema = { templates: [], datasets: [], parents: [] };
  else if (/^\/api\/verify(?:\/[^/]+)?$/.test(p)) schema = p === '/api/verify' ? [verify] : verify;
  else if (p === '/api/experiments') schema = [experiment];
  else if (p === '/api/archive/candidates') schema = [{ id: '', parents: [] }];
  else if (/^\/api\/experiments\/.*\/manifest.json$/.test(p)) schema = { series: [] };
  else if (p === '/api/commands') schema = Array.isArray(value) ? [task] : [];
  else if (/^\/api\/activity\/[^/]+$/.test(p)) schema = [{ label: '', status: '', started: null }];
  else if (p === '/api/figures/presets') schema = [];
  else if (p === '/api/figures/prepare') schema = chart;
  else if (p === '/api/figures/axes') schema = {};
  else if (p === '/api/figures/correlate') schema = { figures: [chartSpec] };
  else if (p === '/api/figures/resolve') schema = [{ name: '', source: {} }];
  else if (/^\/api\/figures\/[^/]+$/.test(p)) schema = chartSpec;
  else if (/^\/api\/reports\/[^/]+$/.test(p) && p !== '/api/reports/templates') schema = report;
  else if (p === '/api/contracts/check') schema = { contract, errors: [], yaml: '' };
  else if (p === '/api/skills') schema = [{ id: '', name: '', description: '', text: '' }];
  else if (p === '/api/materials') schema = [{ id: '', name: '', path: '', description: '' }];
  else if (p === '/api/datasets' && path.includes('?')) schema = { items: [{ name: '', data: '', tags: [] }], total: 0, filtered: 0, tags: [], default_datasets: [], offset: 0, limit: 50 };
  else if (p === '/api/datasets' || p === '/api/datasets/discover') schema = [{ name: '', data: '', tags: [] }];
  else if (p === '/api/artifacts') schema = [{ id: '', title: '', run_id: '', source: '', path: '', relative_path: '', extension: '', size: null }];
  else if (p === '/api/insights') schema = [{ id: '', body: '', scope: '*', evidence: [] }];
  else if (p === '/api/archive/calls') schema = [{ id: '', context_manifest: '', details: {} }];
  else if (p === '/api/figures' || p === '/api/reports') schema = [{ id: '', title: '', type: 'line' }];
  else if (['/api/templates', '/api/reports/templates'].includes(p)) schema = [];
  const result = schema === undefined ? value : shape(value, schema);
  if (result && typeof result === 'object' && !Array.isArray(result)) {
    const row = result as Record<string, unknown>;
    if (row.result && /^\/api\/jobs\//.test(p)) row.result = shape(row.result, { args: {} });
  }
  return result;
}
