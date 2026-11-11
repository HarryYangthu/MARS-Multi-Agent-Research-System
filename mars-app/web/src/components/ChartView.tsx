import { useEffect, useRef, useState } from 'react';
import type { ChartData } from '../workbench';
import { chartOptions } from '../chartOptions';
import { usePrefs, useT } from '../prefs';
import { ErrorNote } from './ui';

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
export function ChartView({ data, onExperiment, height = 430 }: { data: ChartData; onExperiment?: (id: string) => void; height?: number }) {
  const element = useRef<HTMLDivElement>(null);
  const [error, setError] = useState('');
  const { theme, lang } = usePrefs();
  const [systemDark, setSystemDark] = useState(() => matchMedia('(prefers-color-scheme: dark)').matches);
  const t = useT();
  useEffect(() => { const media = matchMedia('(prefers-color-scheme: dark)'); const change = () => setSystemDark(media.matches); media.addEventListener('change', change); return () => media.removeEventListener('change', change); }, []);
  const dark = theme === 'dark' || (theme === 'system' && systemDark);
  useEffect(() => {
    let alive = true;
    let dispose: (() => void) | undefined;
    setError('');
    loadEngine().then((echarts) => {
      if (!alive || !element.current) return;
      const chart = echarts.init(element.current, dark ? 'dark' : undefined, { renderer: 'svg', locale: lang === 'en' ? 'EN' : 'ZH' });
      chart.setOption(chartOptions(data, t));
      chart.on('click', (event) => {
        const item = event.data as { experiment?: string } | undefined;
        if (item?.experiment) onExperiment?.(item.experiment);
      });
      const observer = new ResizeObserver(() => chart.resize());
      observer.observe(element.current);
      dispose = () => { observer.disconnect(); chart.dispose(); };
    }).catch((e: Error) => alive && setError(e.message));
    return () => { alive = false; dispose?.(); };
  }, [data, dark, lang, t, onExperiment]);
  return <div className="chart-panel">{error && <ErrorNote error={error} />}<div ref={element} className="interactive-chart" role="img" aria-label={data.title} style={{ height }} /></div>;
}
