import { DatasetPicker } from '../components/Datasets';
import { useEffect, useState } from 'react';
import { api, type HpoMeta } from '../api';
import { workbench } from '../workbench';
import { useT } from '../prefs';
import { ErrorNote } from '../components/ui';

interface Configuration { name: string; candidate_dir: string; baseline: boolean; overrides: Record<string, string> }
export function Batch() {
  const t = useT();
  const [meta, setMeta] = useState<HpoMeta | null>(null);
  const [datasets, setDatasets] = useState<string[]>([]);
  const [configs, setConfigs] = useState<Configuration[]>([]);
  const [seeds, setSeeds] = useState('1');
  const [steps, setSteps] = useState(0);
  const [title, setTitle] = useState('');
  const [review, setReview] = useState(false);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  useEffect(() => { api.hpoMeta().then((value) => { setMeta(value); setDatasets(value.default_datasets ?? value.search_space.datasets); setConfigs([{ name: '1', candidate_dir: value.baseline_dir, baseline: true, overrides: {} }]); }, (e: Error) => setError(e.message)); }, []);
  const parsedSeeds = [...new Set(seeds.split(/[,，\s]+/).filter(Boolean).map(Number))];
  const valid = datasets.length > 0 && configs.length > 0 && parsedSeeds.length > 0 && parsedSeeds.every(Number.isSafeInteger) && steps >= 0 && Number.isSafeInteger(steps);
  const count = datasets.length * configs.length * parsedSeeds.length;
  const edit = (index: number, patch: Partial<Configuration>) => { setConfigs((old) => old.map((config, i) => i === index ? { ...config, ...patch } : config)); setReview(false); };
  const submit = async () => {
    if (!review || !valid || !meta) return;
    setBusy(true); setError('');
    try {
      const compiled = configs.map((config) => {
        const overrides: Record<string, unknown> = {};
        for (const [key, value] of Object.entries(config.overrides)) {
          if (!value) continue;
          const declaration = meta.search_space.keys.find((item) => item.key === key);
          if (declaration?.type === 'float' || declaration?.type === 'int') {
            const number = Number(value);
            if (!Number.isFinite(number) || (declaration.type === 'int' && !Number.isInteger(number))) throw new Error(`${key}: ${t('数值无效')}`);
            overrides[key] = number;
          } else { try { overrides[key] = JSON.parse(value); } catch { overrides[key] = value; } }
        }
        return { candidate_dir: config.candidate_dir, baseline: config.baseline, overrides, details: true };
      });
      const task = await workbench.submit('batch', { title, datasets, configs: compiled, seeds: parsedSeeds, steps, config_labels: configs.map((c) => c.name) });
      location.hash = `#/jobs/${encodeURIComponent(task.id)}`;
    } catch (e) { setError((e as Error).message); }
    finally { setBusy(false); }
  };
  return <section className="stack"><div className="page-head"><h1>{t('批量仿真')}</h1></div>{error && <ErrorNote error={error} />}
    {meta && <form className="stack" onSubmit={(e) => { e.preventDefault(); setReview(true); }}>
      <div className="card stack"><label>{t('标题')}<input value={title} onChange={(e) => { setTitle(e.target.value); setReview(false); }} /></label>
        <DatasetPicker names={meta.search_space.datasets} value={datasets} onChange={(value) => { setDatasets(value); setReview(false); }} factor={configs.length * parsedSeeds.length} />
        <label>{t('种子')}<input value={seeds} onChange={(e) => { setSeeds(e.target.value); setReview(false); }} /></label>
        <label>{t('训练步数')}<input type="number" min="0" step="1" value={steps} onChange={(e) => { setSteps(Number(e.target.value)); setReview(false); }} /></label>
      </div>
      {configs.map((config, index) => <div className="card stack" key={index}><div className="section-head"><h2>{t('配置')} {index + 1}</h2><button type="button" disabled={configs.length === 1} onClick={() => { setConfigs((old) => old.filter((_, i) => i !== index)); setReview(false); }}>×</button></div>
        <label>{t('名称')}<input value={config.name} onChange={(e) => edit(index, { name: e.target.value })} /></label>
        <label>{t('候选')}<select value={config.candidate_dir} onChange={(e) => edit(index, { candidate_dir: e.target.value, baseline: e.target.value === meta.baseline_dir })}><option value={meta.baseline_dir}>{t('基线')}</option>{meta.candidates.map((candidate) => <option key={candidate.dir} value={candidate.dir}>{t(candidate.label ?? candidate.run_title ?? '候选')}</option>)}</select></label>
        <div className="config-fields">{meta.search_space.keys.map((key) => <label key={key.key}>{key.key}{key.choices ? <select value={config.overrides[key.key] ?? ''} onChange={(e) => edit(index, { overrides: { ...config.overrides, [key.key]: e.target.value } })}><option value="">—</option>{key.choices.map((value) => <option value={JSON.stringify(value)} key={JSON.stringify(value)}>{String(value)}</option>)}</select> : <input value={config.overrides[key.key] ?? ''} onChange={(e) => edit(index, { overrides: { ...config.overrides, [key.key]: e.target.value } })} />}</label>)}</div>
      </div>)}
      <div className="actions"><button type="button" onClick={() => { setConfigs((old) => [...old, { name: String(old.length + 1), candidate_dir: meta.baseline_dir, baseline: true, overrides: {} }]); setReview(false); }}>+ {t('配置')}</button><button className="primary" type="submit" disabled={!valid}>{t('预览任务矩阵')}</button></div>
      {review && <div className="card stack"><h2>{datasets.length} × {configs.length} × {parsedSeeds.length} = {count} {t('评测')}</h2><div className="table-wrap"><table><thead><tr><th>{t('数据集')}</th>{configs.map((config, i) => <th key={i}>{config.name}</th>)}</tr></thead><tbody>{datasets.map((dataset) => <tr key={dataset}><th>{dataset}</th>{configs.map((_, i) => <td key={i}>{parsedSeeds.join(', ')}</td>)}</tr>)}</tbody></table></div><button type="button" className="primary" disabled={busy} onClick={submit}>{t('确认并运行 {n} 个评测', { n: count })}</button></div>}
    </form>}
  </section>;
}
