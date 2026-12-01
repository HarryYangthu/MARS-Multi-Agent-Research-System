import { Discussion } from './Discussion';
import { normalizeContract, reviewContract } from '../payload';
import { DatasetPicker } from './Datasets';
import { useEffect, useRef, useState } from 'react';
import { api, openStartedRun, type ResearchContract, type ContractReview } from '../api';
import { readLocal, useProjects, writeLocal } from '../projects';
import { useT } from '../prefs';
import { ErrorNote, OperationProgress } from './ui';
import { ExecutionEnvironmentPicker, useExecutionEnvironment } from './ExecutionEnvironment';

export function withDatasetSelection(contract: ResearchContract, datasets: string[]): ResearchContract {
  const budget = { ...contract.budget };
  for (const stage of ['screen', 'verify', 'prequick']) {
    const settings = budget[stage];
    if (!settings || typeof settings !== 'object') continue;
    const next = { ...settings as Record<string, unknown> };
    if (Array.isArray(next.datasets)) {
      next.datasets = next.datasets.filter((name) => datasets.includes(String(name)));
      if (!(next.datasets as string[]).length) delete next.datasets;
    }
    if (stage === 'prequick' && (!next.dataset || !datasets.includes(String(next.dataset)))) {
      delete next.dataset;
      if (!next.datasets) next.datasets = datasets.slice(0, 1);
    }
    budget[stage] = next;
  }
  return withInheritanceDiff({ ...contract, targets: { ...contract.targets, datasets }, budget });
}

export function withInheritanceDiff(contract: ResearchContract): ResearchContract {
  if (!contract.inheritance?.baseline) return contract;
  const changes: { field: string; before: unknown; after: unknown }[] = [];
  const compare = (before: unknown, after: unknown, path: string) => {
    if (JSON.stringify(before) === JSON.stringify(after)) return;
    if (before && after && typeof before === 'object' && typeof after === 'object' && !Array.isArray(before) && !Array.isArray(after)) {
      for (const key of [...new Set([...Object.keys(before), ...Object.keys(after)])].sort()) {
        if (!path && ['inheritance', 'execution'].includes(key)) continue;
        compare((before as Record<string, unknown>)[key], (after as Record<string, unknown>)[key], path ? `${path}.${key}` : key);
      }
    } else changes.push({ field: path, before: before ?? null, after: after ?? null });
  };
  compare(contract.inheritance.baseline, contract, '');
  return { ...contract, inheritance: { ...contract.inheritance, changes } };
}

export function researchBudgetValue(budget: Record<string, unknown> | undefined, key: string): number {
  const defaults: Record<string, unknown> = { max_rounds: budget?.max_iterations_per_route ?? 1000000, max_families: 8, step1_minutes: 45 };
  const value = budget?.[key] ?? defaults[key] ?? 1;
  return typeof value === 'number' && Number.isFinite(value) ? value : 1;
}

function ChangeInput({ value, onChange, relative }: { value: number | undefined; onChange: (value: number | undefined) => void; relative?: boolean }) {
  const t = useT();
  const sign = value !== undefined && (value < 0 || Object.is(value, -0)) ? -1 : 1;
  return <span className="margin-input"><select aria-label={t('改善或劣化')} value={sign} onChange={(e) => onChange(Number(e.target.value) * Math.abs(value ?? 0))}>
    <option value={-1}>{t('至少要求改善')}</option><option value={1}>{t('最多允许劣化')}</option></select>
    <input type="number" min={0} step="any" value={value === undefined ? '' : Math.abs(value) * (relative ? 100 : 1)} onChange={(e) => onChange(e.target.value === '' ? undefined : sign * Math.abs(Number(e.target.value)) / (relative ? 100 : 1))} />{relative && '%'}</span>;
}

