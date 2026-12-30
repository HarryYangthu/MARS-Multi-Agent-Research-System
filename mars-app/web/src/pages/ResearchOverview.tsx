import { useEffect, useState } from 'react';
import { api, type Project, type ProjectPlacement, type ResearchRoot } from '../api';
import { useT } from '../prefs';
import { projectPageHref, useProjects } from '../projects';
import { ContextAccess } from '../components/ContextAccess';
import { ErrorNote } from '../components/ui';
import { useProjectHistory } from '../components/ProjectHistory';

export const topicHref = (topic: string, scope = '', start = false) => {
  const query = new URLSearchParams();
  if (scope) query.set('scope', scope);
  if (start) query.set('start', '1');
  return '#/topics/' + encodeURIComponent(topic) + (query.size ? '?' + query : '');
};

export function projectHref(topic: string, scope = '') {
  return '#/projects/new?' + new URLSearchParams({ topic, ...(scope && scope !== 'Common' ? { scope } : {}) });
}

export function topicProjects(projects: Project[], research: ResearchRoot, topic: string, scope = '') {
  return projects.filter(p => !p.demo && !p.missing && p.placement?.root === research.root && p.placement.topic === topic
    && (!scope || (scope === 'Common' ? !!p.placement.scope : p.placement.scope === scope)));
}

export function KnowledgeLink({ current }: { current: Project }) {
  const t = useT();
  const location = current?.placement;
  if (!location) return null;
  return <div className="scope-trail small">
    <a href={topicHref(location.topic)}>{location.topic}</a><span> / </span><span>{current?.name}</span>
    {location.scope && <><span>·</span><a href={topicHref(location.topic, 'Common')}>Common</a>
      <span>+</span><a href={topicHref(location.topic, location.scope)}>{location.scope}</a>
      {current?.config.memory_library?.writeback === false && <span>{t({ zh: '共享知识只读', en: 'Read-only shared knowledge' })}</span>}</>}
  </div>;
}

function SharedDocuments({ placement }: { placement: ProjectPlacement }) {
  const [docs, setDocs] = useState<Awaited<ReturnType<typeof api.researchKnowledge>>>();
  const [error, setError] = useState('');
  const t = useT();
  const {root, topic, scope} = placement;
  useEffect(() => {
    let live = true;
    api.researchKnowledge({root, topic, scope}).then(value => { if (live) setDocs(value); },
      e => { if (live) setError((e as Error).message); });
    return () => { live = false; };
  }, [root, topic, scope]);
  if (error) return <ErrorNote error={error} />;
  if (!docs) return <p className="muted">{t('正在读取…')}</p>;
  return <div className="topic-docs">
    {(['rules', 'background'] as const).map(key => <details key={key}>
      <summary>{key === 'rules' ? 'Rules.md' : 'Background.md'} · {scope}</summary>
      <pre>{docs[key] || '—'}</pre>
    </details>)}
    {docs.truncated && <span className="small muted">{t({ zh: '长文档仅预览开头部分', en: 'Long documents are truncated in the preview' })}</span>}
  </div>;
}

export function ResearchOverview({ topic, scope = '', start = false }: { topic: string; scope?: string; start?: boolean }) {
  const t = useT();
  const { research, projects } = useProjects();
  const {groups, count, error} = useProjectHistory();
  const item = research?.topics.find(row => row.name === topic);
  if (!research?.configured || !item || !research.exists || research.error) return <div className="stack">
    <h1>{t({ zh: '研究目录', en: 'Research folder' })}</h1>
    {research?.topics.map(row => <a key={row.name} href={topicHref(row.name)}>{row.name}</a>)}
    <a href="#/projects">{t('项目管理')}</a>
  </div>;
  const layers = ['Common', ...item.scopes];
  const filter = layers.includes(scope) ? scope : '';
  const members = topicProjects(projects, research, topic, filter);
  return <section className="topic-overview stack">
    <header className="section-head">
      <div className="scope-trail">
        <span>{t('研究')}</span><span> / </span>
        {research.topics.length > 1 ? <select aria-label={t({ zh: '切换研究', en: 'Switch research' })} value={topic}
          onChange={e => { window.location.hash = topicHref(e.target.value, '', start); }}>
          {research.topics.map(row => <option key={row.name}>{row.name}</option>)}
        </select> : <strong>{topic}</strong>}
      </div>
      <div className="actions">
        <a href="#/projects">{t('项目管理')}</a>
        <a className="button" href={projectHref(topic, filter)}>+ {t('新建项目')}</a>
      </div>
    </header>
    <div className="section-head">
      <h2>{start ? t({zh: '为新研究选择项目', en: 'Select a project for the new study'}) : t('项目')} <span className="small muted"> · {members.length}</span></h2>
      {filter && <a href={topicHref(topic, '', start)}>{t('全部项目')}</a>}
    </div>
    {error && <ErrorNote error={error} />}
    <div className={'topic-table' + (count ? ' with-history' : '')}>
      <div className="topic-row small muted" aria-hidden="true"><span>{t('项目名称')}</span><span>{t({zh:'共享知识',en:'Shared knowledge'})}</span><span>{t('数据集')}</span>
        {!!count && <span>{t({zh:'历史任务',en:'History'})}</span>}<span /></div>
      {members.map(p => <a className="topic-row" key={p.id} href={projectPageHref(start ? '#/research/new' : '#/', p.id)}>
        <strong><svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.6" aria-hidden="true"><path d="M3 6a2 2 0 0 1 2-2h5l2 3h7a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2Z"/></svg>{p.name}</strong>
        <span>{p.placement?.scope ? 'Common + ' + p.placement.scope : '—'}</span>
        <span title={p.config.datasets?.map(d => d.name).join(' · ')}>{p.config.datasets?.length ?? 0}</span>
        {!!count && <span>{groups ? groups.get(p.id)?.length ?? 0 : '—'}</span>}<span>›</span>
      </a>)}
      {!members.length && <p className="muted">{t(filter ? {zh:'该知识层尚未关联执行项目',en:'No projects are linked to this knowledge layer'} : {zh:'此研究下暂无项目',en:'No projects in this research topic'})}</p>}
    </div>
    <div className="section-head">
      <h2>{t({zh:'共享知识',en:'Shared knowledge'})} <span className="small muted"> · {t({zh:'只读',en:'Read only'})}</span></h2>
      <ContextAccess research={research} compact />
    </div>
    <div className="topic-layers">
      {layers.map(name => {
        const count = topicProjects(projects, research, topic, name).length;
        return <a key={name} aria-current={filter === name ? 'true' : undefined}
          href={topicHref(topic, filter === name ? '' : name, start)}><strong>{name}</strong>
          <span className="muted small">{name === 'Common' ? t({zh:'公共知识',en:'Shared by projects'}) :
            count ? t({zh:'{n} 个项目',en:'Projects · {n}'}, {n: count}) : t({zh:'未关联项目',en:'No linked projects'})}</span>
        </a>;
      })}
    </div>
    {filter && <SharedDocuments key={JSON.stringify([research.root,topic,filter])} placement={{root:research.root,topic,scope:filter}} />}
  </section>;
}
