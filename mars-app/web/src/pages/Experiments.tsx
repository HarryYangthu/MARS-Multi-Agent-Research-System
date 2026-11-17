import { ExperimentMemory } from '../components/ExperimentMemory';
import { PopupMenu } from '../components/ui';
import { formatMetric } from '../format';
import { DatasetPicker } from '../components/Datasets';
import { useEffect, useMemo, useRef, useState } from 'react';
import { api } from '../api';
import { workbench, type Candidate, type Experiment } from '../workbench';
import { groupedRows, numericColumns, selectRows, tableColumns, tableRows, virtualWindow, formatNumber, shortId, type TableFilter } from '../experimentTable';
import { readLocal, useProjects, writeLocal } from '../projects';
import { useT } from '../prefs';
import { ErrorNote, Identifier, Splitter, useSplit } from '../components/ui';
import { useCommandObjects } from '../components/CommandBar';
import { ChartView } from '../components/ChartView';
import { usePreparedChart } from '../usePreparedChart';
import { OperationProgress } from '../components/OperationProgress';

export const PRESETS = [['spectrum', '频谱'], ['metrics', '多实验指标对比'], ['performance_resource', '性能对资源散点'], ['training', '训练曲线叠图'], ['lineage', '进化谱系']] as const;

export function Experiments() {
  const t = useT();
  const { current } = useProjects();
  const key = `mars.experiments.${current?.id}`;
  const [experiments, setExperiments] = useState<Experiment[]>([]);
  const [columnLabels, setColumnLabels] = useState<NonNullable<import('../api').Declaration['columns']>>({});
  const [candidates, setCandidates] = useState<Candidate[]>([]);
  const [available, setAvailable] = useState<string[]>([]);
  const [error, setError] = useState('');
  const [selected, setSelected] = useState<string[]>([]);
  useCommandObjects(selected);
  const [pinned, setPinned] = useState<string[]>(() => readLocal(`${key}.pinned`, []));
  const [hidden, setHidden] = useState<string[] | null>(() => readLocal(`${key}.hidden`, null));
  const [sort, setSort] = useState('created');
  const [descending, setDescending] = useState(true);
  const [datasetScope, setDatasetScope] = useState<string[] | null>(null);
  const [filters, setFilters] = useState<TableFilter[]>([{ column: 'dataset', value: '', op: 'contains' }]);
  const [group, setGroup] = useState('');
  const [scroll, setScroll] = useState(0);
  const [focus, setFocus] = useState(() => new URLSearchParams(location.hash.split('?')[1]).get('id') ?? '');
  const [compare, setCompare] = useState(false);
  const [busy, setBusy] = useState(false);
  const [operation, setOperation] = useState('');
  const [x, setX] = useState('');
  const [y, setY] = useState('');
  const viewport = useRef<HTMLDivElement>(null);
  const detail = useSplit('mars.experiments.detail', 320, 240, () => Math.max(240, innerWidth - 800), 'after');
  const reload = async () => {
    const [rows, catalog, presets] = await Promise.all([workbench.experiments(), workbench.candidates(), workbench.presets()]);
    setExperiments(rows); setCandidates(catalog); setAvailable(presets);
  };
  useEffect(() => {
    let alive = true;
    const load = () => Promise.all([workbench.experiments(), workbench.candidates(), workbench.presets()]).then(([rows, catalog, presets]) => {
      if (alive) { setExperiments(rows); setCandidates(catalog); setAvailable(presets); setError(''); }
    }, (e: Error) => alive && setError(e.message));
    load(); const timer = setInterval(load, 5000);
    return () => { alive = false; clearInterval(timer); };
  }, []);
  useEffect(() => { let alive = true; api.declaration().then((declaration) => { if (alive) { if ((declaration.datasets?.length ?? 0) > 6) setGroup('dataset_group'); setColumnLabels(declaration.columns ?? {}); if (declaration.metrics?.primary) setY(`metrics.${declaration.metrics?.primary}`); } }, () => {}); return () => { alive = false; }; }, []);
  useEffect(() => { writeLocal(`${key}.pinned`, pinned); }, [key, pinned]);
  useEffect(() => { writeLocal(`${key}.hidden`, hidden); }, [key, hidden]);
  useEffect(() => { setScroll(0); if (viewport.current) viewport.current.scrollTop = 0; }, [filters, group, sort, descending]);
  const datasetNames = [...new Set(experiments.map((row) => row.dataset))];
  const rows = useMemo(() => tableRows(experiments.filter((row) => datasetScope === null || datasetScope.includes(row.dataset)), candidates), [experiments, candidates, datasetScope]);
  const columns = useMemo(() => tableColumns(rows), [rows]);
  const labels = Object.assign({}, columnLabels, ...experiments.map((row) => row.display?.columns ?? {}));
  const label = (key: string) => t(labels[key] ?? ({ created: '时间', seed: '种子', dataset: '数据集' } as Record<string, string>)[key] ?? key.split('.').at(-1)!.replaceAll('_', ' '));
  const byId = new Map(experiments.map((row) => [row.id, row]));
  const cell = (id: string, column: string, value: unknown) => typeof value === 'boolean' || ['frontier', 'external_import'].includes(column) ? t(value === true || value === 'true' || value === 1 || value === '1' ? '是' : '否') : column === 'created' && typeof value === 'number' ? new Date(value * 1000).toLocaleString() : column === 'id' ? shortId(id) : t(typeof value === 'number' && column.startsWith('metrics.') ? formatMetric(value, label(column)) : byId.get(id)?.display?.cells?.[column] ?? formatNumber(value));
  const numeric = useMemo(() => numericColumns(rows).filter((c) => c.startsWith('metrics.') || c.startsWith('checks.') || c.startsWith('derived.')), [rows]);
  const hiddenColumns = hidden ?? columns.filter((c) => c.startsWith('details.') || c.startsWith('derived_provenance.') || ['artifact_dir', 'conditions', 'task_id', 'candidate_id'].includes(c));
  const visible = columns.filter((c) => !hiddenColumns.includes(c));
  const sorted = useMemo(() => selectRows(rows, filters, sort, descending, pinned), [rows, filters, sort, descending, pinned]);
  const virtual = useMemo(() => groupedRows(sorted, group), [sorted, group]);
  const windowed = virtualWindow(virtual.length, scroll, 532);
  const selectedRows = rows.filter((row) => selected.includes(row.id));
  const focused = experiments.find((row) => row.id === focus);
  const toggle = (id: string) => setSelected((old) => old.includes(id) ? old.filter((item) => item !== id) : [...old, id]);
  const generate = async (kind: string) => {
    setBusy(true); setError(''); setOperation(t(PRESETS.find(([value]) => value === kind)?.[1] ?? kind));
    try {
      const primary = y || numeric[0];
      const spec = await workbench.preset(kind, selected, x || numeric.find((c) => c.startsWith('checks.')) || numeric.find((c) => c !== primary), primary);
      spec.title = t(PRESETS.find(([value]) => value === kind)?.[1] ?? kind);
      const saved = await workbench.save(spec);
      location.hash = `#/figures/${saved.id}`;
    } catch (e) { setError((e as Error).message); }
    finally { setBusy(false); }
  };
  return <section className="stack experiments-page">
    <div className="page-head"><h1>{t('实验')}</h1><div className="actions">
      <button onClick={() => reload().catch((e: Error) => setError(e.message))}>{t('刷新')}</button>
      {!current?.demo && <PopupMenu className="new-menu"><summary className="button primary">+ {t('新建')}</summary><div className="card stack">
        {[['verify/new', '仿真验证'], ['batch/new', '批量仿真'], ['hpo/new', '超参寻优'], ['refine', '方案完善']].map(([path, label]) => <a key={path} href={`#/${path}`}>{t(label)}</a>)}
      </div></PopupMenu>}</div></div>
    {error && <ErrorNote error={error} />}
    {!current?.demo && <ExperimentMemory />}
    <details open className="stack"><summary>{t('评测明细')} · {experiments.length}</summary>
    {datasetNames.length > 6 && <details><summary>{t('数据集')}</summary><DatasetPicker names={datasetNames} value={datasetScope ?? datasetNames} onChange={setDatasetScope} factor={0} /></details>}
    <div className="table-tools actions"><PopupMenu><summary className="button">{t('列')}</summary><div className="column-picker card">
      {columns.map((column) => <label key={column}><input type="checkbox" checked={!hiddenColumns.includes(column)} onChange={() => setHidden(hiddenColumns.includes(column) ? hiddenColumns.filter((c) => c !== column) : [...hiddenColumns, column])} />{label(column)}</label>)}
    </div></PopupMenu>
      <label>{t('分组')} <select aria-label={t('分组')} value={group} onChange={(e) => setGroup(e.target.value)}><option value="">—</option>{columns.map((column) => <option key={column} value={column}>{label(column)}</option>)}</select></label>
      <button disabled={selected.length < 2} onClick={() => setCompare(!compare)}>{t('对比')} · {selected.length}</button>
      {(['csv', 'xlsx'] as const).map((format) => <button key={format} disabled={!sorted.length} onClick={() => workbench.exportTable(selected.length ? selected : sorted.map((row) => row.id), visible, format).catch((e: Error) => setError(e.message))}>{t('导出')} {format}</button>)}
    </div>
    <div className="filter-list">{filters.map((filter, index) => <div className="actions" key={index}>
      <select aria-label={t('筛选列')} value={filter.column} onChange={(e) => setFilters((old) => old.map((f, i) => i === index ? { ...f, column: e.target.value } : f))}>{columns.map((c) => <option key={c} value={c}>{label(c)}</option>)}</select>
      <select aria-label={t('筛选方式')} value={filter.op} onChange={(e) => setFilters((old) => old.map((f, i) => i === index ? { ...f, op: e.target.value as TableFilter['op'] } : f))}>{[['contains', '包含'], ['eq', '等于'], ['min', '最小值'], ['max', '最大值']].map(([value, label]) => <option key={value} value={value}>{t(label)}</option>)}</select>
      <input aria-label={t('筛选值')} value={filter.value} onChange={(e) => setFilters((old) => old.map((f, i) => i === index ? { ...f, value: e.target.value } : f))} />
      <button aria-label={t('删除筛选')} onClick={() => setFilters((old) => old.filter((_, i) => i !== index))}>×</button>
    </div>)}<button onClick={() => setFilters((old) => [...old, { column: columns[0] ?? 'id', op: 'contains', value: '' }])}>+ {t('添加筛选')}</button></div>
    {busy && <OperationProgress title={operation} stage="生成图" />}
    <div className="actions figure-shortcuts"><a className="button primary" aria-disabled={!selected.length} href={selected.length ? `#/figures?experiments=${encodeURIComponent(selected.join(','))}` : undefined}>{t('用选中的实验画图')} · {selected.length}</a>{PRESETS.filter(([kind]) => available.includes(kind)).map(([kind, label]) => <button key={kind} disabled={!selected.length || busy || current?.demo} onClick={() => generate(kind)}>{t(label)}</button>)}
      <label>X <select aria-label="X" value={x} onChange={(e) => setX(e.target.value)}><option value="">—</option>{numeric.map((c) => <option key={c} value={c}>{label(c)}</option>)}</select></label>
      <label>Y <select aria-label="Y" value={y} onChange={(e) => setY(e.target.value)}><option value="">—</option>{numeric.map((c) => <option key={c} value={c}>{label(c)}</option>)}</select></label>
    </div>
    <div className="library-layout experiment-layout" style={{ gridTemplateColumns: `minmax(0, 1fr) 6px ${detail.width}px` }}>
      <div><div className="virtual-table" ref={viewport} onScroll={(e) => setScroll(e.currentTarget.scrollTop)} tabIndex={0} aria-label={t('实验表')}>
        <table><thead><tr><th><input type="checkbox" aria-label={t('全选')} checked={sorted.length > 0 && sorted.every((r) => selected.includes(r.id))} onChange={(e) => setSelected(e.target.checked ? sorted.map((r) => r.id) : [])} /></th><th>{t('置顶')}</th>
          {visible.map((column) => <th key={column}><button className="table-sort" onClick={() => { setSort(column); setDescending(sort === column ? !descending : false); }}>{label(column)} {sort === column ? descending ? '↓' : '↑' : ''}</button></th>)}</tr></thead>
          <tbody><tr className="virtual-spacer" aria-hidden="true"><td colSpan={visible.length + 2} style={{ height: windowed.before }} /></tr>
            {virtual.slice(windowed.start, windowed.end).map((item, index) => 'group' in item ? <tr className="virtual-group" key={`group-${item.group}`}><td colSpan={visible.length + 2}>{cell(sorted.find((row) => String(row[group] ?? '—') === item.group)?.id ?? '', group, item.group)} · {item.count}</td></tr> : <tr key={item.row.id} data-row-id={item.row.id} className={item.row.id === focus ? 'selected' : ''} onClick={() => setFocus(item.row.id)}>
              <td><input type="checkbox" aria-label={t('选择 {id}', { id: shortId(item.row.id) })} checked={selected.includes(item.row.id)} onChange={() => toggle(item.row.id)} onClick={(e) => e.stopPropagation()} /></td>
              <td><button aria-label={t('置顶 {id}', { id: shortId(item.row.id) })} aria-pressed={pinned.includes(item.row.id)} onClick={(e) => { e.stopPropagation(); setPinned((old) => old.includes(item.row.id) ? old.filter((id) => id !== item.row.id) : [...old, item.row.id]); }}>{pinned.includes(item.row.id) ? '●' : '○'}</button>{item.row.external_import ? <span className="tag">{t('外部导入')}</span> : null}</td>
              {visible.map((column) => <td key={`${index}-${column}`} >{column === 'external_import' && item.row[column] ? <span className="tag">{t('外部导入')}</span> : cell(item.row.id, column, item.row[column])}</td>)}
            </tr>)}<tr className="virtual-spacer" aria-hidden="true"><td colSpan={visible.length + 2} style={{ height: windowed.after }} /></tr></tbody>
        </table></div><span className="small muted">{sorted.length} / {rows.length}</span></div>
      <Splitter dragging={detail.dragging} handle={detail.handle} label="查看器宽度" />
      <aside className="artifact-viewer">{focused ? <div className="stack"><h2>{focused.display?.label || shortId(focused.id)}</h2><Identifier value={focused.id} />{focused.external_import ? <span className="tag">{t('外部导入')}</span> : null}<dl className="kv">{Object.entries(rows.find((r) => r.id === focused.id) ?? {}).map(([column, value]) => <div key={column}><dt>{label(column)}</dt><dd>{typeof value === 'string' && !['id', 'candidate_id'].includes(column) && /(?:\b[a-f0-9]{24,}\b|job-\d{8}-|\d{8}-\d{6}-)/.test(value) ? <Identifier value={value} /> : cell(focused.id, column, value)}</dd></div>)}</dl>
        <a className="button" href={`#/figures?experiments=${encodeURIComponent(focused.id)}`}>{t('新建图表')}</a>{focused.task_id && <a href={`#/jobs/${encodeURIComponent(focused.task_id)}`}>{t('任务详情')}</a>}
      </div> : t('选择实验')}</aside>
    </div>
    {compare && <div className="card stack"><h2>{t('对比')}</h2><div className="table-wrap"><table><thead><tr><th>{t('指标')}</th>{selectedRows.map((row) => <th key={row.id}>{shortId(row.id)}</th>)}</tr></thead><tbody>{numeric.map((column) => <tr key={column}><th>{label(column)}</th>{selectedRows.map((row) => <td key={row.id}>{cell(row.id, column, row[column])}</td>)}</tr>)}</tbody></table></div><ComparisonCharts ids={selected} available={available} /></div>}
    </details>
  </section>;
}

function ComparisonCharts({ ids, available }: { ids: string[]; available: string[] }) {
  const t = useT();
  const [kind, setKind] = useState('training');
  const { data, error, setSpec } = usePreparedChart();
  const [failure, setFailure] = useState('');
  const choices = PRESETS.filter(([value]) => ['training', 'spectrum', 'metrics'].includes(value) && available.includes(value));
  const active = choices.some(([value]) => value === kind) ? kind : choices[0]?.[0];
  useEffect(() => { let alive = true; if (active) workbench.preset(active, ids).then((spec) => { if (alive) { setSpec(spec); setFailure(''); } }, (e: Error) => alive && (setFailure(e.message), setSpec(null))); else setSpec(null); return () => { alive = false; }; }, [active, ids, setSpec]);
  return <div className="stack"><div className="pills">{choices.map(([value, label]) => <button key={value} className={active === value ? 'on' : ''} onClick={() => setKind(value)}>{t(label)}</button>)}</div>{(error || failure) && <ErrorNote error={error || failure} />}{data && <ChartView data={data} />}</div>;
}
