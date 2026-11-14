import { ActivityStream } from '../components/ActivityStream';
import { useEffect, useMemo, useRef, useState } from 'react';
import { reports, type PreparedReport, type ReportBlock, type ReportSpec } from '../commandClient';
import { workbench, type Experiment, type FigureItem } from '../workbench';
import { flatten, formatNumber, shortId } from '../experimentTable';
import { useProjects } from '../projects';
import { useT } from '../prefs';
import { ErrorNote, Splitter, useSplit } from '../components/ui';
import { ChartView } from '../components/ChartView';
import { OperationProgress } from '../components/OperationProgress';
import { EstimateValue } from '../components/CommandBar';

const EMPTY: ReportSpec = { title: '', blocks: [{ type: 'text', text: '' }] };
export function ReportPreview({ report }: { report: PreparedReport }) {
  const t = useT();
  return <article className="report-preview stack"><h2>{report.title}</h2>{(report.blocks ?? []).filter(Boolean).map((block, i) => <section key={i} className="stack">
    {block.type === 'text' && <p style={{ whiteSpace: 'pre-wrap' }}>{block.text}</p>}
    {block.type === 'figure' && block.data && <ChartView data={block.data} figureId={block.figure} onExperiment={(id) => { location.hash = `#/experiments?id=${encodeURIComponent(id)}`; }} />}
    {block.type === 'number' && block.value !== undefined && <EstimateValue value={block.value} />}
    {block.type === 'table' && <div className="table-wrap"><table><thead><tr>{block.columns?.map((c, k) => <th key={c}>{t(block.display_columns?.[k] ?? c)}</th>)}</tr></thead><tbody>{block.rows?.map((row, j) => <tr key={j}>{(row ?? []).map((value, k) => <td key={k}>{block.display_rows?.[j]?.[k] ? t(block.display_rows[j][k]) : formatNumber(value)}</td>)}</tr>)}</tbody></table></div>}
    {block.type !== 'number' && block.estimates?.map((value, i) => <EstimateValue key={i} value={value} />)}
    {block.sources && <details><summary>{t('数据来源')} · {block.sources.length}</summary>{block.sources.map((source) => <div key={source.experiment} className="report-source"><a href={`#/experiments?id=${encodeURIComponent(source.experiment)}`}>{shortId(source.experiment)}</a><span className="mono small">{source.config}</span>{source.external_import ? <span className="tag">{t('外部导入')}</span> : null}</div>)}</details>}
  </section>)}</article>;
}