export function ResearchForm() {
  const t = useT();
  const { current } = useProjects();
  const key = `mars.director.draft.${current?.id}`;
  const [saved] = useState(() => readLocal<{ text: string; contract: ResearchContract | null; name: string; discussionId?: string }>(key, { text: '', contract: null, name: '' }));
  const [text, setText] = useState(saved.text);
  const [discussing, setDiscussing] = useState(Boolean(saved.discussionId));
  const [discussionId, setDiscussionId] = useState(saved.discussionId ?? saved.contract?.discussion_id ?? '');
  const [available, setAvailable] = useState<string[]>([]);
  const [selected, setSelected] = useState<string[]>([]);
  useEffect(() => { let active = true; api.declaration().then((value) => { if (active) { setAvailable(value.datasets); setSelected(value.default_datasets ?? value.datasets); } }, () => {}); return () => { active = false; }; }, []);
  const [contract, setContract] = useState(saved.contract);
  const [name, setName] = useState(saved.name);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const alive = useRef(true);
  const execution = useExecutionEnvironment();
  useEffect(() => { alive.current = true; return () => { alive.current = false; }; }, []);
  useEffect(() => { writeLocal(key, { text, contract, name, discussionId }); }, [key, text, contract, name, discussionId]);
  const ask = async () => {
    setBusy(true); setError('');
    try {
      const result = await api.ask(text, { page: 'new-research', datasets: selected });
      if (!alive.current) return;
      if (result.action !== 'research') throw new Error(String(result.args.text ?? t('需要研究约定草稿')));
      setContract({ ...(result.args.inheritance ? result.args : withDatasetSelection(result.args, selected)), ...(discussionId ? { discussion_id: discussionId } : {}) });
      if (!name) setName(`research-${Date.now()}`);
    } catch (e) { if (alive.current) setError((e as Error).message); }
    finally { if (alive.current) setBusy(false); }
  };
  const confirm = async () => {
    if (!contract) return;
    setBusy(true); setError('');
    try {
      const result = await api.confirmResearch(name, contract, execution.environment);
      if (alive.current && result.run_id) { writeLocal(key, null); await openStartedRun(result.run_id); }
    } catch (e) { if (alive.current) setError((e as Error).message); }
    finally { if (alive.current) setBusy(false); }
  };
  return <div className="card form">
    <h2>{t('新建研究')}</h2>
    {error && <ErrorNote error={error} />}
    {busy && <OperationProgress title={text} stage={contract ? '正在提交…' : '理解指令'} />}
    <label>{t('研究目标')}<textarea rows={5} value={text} disabled={busy} onChange={(e) => setText(e.target.value)} /></label>
    <div className="actions"><button type="button" disabled={busy} onClick={() => setDiscussing(true)}>{t('先讨论再开始')}</button><button type="button" disabled={busy} onClick={() => {
      setDiscussing(false); setDiscussionId('');
      setContract((value) => { if (!value) return value; const next = { ...value }; delete next.discussion_id; return next; });
    }}>{t('直接开始')}</button></div>
    {discussing && <Discussion id={discussionId} onUpdated={(value) => setDiscussionId(value.id)} onConfirmed={(value) => { setDiscussionId(value.id); setDiscussing(false); if (contract) setContract({ ...contract, discussion_id: value.id }); }} />}
    <DatasetPicker factor={null} names={available} value={selected} onChange={setSelected} />
    <button type="button" disabled={busy || !text.trim() || !selected.length} onClick={ask}>{t(busy ? '正在生成…' : '生成约定草稿')}</button>
    {contract && <>
      <ContractCard contract={contract} onChange={setContract} disabled={busy} />
      <label>{t('运行 id')}<input value={name} disabled={busy} onChange={(e) => setName(e.target.value)} /></label>
      <ExecutionEnvironmentPicker selection={execution} disabled={busy} />
      <button type="button" className="primary" disabled={busy || !name.trim() || !execution.ready || !current?.connected} onClick={confirm}>{t('确认开始')}</button>
    </>}
  </div>;
}

