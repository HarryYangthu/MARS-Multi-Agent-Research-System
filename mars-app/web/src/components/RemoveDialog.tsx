import { useEffect, useRef, useState } from 'react';
import { api, type Project, type RunSummary } from '../api';
import { useT } from '../prefs';
import { ErrorNote } from './ui';

export function RemoveDialog({ project, run, onClose, onRemoved }: {
  project: Project; run?: RunSummary; onClose: () => void; onRemoved: () => Promise<void>;
}) {
  const t = useT();
  const dialog = useRef<HTMLDialogElement>(null);
  const [mode, setMode] = useState<'hide' | 'trash'>('hide');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  useEffect(() => {
    const element = dialog.current;
    element?.showModal();
    return () => element?.close();
  }, []);
  const remove = async () => {
    setBusy(true); setError('');
    try {
      await api.removeItem(project, mode, run?.id);
      await onRemoved();
      onClose();
    } catch (e) { setError((e as Error).message); setBusy(false); }
  };
  return <dialog className="dialog card remove-dialog" ref={dialog} aria-labelledby="remove-title"
    onCancel={(e) => { e.preventDefault(); if (!busy) onClose(); }}>
    <h2 id="remove-title">{t(run ? '删除研究' : '删除项目')}</h2>
    <div><strong>{run ? run.title || (run.draft ? t('新研究') : run.id) : project.name}</strong>
      <div className="mono small muted remove-path">{run?.draft ? run.id : run ? `${project.runs_dir}/${run.id}` : project.path}</div></div>
    <label><input type="radio" name="remove-mode" checked={mode === 'hide'} disabled={busy} onChange={() => setMode('hide')} />
      <span><strong>{t('仅从工作台移除')}</strong><small>{t(run ? '保留本地文件，可在研究列表重新显示。' : '保留整个项目文件夹，可通过「打开已有文件夹」重新打开。')}</small></span></label>
    <label><input type="radio" name="remove-mode" checked={mode === 'trash'} disabled={busy || project.demo || project.missing} onChange={() => setMode('trash')} />
      <span><strong>{t('移到系统回收站')}</strong><small>{t(project.demo ? '演示项目为只读。' : project.missing ? '原项目文件夹未找到。' : run ? '将研究运行文件夹和所属任务记录移到回收站。' : '将上方整个项目文件夹及其中的文件移到回收站。')}</small></span></label>
    {error && <ErrorNote error={error} />}
    <div className="actions dialog-actions"><button disabled={busy} onClick={onClose}>{t('取消')}</button>
      <button disabled={busy} className={mode === 'trash' ? 'danger' : 'primary'} onClick={remove}>
        {t(busy ? '正在处理…' : mode === 'trash' ? '确认移到回收站' : '确认移除')}</button></div>
  </dialog>;
}
