import { normalizePayload } from './payload';
import type { Label } from './prefs';
export interface GoalProgress {
  key: string; label: string; dataset: string; dataset_label?: string; value: number | null; baseline: number | null;
  expected: number | null; acceptable: number | null; better: string; change_percent: number | null;
  baseline_only?: boolean;
  source?: { run_id: string; title: string; started: string | null };
}
export interface ResearchContract {
  discussion_id?: string;
  inheritance?: { source: string; source_hash: string; baseline?: Record<string, unknown>; changes: { field: string; before: unknown; after: unknown }[] };
  task_type?: 'structural' | 'configuration';
  strategy?: Record<string, unknown>;
  title: string; objective: string; constraints: string[];
  targets: { datasets?: string[]; gates: { metric?: string; check?: string; field?: string; direction?: 'lower' | 'higher'; max_worse?: number; max?: number; min?: number; acceptable?: number; relative?: boolean }[]; checks?: Record<string, unknown>[] };
  budget: Record<string, unknown> & { hours?: number; evaluations?: number; tokens?: number };
  approval_mode: 'key_nodes' | 'stepwise' | 'ai_takeover' | 'key' | 'step' | 'ai';
  approval_timeout_hours?: number;
  skills?: string[];
  external_research?: boolean;
  external_papers?: number | 'model';
  memory?: { quotas?: Record<string, number> };
}
export interface ContractReview { external_research: boolean; project_external_research: boolean; requested_external_research?: boolean; unrecognized_fields: string[] }
export interface Insight { id: string; body: string; scope: string; evidence: string[]; status: 'valid' | 'pending_review' | 'refuted'; disabled: boolean | number; user_edited: boolean | number; conditions: string; source: string }
export interface ContextCall { id: string; context_manifest: string; details: { tag?: string; family?: string; iteration?: number }; created: number }
export type DirectorResult = { action: 'research'; args: ResearchContract } | { action: 'task' | 'figure' | 'answer' | 'onboard'; args: Record<string, unknown> };
export type TaskState = 'running' | 'waiting_model' | 'awaiting_approval' | 'interrupted' | 'completed';
export interface DoctorReport {
  ok: boolean; checked_at: number; project_root: string | null;
  checks: { name: string; label?: Label; ok: boolean; detail: string; fix: string; seconds: number }[];
}
export interface Task {
  title?: string; kind_label?: Label; duration_seconds?: number; result_summary?: string; error_message?: string; stop_reason?: string | null;
  id: string; kind: string; state: TaskState; running: boolean; params: Record<string, unknown>;
  current_step: string | null; completed_steps: string[]; error: string | null; result_level: string | null;
  stage_seconds?: Record<string, number>; startup_seconds?: number; rounds?: number; current_activity?: Label;
}

export type RunState = 'running' | 'finished' | 'waiting_approval' | 'stopped' | 'new';

export interface EventItem {
  index: number;
  ts: string;
  stage: string;
  message: string;
  [extra: string]: unknown;
}

export interface RunAlert {
  level: 'error' | 'warn' | 'info';
  code: string;
  title: string;
  detail: string;
  error?: string;
  since: string | null;
  params?: Record<string, string | number | null>;
}

export interface TechnicalPoint { title: string; id: string; round: string; description?: string; diagram?: string; route?: string; iterations: number; iteration?: number; conclusion?: string; status?: string }

export interface RunSummary {
  stop_reason?: string | null;
  draft?: boolean;
  discussion_id?: string | null;
  technical_points?: TechnicalPoint[];
  frontier_view?: Candidate[];
  goal_progress?: GoalProgress[]; result_summary?: string;
  frontier?: Candidate[];
  result_level?: 'expected' | 'acceptable' | 'not_reached';
  controls?: { approval_timeout_hours?: number | null; families?: Record<string, boolean>; suggestions?: { kind: string; text: string }[] };
  id: string;
  title: string;
  task_id: string;
  task_state?: TaskState;
  task_error?: string | null;
  state: RunState;
  kind: string;
  alerts: RunAlert[];
  phase: string;
  pid: number | null;
  step1_round: string | null;
  started: string | null;
  last_event: { ts: string; stage: string; message: string } | null;
  events: number;
  has_report: boolean;
  routes: { id: string; status: string; iterations: number }[];
}

export function studyHref(run: RunSummary, project?: string) {
  const url = (run.draft ? '#/research/new/' : '#/runs/') + encodeURIComponent(run.id);
  return project ? projectUrl(url, project) : url;
}

/** Values per dataset name (any dataset the project declares). */
export type Pair = Record<string, number | null>;

/** The project's metric declaration (.mars/project.yaml metrics). */
export interface MetricMeta { label?: string; unit?: string; better: 'lower' | 'higher' }
export interface MetricsDecl { primary: string | null; fields: Record<string, MetricMeta> }

/** A contract gate on a check's output, as the core judged it. */
export interface CheckGate { check: string; field: string; max?: number; min?: number; stop?: boolean; values: unknown[]; ok: boolean }
export interface Declaration { ready: boolean; metrics: MetricsDecl; checks: string[]; datasets: string[]; default_datasets?: string[]; external_research?: boolean; dataset_specs?: import('./projectSetup').Dataset[]; problems: string[]; columns?: Record<string, Label> }
export interface CheckGates { all?: boolean | null; stop?: boolean | null; gates: CheckGate[] }

/** One dataset at one stage (screen or verify): metrics, the baseline's, and how much worse (negative = better). */
export interface StageEntry {
  metrics?: Record<string, number> | null;
  baseline_metrics?: Record<string, number> | null;
  worse_by?: Record<string, number> | null;
  primary?: string | null;
  margin?: number | null;
  passed?: boolean | null;
  ok?: boolean;
  error?: string | null;
  gates?: Record<string, boolean> | null;
}

