import { formatNumber } from '../format';
import { DatasetPicker } from '../components/Datasets';
import { useEffect, useState } from 'react';
import { api, type Artifact, type RunSummary } from '../api';
import { workbench, type ChartSpec, type ChartType, type Experiment, type FigureItem, type Source } from '../workbench';
import { numericColumns, tableRows, shortId } from '../experimentTable';
import { usePreparedChart } from '../usePreparedChart';
import { useProjects } from '../projects';
import { useT } from '../prefs';
import { ErrorNote, Splitter, useSplit } from '../components/ui';
import { ChartView } from '../components/ChartView';
import { StructureView } from '../components/StructureView';
import { OperationProgress } from '../components/OperationProgress';

const TYPES: [ChartType, string][] = [['line', '折线图'], ['scatter', '散点图'], ['bar', '柱状图'], ['heatmap', '热图'], ['box', '箱线图'], ['lineage', '进化谱系']];
const OP_LABELS: Record<string, string> = { select: '选择片段', filter: '数值筛选', diff: '序列相减', smooth: '平滑', psd: '功率谱', xcorr: '互相关', coherence: '相干谱', corr: '相关性', corr_matrix: '相关矩阵', aggregate: '聚合' };

export function Figures({ id, runs }: { id?: string; runs: RunSummary[] | null }) {
  const t = useT();
  const { current } = useProjects();
  const [items, setItems] = useState<FigureItem[]>([]);
  const [error, setError] = useState('');
  const [creating, setCreating] = useState(!id && !current?.demo);
  const [structures, setStructures] = useState<Artifact[]>([]);
  const [structure, setStructure] = useState<Artifact | null>(null);
  const viewer = useSplit('mars.figures.viewer', 280, 220, () => Math.max(220, innerWidth - 750), 'before');
  const { spec, setSpec, data, error: prepareError, loading } = usePreparedChart();
  const refresh = () => workbench.figures().then(setItems, (e: Error) => setError(e.message));
  useEffect(() => { refresh(); api.artifacts().then((rows) => setStructures(rows.filter((row) => ['.mmd', '.mermaid', '.drawio'].includes(row.extension))), (e: Error) => setError(e.message)); }, []);
  useEffect(() => {
    let alive = true;
    setStructure(null); setError(''); setSpec(null); setCreating(!id && !current?.demo);
    if (id) workbench.figure(id).then((found) => alive && setSpec(found), (e: Error) => alive && setError(e.message));
    return () => { alive = false; };
  }, [id, setSpec, current?.demo]);
  const saved = async (description: ChartSpec) => {
    const result = await workbench.save(description);
    refresh(); location.hash = `#/figures/${result.id}`; setCreating(false); setSpec(result.spec);
  };
  return <section className="stack figures-page"><div className="page-head"><h1>{t('图表与报告')}</h1><div className="actions"><a className="button" href="#/reports">{t('报告')}</a><button onClick={refresh}>{t('刷新')}</button>
    {!current?.demo && <button className="primary" onClick={() => { setCreating(true); setStructure(null); }}>+ {t('新建图表')}</button>}</div></div>
    {(error || prepareError) && <ErrorNote error={error || prepareError} />}
    <div className="figures-layout" style={{ gridTemplateColumns: `${viewer.width}px 6px minmax(0, 1fr)` }}>
      <aside className="card stack figure-list"><h2>{t('图表')}</h2>{items.map((item) => <a key={item.id} href={`#/figures/${item.id}`} className={item.id === id && !creating ? 'active' : ''}>{item.title || t(TYPES.find(([type]) => type === item.type)?.[1] ?? item.type)}</a>)}{!items.length && <span className="muted">{t('暂无图表')}</span>}
        <h2>{t('结构图')}</h2>{structures.map((item) => <button key={item.id} className="link-button" onClick={() => { setStructure(item); setCreating(false); }}>{item.title}</button>)}
        <h2>{t('报告')}</h2>{runs?.filter((run) => run.has_report).map((run) => <div className="stack" key={run.id}><a href={`#/runs/${encodeURIComponent(run.id)}`}>{run.title || t('研究')}</a><div className="actions">{(['md', 'docx', 'pptx', 'xlsx'] as const).map((format) => <a key={format} href={api.exportUrl(run.id, format)}>{format}</a>)}</div></div>)}
      </aside>
      <Splitter dragging={viewer.dragging} handle={viewer.handle} label="侧边栏宽度" />
      <div className="stack figure-content">{structure ? <StructureView item={structure} /> : creating ? <FigureForm onSave={saved} /> : spec && <>
        <div className="section-head"><h2>{data?.title || spec.title}</h2><div className="actions">{id && ['png', 'svg', 'csv'].map((format) => <a className="button" download key={format} href={workbench.exportUrl(id, format)}>{format}</a>)}</div></div>
        {data && <ChartView data={data} figureId={id} />}
        {loading && <OperationProgress title={spec.title} stage="取数" />}
        {data?.series?.map((series, i) => series.statistics && !Array.isArray(series.statistics) ? <dl className="stats-inline" key={i}><dt>Pearson</dt><dd>{formatNumber(series.statistics.pearson)}</dd><dt>Spearman</dt><dd>{formatNumber(series.statistics.spearman)}</dd><dt>{t('样本数')}</dt><dd>{series.statistics.n}</dd></dl> : null)}
        <details><summary>{t('数据来源')}</summary>{spec.series.map((series, i) => <div className="card" key={i}>{'experiment' in series.source ? <a href={`#/experiments?id=${encodeURIComponent(series.source.experiment)}`}>{shortId(series.source.experiment)} / {series.source.series}</a> : series.source.table}</div>)}</details>
      </>}</div>
    </div>
  </section>;
}

