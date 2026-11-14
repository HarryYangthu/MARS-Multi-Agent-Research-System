import { datasetDisplayName } from '../datasetNames';
import { useEffect, useMemo, useState } from 'react';
import { setup, type Dataset } from '../projectSetup';
import { useT } from '../prefs';
import { ErrorNote } from './ui';
import { PathPicker } from './PathPicker';

export function DatasetPicker({
  names,
  value,
  onChange,
  factor = 1,
  metadata: supplied,
}: {
  names: string[];
  value: string[];
  onChange: (names: string[]) => void;
  factor?: number;
  metadata?: Dataset[];
}) {
  const t = useT();
  const [rows, setRows] = useState<Dataset[]>([]);
  const [search, setSearch] = useState('');
  const [tag, setTag] = useState('');
  const [limit, setLimit] = useState(60);
  useEffect(() => {
    if (supplied) return;
    let alive = true;
    setup.datasets().then(
      (data) => {
        if (alive) setRows(data);
      },
      () => {},
    );
    return () => {
      alive = false;
    };
  }, [Boolean(supplied)]);
  const catalog = supplied ?? rows;
  const metadata = useMemo(
    () => new Map(catalog.map((row) => [row.name, row])),
    [catalog],
  );
  const filtered = names.filter((name) => {
    const row = metadata.get(name);
    return (
      (!tag || row?.tags?.includes(tag)) &&
      `${name} ${row?.label ?? ''} ${row?.tags?.join(' ') ?? ''}`
        .toLowerCase()
        .includes(search.toLowerCase())
    );
  });
  const tags = [...new Set(catalog.flatMap((row) => row.tags ?? []))].sort();
  return (
    <div className="stack dataset-picker" role="group" aria-label={t('数据集')}>
      <div className="section-head">
        <span>{t('已选 {n} 份', { n: value.length })}</span>
        <span>
          {value.length * factor} {t('次评测')}
        </span>
      </div>
      {names.length > 6 && (
        <div className="actions">
          <input
            type="search"
            aria-label={t('搜索数据集')}
            placeholder={t('搜索数据集')}
            value={search}
            onChange={(e) => {
              setSearch(e.target.value);
              setLimit(60);
            }}
          />
          <select
            aria-label={t('标签')}
            value={tag}
            onChange={(e) => {
              setTag(e.target.value);
              setLimit(60);
            }}
          >
            <option value="">{t('全部标签')}</option>
            {tags.map((tag) => (
              <option key={tag}>{tag}</option>
            ))}
          </select>
          <button type="button" onClick={() => onChange(filtered)}>
            {t(tag ? '只选此标签' : '全选')}
          </button>
          <button type="button" onClick={() => onChange([])}>
            {t('清空')}
          </button>
        </div>
      )}
      <div className="dataset-options">
        {filtered.slice(0, limit).map((name) => (
          <label className="inline" key={name}>
            <input
              type="checkbox"
              checked={value.includes(name)}
              onChange={(e) =>
                onChange(
                  e.target.checked
                    ? [...value, name]
                    : value.filter((v) => v !== name),
                )
              }
            />
            {datasetDisplayName(name, catalog, t)}
          </label>
        ))}
      </div>
      {filtered.length > limit && (
        <button type="button" onClick={() => setLimit(limit + 60)}>
          {t('显示更多')}
        </button>
      )}
    </div>
  );
}