export interface IterationRow {
  training?: { steps: number; limit: number } | null;
  step_status?: Record<string, string>;
  result_level?: 'expected' | 'acceptable' | 'not_reached';
  iteration: number;
  summary: string;
  branch: string | null;
  commit: string | null;
  implemented: boolean | null;
  stopped_at: string | null;
  check_gates: CheckGates;
  screen_gap: Pair;
  screen_passed: boolean | null;
  verify_passed: boolean | null;
  verdict: string | null;
  assessment: string;
  decision_error: boolean;
  next_change: string | null;
  implementation: { ok: boolean | null; turns: number; files: string[] };
  prequick: { passed: boolean | null; metrics: Record<string, number> | null; gates: { metric: string; min?: number; max?: number; value: number | null; ok: boolean }[] | null; error: string | null };
  screen: Record<string, StageEntry>;
  diagnostics?: { name?: string; question?: string; result?: Record<string, unknown>; error?: string }[];
  verify: Record<string, StageEntry>;
  plots: Record<string, string>;
  baseline_plots?: Record<string, { route: string; name: string }>;
  parent_iteration: number | null;
  base_commit: string | null;
  datasets?: string[];
}

export interface IterationDiff {
  base_commit: string | null;
  commit: string | null;
  files: { path: string; status: 'added' | 'modified' | 'deleted' | string; patch: string; truncated: boolean }[];
}

export interface CodingSummary {
  turns: { turn: number; status: string; seconds: number | null; outcome: string; summary: string; violations: string[] | null; reverted?: string[] | null; denials?: unknown }[];
  tools: Record<string, number>;
  tool_errors: number;
  permissions: { approved: number; denied: number };
  files_touched: string[];
  started: number | null;
  ended: number | null;
}

export interface CoreJob {
  title?: string;
  kind: 'train' | 'codingagent' | string;
  run_id: string;
  route: string;
  iteration: number | null;
  stage: string | null;
  dataset: string | null;
  seed?: number | null;
  baseline?: boolean;
  started: number | string | null;
  target: string | null;
  progress: { step?: number | null; total?: number | null; epoch?: number | null } | null;
}

export interface Jobs {
  tasks: Task[];
  core: CoreJob[];
  app: { kind: string; id: string; title: string; state: TaskState; run_id?: string; counts?: Record<string, number> }[];
  core_error: string | null;
  max_parallel: number;
  usage: { input_tokens: number; output_tokens: number; cached_tokens: number; known_calls: number; unknown_calls: number };
  recent: { run_id: string; title?: string; route: string; iteration: number; stage: string; passed: boolean; modified: number }[];
}

export interface Route {
  step_status?: Record<string, string>;
  recommended_iteration?: number | null;
  id: string;
  title: string;
  status: string;
  running_iteration: number | null;
  best: { iteration: number; branch: string; score: number } | null;
  iterations: IterationRow[];
}

export interface ReviewTrace {
  revision_status?: string;
  revision_reason?: string;
  review_gap?: string;
  review_concern?: string;
  ranking_status?: string;
  selection_order?: string;
  fatal_verdicts?: string[];
  evidence_ids?: string[];
}
export interface RankingItem extends ReviewTrace {
  review_disagreement?: boolean;
  judge_scores?: number[];
  id: string;
  title: string;
  score: number | string | null; // judges' mean, or a label such as "用户方案" for a refine proposal
  precheck: string[];
  duplicate_of: string | null;
  one_sentence: string;
  handed_off: boolean;
  pretest?: Pretest | null;
}

export interface Pretest {
  status: string;
  passed: boolean;
  improvement?: number | null;
  metrics?: Record<string, Record<string, number>>;
  reason?: unknown;
}

export interface Step1Round {
  paper_quota?: { minimum?: number; completed?: number; shortfall?: number };
  partial_cards?: { source_id: string; title?: string; full_text?: boolean; verified?: boolean }[];
  partial_proposals?: { proposal: { id: string; title: string; one_sentence?: string; mechanism_hypothesis?: string } }[];
  proposal_exceptions?: ProposalException[];
  round: string;
  stages: { key: string; label: string; done: boolean; status?: string }[];
  directions: { id: string; name: string; hypothesis: string }[];
  cards: { total: number; verified: number };
  ranking: RankingItem[];
  handoff: string[];
}

export interface ResearchBudget { limits: Record<string, number>; used: Record<string, number | null>; exhausted: string[]; warning?: string[] }
export interface RunEfficiency {
  first_target_seconds: number | null; target_candidates: number; full_trainings: number | null;
  full_trainings_per_target: number | null; gpu_idle_ratio: number | null;
  model_calls_per_target: number | null; tokens_per_target: number | null;
  round_waste?: { numerator: number; denominator: number; ratio: number | null };
  duplicates?: { numerator: number; denominator: number; ratio: number | null };
  time_composition?: Record<string, { seconds: number | null; wall_ratio: number | null }>;
}
export interface ProposalEvidence {
  text: string; no_history?: string[];
  rows?: { kind: string; sources: { object: string; revision: string; path: string }[] }[];
}
export interface HistoryPartial {
  route: string; iteration: number; files: number; stages: string[]; summary: string; coding: boolean; diff: boolean;
}
export interface RunDetail extends Omit<RunSummary, 'routes'> {
  history_partial?: HistoryPartial[];
  efficiency?: RunEfficiency;
  pipeline?: { state: string; iteration: number; route: { id: string }; reason?: string }[];
  block_ledger?: { name: string; cost_account: unknown; remaining: number; attempts: number; wins: number; success_rate: number; priority: number }[];
  contract_review?: ContractReview;
  budget_status?: ResearchBudget;
  pending_node?: { id: string; kind: string; payload: Record<string, unknown> } | null;
  approval_mode?: 'key' | 'step' | 'ai';
  result_level?: 'expected' | 'acceptable' | 'not_reached';
  frontier?: Candidate[];
  closest?: Candidate[];
  review_correlation?: { spearman: number | null; samples: number } | null;
  controls?: { approval_timeout_hours?: number | null; families?: Record<string, boolean>; suggestions?: { kind: string; text: string }[] };
  contract: Record<string, unknown>;
  metrics: MetricsDecl;
  step1: Step1Round[];
  routes: Route[];
  datasets: string[];
  recommended?: { route: string; iteration: number } | null;
  followups?: Followup[];
  user_proposal: string | null;
  implementation: (Omit<Implementation, 'turns'> & { turns?: unknown[] }) | null;
}

