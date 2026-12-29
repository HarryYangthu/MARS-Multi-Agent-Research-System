import { normalizeRun, reviewContract } from '../payload';
import { ProposalExceptions } from './ProposalExceptions';
import { useDatasetName } from '../useDatasetName';
import { formatDuration, formatPercent, formatMetric } from '../format';
import { useState } from 'react';
import { api, type RunDetail, type GoalProgress, type ResearchContract } from '../api';
import { ErrorNote, Identifier } from './ui';
import { formatNumber, startTime } from '../experimentTable';
import { useT } from '../prefs';
import { userStopped } from '../vocabulary';
import { useProjects } from '../projects';
import { ContractCard, ResearchAccess } from './ResearchContract';

export function parseResearchBudget(text: string): Record<string, number | null> {
  return Object.fromEntries(text.split(',').map((entry) => {
    const parts = entry.split('=');
    const key = parts[0].trim();
    const raw = parts[1]?.trim();
    if (parts.length !== 2 || !key || !raw) throw new Error('请输入有效预算');
    const value = raw === 'null' ? null : Number(raw);
    if (value !== null && !Number.isFinite(value)) throw new Error('请输入有效预算');
    return [key, value];
  }));
}

export function TrainingTarget({ run, refresh }: { run: RunDetail; refresh: () => void }) {
  const t = useT();
  const datasetName = useDatasetName();
  const { current } = useProjects();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const pending = run.pending_node;
  if (pending?.kind !== 'training_target') return null;
  const { steps, limit, readings } = pending.payload as {
    steps: number; limit: number; readings: { dataset: string; metric: string; value: number; baseline: number | null; unit: string }[];
  };
  const choose = async (more: boolean) => {
    setBusy(true); setError('');
    try { await api.approveNode(run.id, pending.id, more); refresh(); }
    catch (e) { setError(t((e as Error).message)); }
    finally { setBusy(false); }
  };
  return <section className="card stack">
    <strong>{t('当前检查点达到性能门槛')} · {t('已训练 {steps} / {limit} 步', { steps, limit })}</strong>
    <div className="table-wrap"><table><thead><tr>{['数据集', '指标', '实测', '基线'].map(label => <th key={label}>{t(label)}</th>)}</tr></thead>
      <tbody>{readings.map(row => <tr key={row.dataset + ':' + row.metric}><td>{datasetName(row.dataset)}</td><td>{row.metric} {row.unit}</td>
        <td>{formatNumber(row.value)}</td><td>{row.baseline == null ? '—' : formatNumber(row.baseline)}</td></tr>)}</tbody></table></div>
    {error && <ErrorNote error={error} />}
    {current?.connected && <div className="actions">
      <button className="primary" disabled={busy} onClick={() => choose(false)}>{t('采用当前结果')}</button>
      <button disabled={busy} onClick={() => choose(true)}>{t('继续训练')}</button>
    </div>}
  </section>;
}

