import { useState } from 'react';
import { api, type ResearchRoot } from '../api';
import { useT } from '../prefs';
import { useProjects } from '../projects';
import { ContextAccess } from './ContextAccess';
import { PathPicker } from './PathPicker';
import { ErrorNote } from './ui';

export function ResearchFolders({ research, onManual }: { research: ResearchRoot; onManual?: () => void }) {
  const t = useT();
  const { reload } = useProjects();
  const [choice, setChoice] = useState(research);
  const [picking, setPicking] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const active = research.configured && research.exists && !research.error;
  const changed = choice.root !== research.root;
  const choose = async (path: string, preview: boolean) => {
    setBusy(true); setError('');
    try {
      const result = await api.researchRoot(path, preview);
      setChoice(result);
      if (!preview) {
        if (onManual && result.project_count > 0) window.location.hash = '#/projects';
        await reload();
      }
    } catch (err) { setError((err as Error).message); }
    finally { setBusy(false); }
  };
  const selecting = !active || changed;
  return <section className={'card research-folders' + (onManual ? ' research-first' : '')}>
    {onManual && <strong className="small tone-info-text">MARS</strong>}
    <h2>{t(selecting ? { zh: '选择研究目录', en: 'Choose a research folder' } : { zh: '研究目录', en: 'Research folder' })}</h2>
    {selecting && <p className="muted">{t({
      zh: 'MARS 会在这里保存课题和项目，自动创建所需目录并识别已有项目。',
      en: 'MARS stores your research here, creates folders as needed and finds existing projects.',
    })}</p>}
    {research.configured && !research.exists && !changed && <p className="tone-warn-text">{t({ zh: '上次的目录已找不到，请先确认磁盘已连接。', en: 'The saved location is missing. Check that the drive is connected.' })}</p>}
    <div className="research-location">
      <span className="mono">{choice.root}</span>
      {!selecting && <button type="button" disabled={busy} onClick={() => choose(choice.root, false)}>{t({ zh: '重新扫描项目', en: 'Scan for projects' })}</button>}
      <button type="button" disabled={busy} onClick={() => setPicking(true)}>{t({ zh: '更换位置', en: 'Change location' })}</button>
    </div>
    {changed && active && <div className="small muted">{t({ zh: '更换位置只影响以后新建的项目。已有项目不会移动。', en: 'Only new projects use this location. Existing projects stay in place.' })}</div>}
    {(error || choice.error) && <ErrorNote error={error || choice.error!} />}
    {selecting && <div className="actions">
      <button type="button" className="primary" disabled={busy} onClick={() => choose(choice.root, false)}>{busy ? t('正在保存…') : t({ zh: '使用此目录', en: 'Use this folder' })}</button>
      {changed && <button type="button" disabled={busy} onClick={() => { setChoice(research); setError(''); }}>{t('取消')}</button>}
      {onManual && <button type="button" disabled={busy} onClick={onManual}>{t({ zh: '单独创建项目', en: 'Create a standalone project' })}</button>}
    </div>}
    {!selecting && <ContextAccess research={research} />}
    {picking && <PathPicker onPick={path => void choose(path, true)} onClose={() => setPicking(false)} />}
  </section>;
}

export interface FolderDraft { root?: string; topic?: string; newTopic?: string; scope?: string; manual?: boolean }

export function projectFolder(research: ResearchRoot, folders: FolderDraft, name: string) {
  const selected = folders.topic ?? (research.topics.length === 1 ? research.topics[0].name : '');
  const topic = selected || folders.newTopic?.trim() || '';
  const scopes = research.topics.find(item => item.name === selected)?.scopes ?? [];
  const scope = folders.scope ?? '';
  const placement = { root: research.root, topic, scope };
  const path = [research.root, topic, 'projects', name.trim()].join(research.root.includes('\\') ? '\\' : '/');
  return { placement, selected, scopes, path };
}