export interface Candidate {
  display?: { label: string; label_en?: string; objectives: GoalProgress[]; constraints: { key: string; label: string; values: number[]; min?: number; max?: number }[] };
  id: string; family: string; stage: string; card: string; commit_hash?: string;
  details: { iteration?: number; feasible?: boolean; vector?: number[]; gates?: { metric?: string; check?: string; field?: string; values: number[]; min?: number; max?: number; max_worse?: number; acceptable?: number; relative?: boolean }[] };
}

export interface Followup {
  kind: 'seeds' | 'search' | 'paired';
  title?: string;
  steps?: number;
  figures?: { title: string; artifact_id: string }[];
  files?: { title: string; artifact_id: string }[];
  route: string;
  iteration: number;
  dataset?: string;
  epochs?: number;
  commit: string;
  source: { file: string; sha256: string };
  rows: { role?: string; seed?: number | string; dataset?: string; params?: Record<string, unknown>;
          metrics: Record<string, number | null>; baseline_metrics?: Record<string, number | null> }[];
}

export interface ApprovalCandidate extends ReviewTrace {
  generation?: number; operation?: string; parent_proposals?: string[];
  evidence_table?: ProposalEvidence;
  forecast?: { status: string; reason?: string; prediction?: { start_probability: number; screen_probability: number; target_probability: number; delta_quantiles: number[]; dangerous_datasets: string[]; failure_mode: string } };
  settlement?: Record<string, unknown>;
  review_disagreement?: boolean;
  reviewer_scores?: { reviewer: string; score: number; raw: unknown }[];
  original?: unknown;
  id: string;
  title: string;
  score: number | string | null;
  judge_scores: number[];
  precheck: string[];
  duplicate_of: string | null;
  one_sentence: string;
  mechanism_hypothesis: string;
  removed_or_shrunk: string;
  added_capability: string;
  resource_estimate: string;
  constraints_argument: string;
  history_relation: string;
  falsification: string;
  evidence: string[];
  critiques: { fatal: number; major: number; minor: number; verdicts: string[] };
  rebuttals: number;
  proposal?: Record<string, unknown>;
  critique_details?: unknown[];
  rebuttal_details?: unknown[];
  evidence_cards?: unknown[];
  pretest?: Pretest | null;
}

export interface Approval {
  proposal_exceptions?: ProposalException[];
  enabled: boolean;
  pending: boolean;
  round?: string;
  routes_budget?: number;
  candidates?: ApprovalCandidate[];
  default_selection?: string[];
}

export interface ProposalException {
  id: string; proposal_id: string; status: string; reason: string; occurred_at: number; original: unknown;
}

export interface Template {
  name: string;
  title: string;
  yaml: string;
  human_approval: boolean;
  contract: Record<string, unknown>;
}

export interface HistoryFolder { root: string; available: number; connected: number; invalid: number }
export interface HistoryImport extends HistoryFolder { imported: number; skipped: number; conflicts: number }
export interface HistoryEntry {
  full?: boolean; detached?: boolean; files?: number; bytes?: number;
  id: string; project: string; run_id: string; title: string; status: '已结题' | '未结题'; updated: string;
}
export interface HistoryDetail extends HistoryEntry {
  report: string;
  events: {ts: string; stage: string; message: string}[];
  results: {route: string; iteration: number; stage: string; dataset: string; metric: string;
    value: number; baseline: number | null; steps: number | null; seed: number | null}[];
}
export interface ContextImport { topics: ResearchRoot['topics']; files: number; imported: number; fingerprint: string }

export interface ResearchRoot {
  history?: HistoryFolder;
  root: string; configured: boolean; exists: boolean; error?: string;
  topics: { name: string; scopes: string[] }[]; project_count: number;
}
export interface ProjectPlacement { root: string; topic: string; scope: string }

export interface ProjectConfig {
  name: string;
  objective?: string;
  repo?: { path: string; ref: string; commit: string; editable_files: string[] | string };
  dataset_defaults?: { config?: string; tags?: string[] };
  dataset_rules?: { match: string; config?: string; tags?: string[] }[];
  default_datasets?: string[];
  datasets?: import('./projectSetup').Dataset[];
  context_sources?: string[];
  memory_library?: { path: string; library_root?: string; format?: 'context' | 'export'; project?: string; writeback?: boolean } | null;
  storage?: { raw_data_limit_gb?: number } | null;
  remote?: { enabled?: boolean; name?: string; device?: string; parallel?: number; data_path?: string };
  copy_repo?: boolean;  // new project only: clone the repository into code/ (default) instead of referencing it
  copy_data?: boolean;  // new project only: copy the data into data/ (default: reference in place)
  model_mode?: string;
}

