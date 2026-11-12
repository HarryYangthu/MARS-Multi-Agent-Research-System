import type { ChartData } from './workbench';

/** Presentation only. All transforms, statistics and box quantiles come from the kernel. */
export function chartOptions(data: ChartData, text: (key: string) => string = (x) => x): Record<string, unknown> {
  const numeric = (value: unknown) => typeof value === 'number' ? Number(value.toPrecision(4)).toString() : String(value ?? '—');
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
    return { ...base, xAxis: { type: 'category', data: series.x, axisLabel: { rotate: 30 } }, yAxis: { type: 'category', data: series.y },
      visualMap: { min: -1, max: 1, calculable: true, orient: 'horizontal', left: 'center', bottom: 0, inRange: { color: ['#4575b4', '#fafafa', '#d73027'] } },
      series: [{ type: 'heatmap', data: series.z?.flatMap((row, j) => row.map((value, i) => [i, j, value]).filter((cell) => cell[2] != null)), label: { show: true } }] };
  }
  const category = data.type === 'bar' || data.type === 'box' || data.x?.type === 'category' || data.series.some((s) => typeof s.x[0] === 'string');
  const categories = data.type === 'box' ? data.series.map((s) => s.label) : [...new Set(data.series.flatMap((s) => s.x))];
  const time = data.x?.type === 'time';
  const xAxis = { type: category ? 'category' : time ? 'time' : data.x?.scale === 'log' ? 'log' : 'value', name: data.x?.label ?? '',
    nameLocation: 'middle', nameGap: 40, axisLabel: { hideOverlap: true, ...(!category && !time ? { formatter: numeric } : {}) }, ...(time ? { min: 'dataMin', max: 'dataMax' } : {}), ...(category ? { data: categories } : {}) };
  const yAxis = { type: data.y?.scale === 'log' ? 'log' : 'value', name: data.y?.label ?? '', scale: true, axisLabel: { formatter: numeric } };
  const series = data.type === 'box' ? [{ type: 'boxplot', data: data.series.map((s) => s.box) }] : data.series.map((s) => ({
    type: data.type, name: s.label, showSymbol: false, connectNulls: false,
    data: category ? categories.map((x) => { const i = s.x.indexOf(x); return i < 0 ? null : s.y[i]; }) : s.x.map((x, i) => ({
      value: [time && typeof x === 'number' ? x * 1000 : x, s.y[i]], experiment: s.ids?.[i] ?? ('experiment' in s.source ? s.source.experiment : undefined),
      ...(data.type === 'scatter' ? { symbolSize: s.frontier?.[i] ? 15 : 8, itemStyle: { color: s.frontier?.[i] ? '#139c70' : '#5986c9', borderWidth: s.frontier?.[i] ? 2 : 0 } } : {}),
    })),
  }));
  return { ...base, xAxis, yAxis, series, dataZoom: [{ type: 'inside', filterMode: 'none' }, { type: 'slider', bottom: 10, filterMode: 'none' }] };
}