export function ResearchAccess({ review }: { review: ContractReview }) {
  const t = useT();
  return <div className="stack small">
    <span>{t(review.external_research ? '外部调研：开启' : '外部调研：关闭')}</span>
    {!review.project_external_research && review.requested_external_research !== false && <span className="note-warn">{t('项目已禁止外部调研，约定开启无效')}</span>}
    {review.unrecognized_fields.map((field) => <span className="note-warn" key={field}>{field} · {t('未识别、不会生效')}</span>)}
  </div>;
}

type PaperSetting = ResearchContract['external_papers'];

export function paperContract(contract: ResearchContract, value: PaperSetting): ResearchContract {
  const next = { ...contract };
  delete next.external_papers;
  if (value !== undefined) {
    next.external_papers = value;
    if (value !== 0) next.external_research = true;
  }
  return withInheritanceDiff(next);
}

export function ExternalPapers({ value, onChange, disabled }: { value: PaperSetting; onChange: (value: PaperSetting) => void; disabled?: boolean }) {
  const t = useT();
  return <div className="external-papers">
    <label title={t('默认先查历史库，证据不足再外查')}><input type="checkbox" checked={value !== undefined} disabled={disabled}
      onChange={e => onChange(e.target.checked ? 'model' : undefined)} />{t('强制外部调研')}</label>
    {value !== undefined && <label title={t('留空由模型决定，0 关闭外部调研')}>{t('至少精读')}<input type="number" min={0} step={1}
      disabled={disabled} aria-label={t('至少精读论文数')} placeholder={t('模型决定')} value={value === 'model' ? '' : value}
      onChange={e => { const raw = e.target.value; if (raw === '') onChange('model'); else if (/^\d+$/.test(raw) && Number.isSafeInteger(Number(raw))) onChange(Number(raw)); }} />{t('篇')}</label>}
  </div>;
}