export function FigureForm({ onSave }: { onSave: (spec: ChartSpec) => Promise<void> }) {
  const t = useT();
  const [experiments, setExperiments] = useState<Experiment[]>([]);
  const [selected, setSelected] = useState<string[]>(() => (new URLSearchParams(location.hash.split('?')[1]).get('experiments') ?? '').split(',').filter(Boolean));
  const [filter, setFilter] = useState('');
  const [columns, setColumns] = useState<string[]>([]);
  const [chosen, setChosen] = useState<string[]>([]);
  const [mode, setMode] = useState('table');
  const [correlation, setCorrelation] = useState(false);
  const [title, setTitle] = useState('');
  const [type, setType] = useState<ChartType>('line');
  const [x, setX] = useState('');
  const [raw, setRaw] = useState<{ label: string; source: Source }[]>([]);
  const [rawChosen, setRawChosen] = useState<string[]>([]);
  const [requestedSource, setRequestedSource] = useState<string | null>(null);
  const [operations, setOperations] = useState<Record<string, unknown>[]>([]);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [name, setName] = useState('');
  const [matches, setMatches] = useState<{ name: string; source: Source }[]>([]);
  useEffect(() => { workbench.experiments().then((rows) => { setExperiments([...rows].sort((a, b) => b.created - a.created)); setColumns(numericColumns(tableRows(rows, [])).filter((c) => !c.startsWith('details.') && !['created', 'external_import', 'seed'].includes(c))); }, (e: Error) => setError(e.message)); }, []);
  useEffect(() => {
    let alive = true;
    Promise.all(selected.map(async (id) => {
      try { const data = await workbench.manifest(id); return data.series.map((series) => ({ label: `${experiments.find((r) => r.id === id)?.display?.label || shortId(id)} / ${series.label || series.name}`, source: { experiment: id, series: series.name } as Source })); }
      catch { const row = experiments.find((r) => r.id === id); return row?.details.curve ? [{ label: `${shortId(id)} / ${t('训练曲线')}`, source: { experiment: id, series: 'curve' } as Source }] : []; }
    })).then((values) => { if (alive) { setRaw(values.flat()); setRawChosen(requestedSource ? [requestedSource] : []); setRequestedSource(null); } });
    return () => { alive = false; };
  }, [selected, experiments]);
  const labels = Object.assign({}, ...experiments.map((row) => row.display?.columns ?? {}));
  const datasetNames = [...new Set(experiments.map((row) => row.dataset))];
  const label = (key: string) => t(labels[key] ?? ({ created: '时间', seed: '种子', dataset: '数据集' } as Record<string, string>)[key] ?? key.split('.').at(-1)!.replaceAll('_', ' '));
  const filters = selected.length ? { id: selected } : {};
  const sources: Source[] = mode === 'table' ? chosen.map((column) => ({ table: column, filter: filters, ...(x ? { x } : {}) })) : rawChosen.map((encoded) => JSON.parse(encoded) as Source);
  const submit = async () => {
    setBusy(true); setError('');
    try {
      if (!sources.length && type !== 'lineage') throw new Error(t('选择数据'));
      if (correlation) {
        const result = await workbench.correlate(mode === 'table' ? { columns: chosen, filters } : { sources });
        const saved = await Promise.all(result.figures.map(async (spec) => { if (title) spec.title = `${title} · ${t(TYPES.find(([value]) => value === spec.type)?.[1] ?? spec.type)}`; return workbench.save(spec); }));
        location.hash = `#/figures/${saved[0].id}`;
      } else {
        const transforms: Record<string, unknown>[] = operations.map((op) => {
          const { pair, ...rest } = op;
          return pair ? { ...rest, source: JSON.parse(String(pair)) } : rest;
        });
        const series = type === 'heatmap' && mode === 'table' ? [{ source: { table: chosen[0], columns: chosen, filter: filters }, label: 'Pearson', transform: [{ op: 'corr_matrix' }] }]
          : type === 'lineage' ? [{ source: { table: 'candidate_id', filter: filters }, label: '', transform: [] }]
          : sources.map((source) => ({ source, label: 'table' in source ? label(source.table) : `${shortId(source.experiment)}/${source.series}`, transform: transforms }));
        await onSave({ title, type, series, x: x ? { field: x, label: label(x) } : {}, y: {} });
      }
    } catch (e) { setError((e as Error).message); }
    finally { setBusy(false); }
  };
  const choices = mode === 'raw' ? raw : columns.map((column) => ({ label: label(column), source: { table: column, filter: filters } as Source }));
  return <form className="card stack" onSubmit={(e) => { e.preventDefault(); void submit(); }}><h2>{t(correlation ? '相关性分析' : '新建图表')}</h2>
    {error && <ErrorNote error={error} />}
    <div className="pills">{[[false, '新建图表'], [true, '相关性分析']].map(([value, label]) => <button type="button" key={String(value)} className={correlation === value ? 'on' : ''} onClick={() => setCorrelation(Boolean(value))}>{t(String(label))}</button>)}</div>
    <label>{t('标题')}<input value={title} onChange={(e) => setTitle(e.target.value)} /></label>
    <div className="actions"><input aria-label={t('筛选实验')} placeholder={t('筛选实验')} value={filter} onChange={(e) => setFilter(e.target.value)} /><a href="#/experiments">{t('实验表')}</a></div>
    {datasetNames.length > 6 && <details><summary>{t('数据集')}</summary><DatasetPicker names={datasetNames} value={[...new Set(experiments.filter((row) => selected.includes(row.id)).map((row) => row.dataset))]} onChange={(names) => setSelected(experiments.filter((row) => names.includes(row.dataset)).map((row) => row.id))} factor={0} /></details>}
    <label>{t('实验')} · {selected.length}<select multiple aria-label={t('实验')} value={selected} onChange={(e) => setSelected(Array.from(e.target.selectedOptions, (option) => option.value))}>{experiments.filter((row) => !filter || `${row.display?.label} ${row.dataset} ${row.display?.metrics}`.toLowerCase().includes(filter.toLowerCase())).map((row) => <option key={row.id} value={row.id}>{row.display?.label || shortId(row.id)} · {t(row.display?.candidate ?? '—')} · {row.display?.metrics}</option>)}</select></label>
    <div className="pills">{[['table', '实验表列'], ['raw', '原始序列']].map(([value, label]) => <button type="button" key={value} className={mode === value ? 'on' : ''} onClick={() => { setMode(value); setOperations([]); }}>{t(label)}</button>)}</div>
    {mode === 'table' ? <label>{t('选择列')}<select multiple aria-label={t('选择列')} value={chosen} onChange={(e) => setChosen(Array.from(e.target.selectedOptions, (option) => option.value))}>{columns.map((c) => <option key={c} value={c}>{label(c)}</option>)}</select></label> : <label>{t('选择序列')}<select multiple aria-label={t('选择序列')} value={rawChosen} onChange={(e) => setRawChosen(Array.from(e.target.selectedOptions, (option) => option.value))}>{raw.map((s) => <option key={s.label} value={JSON.stringify(s.source)}>{s.label}</option>)}</select></label>}
    {!correlation && <><label>{t('图型')}<select value={type} onChange={(e) => setType(e.target.value as ChartType)}>{TYPES.map(([value, label]) => <option key={value} value={value}>{t(label)}</option>)}</select></label>
      {mode === 'table' && <label>{t('横轴')}<select value={x} onChange={(e) => setX(e.target.value)}><option value="">{t('实验')}</option>{['created', 'seed', 'dataset', ...columns].map((c) => <option key={c} value={c}>{label(c)}</option>)}</select></label>}
      {operations.map((operation, index) => <div className="transform-row card stack" key={index}><div className="actions"><strong>{t(OP_LABELS[String(operation.op)])}</strong><button type="button" onClick={() => setOperations((old) => old.filter((_, i) => i !== index))}>×</button></div>
        <TransformFields operation={operation} choices={choices} onChange={(next) => setOperations((old) => old.map((op, i) => i === index ? next : op))} />
      </div>)}
      <label>{t('添加变换')}<select aria-label={t('添加变换')} value="" onChange={(e) => { if (e.target.value) setOperations((old) => [...old, { op: e.target.value }]); }}><option value="">—</option>{Object.entries(OP_LABELS).filter(([op]) => op !== 'corr_matrix').map(([op, label]) => <option key={op} value={op}>{t(label)}</option>)}</select></label>
    </>}
    <div className="actions"><input aria-label={t('查找名称')} value={name} onChange={(e) => setName(e.target.value)} /><button type="button" onClick={() => workbench.resolve(name).then(setMatches, (e: Error) => setError(e.message))}>{t('查找名称')}</button></div>
    {matches.length > 0 && <div className="name-matches">{matches.map((match, i) => <button type="button" key={i} onClick={() => { if ('table' in match.source) { setMode('table'); setChosen((old) => [...new Set([...old, (match.source as { table: string }).table])]); } else { setMode('raw'); setRequestedSource(JSON.stringify(match.source)); setSelected((old) => [...new Set([...old, (match.source as { experiment: string }).experiment])]); } }}>{match.name}{'experiment' in match.source ? ` · ${shortId(match.source.experiment)}` : ''}</button>)}</div>}
    {busy && <OperationProgress title={title || t('新建图表')} stage="生成图" />}
    <button className="primary" disabled={busy || (!sources.length && type !== 'lineage')} type="submit">{t(busy ? '正在生成…' : '生成并保存')}</button>
  </form>;
}