export function Reports({ id }: { id?: string }) {
  const t = useT();
  const { current } = useProjects();
  const [spec, setSpec] = useState<ReportSpec>(EMPTY);
  const [saved, setSaved] = useState<string | undefined>(id);
  const [items, setItems] = useState<{ id: string; title: string }[]>([]);
  const [experiments, setExperiments] = useState<Experiment[]>([]);
  const [figures, setFigures] = useState<FigureItem[]>([]);
  const [templates, setTemplates] = useState<{ name: string; format: string }[]>([]);
  const [preview, setPreview] = useState<PreparedReport | null>(null);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [exporting, setExporting] = useState(false);
  const alive = useRef(true);
  const sidebar = useSplit('mars.reports.list', 230, 160, () => 400, 'before');
  useEffect(() => {
    alive.current = true;
    Promise.all([reports.list(), workbench.experiments(), workbench.figures(), reports.templates()]).then(([list, rows, charts, choices]) => {
      if (alive.current) { setItems(list); setExperiments(rows); setFigures(charts); setTemplates(choices); }
    }, (e: Error) => alive.current && setError(e.message));
    return () => { alive.current = false; };
  }, []);
  useEffect(() => {
    let live = true;
    if (id) reports.load(id).then(async (value) => {
      const prepared = await reports.prepare(value);
      if (live) { setSpec(value); setPreview(prepared); }
    }).catch((e: Error) => { if (live) setError(e.message); });
    return () => { live = false; };
  }, [id]);
  const columns = useMemo(() => [...new Set(experiments.flatMap(({ display: _display, ...row }) => Object.keys(flatten(row as unknown as Record<string, unknown>))))], [experiments]);
  const labels = Object.assign({}, ...experiments.map((row) => row.display?.columns ?? {}));
  const label = (key: string) => t(labels[key] ?? ({ created: '时间', seed: '种子', dataset: '数据集' } as Record<string, string>)[key] ?? key.split('.').at(-1)!.replaceAll('_', ' '));
  const edit = (value: ReportSpec) => { setSpec(value); setSaved(undefined); setPreview(null); };
  const update = (i: number, block: ReportBlock) => edit({ ...spec, blocks: spec.blocks.map((b, j) => i === j ? block : b) });
  const persist = async () => {
    if (busy) return;
    setBusy(true); setError('');
    try {
      const [result, prepared] = await Promise.all([reports.save(spec, id), reports.prepare(spec)]);
      const list = await reports.list();
      if (alive.current) { setSaved(result.id); setPreview(prepared); setItems(list); }
    } catch (e) { if (alive.current) setError((e as Error).message); }
    finally { if (alive.current) setBusy(false); }
  };
  const download = async (format: string) => {
    if (!saved || exporting) return;
    setExporting(true); setError('');
    try {
      const response = await fetch(reports.exportUrl(saved, format, spec.template?.endsWith(`.${format}`) ? spec.template : undefined));
      if (!response.ok) throw new Error(await response.text());
      const url = URL.createObjectURL(await response.blob());
      const link = document.createElement('a'); link.href = url; link.download = `${saved}.${format}`; link.click();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    } catch (e) { if (alive.current) setError((e as Error).message); }
    finally { if (alive.current) setExporting(false); }
  };
  return <section className="stack"><div className="page-head"><h1>{t('图表与报告')}</h1><div className="actions"><a className="button" href="#/figures">{t('图表')}</a><a className="button" href="#/reports">+ {t('新建报告')}</a></div></div>
    {error && <ErrorNote error={error} />}
    {busy && <OperationProgress title={spec.title || t('报告')} stage="生成报告" />}
    <div className="figures-layout" style={{ gridTemplateColumns: `${sidebar.width}px 6px minmax(0, 1fr)` }}>
      <aside className="card stack"><h2>{t('报告')}</h2>{items.map((item) => <a key={item.id} href={`#/reports/${item.id}`}>{item.title}</a>)}</aside>
      <Splitter dragging={sidebar.dragging} handle={sidebar.handle} label="侧边栏宽度" />
      <div className="stack"><fieldset disabled={busy || current?.demo} className="form report-editor"><label>{t('标题')}<input value={spec.title} onChange={(e) => edit({ ...spec, title: e.target.value })} /></label>
        {spec.blocks.map((block, i) => <div className="card stack" key={i}><div className="section-head"><label>{t('内容块')} {i + 1}<select value={block.type} onChange={(e) => update(i, { type: e.target.value as ReportBlock['type'] })}>{[['text', '文字'], ['figure', '图表'], ['table', '表格'], ['number', '数字']].map(([v, label]) => <option key={v} value={v}>{t(label)}</option>)}</select></label>
          <div className="actions"><button type="button" disabled={i === 0} aria-label={t('上移')} onClick={() => { const blocks = [...spec.blocks]; [blocks[i - 1], blocks[i]] = [blocks[i], blocks[i - 1]]; edit({ ...spec, blocks }); }}>↑</button><button type="button" aria-label={t('删除内容块')} onClick={() => edit({ ...spec, blocks: spec.blocks.filter((_, j) => j !== i) })}>×</button></div></div>
          {block.type === 'text' && <label>{t('文字')}<textarea rows={4} value={block.text ?? ''} onChange={(e) => update(i, { ...block, text: e.target.value })} /></label>}
          {block.type === 'figure' && <label>{t('图表')}<select value={block.figure ?? ''} onChange={(e) => update(i, { ...block, figure: e.target.value })}><option value="">—</option>{figures.map((f) => <option key={f.id} value={f.id}>{f.title}</option>)}</select></label>}
          {block.type === 'number' && <><label>{t('实验')}<select value={block.experiment ?? ''} onChange={(e) => update(i, { ...block, experiment: e.target.value, metric: undefined, field: undefined })}><option value="">—</option>{experiments.map((row) => <option key={row.id} value={row.id}>{row.display?.label || shortId(row.id)} · {row.display?.metrics}</option>)}</select></label>
            <label>{t('指标')}<select value={block.metric ?? ''} onChange={(e) => update(i, { ...block, metric: e.target.value })}><option value="">—</option>{Object.keys(experiments.find((row) => row.id === block.experiment)?.metrics ?? {}).map((key) => <option key={key} value={key}>{label(`metrics.${key}`)}</option>)}</select></label></>}
          {block.type === 'table' && <><label>{t('实验')}<select multiple value={(block.query?.filters?.id as string[]) ?? []} onChange={(e) => update(i, { ...block, query: { filters: { id: Array.from(e.target.selectedOptions, (o) => o.value) } } })}>{experiments.map((row) => <option key={row.id} value={row.id}>{row.display?.label || shortId(row.id)} · {row.display?.metrics}</option>)}</select></label>
            <label>{t('列')}<select multiple value={block.columns ?? []} onChange={(e) => update(i, { ...block, columns: Array.from(e.target.selectedOptions, (o) => o.value) })}>{columns.map((c) => <option key={c} value={c}>{label(c)}</option>)}</select></label></>}
        </div>)}
        <div className="actions"><button type="button" onClick={() => edit({ ...spec, blocks: [...spec.blocks, { type: 'text', text: '' }] })}>+ {t('内容块')}</button><button type="button" className="primary" disabled={!spec.title.trim() || !spec.blocks.length} onClick={persist}>{t('保存并预览')}</button></div>
      </fieldset>
      {saved && <div className="actions"><label>{t('模板')}<select value={spec.template ?? ''} onChange={(e) => setSpec({ ...spec, template: e.target.value || undefined })}><option value="">—</option>{templates.map((item) => <option key={item.name}>{item.name}</option>)}</select></label>
        {['md', 'docx', 'pptx', 'xlsx'].map((fmt) => <a className="button" aria-disabled={exporting} onClick={(e) => { e.preventDefault(); void download(fmt); }} download key={fmt} href={reports.exportUrl(saved, fmt, spec.template?.endsWith(`.${fmt}`) ? spec.template : undefined)}>{t('导出')} {fmt}</a>)}</div>}
      {saved && <ActivityStream objectId={`report-${saved}`} active={exporting} />}
      {preview && <ReportPreview report={preview} />}
      </div>
    </div>
  </section>;
}
