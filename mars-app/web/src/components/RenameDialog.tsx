import { useEffect, useRef, useState } from 'react';
import { api, type Project, type RunSummary } from '../api';
import { useT } from '../prefs';
import { ErrorNote } from './ui';

export function RenameDialog({ project, run, onClose, onSaved }: {
  project: Project; run?: RunSummary; onClose: () => void; onSaved: (name: string) => Promise<void>;
}) {
  const t = useT();
  const dialog = useRef<HTMLDialogElement>(null);
  const input = useRef<HTMLInputElement>(null);
  const [name, setName] = useState(run ? run.title || (run.draft ? t('新研究') : run.id) : project.name);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  useEffect(() => {
    const element = dialog.current;
    element?.showModal();
    input.current?.select();
    return () => element?.close();
  }, []);
  const save = async () => {
    setBusy(true); setError('');
    try {
      const result = await api.renameItem(project, name.trim(), run?.id);
      await onSaved(result.name);
      onClose();
    } catch (e) { setError((e as Error).message); setBusy(false); }
  };
  return <dialog className="dialog card remove-dialog" ref={dialog} aria-labelledby="rename-title"
    onCancel={(e) => { e.preventDefault(); if (!busy) onClose(); }}>
    <h2 id="rename-title">{t(run ? '重命名研究' : '重命名项目')}</h2>
    <form className="form" onSubmit={e => { e.preventDefault(); if (!busy && name.trim()) void save(); }}>
      <label><span>{t('显示名称')}</span><input ref={input} value={name} maxLength={160} required
        onChange={e => setName(e.target.value)} disabled={busy} /></label>
      <span className="mono small muted remove-path">{run ? run.id : project.path}</span>
      {error && <ErrorNote error={error} />}
      <div className="actions dialog-actions"><button type="button" disabled={busy} onClick={onClose}>{t('取消')}</button>
        <button className="primary" disabled={busy || !name.trim()}>{t('保存')}</button></div>
    </form>
  </dialog>;
}
