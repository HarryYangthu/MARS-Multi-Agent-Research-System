import { useEffect, useState } from 'react';
import ReactMarkdown from 'react-markdown';
import remarkGfm from 'remark-gfm';
import { useT } from '../prefs';
import { workbench } from '../workbench';
import { ErrorNote } from './ui';

interface LibraryCard {
  id: string;
  title: string;
  scope: string;
  status: string;
  confidence: string;
  path: string;
  category: string;
}

interface LibraryPage {
  configured: boolean;
  items: LibraryCard[];
  total: number;
  filtered: number;
  categories: string[];
  statuses: string[];
  next_offset: number | null;
  error_count: number;
  errors: string[];
}

interface LibraryEntry extends LibraryCard {
  body: string;
  truncated: boolean;
}

const pageSize = 24;
const markdownComponents = {
  img: ({ alt }: { alt?: string }) => <span>{alt}</span>,
  a: ({ children }: { children?: React.ReactNode }) => <span>{children}</span>,
};

export function MemoryLibrary({ experience = false }: { experience?: boolean }) {
  const t = useT();
  const [search, setSearch] = useState('');
  const [query, setQuery] = useState('');
  const [category, setCategory] = useState('');
  const [status, setStatus] = useState('');
  const [offset, setOffset] = useState(0);
  const [page, setPage] = useState<LibraryPage | null>(null);
  const [selected, setSelected] = useState('');
  const [error, setError] = useState('');
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    let active = true;
    setLoading(true);
    setError('');
    workbench.memoryRead<LibraryPage>('library', { query, category, status, offset, limit: pageSize, experience: String(experience) }).then(
      result => { if (active) { setPage(result); setLoading(false); } },
      (err: Error) => { if (active) { setError(err.message); setLoading(false); } },
    );
    return () => { active = false; };
  }, [query, category, status, offset, experience]);

  const resetPage = () => { setSelected(''); setOffset(0); };
  return <section className="card stack memory-library">
    <div className="section-head">
      <h2>{t(experience ? '知识库经验' : '项目绑定的知识库')}</h2>
      {page?.configured && <span className="small muted">{t('{n} 条', { n: page.total.toLocaleString() })}</span>}
    </div>
    {error && <ErrorNote error={error} />}
    {page?.errors.length ? <details className="memory-disclosure">
      <summary>{t('有 {n} 条知识库读取提示', { n: page.error_count })}</summary>
      <ul>{page.errors.map((message, index) => <li key={index}>{message}</li>)}</ul>
    </details> : null}
    {page && !page.configured && <p className="muted small">{t('项目尚未绑定可读取的知识库')}</p>}
    {page?.configured && <form className="memory-object-tools" onSubmit={event => {
      event.preventDefault();
      setQuery(search.trim());
      resetPage();
    }}>
      <select aria-label={t('知识库分类')} value={category} onChange={event => { setCategory(event.target.value); resetPage(); }}>
        <option value="">{t('全部分类')}</option>
        {page.categories.map(value => <option key={value}>{value}</option>)}
      </select>
      <select aria-label={t('条目状态')} value={status} onChange={event => { setStatus(event.target.value); resetPage(); }}>
        <option value="">{t('全部状态')}</option>
        {page.statuses.map(value => <option key={value} value={value}>{t(value)}</option>)}
      </select>
      <div className="memory-search">
        <input type="search" aria-label={t('搜索知识库')} placeholder={t('搜索知识库')} maxLength={240}
          value={search} onChange={event => setSearch(event.target.value)} />
        <button type="submit">{t('搜索')}</button>
        {query && <button type="button" onClick={() => { setSearch(''); setQuery(''); resetPage(); }}>{t('清除搜索')}</button>}
      </div>
    </form>}
    {loading && <p className="muted small" role="status">{t('正在读取…')}</p>}
    {page?.configured && !loading && !error && <>
      <p className="muted small" role="status">{page.items.length
        ? `${(offset + 1).toLocaleString()}–${(offset + page.items.length).toLocaleString()} / ${page.filtered.toLocaleString()}`
        : t('没有匹配的条目')}</p>
      <div className="memory-library-list">
        {page.items.map(card => <div className="memory-library-row" key={card.id}>
          <button type="button" className="memory-library-entry" aria-expanded={selected === card.id} onClick={() => setSelected(value => value === card.id ? '' : card.id)}>
            <strong>{card.title}</strong>
            <span className="tag">{t(card.status)}</span>
            {card.scope && <span className="muted small">{[card.category, card.scope].filter(Boolean).join(' · ')}</span>}
          </button>
          {selected === card.id && <EntryDetail id={card.id} />}
        </div>)}
      </div>
      {(offset > 0 || page.next_offset !== null) && <div className="actions">
        <button type="button" disabled={offset === 0} onClick={() => { setSelected(''); setOffset(Math.max(0, offset - pageSize)); }}>{t('上一页')}</button>
        <button type="button" disabled={page.next_offset === null} onClick={() => { setSelected(''); if (page.next_offset !== null) setOffset(page.next_offset); }}>{t('下一页')}</button>
      </div>}
    </>}
  </section>;
}

function EntryDetail({ id }: { id: string }) {
  const t = useT();
  const [entry, setEntry] = useState<LibraryEntry | null>(null);
  const [error, setError] = useState('');
  useEffect(() => {
    let active = true;
    workbench.memoryRead<LibraryEntry>('library/' + encodeURIComponent(id)).then(
      result => { if (active) setEntry(result); },
      (err: Error) => { if (active) setError(err.message); },
    );
    return () => { active = false; };
  }, [id]);
  return <div className="memory-library-detail stack">
    {error && <ErrorNote error={error} />}
    {!entry && !error && <p className="muted small" role="status">{t('正在读取…')}</p>}
    {entry && <>
      <div className="actions small muted"><span>{t(entry.confidence)}</span><code>{entry.path}</code></div>
      <div className="markdown"><ReactMarkdown remarkPlugins={[remarkGfm]} components={markdownComponents}>{entry.body}</ReactMarkdown></div>
      {entry.truncated && <p className="muted small">{t('预览已截断')}</p>}
    </>}
  </div>;
}
