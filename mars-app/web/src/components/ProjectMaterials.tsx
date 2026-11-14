import { useEffect, useRef, useState } from 'react';
import { projectUrl } from '../api';
import { setup, type Material } from '../projectSetup';
import { useT } from '../prefs';
import { ErrorNote } from './ui';

function content(file: File): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result).split(',')[1]);
    reader.onerror = () => reject(reader.error);
    reader.readAsDataURL(file);
  });
}

async function droppedFiles(items: DataTransferItemList): Promise<File[]> {
  const walk = async (entry: FileSystemEntry): Promise<File[]> => {
    if (entry.isFile)
      return [
        await new Promise<File>((resolve, reject) =>
          (entry as FileSystemFileEntry).file(resolve, reject),
        ),
      ];
    const reader = (entry as FileSystemDirectoryEntry).createReader();
    const found: File[] = [];
    while (true) {
      const entries = await new Promise<FileSystemEntry[]>((resolve, reject) =>
        reader.readEntries(resolve, reject),
      );
      if (!entries.length) return found;
      for (const child of entries) found.push(...(await walk(child)));
    }
  };
  const result: File[] = [];
  for (const item of Array.from(items)) {
    const entry = item.webkitGetAsEntry();
    if (entry) result.push(...(await walk(entry)));
    else if (item.getAsFile()) result.push(item.getAsFile()!);
  }
  return result;
}

export function ProjectMaterials({ readOnly = false }: { readOnly?: boolean }) {
  const t = useT();
  const [rows, setRows] = useState<Material[]>([]);
  const [selected, setSelected] = useState<Material | null>(null);
  const [name, setName] = useState('');
  const [text, setText] = useState('');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const folder = useRef<HTMLInputElement>(null);
  const load = () =>
    setup.materials().then(setRows, (e: Error) => setError(e.message));
  useEffect(() => {
    void load();
    folder.current?.setAttribute('webkitdirectory', '');
  }, []);
  const act = async (fn: () => Promise<unknown>) => {
    setBusy(true);
    setError('');
    try {
      await fn();
      await load();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  };
  const upload = (files: File[]) =>
    act(async () => {
      for (const file of files)
        await setup.add({ name: file.name, content: await content(file) });
    });
  return (
    <section
      className="card stack project-materials"
      onDragOver={(e) => e.preventDefault()}
      onDrop={(e) => {
        e.preventDefault();
        if (!readOnly)
          void act(async () => {
            const files = await droppedFiles(e.dataTransfer.items);
            for (const file of files)
              await setup.add({
                name: file.name,
                content: await content(file),
              });
          });
      }}
    >
      <h2>{t('项目资料')}</h2>
      {error && <ErrorNote error={error} />}
      {!readOnly && (
        <>
          <div className="actions">
            <label className="button">
              {t('添加文件')}
              <input
                type="file"
                multiple
                disabled={busy}
                accept=".md,.txt,.pdf,.docx,.pptx,.xlsx,.csv,.png,.jpg,.jpeg,.svg"
                onChange={(e) => {
                  void upload(Array.from(e.target.files ?? []));
                  e.target.value = '';
                }}
              />
            </label>
            <label className="button">
              {t('添加文件夹')}
              <input
                ref={folder}
                type="file"
                multiple
                disabled={busy}
                onChange={(e) => {
                  void upload(Array.from(e.target.files ?? []));
                  e.target.value = '';
                }}
              />
            </label>
          </div>
          <details>
            <summary>{t('粘贴笔记')}</summary>
            <div className="form">
              <label>
                {t('笔记名称')}
                <input value={name} onChange={(e) => setName(e.target.value)} />
              </label>
              <textarea
                aria-label={t('内容')}
                value={text}
                onChange={(e) => setText(e.target.value)}
              />
              <button
                disabled={busy || !text.trim()}
                onClick={() =>
                  act(async () => {
                    await setup.add({ name: (name || 'note') + '.md', text });
                    setText('');
                    setName('');
                  })
                }
              >
                {t('添加')}
              </button>
            </div>
          </details>
        </>
      )}
      {busy && <span role="status">{t('正在提取资料')}</span>}
      <div className="material-list">
        {rows.map((row) => (
          <div className="readiness-item" key={row.id}>
            <label className="inline">
              <input
                type="checkbox"
                disabled={readOnly || busy}
                checked={row.enabled}
                onChange={(e) =>
                  act(() => setup.update(row.id, { enabled: e.target.checked }))
                }
              />
              <button
                className="link-button"
                onClick={() =>
                  setup
                    .material(row.id)
                    .then(setSelected, (e: Error) => setError(e.message))
                }
              >
                {row.name}
              </button>
            </label>
            <span className="tag">
              {t(
                !row.enabled
                  ? '未纳入'
                  : row.image
                    ? (row.image_status ?? '模型未读取图像')
                    : row.indexed
                      ? '已纳入知识库'
                      : '未纳入',
              )}
            </span>
            {!readOnly && (
              <button
                disabled={busy}
                onClick={() =>
                  act(async () => {
                    await setup.remove(row.id);
                    if (selected?.id === row.id) setSelected(null);
                  })
                }
              >
                {t('删除')}
              </button>
            )}
          </div>
        ))}
      </div>
      {selected && (
        <div className="stack">
          <div className="section-head">
            <h3>{selected.name}</h3>
            <button onClick={() => setSelected(null)}>{t('收起')}</button>
          </div>
          <label>
            {t('显示名')}
            <input
              disabled={readOnly}
              value={selected.name}
              onChange={(e) =>
                setSelected({ ...selected, name: e.target.value })
              }
            />
          </label>
          <label>
            {t('说明')}
            <textarea
              disabled={readOnly}
              value={selected.description}
              onChange={(e) =>
                setSelected({ ...selected, description: e.target.value })
              }
            />
          </label>
          {!readOnly && (
            <button
              disabled={busy}
              onClick={() =>
                act(() =>
                  setup.update(selected.id, {
                    name: selected.name,
                    description: selected.description,
                  }),
                )
              }
            >
              {t('保存')}
            </button>
          )}
          {selected.error && <ErrorNote error={selected.error} />}
          {selected.image ? (
            <img
              className="artifact-image"
              src={projectUrl(`/api/materials/${selected.id}/file`)}
              alt={selected.name}
            />
          ) : (
            <pre className="code-block activity-raw">{selected.text}</pre>
          )}
        </div>
      )}
    </section>
  );
}
