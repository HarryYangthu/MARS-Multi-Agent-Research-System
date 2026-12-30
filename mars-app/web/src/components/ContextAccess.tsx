import { useState } from 'react';
import { api, type ContextImport, type ResearchRoot } from '../api';
import { useT } from '../prefs';
import { useProjects } from '../projects';
import { ErrorNote } from './ui';
import { PathPicker } from './PathPicker';

function Topics({ items }: { items: ResearchRoot['topics'] }) {
  return <div className="context-topics">{items.map(item => <div key={item.name}>
    <strong>{item.name}</strong>
    {item.scopes.map(name => <span className="tag" key={name}>Common + {name}</span>)}
  </div>)}</div>;
}

export function ContextAccess({ research, onImported, compact }: {
  research: ResearchRoot; onImported?: (topics: ResearchRoot['topics']) => void; compact?: boolean;
}) {
  const t = useT();
  const { reload } = useProjects();
  const [open, setOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const [picker, setPicker] = useState<'folder' | 'zip'>();
  const [path, setPath] = useState('');
  const [topic, setTopic] = useState('');
  const [preview, setPreview] = useState<ContextImport>();
  const [imported, setImported] = useState<ContextImport>();
  const [error, setError] = useState('');
  const reset = () => { setPreview(undefined); setError(''); setImported(undefined); };
  const change = (value: string) => { reset(); setPath(value); };
  const run = async () => {
    setError(''); setBusy(true);
    try {
      const result = await api.importContext(research.root, path.trim(), topic.trim(), !preview, preview?.fingerprint);
      if (!preview) { setPreview(result); return; }
      await reload();
      setImported(result); setOpen(false); setPreview(undefined); setPath(''); setTopic('');
      onImported?.(result.topics);
    } catch (e) { setPreview(undefined); setError((e as Error).message); }
    finally { setBusy(false); }
  };
  return <div className="context-access">
    <div className="actions">
      {!onImported && !compact && <strong>{t({zh: '课题知识', en: 'Topic knowledge'})} · {research.topics.length}</strong>}
      <button type="button" disabled={busy} aria-expanded={open} onClick={() => { reset(); setOpen(!open); }}>
        {open ? t('取消') : t({zh: '导入 Context', en: 'Import Context'})}
      </button>
      {onImported && <button type="button" disabled={busy} onClick={() => reload()}>{t({zh: '刷新课题', en: 'Refresh topics'})}</button>}
    </div>
    {!onImported && !compact && !open && <Topics items={research.topics} />}
    {open && <>
      <p className="small muted">{t({zh: '每个课题应含 Common 和至少一个专题，各有 Rules.md 与 Background.md。只导入可信资料，同名课题不会被覆盖。',
        en: 'Include Common and at least one section, each with Rules.md and Background.md. Only import trusted material. Existing knowledge is preserved.'})}</p>
      <div className="actions">
        <button type="button" disabled={busy} onClick={() => setPicker('folder')}>{t({zh: '选择文件夹', en: 'Choose folder'})}</button>
        <button type="button" disabled={busy} onClick={() => setPicker('zip')}>{t({zh: '选择 ZIP', en: 'Choose ZIP'})}</button>
      </div>
      <div className="form-row">
        <label>{t({zh: 'Context 路径', en: 'Context path'})}<input value={path} disabled={busy} onChange={e => change(e.target.value)} /></label>
        <label>{t({zh: '课题名称（可选）', en: 'Topic name (optional)'})}
          <input value={topic} disabled={busy} placeholder={t({zh: '自动识别，多课题请留空', en: 'Auto-detect. Leave blank for multiple topics.'})}
            onChange={e => { reset(); setTopic(e.target.value); }} /></label>
      </div>
      {preview && <div className="project-destination small">
        <span className="mono">{research.root}</span><Topics items={preview.topics} />
        <span>{preview.files} {t({zh: '个文件', en: 'files'})}</span>
      </div>}
      <div className="actions"><button type="button" className="primary" disabled={busy || !path.trim()} onClick={run}>
        {busy ? t({zh: '处理中…', en: 'Working…'}) : preview ? t({zh: '确认导入', en: 'Confirm import'}) : t({zh: '检查并预览', en: 'Check and preview'})}
      </button></div>
      {error && <ErrorNote error={error} />}
    </>}
    {imported && <div role="status" className="small">
      {t({zh: '已导入课题', en: 'Topics imported'})} · {imported.topics.map(item => item.name).join(' / ')}
      {onImported && <span> · {t({zh: '在共享知识中选择一个专题', en: 'Choose one shared section'})}</span>}
    </div>}
    {picker && <PathPicker files={picker === 'zip'} onPick={change} onClose={() => setPicker(undefined)} />}
  </div>;
}
