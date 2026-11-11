import { useEffect, useState } from 'react';
import ReactMarkdown from 'react-markdown';
import { api, type Skill } from '../api';
import { ErrorNote } from './ui';
import { useT } from '../prefs';

export function Skills() {
  const t = useT();
  const [items, setItems] = useState<Skill[]>([]);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState('');
  useEffect(() => {
    let active = true;
    api.skills().then((rows) => { if (active) setItems(rows); }, (e: Error) => { if (active) setError(e.message); });
    return () => { active = false; };
  }, []);
  const toggle = async (skill: Skill) => {
    setBusy(skill.name);
    try { setItems(await api.setSkillEnabled(skill.name, !skill.enabled)); setError(''); }
    catch (e) { setError((e as Error).message); }
    finally { setBusy(''); }
  };
  return <details className="panel">
    <summary>{t('Skill')} <span className="muted">{items.length}</span></summary>
    {error && <ErrorNote error={error} />}
    {items.map((skill) => <details key={skill.id} className="panel">
      <summary>{skill.name}</summary>
      <label><input type="checkbox" checked={skill.enabled} disabled={Boolean(busy)}
        aria-label={`${t('启用 Skill')} ${skill.name}`} onChange={() => { void toggle(skill); }} />{t('启用')}</label>
      <p>{skill.description}</p>
      <div className="markdown"><ReactMarkdown>{skill.text}</ReactMarkdown></div>
    </details>)}
  </details>;
}