export function DatasetEditor({
  rows,
  onChange,
}: {
  rows: Dataset[];
  onChange: (rows: Dataset[]) => void;
}) {
  const t = useT();
  const [search, setSearch] = useState('');
  const [page, setPage] = useState(0);
  const filtered = rows
    .map((row, index) => ({ row, index }))
    .filter(({ row }) =>
      `${row.name} ${row.label} ${row.tags?.join(' ')}`
        .toLowerCase()
        .includes(search.toLowerCase()),
    );
  const update = (index: number, value: Partial<Dataset>) =>
    onChange(rows.map((row, i) => (i === index ? { ...row, ...value } : row)));
  return (
    <div className="stack">
      {rows.length > 6 && (
        <input
          type="search"
          aria-label={t('搜索数据集')}
          placeholder={t('搜索数据集')}
          value={search}
          onChange={(e) => {
            setSearch(e.target.value);
            setPage(0);
          }}
        />
      )}
      {filtered.slice(page * 30, page * 30 + 30).map(({ row, index }) => (
        <details className="card" key={index} open={rows.length <= 6}>
          <summary>{row.label || row.name || t('数据集')}</summary>
          <div className="form">
            {(['name', 'label', 'data', 'config'] as const).map((key) => (
              <label key={key}>
                {t(
                  {
                    name: '数据集名称',
                    label: '显示名',
                    data: '数据路径',
                    config: '训练配置',
                  }[key],
                )}
                <input
                  value={row[key] ?? ''}
                  onChange={(e) => update(index, { [key]: e.target.value })}
                />
              </label>
            ))}
            <label>
              {t('标签')}
              <input
                value={(row.tags ?? []).join(', ')}
                onChange={(e) =>
                  update(index, {
                    tags: e.target.value
                      .split(/[,，]/)
                      .map((s) => s.trim())
                      .filter(Boolean),
                  })
                }
              />
            </label>
            <button
              type="button"
              onClick={() => onChange(rows.filter((_, i) => i !== index))}
            >
              {t('移除数据集')}
            </button>
          </div>
        </details>
      ))}
      {filtered.length > 30 && (
        <div className="actions">
          <button disabled={page === 0} onClick={() => setPage(page - 1)}>
            {t('上一页')}
          </button>
          <span>
            {page + 1} / {Math.ceil(filtered.length / 30)}
          </span>
          <button
            disabled={(page + 1) * 30 >= filtered.length}
            onClick={() => setPage(page + 1)}
          >
            {t('下一页')}
          </button>
        </div>
      )}
      <button
        type="button"
        onClick={() => onChange([...rows, { name: '', data: '' }])}
      >
        + {t('添加数据集')}
      </button>
    </div>
  );
}

export function DatasetManager() {
  const t = useT();
  const [rows, setRows] = useState<Dataset[]>([]);
  const [selected, setSelected] = useState<string[]>([]);
  const [folder, setFolder] = useState('');
  const [pattern, setPattern] = useState('*');
  const [config, setConfig] = useState('');
  const [tag, setTag] = useState('');
  const [picking, setPicking] = useState<'files' | 'folder' | null>(null);
  const [error, setError] = useState('');
  const [saved, setSaved] = useState(false);
  const act = async (fn: () => Promise<unknown>) => {
    setError('');
    setSaved(false);
    try {
      await fn();
    } catch (e) {
      setError((e as Error).message);
    }
  };
  useEffect(() => {
    void act(async () => setRows(await setup.datasets()));
  }, []);
  const discover = (paths: string[] = []) =>
    act(async () => {
      const found = await setup.discover({
        paths,
        ...(paths.length ? {} : { folder, pattern }),
        tags: tag ? [tag] : [],
        config,
      });
      setRows((old) => [...old, ...found]);
    });
  return (
    <section className="stack">
      {error && <ErrorNote error={error} />}
      <div className="actions">
        <button onClick={() => setPicking('files')}>{t('选择多个文件')}</button>
        <button onClick={() => setPicking('folder')}>{t('选择文件夹')}</button>
      </div>
      <div className="target-grid">
        <label>
          {t('文件夹路径')}
          <input value={folder} onChange={(e) => setFolder(e.target.value)} />
        </label>
        <label>
          {t('通配规则')}
          <input value={pattern} onChange={(e) => setPattern(e.target.value)} />
        </label>
        <button disabled={!folder} onClick={() => discover()}>
          {t('批量登记')}
        </button>
      </div>
      <DatasetPicker
        metadata={rows}
        names={rows.map((row) => row.name)}
        value={selected}
        onChange={setSelected}
      />
      <div className="actions">
        <label>
          {t('训练配置')}
          <input value={config} onChange={(e) => setConfig(e.target.value)} />
        </label>
        <label>
          {t('标签')}
          <input value={tag} onChange={(e) => setTag(e.target.value)} />
        </label>
        <button
          disabled={!selected.length}
          onClick={() =>
            setRows(
              rows.map((row) =>
                selected.includes(row.name)
                  ? {
                      ...row,
                      config,
                      tags: [
                        ...new Set([
                          ...(row.tags ?? []),
                          ...(tag ? [tag] : []),
                        ]),
                      ],
                    }
                  : row,
              ),
            )
          }
        >
          {t('应用到所选')}
        </button>
      </div>
      <DatasetEditor
        rows={rows}
        onChange={(value) => {
          setRows(value);
          setSaved(false);
        }}
      />
      <div className="actions">
        <button
          className="primary"
          onClick={() =>
            act(async () => {
              setRows(await setup.saveDatasets(rows));
              setSaved(true);
            })
          }
        >
          {t('保存')}
        </button>
        {saved && <span role="status">{t('已保存')}</span>}
      </div>
      {picking && (
        <PathPicker
          files={picking === 'files'}
          multiple={picking === 'files'}
          onPick={(path) => setFolder(path)}
          onPickMany={(paths) => {
            void discover(paths);
          }}
          onClose={() => setPicking(null)}
        />
      )}
    </section>
  );
}
