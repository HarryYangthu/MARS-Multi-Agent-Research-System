import { normalizeChart } from './payload';
import { formatNumber } from './format';
import type { ChartData } from './workbench';

function logCoordinates(values: unknown[], enabled: boolean) {
  const finite = values.filter((v): v is number => typeof v === 'number' && Number.isFinite(v) && v > 0);
  const low = enabled && finite.length ? Math.floor(Math.log10(finite.reduce((a, b) => Math.min(a, b)))) * Math.LN10 : 0;
  const span = enabled && finite.length ? Math.log(finite.reduce((a, b) => Math.max(a, b))) - low : 0;
  // ECharts 5 rounds tiny log ticks to zero. Shift log coordinates above one;
  // compress extreme spans to keep finite observations finite in the renderer.
  const stretch = Math.max(1, span / 500);
  return {
    forward: (v: unknown) => enabled && typeof v === 'number' ? Math.exp((Math.log(v) - low) / stretch) : v,
    inverse: (v: unknown) => enabled && typeof v === 'number' ? Math.exp(Math.log(v) * stretch + low) : v,
  };
}

/** Presentation only. Analyses, statistics and box quantiles come from the kernel. */
export function chartOptions(data: ChartData, text: (key: string) => string = (x) => x): Record<string, unknown> {
  data = normalizeChart(data);
  const numeric = (value: unknown) => formatNumber(value);
  const base = {
    animation: false, backgroundColor: 'transparent', aria: { enabled: true },
    tooltip: { trigger: 'item', confine: true, renderMode: 'richText', valueFormatter: numeric },
    toolbox: { feature: { restore: { title: text('重置') }, saveAsImage: { type: 'svg', title: text('下载') } } },
    legend: { show: data.series.some((s) => s.label && s.label !== 'correlation'), type: 'scroll', top: 25 }, grid: { left: 72, right: 40, top: 70, bottom: 80, containLabel: true },
    color: ['#397dc5', '#d17b40', '#7b69b4', '#189a76', '#c95775'],
  };
  if (data.type === 'lineage') return { ...base, series: [{ type: 'graph', layout: 'force', roam: true,
    label: { show: true, formatter: '{b}' }, edgeSymbol: ['none', 'arrow'], force: { repulsion: 300, edgeLength: 100 },
    data: data.nodes?.map((node) => ({ id: node.id, name: node.label, value: node.family, symbolSize: node.frontier ? 30 : 20,
      itemStyle: { color: node.frontier ? '#139c70' : '#5986c9' } })), links: data.links }] };
  if (data.type === 'heatmap') {
    const series = data.series[0];
    if (!series) return base;
    return { ...base, xAxis: { type: 'category', data: series.x, axisLabel: { rotate: 30 } }, yAxis: { type: 'category', data: series.y },
      visualMap: { min: -1, max: 1, calculable: true, orient: 'horizontal', left: 'center', bottom: 0, inRange: { color: ['#4575b4', '#fafafa', '#d73027'] } },
      series: [{ type: 'heatmap', data: series.z?.flatMap((row, j) => row.map((value, i) => [i, j, value]).filter((cell) => cell[2] != null)), label: { show: true } }] };
  }
  const category = data.type === 'bar' || data.type === 'box' || data.x?.type === 'category' || data.series.some((s) => typeof s.x[0] === 'string');
  const categories = data.type === 'box' ? data.series.map((s) => s.label) : [...new Set(data.series.flatMap((s) => s.x))];
  const time = data.x?.type === 'time';
  const xlog = !category && !time && data.x?.scale === 'log', ylog = data.y?.scale === 'log';
  const xc = logCoordinates(data.series.flatMap((s) => s.x), xlog), yc = logCoordinates(data.series.flatMap((s) => s.y), ylog);
  const xAxis = { type: category ? 'category' : time ? 'time' : data.x?.scale === 'log' ? 'log' : 'value', name: data.x?.label ?? '',
    nameLocation: 'middle', nameGap: 40, axisLabel: { hideOverlap: true, ...(!category && !time ? { formatter: (v: unknown) => numeric(xc.inverse(v)) } : {}) }, ...(time || xlog ? { min: 'dataMin', max: 'dataMax' } : {}), ...(xlog ? { splitNumber: 12 } : {}), ...(category ? { data: categories } : {}) };
  const yAxis = { type: ylog ? 'log' : 'value', name: data.y?.label ?? '', scale: true, axisLabel: { formatter: (v: unknown) => numeric(yc.inverse(v)) }, ...(ylog ? { min: 'dataMin', max: 'dataMax', splitNumber: 12 } : {}) };
  const series = data.type === 'box' ? [{ type: 'boxplot', data: data.series.map((s) => s.box?.map(yc.forward)) }] : data.series.map((s) => ({
    type: data.type, name: s.label, showSymbol: s.x.length === 1, connectNulls: false,
    data: category ? categories.map((x) => { const i = s.x.indexOf(x); return i < 0 ? null : ylog ? { value: yc.forward(s.y[i]), rawValue: s.y[i] } : s.y[i]; }) : s.x.map((x, i) => ({
      value: [time && typeof x === 'number' ? x * 1000 : xc.forward(x), yc.forward(s.y[i])], rawValue: [x, s.y[i]], experiment: s.ids?.[i] ?? ('experiment' in s.source ? s.source.experiment : undefined),
      ...(data.type === 'scatter' ? { symbolSize: s.frontier?.[i] ? 15 : 8, itemStyle: { color: s.frontier?.[i] ? '#139c70' : '#5986c9', borderWidth: s.frontier?.[i] ? 2 : 0 } } : {}),
    })),
  }));
  const tooltip = xlog || ylog ? { ...base.tooltip, formatter: (item: { name?: string; seriesName?: string; dataIndex: number; data?: { rawValue?: unknown }; value: unknown }) => {
    const raw = data.type === 'box' ? data.series[item.dataIndex]?.box : item.data?.rawValue ?? item.value;
    return `${item.seriesName || item.name || ''}\n${(Array.isArray(raw) ? raw : [raw]).map(numeric).join(' · ')}`;
  } } : base.tooltip;
  return { ...base, tooltip, xAxis, yAxis, series, dataZoom: [{ type: 'inside', filterMode: 'none' }, { type: 'slider', bottom: 10, filterMode: 'none', ...(xlog ? { labelFormatter: (v: unknown) => numeric(xc.inverse(v)) } : {}) }] };
}