export function ContractCard({ contract, onChange, disabled = false, showPaperControl = true }: { contract: ResearchContract; onChange: (value: ResearchContract) => void; disabled?: boolean; showPaperControl?: boolean }) {
  const t = useT();
  const [datasets, setDatasets] = useState<string[]>([]);
  const [defaultDatasets, setDefaultDatasets] = useState<string[]>([]);
  const [projectExternalResearch, setProjectExternalResearch] = useState(true);
  useEffect(() => { api.declaration().then((value) => { setDatasets(value.datasets); setDefaultDatasets(value.default_datasets ?? value.datasets); setProjectExternalResearch(value.external_research !== false); }, () => {}); }, []);
  const patch = (value: Partial<ResearchContract>) => onChange(withInheritanceDiff({ ...contract, ...value }));
  contract = normalizeContract(contract);
  const review = reviewContract(contract, projectExternalResearch);
  const gates = contract.targets.gates;
  const updateGate = (i: number, value: Partial<ResearchContract['targets']['gates'][number]>) => patch({ targets: { ...contract.targets, gates: gates.map((g, n) => n === i ? { ...g, ...value } : g) } });
  const checks = contract.targets.checks ?? [];
  const updateCheck = (i: number, value: Record<string, unknown>) => patch({ targets: { ...contract.targets, checks: checks.map((g, n) => n === i ? { ...g, ...value } : g) } });
  return <fieldset disabled={disabled} className="form">
    <legend>{t('研究约定草稿')}</legend>
    {contract.inheritance && <details open><summary>{t('约定差异')}</summary>
      <span>{contract.inheritance.source}</span><table><tbody>{contract.inheritance.changes.map((change) =>
        <tr key={change.field}><th>{change.field}</th><td>{JSON.stringify(change.before)}</td><td>{JSON.stringify(change.after)}</td></tr>
      )}</tbody></table></details>}
    <ResearchAccess review={review} />
    <details><summary>{t('记忆配额')}</summary><div className="target-grid">{[['analysis', '分析', 2000], ['proposal', '提案', 1000], ['critique', '质询', 300], ['review', '评审', 300], ['coding', '写代码', 500], ['screening', '筛选', 1000], ['validation', '验证', 1000], ['summary', '总结', 4000]].map(([stage, label, fallback]) => <label key={stage}>{t(String(label))}<input type="number" min={0} max={100000} value={contract.memory?.quotas?.[stage] ?? Number(fallback)} onChange={(e) => patch({ memory: { quotas: { ...contract.memory?.quotas, [stage]: Number(e.target.value) } } })} /></label>)}</div></details>
    {showPaperControl && <ExternalPapers value={contract.external_papers} onChange={value => onChange(paperContract(contract, value))} disabled={!projectExternalResearch} />}
    <label>{t('外部调研')}<select value={review.external_research ? 'true' : 'false'} disabled={contract.external_papers !== undefined || !projectExternalResearch || contract.budget.research_sources === 0} onChange={(e) => patch({ external_research: e.target.value === 'true' })}>
      <option value="false">{t('已关闭')}</option><option value="true">{t('已启用')}</option>
    </select></label>
    <label>{t('研究标题')}<input value={contract.title} onChange={(e) => patch({ title: e.target.value })} /></label>
    <label>{t('研究目标')}<textarea value={contract.objective} onChange={(e) => patch({ objective: e.target.value })} /></label>
    {gates.map((g, i) => {
      const bound = g.max !== undefined ? 'max' : g.min !== undefined ? 'min' : 'max_worse';
      return <div className="target-grid" key={i}>
        <label>{t('指标或检查字段')}<input value={g.metric ?? `${g.check}.${g.field}`} onChange={(e) => updateGate(i, g.check ? { metric: undefined, check: e.target.value.split('.')[0], field: e.target.value.split('.').slice(1).join('.') } : { metric: e.target.value })} /></label>
        <label>{t('方向')}<select value={g.direction ?? (bound === 'min' ? 'higher' : 'lower')} onChange={(e) => updateGate(i, { direction: e.target.value as 'lower' | 'higher' })}><option value="lower">{t('越低越好')}</option><option value="higher">{t('越高越好')}</option></select></label>
        <label>{t('期望值')}{bound === 'max_worse' ? <ChangeInput relative={g.relative} value={g.max_worse} onChange={(value) => updateGate(i, { max_worse: value })} /> : <input type="number" step="any" value={g[bound] ?? 0} onChange={(e) => updateGate(i, { [bound]: Number(e.target.value) })} />}</label>
        <label>{t('可接受值')}{bound === 'max_worse' ? <ChangeInput relative={g.relative} value={g.acceptable} onChange={(value) => updateGate(i, { acceptable: value })} /> : <input type="number" step="any" value={g.acceptable ?? ''} onChange={(e) => updateGate(i, { acceptable: e.target.value === '' ? undefined : Number(e.target.value) })} />}</label>
        <button type="button" onClick={() => patch({ targets: { ...contract.targets, gates: gates.filter((_, n) => n !== i) } })}>{t('移除门槛')}</button>
      </div>;
    })}
    <button type="button" onClick={() => patch({ targets: { ...contract.targets, gates: [...gates, { metric: '', max_worse: 0, acceptable: 0 }] } })}>+ {t('添加验收指标')}</button>
    {checks.map((g, i) => <div className="target-grid" key={i}>
      <label>{t('检查')}<input value={String(g.check ?? '')} onChange={(e) => updateCheck(i, { check: e.target.value })} /></label>
      <label>{t('字段')}<input value={String(g.field ?? '')} onChange={(e) => updateCheck(i, { field: e.target.value })} /></label>
      <label>{t('上限或下限')}<select value={g.min !== undefined ? 'min' : 'max'} onChange={(e) => updateCheck(i, e.target.value === 'max' ? { min: undefined, max: g.min ?? 0 } : { max: undefined, min: g.max ?? 0 })}><option value="max">≤</option><option value="min">≥</option></select></label>
      <label>{t('数值')}<input type="number" step="any" value={Number(g.min ?? g.max ?? 0)} onChange={(e) => updateCheck(i, { [g.min !== undefined ? 'min' : 'max']: Number(e.target.value) })} /></label>
      <label className="inline"><input type="checkbox" checked={Boolean(g.stop)} onChange={(e) => updateCheck(i, { stop: e.target.checked })} />{t('检查失败时停止')}</label>
    </div>)}
    <label>{t('研究数据集')}</label><DatasetPicker factor={null} names={datasets} value={contract.targets.datasets ?? defaultDatasets} onChange={(value) => onChange(withDatasetSelection(contract, value))} />
    {(['screen', 'verify'] as const).map((stage) => { const settings = (contract.budget[stage] ?? {}) as Record<string, unknown>; return <details key={stage}><summary>{t(stage === 'screen' ? '筛选数据集' : '验证数据集')}</summary><DatasetPicker factor={stage === 'screen' && Array.isArray(settings.seeds) ? settings.seeds.length : 1} names={datasets} value={settings.datasets as string[] ?? contract.targets.datasets ?? defaultDatasets} onChange={(value) => patch({ budget: { ...contract.budget, [stage]: { ...settings, datasets: value } } })} /></details>; })}
    {Boolean(contract.budget.prequick) && <details><summary>{t('预筛数据集')}</summary><DatasetPicker names={datasets} value={((contract.budget.prequick as { datasets?: string[]; dataset?: string }).datasets ?? [(contract.budget.prequick as { dataset?: string }).dataset ?? '']).filter(Boolean)} onChange={(value) => patch({ budget: { ...contract.budget, prequick: { ...contract.budget.prequick as object, datasets: value } } })} /></details>}
    <label>{t('硬约束')}<textarea value={contract.constraints.join('\n')} onChange={(e) => patch({ constraints: e.target.value.split('\n').filter(Boolean) })} /></label>
    <div className="target-grid">{(['hours', 'evaluations', 'tokens'] as const).map((key) => <label key={key}>{t({ hours: '时长（小时）', evaluations: '评测次数', tokens: 'Token 预算' }[key])}
      <input type="number" min={1} value={contract.budget[key] ?? ''} onChange={(e) => patch({ budget: { ...contract.budget, [key]: e.target.value ? Number(e.target.value) : undefined } })} /></label>)}</div>
    <div className="target-grid">{[['proposers', '独立提案数'], ['routes', '每轮并行名额'], ['max_rounds', '进化轮数上限'], ['max_families', '家族总数上限'], ['research_sources', '精读文献数上限'], ['step1_minutes', '调研时限（分钟）'], ['codingagent_minutes', '每轮编码时间（分钟）']].map(([key, label]) => <label key={key}>{t(label)}<input type="number" disabled={key === 'research_sources' && contract.external_papers !== undefined} min={key === 'research_sources' ? 0 : 1} step={1} value={researchBudgetValue(contract.budget, key)} onChange={(e) => patch({ budget: { ...contract.budget, [key]: Number(e.target.value) } })} /></label>)}</div>
    <label>Skill<input value={(contract.skills ?? []).join(', ')} onChange={(e) => patch({ skills: e.target.value.split(',').map((s) => s.trim()).filter(Boolean) })} /></label>
    <label><input type="checkbox" value="ai_takeover" checked={['ai', 'ai_takeover'].includes(contract.approval_mode)}
      onChange={event => patch({ approval_mode: event.target.checked ? 'ai_takeover' : 'key_nodes' })} />{t('全托管模式')}</label>
    {!['ai', 'ai_takeover'].includes(contract.approval_mode) && <label>{t('审批方式')}<select value={({ key: 'key_nodes', step: 'stepwise', ai: 'ai_takeover' } as Record<string, string>)[contract.approval_mode] ?? contract.approval_mode} onChange={(e) => patch({ approval_mode: e.target.value as ResearchContract['approval_mode'] })}>
      <option value="key_nodes">{t('关键节点审批')}</option><option value="stepwise">{t('逐步审批')}</option>
    </select></label>}
    {['key', 'key_nodes'].includes(contract.approval_mode) && <label>{t('自动决定时限（小时）')}<input type="number" min={0} step="any" value={contract.approval_timeout_hours ?? ''} onChange={(e) => patch({ approval_timeout_hours: e.target.value ? Number(e.target.value) : undefined })} /></label>}
  </fieldset>;
}
