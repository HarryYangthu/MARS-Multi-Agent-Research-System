import { useEffect, useState, type ReactNode } from 'react';
import type { HistoryCall, HistoryReader, HistoryFileReader } from '../historyReader';
import { useT } from '../prefs';
import { ErrorNote } from './ui';

export function sizeLabel(bytes: number) {
  if (bytes < 1024) return bytes + ' B';
  if (bytes < 1024 ** 2) return (bytes / 1024).toFixed(1) + ' KiB';
  return (bytes / 1024 ** 2).toFixed(1) + ' MiB';
}

export function raw(value: unknown) {
  return typeof value === 'string' ? value : JSON.stringify(value, null, 2);
}

/** Render only responses for the current selection, including when a slow request finishes out of order. */
export function ReadHistory<T>({ query, load, children }: {
  query: string; load: () => Promise<T>; children: (data: T) => ReactNode;
}) {
  const t = useT();
  const [result, set] = useState<{ key: string; data: T } | { key: string; error: string }>();
  useEffect(() => {
    let active = true;
    void load().then(data => { if (active) set({ key: query, data }); }, e => {
      if (active) set({ key: query, error: (e as Error).message });
    });
    return () => { active = false; };
  }, [query]);
  if (!result || result.key !== query) return <p role="status" className="muted">{t('正在读取…')}</p>;
  return 'error' in result ? <ErrorNote error={result.error} /> : <>{children(result.data)}</>;
}

export function PagedRows<T>({ rows, render }: { rows: T[]; render: (row: T, index: number) => ReactNode }) {
  const t = useT();
  const [page, setPage] = useState(0);
  const count = Math.ceil(rows.length / 40);
  const current = Math.max(0, Math.min(count - 1, page));
  const start = current * 40;
  if (!count) return <p className="muted">{t({ zh: '无匹配记录', en: 'No matching records' })}</p>;
  return <>
    {count > 1 && <div className="actions">
      <button type="button" disabled={!current} onClick={() => setPage(current - 1)}>{t({zh: '上一页', en: 'Previous'})}</button>
      {count > 10 ? <label className="inline"><input type="number" min={1} max={count} key={current}
        style={{width:'5rem'}} aria-label={t({zh:'页码', en:'Page number'})} defaultValue={current + 1}
        onKeyDown={e => { if (e.key === 'Enter') e.currentTarget.blur(); }}
        onBlur={e => {
          const n = e.target.valueAsNumber;
          if (Number.isInteger(n) && n >= 1 && n <= count) setPage(n - 1);
          else e.target.value = String(current + 1);
        }} /> / {count}</label> : <span>{current + 1} / {count}</span>}
      <button type="button" disabled={current + 1 === count} onClick={() => setPage(current + 1)}>{t({zh: '下一页', en: 'Next'})}</button>
    </div>}
    {rows.slice(start, start + 40).map((row, i) => render(row, start + i))}
  </>;
}

function FileContents({ reader, path, manifest = false }: { reader: HistoryFileReader; path: string; manifest?: boolean }) {
  const t = useT();
  const [offsets, setOffsets] = useState([0]);
  const offset = offsets.at(-1)!;
  return <div className="history-doc">
    <div className="actions"><strong className="mono">{path}</strong>
      <a href={reader.download(path)} download>{t('下载')}</a>
    </div>
    <ReadHistory query={JSON.stringify([path, offset])} load={() => reader.file(path, offset)}>{file => {
      if (file.binary) return /\.(?:png|webp|jpe?g|gif)$/i.test(path) ?
        <img src={reader.download(path)} alt={path} loading="lazy" /> :
        <span className="muted">{t({zh: '二进制文件，可下载查看', en: 'Download to view this binary file'})}</span>;
      let text = file.text;
      if (!offset && file.next == null && path.endsWith('.json')) {
        try {
          const data = JSON.parse(text);
          text = raw(manifest && data?.messages ? data.messages : data);
        } catch { /* Retain the exact source if the file is not valid JSON. */ }
      }
      const next = file.next;
      return <>
        {(offset > 0 || next != null) && <div className="actions">
          <button type="button" disabled={!offset} onClick={() => setOffsets(offsets.slice(0, -1))}>{t({zh: '上一段', en: 'Back'})}</button>
          <span>{sizeLabel(offset)} – {sizeLabel(next ?? file.size)} / {sizeLabel(file.size)}</span>
          <button type="button" disabled={next == null || next <= offset} onClick={() => {
            if (next != null && next > offset) setOffsets([...offsets, next]);
          }}>{t({zh: '下一段', en: 'Next chunk'})}</button>
        </div>}
        <pre key={offset}>{text}</pre>
      </>;
    }}</ReadHistory>
  </div>;
}