export function ResearchPanel({ run, refresh }: { run: RunDetail; refresh: () => void }) {
  const datasetName = useDatasetName();
  run = normalizeRun(run);
  const t = useT();
  const { current } = useProjects();
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [action, setAction] = useState('note');
  const [text, setText] = useState('');
  const [family, setFamily] = useState('');
  const [extraTokens, setExtraTokens] = useState(0);
  const [extraEvaluations, setExtraEvaluations] = useState(0);
  const [timeout, setTimeout] = useState(String(run.controls?.approval_timeout_hours ?? run.contract?.approval_timeout_hours ?? ''));
  const act = async (execute: () => Promise<unknown>) => {
    setBusy(true); setError('');
    try { await execute(); refresh(); } catch (e) { setError(t((e as Error).message)); } finally { setBusy(false); }
  };
  const submit = () => act(() => {
    if (action === 'budget') {
      const budget = parseResearchBudget(text);
      return api.researchControl(run.id, { action, budget });
    }
    return api.researchControl(run.id, { action, text, family, candidate: text });
  });
  const levels = { expected: '达到期望', acceptable: '落在可接受范围', not_reached: '未达到' };
  const nodes: Record<string, string> = { contract: '研究约定确认', conclusion: '最终结论确认', verify: '全预算复验确认', paused: '家族已暂停' };
  const pending = run.pending_node;
  const frontier = run.frontier_view ?? run.frontier;
  const budget = run.budget_status;
  const duration = (hours: unknown) => typeof hours === 'number' ? formatDuration(hours * 3600, t) : '—';
  const exhausted = budget?.exhausted ?? [];
  const budgetPause = exhausted.length > 0 || /预算|budget:/i.test(run.task_error ?? '');
  return <section className="card stack">
    {error && <ErrorNote error={error} />}
    <ResearchAccess review={run.contract_review ?? reviewContract(run.contract)} />
    {run.step1.map((round) => <ProposalExceptions key={round.round} items={round.proposal_exceptions} />)}
    {!!run.pipeline?.length && <details><summary>{t('流水线候选')}</summary>{run.pipeline.map((item) => <div key={`${item.route.id}:${item.iteration}`}>{item.route.id} · {item.iteration} · {t(({ queued: '排队中', preparing: '准备中', ready: '已准备', consuming: '评测中', consumed: '已使用', failed: '失败' } as Record<string, string>)[item.state] ?? item.state)}{item.reason && <span>{item.reason}</span>}</div>)}</details>}
    {!!run.block_ledger?.length && <details><summary>{t('分块账本')}</summary><table><thead><tr>
      {['主块', '成本账', '剩余量', '尝试', '胜出', '成功率', '建议顺序'].map((label) => <th key={label}>{t(label)}</th>)}
    </tr></thead><tbody>{run.block_ledger.map((row) => <tr key={row.name}><th>{row.name}</th>
      <td>{JSON.stringify(row.cost_account)}</td><td>{row.remaining}</td><td>{row.attempts}</td><td>{row.wins}</td><td>{row.success_rate}</td><td>{row.priority}</td>
    </tr>)}</tbody></table></details>}
    <div className="section-head">
      <strong>{userStopped(run.stop_reason) ? t('已停止') : run.result_level && run.state === 'finished' && !run.task_error ? t(levels[run.result_level]) : t('研究')}</strong>
      {current?.connected && run.state !== 'finished' && run.task_state !== 'completed' && <div className="actions">
        <select aria-label={t('审批方式')} disabled={busy} value={run.approval_mode ?? 'key'} onChange={(e) => act(() => api.researchControl(run.id, { action: 'mode', mode: e.target.value, timeout_hours: timeout ? Number(timeout) : null }))}>
          <option value="key">{t('关键节点审批')}</option><option value="step">{t('逐步审批')}</option><option value="ai">{t('AI 接管')}</option>
        </select>
        <span className="tag">{t('当前生效')} · {t(run.approval_mode === 'ai' ? 'AI 接管' : run.approval_mode === 'step' ? '逐步审批' : '关键节点审批')}</span>
        {run.approval_mode === 'key' && <label><span className="tag">{t(timeout ? '已启用' : '已关闭')}</span>{t('自动决定时限（小时）')}<input type="number" min={0} step="any" value={timeout} onChange={(e) => setTimeout(e.target.value)} onBlur={() => act(() => api.researchControl(run.id, { action: 'mode', mode: 'key', timeout_hours: timeout ? Number(timeout) : null }))} /></label>}
      </div>}
    </div>
    {(budget?.used || budget?.limits) && <div className="actions small">
      <span>{t('已用时')} {duration(budget?.used?.hours)} / {duration(budget?.limits?.hours)}</span>
      <span>Token {formatNumber(budget?.used?.tokens)} / {formatNumber(budget?.limits?.tokens)}</span>
      <span>{t('评测')} {formatNumber(budget?.used?.evaluations)} / {formatNumber(budget?.limits?.evaluations)}</span>
      {budget?.used?.training_steps != null && <span>{t('训练步数')} {formatNumber(budget.used.training_steps)}{!!budget.used.unknown_training_steps && ' + ?'} / {formatNumber(budget.limits?.training_steps)}</span>}
      {!!budget?.used?.cancelled_evaluations && <span>{t('已取消')} {formatNumber(budget.used.cancelled_evaluations)}</span>}
    </div>}
    {(run.task_state === 'interrupted' && budgetPause || run.task_state === 'awaiting_approval' && pending?.kind === 'conclusion' && exhausted.length > 0) && <div className="form">
      {exhausted.includes('tokens') && <label>{t('追加 Token')}<input type="number" min={0} value={extraTokens} onChange={(e) => setExtraTokens(Number(e.target.value))} /></label>}
      {exhausted.includes('evaluations') && <label>{t('追加评测次数')}<input type="number" min={0} value={extraEvaluations} onChange={(e) => setExtraEvaluations(Number(e.target.value))} /></label>}
      <div className="actions">
        <button disabled={busy || exhausted.includes('tokens') && extraTokens <= 0 || exhausted.includes('evaluations') && extraEvaluations <= 0} onClick={() => act(async () => {
          const limits = budget?.limits ?? run.contract.budget as Record<string, number> ?? {};
          const extension: Record<string, number> = {};
          if (exhausted.includes('tokens')) extension.tokens = (limits.tokens ?? 0) + extraTokens;
          if (exhausted.includes('evaluations')) extension.evaluations = (limits.evaluations ?? 0) + extraEvaluations;
          if (exhausted.includes('max_rounds')) extension.max_rounds = (limits.max_rounds ?? 1) + 1;
          if (/Step1|调研|step1_minutes/.test(run.task_error ?? '')) extension.step1_minutes = (limits.step1_minutes ?? 45) + 30;
          else extension.hours = (limits.hours ?? 24) + 0.5;
          await api.researchControl(run.id, { action: 'budget', budget: extension });
          await api.resume(run.id);
        })}>{t('延长 30 分钟并继续')}</button>
        <button disabled={busy} onClick={() => act(async () => {
          await api.researchControl(run.id, { action: 'stop' });
          const current = await api.run(run.id);
          if (current.task_state === 'interrupted' || current.state === 'stopped') await api.resume(run.id);
        })}>{t('就此收尾')}</button>
        <button disabled={busy} onClick={() => act(() => api.stop(run.id))}>{t('停止')}</button>
      </div>
    </div>}
    {pending?.kind === 'training_target' && <TrainingTarget run={run} refresh={refresh} />}
    {pending && pending.kind !== 'proposals' && pending.kind !== 'training_target' && <div className="stack">
      <h3>{t(nodes[pending.kind] ?? pending.kind)}</h3>
      {pending.kind === 'contract' && <ContractCard contract={(pending.payload?.contract ?? {}) as ResearchContract} onChange={() => {}} disabled />}
      {pending.kind === 'verify' && <div>{t('候选')}<Identifier value={String(pending.payload?.candidate ?? '')} /></div>}
      {current?.connected && <button className="primary" disabled={busy} onClick={() => act(() => api.approveNode(run.id, pending.id))}>{t('确认')}</button>}
    </div>}
    {Boolean(frontier?.length) && <div className="table-wrap"><table><thead><tr><th>{t('折中前沿')}</th><th>{t('阶段')}</th><th>{t('实测')}</th><th>{t('硬约束')}</th></tr></thead>
      <tbody>{frontier?.map((c) => <tr key={c.id} title={c.card}><td><strong>{t({ zh: c.display?.label ?? c.family, en: c.display?.label_en ?? c.family })}</strong><Identifier value={c.id} /></td><td>{t(({ screen: '筛选', verify: '复验', confirm: '确认' } as Record<string, string>)[c.stage] ?? c.stage)}</td>
        <td>{c.display?.objectives?.map((g) => <div key={`${g.key}:${g.dataset}`}>{g.label} ({datasetName(g.dataset_label || g.dataset)}) · {formatMetric(g.value, g.label)}{g.change_percent != null && <span className="metric-change"> · {g.change_percent < 0 ? '↓' : '↑'}{formatPercent(Math.abs(g.change_percent)).replace('%', '')}%</span>}</div>)}</td>
        <td>{c.display?.constraints?.map((g) => <div key={g.key}>{g.label} {(g.values ?? []).map((v) => formatNumber(v)).join(' / ')}{g.max != null && ` ≤ ${formatNumber(g.max)}`}{g.min != null && ` ≥ ${formatNumber(g.min)}`}</div>)}</td></tr>)}</tbody></table></div>}
    {run.controls?.suggestions?.map((s, i) => <div className="note" key={i}>{t(s.text)}</div>)}
    {current?.connected && run.state !== 'finished' && <details><summary>{t('介入')}</summary><div className="form">
      <label>{t('操作')}<select value={action} onChange={(e) => setAction(e.target.value)}>
        <option value="note">{t('批注')}</option><option value="pause">{t('暂停家族')}</option><option value="continue">{t('从候选继续')}</option><option value="proposal">{t('追加方案')}</option><option value="budget">{t('改预算')}</option><option value="stop">{t('停止')}</option>
      </select></label>
      {['note', 'pause'].includes(action) && <label>{t('家族')}<select value={family} onChange={(e) => setFamily(e.target.value)}><option value="">{t('全项目')}</option>{run.routes.map((r) => <option key={r.id} value={r.id}>{r.id}</option>)}</select></label>}
      {!['pause', 'stop'].includes(action) && <label>{t(action === 'continue' ? '候选 ID' : action === 'budget' ? '预算' : '内容')}<textarea value={text} onChange={(e) => setText(e.target.value)} /></label>}
      <div className="actions"><button disabled={busy || (action === 'pause' && !family)} onClick={submit}>{t('应用')}</button>{action === 'pause' && <button disabled={busy || !family} onClick={() => act(() => api.researchControl(run.id, { action, family, paused: false }))}>{t('恢复家族')}</button>}</div>
    </div></details>}
  </section>;
}

export function GoalTable({ rows }: { rows: GoalProgress[] }) {
  const datasetName = useDatasetName();
  const t = useT();
  return <div className="table-wrap goal-table"><table><thead><tr>{['目标', '数据集', '基线', '当前最好', '可接受值', '期望值'].map((label) => <th key={label}>{t(label)}</th>)}</tr></thead>
    <tbody>{rows.map((row) => <tr key={`${row.key}:${row.dataset_label ?? row.dataset}`}><th>{row.label}</th><td>{datasetName(row.dataset_label || row.dataset)}</td><td>{formatMetric(row.baseline, row.label)}</td><td className="metric-best">{formatMetric(row.value, row.label)}{row.source && <a className="goal-source small" href={`#/runs/${encodeURIComponent(row.source.run_id)}`}>{row.source.title || t('研究')} · {startTime(row.source.started)}</a>}</td><td>{formatMetric(row.acceptable, row.label)}</td><td>{row.baseline_only ? t('不差于基线') : formatMetric(row.expected, row.label)}</td></tr>)}</tbody></table></div>;
}
