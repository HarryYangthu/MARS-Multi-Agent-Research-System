import { withDatasetSelection } from '../components/ResearchContract';
import { normalizeContract } from '../payload';
import { DatasetPicker } from '../components/Datasets';
import { useEffect, useState } from 'react';
import { api, openStartedRun, type Template, type ResearchContract } from '../api';
import { ErrorNote } from '../components/ui';
import { ExecutionEnvironmentPicker, useExecutionEnvironment } from '../components/ExecutionEnvironment';
import { useT } from '../prefs';
import { useConfirm } from '../components/Confirm';
import { missingModels } from '../modelStatus';


function defaultId(): string {
  const now = new Date();
  const pad = (n: number) => String(n).padStart(2, '0');
  return `${now.getFullYear()}${pad(now.getMonth() + 1)}${pad(now.getDate())}-${pad(now.getHours())}${pad(now.getMinutes())}-refine`;
}

/** Refine scenario: a rough design of the user's own is structured, prechecked and evolved nearby (no Step1). */
export function Refine() {
  const confirm = useConfirm();
  const t = useT();
  const [available, setAvailable] = useState<string[]>([]);
  const [datasets, setDatasets] = useState<string[]>([]);
  const [templates, setTemplates] = useState<Template[]>([]);
  const [chosen, setChosen] = useState('');
  const [yaml, setYaml] = useState('');
  const [runId, setRunId] = useState(defaultId);
  const [proposal, setProposal] = useState('');
  const [humanApproval, setHumanApproval] = useState(true);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const execution = useExecutionEnvironment();

  useEffect(() => {
    api.declaration().then((value) => { setAvailable(value.datasets); setDatasets(value.default_datasets ?? value.datasets); }, (e: Error) => setError(e.message));
    api.templates().then((items) => {
      setTemplates(items);
      const preferred = items[0];
      if (preferred) {
        setChosen(preferred.name);
        setYaml(preferred.yaml);
      }
    }, (e: Error) => setError(e.message));
  }, []);

  const submit = async () => {
    try {
      const missing = await missingModels();
      if (missing.length) {
        setError(t('模型配置缺失 {p}', { p: missing.map((m) => t(m.text, m.params)).join('；') }));
        return;
      }
    } catch (e) {
      setError((e as Error).message);
      return;
    }
    setBusy(true);
    setError('');
    try {
      const checked = await api.checkContract({ yaml, environment: execution.environment });
      if (checked.errors.length) throw new Error(checked.errors.join('；'));
      const contract = { ...withDatasetSelection(normalizeContract(checked.contract as unknown as ResearchContract), datasets) };
      const selected = await api.checkContract({ contract, environment: execution.environment });
      if (selected.errors.length) throw new Error(selected.errors.join('；'));
      const review = selected.review;
      const message = [t('启动方案完善 {id}？', { id: runId }),
        t(review?.external_research === false ? '外部调研：关闭' : '外部调研：开启'),
        ...(review?.project_external_research === false && review?.requested_external_research !== false ? [t('项目已禁止外部调研，约定开启无效')] : []),
        ...(review?.unrecognized_fields ?? []).map((field) => `${field} · ${t('未识别、不会生效')}`)].join('\n');
      if (!(await confirm(message))) return;
      const result = await api.refine(runId, selected.yaml, proposal, humanApproval);
      await openStartedRun(result.run_id);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  };

  return (
    <section>
      <div className="page-head"><h1>{t('方案完善')}</h1></div>
      {error && <ErrorNote error={error} />}
      <div className="card form">
        <ExecutionEnvironmentPicker selection={execution} disabled={busy} />
        <label>
          {t('你的方案')}
          <textarea rows={10} value={proposal} onChange={(e) => setProposal(e.target.value)} placeholder={t('方案描述')} />
        </label>
        <DatasetPicker factor={null} names={available} value={datasets} onChange={setDatasets} />
        <label className="switch">
          <input type="checkbox" checked={humanApproval} onChange={(e) => setHumanApproval(e.target.checked)} />
          <span>{t('方案审批')}</span>
        </label>
        <label>
          {t('运行 id')}
          <input className="mono" value={runId} onChange={(e) => setRunId(e.target.value)} spellCheck={false} />
        </label>
        <details>
          <summary>{t('研究约定')}</summary>
          <label>
            {t('模板')}
            <select value={chosen} onChange={(e) => { const found = templates.find((x) => x.name === e.target.value); if (found) { setChosen(found.name); setYaml(found.yaml); } }}>
              {templates.map((x) => <option key={x.name} value={x.name}>{x.name} · {x.title}</option>)}
            </select>
          </label>
          <textarea className="mono" rows={18} value={yaml} onChange={(e) => setYaml(e.target.value)} spellCheck={false} />
        </details>
        <div className="actions">
          <button className="primary" disabled={busy || !execution.ready || !proposal.trim() || !runId || !yaml || !datasets.length} onClick={submit}>{busy ? t('正在启动…') : t('开始完善')}</button>
        </div>
      </div>
    </section>
  );
}