/** Steps per epoch for each bound dataset, from the core's own data windowing. */
export type EpochInfo = Record<string, { steps_per_epoch: number; epochs: number }>;

/** A note left for a route; `answer` appears once a decision has read it. */
export interface RouteNote { ts: string; text: string; answer?: { adopted: boolean; reason?: string; iteration?: number } }

export interface Project {
  placement?: ProjectPlacement;
  hidden_runs?: string[];
  run_names?: Record<string, string>;
  missing?: boolean;
  last_activity?: number | null;
  id: string; name: string; path: string; runs_dir: string; reports_dir: string;
  connected: boolean; builtin: boolean; demo?: boolean; preferred?: boolean; config: ProjectConfig;
}
export interface FolderEntries { path: string; parent: string; entries: { name: string; path: string; directory: boolean }[] }
export interface PreflightCheck { key: string; title: string; status: 'pass' | 'warn' | 'error'; detail: string }
export interface Artifact {
  run_title?: string;
  id: string; kind: 'fig' | 'code' | 'report' | 'record'; title: string; run_id: string;
  route: string | null; iteration: number | null; step1_round?: string | null; source: string; path: string; relative_path: string;
  size: number | null; modified: number; extension: string; virtual: boolean; commit?: string;
}
export interface ArtifactPreview { format: 'image' | 'text' | 'markdown' | 'download' | 'diff' | 'mermaid' | 'structure' | 'pdf'; text?: string; truncated?: boolean; diff?: IterationDiff; preview_id?: string | null; preview_format?: 'pdf' | 'image' }
export interface ProjectOverview {
  stats: { runs: number; routes: number; iterations: number; sources: number; passed: number };
  contract: Record<string, unknown>; datasets: string[];
}

let activeProject = 'current';
export function setApiProject(id: string) { activeProject = id; }
export function projectUrl(path: string, projectId = activeProject): string {
  return `${path}${path.includes('?') ? '&' : '?'}project=${encodeURIComponent(projectId)}`;
}

export interface SearchKey {
  key: string;
  type?: 'float' | 'int' | 'str' | 'bool' | 'categorical';
  low?: number;
  high?: number;
  log?: boolean;
  choices?: unknown[];
  declared: boolean;
}

export interface HpoCandidate {
  run_title?: string; label?: Label;
  run_id: string;
  route: string;
  iteration: number;
  dir: string;
  change: string;
  stopped_at: string | null;
  screen: Record<string, number | null>;
}

export interface HpoMeta {
  default_datasets?: string[];
  search_space: { datasets: string[]; keys: SearchKey[]; metrics: MetricsDecl };
  baseline_dir: string;
  max_parallel: number;
  max_trials: number;
  candidates: HpoCandidate[];
}

export type HpoParam =
  | { key: string; mode: 'range'; low: number | string; high: number | string; log: boolean; type?: string }
  | { key: string; mode: 'choices'; choices: unknown[]; type?: string };

export interface HpoSpec {
  environment?: ExecutionEnvironment;
  title: string;
  target: { kind: 'baseline' | 'candidate'; dir: string; label: string };
  datasets: string[];
  steps: number;
  seed: number;
  n_trials: number;
  parallel: number;
  params: HpoParam[];
  metric?: string;
  direction?: 'minimize' | 'maximize';
  created?: string;
}

export interface EvalSummary {
  ok: boolean;
  metrics: Record<string, number> | null;
  elapsed_seconds: number | null;
  executed_on: string | null;
  error: string | null;
}

export interface HpoTrial {
  number: number;
  state: 'complete' | 'fail' | 'running' | 'interrupted' | 'waiting' | 'pruned';
  value: number | null;
  params: Record<string, unknown>;
  datasets: Record<string, EvalSummary>;
  error: string | null;
  started: string | null;
  seconds: number | null;
}

export type HpoState = TaskState;

export interface HpoSummary {
  id: string;
  spec: HpoSpec;
  state: HpoState;
  counts: { complete: number; fail: number; running: number; interrupted: number };
  best: HpoTrial | null;
  best_gain: number | null;
}

export interface HpoDetail extends HpoSummary {
  error?: string | null;
  running: boolean;
  stopping: boolean;
  reference: { datasets?: Record<string, EvalSummary>; value?: number | null; error?: string } | null;
  trials: HpoTrial[];
}

export interface VerifyEval extends EvalSummary {
  run_dir?: string | null;
  plots?: string[] | null;
  info?: Record<string, unknown> | null;
}

export interface Implementation {
  ok: boolean;
  candidate_dir: string | null;
  branch: string | null;
  commit: string | null;
  changed_files: string[] | null;
  violations: string[] | null;
  checks: Record<string, Record<string, unknown>> | null;
  measure_checks: Record<string, Record<string, unknown>> | null;
  gates: CheckGates | null;
  turns: { turn: number; status: string; seconds: number | null; violations: string[] | null; reverted: string[] | null; error: string | null }[];
  summary: string;
}

export interface VerifyMetric { candidate: number | null; baseline: number | null; worse_by: number | null; max_worse: number | null; ok: boolean | null }

export interface VerifyComparisonRow {
  metrics: Record<string, VerifyMetric>;
  plots: { candidate: string[]; baseline: string[] };
}

export type VerifyStage = 'implementing' | 'evaluating' | 'done' | 'failed' | 'interrupted';

export interface VerifySummary {
  id: string;
  title: string;
  run_id: string;
  stage: VerifyStage;
  state: TaskState;
  result_level?: string | null;
  running: boolean;
  datasets: string[];
  steps: number;
  created: string;
  error: string | null;
  all_ok: boolean | null;
}

