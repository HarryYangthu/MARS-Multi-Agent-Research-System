import { ErrorBoundary } from './ErrorBoundary';
import { normalizeChart } from '../payload';
import { useEffect, useMemo, useRef, useState } from 'react';
import { workbench, type ChartData } from '../workbench';
import { chartOptions } from '../chartOptions';
import { usePrefs, useT } from '../prefs';
import { useProjects } from '../projects';
import { ErrorNote, OperationProgress } from './ui';

let engine: Promise<typeof import('echarts/core')> | undefined;
function loadEngine() {
  engine ??= Promise.all([import('echarts/core'), import('echarts/charts'), import('echarts/components'), import('echarts/renderers')])
    .then(([core, charts, components, renderers]) => {
      core.use([charts.LineChart, charts.ScatterChart, charts.BarChart, charts.HeatmapChart, charts.BoxplotChart, charts.GraphChart,
        components.GridComponent, components.LegendComponent, components.TooltipComponent, components.DataZoomComponent,
        components.ToolboxComponent, components.VisualMapComponent, components.AriaComponent, renderers.SVGRenderer]);
      return core;
    });
  return engine;
}
export function ChartView({ data: original, figureId, onExperiment, height = 430 }: { data: ChartData; figureId?: string; onExperiment?: (id: string) => void; height?: number }) {
  const data = useMemo(() => normalizeChart(original), [original]);
  const element = useRef<HTMLDivElement>(null);
  const [error, setError] = useState('');
  const [axes, setAxes] = useState<Pick<ChartData, 'x' | 'y'> | null>(() => data.x?.numeric !== undefined ? { x: data.x, y: data.y } : null);
  const [saving, setSaving] = useState(false);
  const { theme, lang } = usePrefs();
  const { current } = useProjects();
  const [systemDark, setSystemDark] = useState(() => matchMedia('(prefers-color-scheme: dark)').matches);
  const t = useT();
  useEffect(() => {
    let alive = true;
    setAxes(data.x?.numeric !== undefined ? { x: data.x, y: data.y } : null);
    const resolve = async () => {
      if (figureId) {
        const spec = await workbench.figure(figureId);
        return workbench.axes({ ...data, x: { ...data.x, scale: spec.x?.scale }, y: { ...data.y, scale: spec.y?.scale } });
      }
      return data.x?.numeric !== undefined ? { x: data.x, y: data.y } : workbench.axes(data);
    };
    resolve().then((value) => { if (alive) setAxes(value); }, (e: Error) => { if (alive) setError(e.message); });
    return () => { alive = false; };
  }, [data, figureId]);
  const changeScale = async (axis: 'x' | 'y', scale: string) => {
    if (!axes) return;
    const previous = axes;
    setAxes({ ...axes, [axis]: { ...axes[axis], scale } }); setError('');
    if (!figureId || current?.demo) return;
    setSaving(true);
    try {
      await workbench.saveScale(figureId, axis, scale);
    } catch (e) { setAxes(previous); setError(t((e as Error).message)); }
    finally { setSaving(false); }
  };
  useEffect(() => { const media = matchMedia('(prefers-color-scheme: dark)'); const change = () => setSystemDark(media.matches); media.addEventListener('change', change); return () => media.removeEventListener('change', change); }, []);
  const dark = theme === 'dark' || (theme === 'system' && systemDark);
  useEffect(() => {
    if (!axes) return;
    let alive = true;
    let dispose: (() => void) | undefined;
    setError('');
    loadEngine().then((echarts) => {
      if (!alive || !element.current) return;
      const chart = echarts.init(element.current, dark ? 'dark' : undefined, { renderer: 'svg', locale: lang === 'en' ? 'EN' : 'ZH' });
      chart.setOption(chartOptions({ ...data, ...axes }, t));
      chart.on('click', (event) => {
        const item = event.data as { experiment?: string } | undefined;
        if (item?.experiment) onExperiment?.(item.experiment);
      });
      const observer = new ResizeObserver(() => chart.resize());
      observer.observe(element.current);
      dispose = () => { observer.disconnect(); chart.dispose(); };
    }).catch((e: Error) => alive && setError(e.message));
    return () => { alive = false; dispose?.(); };
  }, [data, axes, dark, lang, t, onExperiment]);
  return <ErrorBoundary resetKey={figureId}><div className="chart-panel">{error && <ErrorNote error={error} />}{!axes && !error && <OperationProgress title={data.title} stage="取数" />}<div className="actions chart-scales">{(['x', 'y'] as const).filter((axis) => axes?.[axis]?.numeric).map((axis) => <label key={axis}>{t(axis === 'x' ? '横轴' : '纵轴')} <select aria-label={t(axis === 'x' ? '横轴刻度' : '纵轴刻度')} disabled={saving} value={axes?.[axis]?.scale ?? 'linear'} onChange={(e) => void changeScale(axis, e.target.value)}>
    <option value="linear">{t('线性')}</option><option value="log" disabled={!axes?.[axis]?.log_allowed}>{t('对数')}</option>
  </select></label>)}</div><div ref={element} className="interactive-chart" role="img" aria-label={data.title} style={{ height }} /></div></ErrorBoundary>;
}
