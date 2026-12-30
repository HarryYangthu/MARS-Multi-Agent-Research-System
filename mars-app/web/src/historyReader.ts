import { createContext, useContext } from 'react';
import { request, type CodingSummary, type EventItem, type IterationDiff, type RunDetail } from './api';
import type { EvolutionData, Step1Story } from './components/EvolutionStory';

export interface HistoryCall {
  offset: number; size: number; tag: string; model: string; role: string; ts: string;
  family?: string; iteration?: number | null; round?: string;
}
export interface HistoryFile { path: string; size: number }
export interface FileChunk { text: string; size: number; next: number | null; binary: boolean }

export type HistoryFileReader = ReturnType<typeof fileReader>;

function fileReader(base: string) {
  const file = (path: string) => base + '/file?path=' + encodeURIComponent(path);
  return {
    files: (prefix = '') => request<{ entries: HistoryFile[]; total: number }>(base + '/files?prefix=' + encodeURIComponent(prefix)),
    file: (path: string, offset = 0) => request<FileChunk>(file(path) + '&offset=' + offset),
    download: (path: string) => file(path) + '&download=true',
  };
}

export function projectMaterialsReader(id: string) {
  if (!id || id === '.' || id === '..' || /[\\/]/.test(id)) throw new Error('Invalid materials ID');
  return fileReader('/api/projects/history-data/' + encodeURIComponent(id));
}

/** Scoped to one mounted history page. No global project changes, writable calls or live-data fallback. */
export function historyReader(ident: string) {
  if (!/^[a-zA-Z0-9_-]+$/.test(ident)) throw new Error('Invalid history ID');
  const segment = (value: string) => {
    if (!value || value === '.' || value === '..') throw new Error('Invalid history path');
    return encodeURIComponent(value);
  };
  const base = '/api/projects/history/' + segment(ident);
  const scoped = (path: string) => path + (path.includes('?') ? '&' : '?') + 'history=' + segment(ident);
  const read = <T,>(path: string) => request<T>(scoped(path), undefined, 'none');
  const run = (id: string) => '/api/runs/' + segment(id);
  const iteration = (id: string, route: string, k: number) => run(id) + '/routes/' + segment(route) + '/iterations/' + Number(k);
  return {
    ident,
    scoped,
    run: (id: string) => read<RunDetail>(run(id) + '?include_efficiency=false'),
    record: (id: string, route: string, k: number) => read<Record<string, unknown>>(iteration(id, route, k)),
    diff: (id: string, route: string, k: number) => read<IterationDiff>(iteration(id, route, k) + '/diff'),
    coding: (id: string, route: string, k: number) => read<CodingSummary>(iteration(id, route, k) + '/coding'),
    runPlotUrl: (id: string, route: string, name: string, k: number) =>
      scoped(run(id) + '/plots/' + segment(route) + '/' + segment(name) + '?iteration=' + Number(k)),
    stageOutput: (id: string, round: string, stage: string) =>
      read<unknown>('/api/research/' + segment(id) + '/' + segment(round) + '/' + segment(stage)),
    evolution: (id: string, route: string | null, k: number | null) =>
      read<EvolutionData>(run(id) + '/evolution' + (route ? '?route=' + segment(route) + (k != null ? '&iteration=' + Number(k) : '') : '')),
    step1Story: (id: string, round: string) => read<Step1Story | null>(run(id) + '/step1/' + segment(round) + '/story'),
    events: (id: string) => read<EventItem[]>(run(id) + '/events'),
    report: (id: string) => read<string>(run(id) + '/report'),
    log: (id: string) => read<string>(run(id) + '/log'),
    calls: () => request<{ items: HistoryCall[] }>(base + '/calls'),
    call: (offset: number) => request<Record<string, unknown>>(base + '/calls/' + Number(offset)),
    ...fileReader(base),
  };
}

export type HistoryReader = ReturnType<typeof historyReader>;
export const HistoryContext = createContext<HistoryReader | null>(null);
export const useHistoryReader = () => useContext(HistoryContext);