export interface VerifyDetail extends VerifySummary {
  environment?: ExecutionEnvironment | null;
  spec: string;
  parent: string;
  seed: number;
  task: string;
  implementation: Implementation | null;
  results: Record<string, { baseline?: VerifyEval; candidate?: VerifyEval }>;
  targets: { gates?: { metric: string; max_worse?: number }[]; checks?: Omit<CheckGate, 'values' | 'ok'>[] };
  metrics?: MetricsDecl;
  comparison: { metrics: MetricsDecl; datasets: Record<string, VerifyComparisonRow>; check_gates: CheckGates | Record<string, never>; all_ok: boolean | null; full_budget: boolean; error?: string | null };
}

export interface VerifyMeta {
  default_datasets?: string[];
  templates: { name: string; title: string }[];
  datasets: string[];
  max_parallel: number;
  parents: { branch: string; label: Label; run_title?: string; change: string; run_id?: string; route?: string; iteration?: number }[];
}

export interface ModelProvider {
  api_base?: string;
  api_key_env?: string;
  models?: string[];
  [extra: string]: unknown;
}

export interface ModelRole {
  provider?: string;
  model?: string;
  max_tokens?: number;
  timeout?: number;
  idle_timeout?: number;
  stream?: boolean | 'auto';
  context_length?: number; supports_images?: boolean;
  tier?: 'auto' | 'strong' | 'weak';
  json_mode?: boolean;
  single_user?: boolean;
  thinking?: boolean;
  reasoning_effort?: string;
  extra_body?: Record<string, unknown>;
  concurrency?: number;
  [extra: string]: unknown;
}

export interface ProbeResult {
  skipped?: boolean;
  ok?: boolean;
  error?: string;
  seconds?: number;
  status?: number;
  reply?: string;
  reasoning_chars?: number;
  think_tag?: boolean;
  native_tool_call?: boolean;
  valid_json_tail?: boolean;
  sse_body_for_non_stream?: boolean;
  first_chunk_s?: number | null;
  transport?: 'stream' | 'nonstream';
  finish_reason?: string | null;
  arguments_valid?: boolean;
  round_trip?: ProbeResult;
}

export interface RemoteProbe {
  name: string; device: string; max_parallel: number; seconds: number; python: string; root: string; root_exists: boolean; disk_free?: number;
  gpus: { index: number | null; name: string; memory_used_mb: number | null; memory_total_mb: number | null; utilization: number | null }[];
  gpu_processes?: number; gpu_error?: string; torch: string | null; cuda?: boolean; torch_error?: string;
}

export interface ModelCheck {
  id: string;
  role: string;
  status: 'running' | 'done' | 'failed';
  started: string;
  finished?: string;
  skip_thinking: boolean;
  full?: boolean;
  passed?: boolean;
  error: string | null;
  config: string;
  report: {
    error?: string;
    model?: string;
    api_base?: string;
    mode?: 'ping';
    ok?: boolean;
    transport?: 'stream' | 'nonstream' | null;
    seconds?: number;
    report_version?: number;
    ready?: boolean;
    capability_transport?: 'stream' | 'nonstream' | null;
    raw?: ProbeResult;
    nonstream?: ProbeResult;
    stream?: ProbeResult;
    json?: ProbeResult;
    structured?: ProbeResult;
    tools?: ProbeResult;
    probes?: Record<string, Record<string, ProbeResult>>;
    profile?: ModelProfile;
    thinking?: Record<string, ProbeResult>;
    thinking_switches?: Record<string, { status: string; on: string; off: string }>;
    suggested?: { stream?: boolean; json_mode?: boolean; note_raw?: string; coder?: string;
      to_disable_thinking?: Record<string, unknown>; thinking_switch_effect?: Record<string, number>; thinking_note?: string };
  } | null;
}

export interface ModelProfile {
  context_length: number;
  context_budget_ratio: number;
  tier: 'strong' | 'weak';
  automatic_tier: 'strong' | 'weak' | null;
  transport?: 'stream' | 'nonstream' | null;
  available?: boolean;
  error?: string | null;
  json_successes?: number;
  tool_calls?: boolean;
  thinking_output?: boolean;
  first_token_s?: number | null;
  tokens_per_second?: number | null;
  call_success_rate?: number;
}

export interface ModelsView {
  editable: boolean;
  path: string;
  exists: boolean;
  error: string | null;
  env_files: string[];
  providers: Record<string, ModelProvider>;
  roles: Record<string, ModelRole>;
  fallbacks: Record<string, string>;
  retries: number | null;
  retry_window_minutes: number;
  profiles: Record<string, ModelProfile>;
  same_vendor: boolean;
  keys: Record<string, { set: boolean; in_file: string | null; in_environment: boolean }>;
  roles_required: string[];
  check_available: boolean;
  check_script: string;
  checks: Record<string, ModelCheck>;
}

const put = <T,>(path: string, body: unknown) =>
  request<T>(path, { method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });

export async function request<T>(path: string, init?: RequestInit, projectId = activeProject): Promise<T> {
  const headers = new Headers(init?.headers);
  if (!path.startsWith('/api/projects') && !path.startsWith('/api/filesystem')) headers.set('X-Mars-Project', projectId);
  const response = await fetch(path, { ...init, headers });
  const text = await response.text();
  if (!response.ok) {
    let detail = text;
    try {
      detail = (JSON.parse(text) as { detail?: string }).detail ?? text;
    } catch {
      /* plain-text error body */
    }
    throw new Error(detail || `${response.status} ${response.statusText}`);
  }
  const type = response.headers.get('content-type') ?? '';
  return (type.includes('application/json') ? normalizePayload(path, text ? JSON.parse(text) : null, init?.method ?? 'GET') : text) as T;
}