export function HistoryFiles({ reader, prefix = '' }: { reader: HistoryFileReader; prefix?: string }) {
  const t = useT();
  const [filter, setFilter] = useState('');
  const [picked, setPicked] = useState('');
  return <ReadHistory query={prefix} load={() => reader.files(prefix)}>{({entries, total}) => {
    const needle = filter.trim().toLowerCase();
    const filtered = needle ? entries.filter(f => f.path.toLowerCase().includes(needle)) : entries;
    const selected = (picked && filtered.find(f => f.path === picked)) || filtered[0];
    return <div className="history-split">
      <div className="history-browser">
        <label>{t({zh: '筛选产物', en: 'Filter artifacts'})} · {filtered.length} / {total}
          <input type="search" value={filter} onChange={e => setFilter(e.target.value)} placeholder={prefix || '…'} /></label>
        <PagedRows key={filter} rows={filtered} render={f => <button type="button" key={f.path} aria-pressed={selected?.path === f.path}
          onClick={() => setPicked(f.path)}><span className="mono">{f.path.slice(prefix.length) || f.path}</span>
          <small>{sizeLabel(f.size)}</small></button>} />
      </div>
      {selected && <FileContents key={selected.path} reader={reader} path={selected.path} />}
    </div>;
  }}</ReadHistory>;
}

function manifestPath(value: unknown) {
  if (typeof value !== 'string') return '';
  const path = value.replaceAll('\\', '/').match(/(?:^|\/)(context\/[^/]+\.json)$/)?.[1];
  return path ?? '';
}

function ModelExchange({ reader, item }: { reader: HistoryReader; item: HistoryCall }) {
  const t = useT();
  return <ReadHistory query={String(item.offset)} load={() => reader.call(item.offset)}>{data => {
    const manifest = manifestPath(data.context_manifest);
    const prompt = data.prompt ?? data.messages ?? data.input ?? data.request;
    const output = data.output ?? data.response ?? data.error;
    return <article className="history-doc">
      <strong>{[item.tag, item.role, item.model, item.ts].filter(Boolean).join(' · ')}</strong>
      <div className="small muted">{[data.call_id, data.input_tokens != null && 'In ' + data.input_tokens,
        data.output_tokens != null && 'Out ' + data.output_tokens, data.seconds != null && data.seconds + ' s'].filter(Boolean).join(' · ')}</div>
      <h3>{t({zh: '模型输入', en: 'Model input'})}</h3>
      {prompt != null && <pre>{raw(prompt)}</pre>}
      {manifest && <FileContents key={manifest} reader={reader} path={manifest} manifest />}
      {!manifest && prompt == null && <span>—</span>}
      <h3>{t({zh: '模型输出', en: 'Model output'})}</h3>
      <pre>{raw(output) || '—'}</pre>
      <details><summary>{t({zh: '完整调用记录', en: 'Complete call record'})}</summary><pre>{raw(data)}</pre></details>
    </article>;
  }}</ReadHistory>;
}

export function filterCalls(items: HistoryCall[], filter: string, model: string, family?: string, iteration?: number) {
  const needle = filter.trim().toLowerCase();
  return items.filter(item => (!model || model === item.model) &&
    (!family || (item.family === family && item.iteration === iteration)) &&
    [item.tag, item.role, item.model, item.family, item.round].join(' ').toLowerCase().includes(needle));
}

export function HistoryCalls({ reader, family, iteration }: { reader: HistoryReader; family?: string; iteration?: number }) {
  const t = useT();
  const [filter, setFilter] = useState('');
  const [model, setModel] = useState('');
  const [only, setOnly] = useState(Boolean(family));
  const [offset, setOffset] = useState<number>();
  return <ReadHistory query="calls" load={reader.calls}>{({items}) => {
    const models = [...new Set(items.map(item => item.model).filter(Boolean))];
    const rows = filterCalls(items, filter, model, only ? family : undefined, iteration);
    const selected = rows.find(item => item.offset === offset) ?? rows[0];
    return <div className="history-split">
      <div className="history-browser">
        <label>{t({zh: '标签、模型或角色', en: 'Tag, model or role'})} · {rows.length} / {items.length}
          <input type="search" value={filter} onChange={e => setFilter(e.target.value)} placeholder="tag / model" /></label>
        <select aria-label={t({zh: '模型', en: 'Model'})} value={model} onChange={e => setModel(e.target.value)}>
          <option value="">{t({zh: '全部模型', en: 'All models'})}</option>
          {models.map(name => <option key={name}>{name}</option>)}
        </select>
        {family && <label className="inline"><input type="checkbox" checked={only} onChange={e => setOnly(e.target.checked)} />
          {t({zh: '仅本轮', en: 'This round only'})} · {family} / {iteration}</label>}
        <PagedRows key={JSON.stringify([filter, model, only])} rows={rows} render={(item, index) => <button type="button"
          key={item.offset} aria-pressed={item.offset === selected?.offset} onClick={() => setOffset(item.offset)}>
          <strong>{index + 1} · {item.tag || item.role || '—'}</strong>
          <small>{[item.model, item.family, item.iteration, item.round].filter(x => x != null && x !== '').join(' · ')}</small>
        </button>} />
      </div>
      {selected && <ModelExchange key={selected.offset} reader={reader} item={selected} />}
    </div>;
  }}</ReadHistory>;
}