function TransformFields({ operation, choices, onChange }: { operation: Record<string, unknown>; choices: { label: string; source: Source }[]; onChange: (operation: Record<string, unknown>) => void }) {
  const t = useT();
  const name = String(operation.op);
  const fields: Record<string, [string, string, number?][]> = { select: [['start', '起点', 0], ['stop', '终点'], ['step', '间隔', 1]], filter: [['min', '最小值'], ['max', '最大值']], smooth: [['n', '窗口', 8]], psd: [['fs', '采样率']], xcorr: [['fs', '采样率']], coherence: [['n', '窗口'], ['fs', '采样率']] };
  return <>
    {fields[name]?.map(([key, label, fallback]) => <label key={key}>{t(label)}<input type="number" value={String(operation[key] ?? fallback ?? '')} onChange={(e) => { const next = { ...operation }; if (e.target.value) next[key] = Number(e.target.value); else delete next[key]; onChange(next); }} /></label>)}
    {name === 'select' && <label>{t('分量')}<select value={String(operation.component ?? '')} onChange={(e) => onChange({ ...operation, component: e.target.value })}>{[['', '—'], ['real', '实部'], ['imag', '虚部'], ['abs', '幅度'], ['phase', '相位']].map(([v, name]) => <option key={v} value={v}>{t(name)}</option>)}</select></label>}
    {['diff', 'corr', 'xcorr', 'coherence'].includes(name) && <label>{t('第二个量')}<select value={String(operation.pair ?? '')} onChange={(e) => onChange({ ...operation, pair: e.target.value })}><option value="">—</option>{choices.map((choice) => <option key={choice.label} value={JSON.stringify(choice.source)}>{choice.label}</option>)}</select></label>}
    {name === 'aggregate' && <label>{t('聚合')}<select value={String(operation.reducer ?? 'mean')} onChange={(e) => onChange({ ...operation, reducer: e.target.value })}>{[['mean', '均值'], ['sum', '总和'], ['min', '最小值'], ['max', '最大值'], ['median', '中位数'], ['std', '标准差']].map(([v, name]) => <option key={v} value={v}>{t(name)}</option>)}</select></label>}
    {name === 'psd' && <label><input type="checkbox" checked={operation.db === true} onChange={(e) => onChange({ ...operation, db: e.target.checked })} />dB</label>}
  </>;
}