const post = <T,>(path: string, body?: unknown) =>
  request<T>(path, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: body ? JSON.stringify(body) : undefined });

const projectPost = <T,>(path: string, body: unknown) => request<T>(path, {
  method: 'POST', headers: { 'Content-Type': 'application/json', 'X-Mars-Project': 'none' }, body: JSON.stringify(body),
});

export type ExecutionEnvironment = 'local' | 'remote';
export interface ExecutionOption {
  id: ExecutionEnvironment;
  label: string;
  device?: string;
  name?: string;
  configured: boolean;
}

/** After a start: wait (up to ~20 s) until the core has written the run, so its page does not open on a 404. */
export async function openStartedRun(id: string): Promise<void> {
  for (let i = 0; i < 40; i++) {
    try { await api.run(id); break; } catch { await new Promise((done) => setTimeout(done, 500)); }
  }
  window.location.hash = `#/runs/${encodeURIComponent(id)}`;
}

export interface Skill {
  id: string;
  name: string;
  description: string;
  text: string;
  source: string;
  kind: 'skill';
  enabled: boolean;
}

export interface DiscussionState {
  minutes_format?: string;
  transcript_digest?: string;
  id: string; status: string; decision_id?: string;
  turns: { text: string; response: { action: string; args?: Record<string, unknown> } }[];
  minutes?: Record<string, unknown[]>;
}
export const api = {
  startStudyDraft: (id: string, input: { discussion_id?: string; minutes?: Record<string, unknown[]>; transcript_digest?: string;
    text: string; external_papers?: ResearchContract['external_papers']; datasets: string[]; environment: ExecutionEnvironment; contract?: ResearchContract }) =>
    post<{ run_id: string }>(`/api/study-drafts/${encodeURIComponent(id)}/start`, input),
  beginDiscussion: () => post<DiscussionState>('/api/discussions', {}),
  discussionTurn: (text: string, id = '') => post<DiscussionState>('/api/discussions', { text, id }),
  discussionCurrent: (scope = '') => request<DiscussionState | null>(`/api/discussions/current?scope=${encodeURIComponent(scope)}`),
  leaveDiscussion: (id: string) => post<DiscussionState>(`/api/discussions/${encodeURIComponent(id)}/leave`),
  discussionRead: (id: string) => request<DiscussionState>(`/api/discussions/${encodeURIComponent(id)}`),
  draftMinutes: (id: string) => post<DiscussionState>(`/api/discussions/${encodeURIComponent(id)}/minutes`),
  confirmMinutes: (id: string, minutes: Record<string, unknown[]>, sections: string[]) => post<DiscussionState>(`/api/discussions/${encodeURIComponent(id)}/confirm`, { minutes, sections }),
  skills: () => request<Skill[]>('/api/skills'),
  setSkillEnabled: (name: string, enabled: boolean) => put<Skill[]>('/api/skills', { name, enabled }),
  ask: (text: string, context: Record<string, unknown>) => post<DirectorResult>('/api/ask', { text, context }),
  confirmResearch: (name: string, contract: ResearchContract, environment: ExecutionEnvironment) => post<{ path: string; run_id?: string }>('/api/director/confirm', { name, contract, start: true, environment }),
  insights: () => request<Insight[]>('/api/insights'),
  editInsight: (id: string, changes: Partial<Insight>) => put<Insight>(`/api/insights/${encodeURIComponent(id)}`, changes),
  insightEvidence: (id: string) => request<Record<string, unknown>[]>(`/api/insights/${encodeURIComponent(id)}/evidence`),
  contextCalls: () => request<ContextCall[]>('/api/archive/calls?limit=10000'),
  callContext: (id: string) => request<Record<string, unknown>>(`/api/calls/${encodeURIComponent(id)}/context`),
  executionSandbox: () => request<boolean>('/api/execution-sandbox'),
  setExecutionSandbox: (enabled: boolean) => put<boolean>('/api/execution-sandbox', { enabled }),
  jobSettings: () => request<{ auto_resume: boolean }>('/api/job-settings'),
  doctorReport: () => request<DoctorReport | null>('/api/doctor'),
  doctorRun: () => post<DoctorReport>('/api/doctor'),
  saveJobSettings: (auto_resume: boolean) => put<{ auto_resume: boolean }>('/api/job-settings', { auto_resume }),
  resumeJob: (id: string) => post<Task>(`/api/jobs/${encodeURIComponent(id)}/resume`),
  executionEnvironments: () => request<{ options: ExecutionOption[] }>('/api/execution-environments'),
  health: () => request<{ core_root: string; core_found: boolean; api_version: number | null; version?: string; error: string | null }>('/api/health'),
  saveStudyDraft: (id: string) => put<RunSummary>(`/api/study-drafts/${encodeURIComponent(id)}`, {}),
  runs: (includeDrafts = false, projectId?: string) =>
    request<RunSummary[]>(includeDrafts ? '/api/runs?include_drafts=true' : '/api/runs', undefined, projectId),
  run: (id: string, projectId?: string) =>
    request<RunDetail>(`/api/runs/${encodeURIComponent(id)}?include_efficiency=false`, undefined, projectId),
  stageOutput: (id: string, round: string, stage: string) => request<unknown>(`/api/research/${encodeURIComponent(id)}/${round}/${stage}`),
  events: (id: string) => request<EventItem[]>(`/api/runs/${encodeURIComponent(id)}/events`),
  record: (id: string, route: string, k: number, projectId?: string) =>
    request<Record<string, unknown>>(`/api/runs/${encodeURIComponent(id)}/routes/${encodeURIComponent(route)}/iterations/${k}`, undefined, projectId),
  report: (id: string) => request<string>(`/api/runs/${encodeURIComponent(id)}/report`),
  log: (id: string) => request<string>(`/api/runs/${encodeURIComponent(id)}/log`),
  approval: (id: string) => request<Approval>(`/api/runs/${encodeURIComponent(id)}/approval`),
  templates: () => request<Template[]>('/api/templates'),
  declaration: () => request<Declaration>('/api/declaration'),
  approve: (id: string, approve: string[]) => post<{ run_id: string }>(`/api/runs/${encodeURIComponent(id)}/approval`, { approve }),
  approveNode: (id: string, approval_id: string, approve = true) => post(`/api/runs/${encodeURIComponent(id)}/approval`, { approve, approval_id }),
  researchControl: (id: string, control: Record<string, unknown>) => post(`/api/runs/${encodeURIComponent(id)}/control`, control),
  start: (run_id: string, contract_yaml: string, human_approval: boolean) =>
    post<{ run_id: string }>('/api/runs', { run_id, contract_yaml, human_approval }),
  resume: (id: string) => post<{ run_id: string }>(`/api/runs/${encodeURIComponent(id)}/resume`),
  stop: (id: string) => post<{ run_id: string }>(`/api/runs/${encodeURIComponent(id)}/stop`),
  streamUrl: (id: string) => projectUrl(`/api/runs/${encodeURIComponent(id)}/stream`),
  models: () => request<ModelsView>('/api/models'),
  modelsSave: (body: { providers: Record<string, ModelProvider>; roles: Record<string, Record<string, unknown>>; fallbacks: Record<string, string>; retry_window_minutes: number }) =>
    put<ModelsView>('/api/models', body),
  modelsKey: (name: string, value: string) =>
    put<{ env_file: string; warning: string | null; keys: ModelsView['keys'] }>('/api/models/keys', { name, value }),
  modelsCheck: (role: string, skip_thinking: boolean, full = false) => post<{ id: string }>('/api/models/check', { role, skip_thinking, full }),
  modelsCheckStatus: (id: string) => request<ModelCheck>(`/api/models/check/${encodeURIComponent(id)}`),
  diff: (id: string, route: string, k: number) =>
    request<IterationDiff>(`/api/runs/${encodeURIComponent(id)}/routes/${encodeURIComponent(route)}/iterations/${k}/diff`),
  coding: (id: string, route: string, k: number) =>
    request<CodingSummary>(`/api/runs/${encodeURIComponent(id)}/routes/${encodeURIComponent(route)}/iterations/${k}/coding`),
  runPlotUrl: (id: string, route: string, name: string, k?: number, projectId?: string) =>
    projectUrl(`/api/runs/${encodeURIComponent(id)}/plots/${encodeURIComponent(route)}/${encodeURIComponent(name)}${k === undefined ? '' : `?iteration=${k}`}`, projectId),
  evolution: (id: string, route: string | null, iteration: number | null = null) =>
    request<import('./components/EvolutionStory').EvolutionData>(`/api/runs/${encodeURIComponent(id)}/evolution${route ? `?route=${encodeURIComponent(route)}${iteration ? `&iteration=${iteration}` : ''}` : ''}`),
  step1Story: (id: string, round: string) =>
    request<import('./components/EvolutionStory').Step1Story | null>(`/api/runs/${encodeURIComponent(id)}/step1/${encodeURIComponent(round)}/story`),
  notes: (id: string, route: string) => request<RouteNote[]>(`/api/runs/${encodeURIComponent(id)}/routes/${encodeURIComponent(route)}/notes`),
  addNote: (id: string, route: string, text: string) =>
    post<RouteNote[]>(`/api/runs/${encodeURIComponent(id)}/routes/${encodeURIComponent(route)}/notes`, { text }),
  jobs: (remote = false) => request<Jobs>(`/api/jobs${remote ? '?remote_progress=true' : ''}`),
  plotUrl: (path: string) => projectUrl(`/api/plot?path=${encodeURIComponent(path)}`),
  exportUrl: (id: string, format: 'md' | 'docx' | 'pptx' | 'xlsx') => projectUrl(`/api/runs/${encodeURIComponent(id)}/export/${format}`),
  verifyMeta: () => request<VerifyMeta>('/api/verify/meta'),
  verifyList: () => request<VerifySummary[]>('/api/verify'),
  verify: (id: string) => request<VerifyDetail>(`/api/verify/${encodeURIComponent(id)}`),
  verifyCreate: (body: { title: string; template: string; spec: string; datasets: string[]; steps: number; seed: number; parent: string; environment?: ExecutionEnvironment }) =>
    post<{ id: string }>('/api/verify', body),
  verifyControl: (id: string, action: 'stop' | 'resume') => post<{ id: string }>(`/api/verify/${encodeURIComponent(id)}/${action}`),
  refine: (run_id: string, contract_yaml: string, proposal: string, human_approval: boolean) =>
    post<{ run_id: string }>('/api/refine', { run_id, contract_yaml, proposal, human_approval }),
  hpoMeta: () => request<HpoMeta>('/api/hpo/meta'),
  hpoList: () => request<HpoSummary[]>('/api/hpo'),
  hpo: (id: string) => request<HpoDetail>(`/api/hpo/${encodeURIComponent(id)}`),
  hpoCreate: (spec: HpoSpec) => post<{ id: string }>('/api/hpo', { spec }),
  hpoControl: (id: string, action: 'stop' | 'resume') => post<{ id: string }>(`/api/hpo/${encodeURIComponent(id)}/${action}`),
  projects: () => request<{ projects: Project[]; default_parent: string; research?: ResearchRoot }>('/api/projects'),
  researchRoot: (path: string, preview = false) => projectPost<ResearchRoot>('/api/projects/research-root', { path, preview }),
  researchKnowledge: (placement: ProjectPlacement) =>
    request<{ rules: string; background: string; truncated?: boolean }>('/api/projects/knowledge?' + new URLSearchParams({ ...placement })),
  importContext: (root: string, path: string, topic: string, preview: boolean, fingerprint = '') =>
    projectPost<ContextImport>('/api/projects/import-context', { root, path, topic, preview, fingerprint }),
  importRuns: () => projectPost<HistoryImport>('/api/projects/import-runs', {}),
  history: () => request<HistoryEntry[]>('/api/projects/history'),
  historyData: () => request<{id: string; project: string; files: number}[]>('/api/projects/history-data'),
  historyDetail: (id: string) => request<HistoryDetail>(`/api/projects/history/${encodeURIComponent(id)}`),
  createProject: (path: string, config: ProjectConfig, placement?: ProjectPlacement) =>
    projectPost<Project>('/api/projects', { path, config, placement }),
  codeIn: (id: string) => post<Project>(`/api/projects/${encodeURIComponent(id)}/code-in`),
  openProject: (path: string) => request<Project>('/api/projects/open', {
    method: 'POST', headers: { 'Content-Type': 'application/json', 'X-Mars-Project': 'none' }, body: JSON.stringify({ path }),
  }),
  removeItem: (project: Project, mode: 'hide' | 'trash', run?: string) =>
    request(`/api/projects/${encodeURIComponent(project.id)}${run ? '/runs/' + encodeURIComponent(run) : ''}`, {
      method: 'DELETE', headers: { 'Content-Type': 'application/json', 'X-Mars-Project': 'none' },
      body: JSON.stringify({ path: project.path, mode }),
    }),
  renameItem: (project: Project, name: string, run?: string) =>
    request<{name: string}>(`/api/projects/${encodeURIComponent(project.id)}${run ? '/runs/' + encodeURIComponent(run) : ''}/name`, {
      method: 'PUT', headers: { 'Content-Type': 'application/json', 'X-Mars-Project': 'none' },
      body: JSON.stringify({ path: project.path, name }),
    }),
  restoreRun: (project: Project, run: string) =>
    request(`/api/projects/${encodeURIComponent(project.id)}/hidden-runs/${encodeURIComponent(run)}`, {
      method: 'PUT', headers: { 'Content-Type': 'application/json', 'X-Mars-Project': 'none' },
      body: JSON.stringify({ path: project.path }),
    }),
  saveProject: (id: string, config: ProjectConfig) => put<Project>(`/api/projects/${encodeURIComponent(id)}`, config),
  stepsPerEpoch: (candidate_dir: string | null, overrides: Record<string, unknown> | null) =>
    post<EpochInfo>('/api/steps-per-epoch', { candidate_dir, overrides }),
  moveProject: (id: string, path: string) => put<Project>(`/api/projects/${encodeURIComponent(id)}/location`, { path, config: {} }),
  relocateProject: (id: string, path: string) => put<Project>(`/api/projects/${encodeURIComponent(id)}/relocate`, { path }),
  projectPreflight: (path: string, config: ProjectConfig, placement?: ProjectPlacement) =>
    projectPost<{ checks: PreflightCheck[] }>('/api/projects/preflight', { path, config, placement }),
  remoteServers: () => request<{ servers: { name: string; device: string; max_parallel: number }[] }>('/api/projects/remote-servers'),
  remoteCheck: (name: string) => post<RemoteProbe>('/api/projects/remote-check', { name }),
  remoteDirectory: (name: string, path: string) => post<{ path: string; entries: { name: string; size: number; is_dir: boolean }[]; truncated: boolean }>('/api/projects/remote-directory', { name, path }),
  makeFolder: (parent: string, name: string) => post<{ path: string }>('/api/filesystem/folder', { parent, name }),
  folders: (path = '', files = false) => request<FolderEntries>(`/api/filesystem?path=${encodeURIComponent(path)}&files=${files}`),
  overview: () => request<ProjectOverview>('/api/project/overview'),
  artifacts: (projectId?: string) => request<Artifact[]>('/api/artifacts', undefined, projectId),
  artifactPreview: (id: string, projectId?: string) =>
    request<ArtifactPreview>(`/api/artifacts/${encodeURIComponent(id)}/preview`, undefined, projectId),
  artifactUrl: (id: string, download = false, projectId?: string) =>
    projectUrl(`/api/artifacts/${encodeURIComponent(id)}/file${download ? '?download=true' : ''}`, projectId),
  artifactReveal: (id: string) => post<{ opened: boolean }>(`/api/artifacts/${encodeURIComponent(id)}/reveal`),
  checkContract: (body: { yaml?: string; contract?: Record<string, unknown>; environment?: ExecutionEnvironment }) => post<{ contract: Record<string, unknown>; yaml: string; errors: string[]; review?: ContractReview }>('/api/contracts/check', body),
  saveContract: (pid: string, run_id: string, contract_yaml: string, human_approval: boolean) => post<{ path: string; saved: boolean }>(`/api/projects/${encodeURIComponent(pid)}/contracts`, { run_id, contract_yaml, human_approval }),
  proposals: (id: string, round: string) => request<Approval>(`/api/runs/${encodeURIComponent(id)}/proposals/${encodeURIComponent(round)}`),
  stopRoute: (id: string, route: string) => post<{ requested: boolean }>(`/api/runs/${encodeURIComponent(id)}/routes/${encodeURIComponent(route)}/stop`, {}),
};
