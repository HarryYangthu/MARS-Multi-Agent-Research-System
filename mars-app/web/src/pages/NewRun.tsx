import { useState } from 'react';
import { ProjectReadiness } from '../components/ProjectReadiness';
import { useProjects } from '../projects';
import { useT } from '../prefs';
import { ResearchForm } from '../components/ResearchContract';
import { Refine } from './Refine';
import { VerifyNew } from './Verify';
import { HpoNew } from './Hpo';

export type Scenario = 'rsi' | 'refine' | 'verify' | 'hpo';
const SCENARIOS: { id: Scenario; name: string; href: string }[] = [
  { id: 'refine', name: '方案完善', href: '#/refine' },
  { id: 'verify', name: '仿真验证', href: '#/verify/new' },
  { id: 'hpo', name: '超参寻优', href: '#/hpo/new' },
  { id: 'rsi', name: '自主研究', href: '#/research' },
];
export function NewRun({ scenario = 'refine' }: { scenario?: Scenario }) {
  const t = useT();
  const { current } = useProjects();
  const [ready, setReady] = useState(false);
  return <section>
    {scenario !== 'rsi' && <>
      <div className="page-head"><div><h1>{t('新建运行')}</h1></div>
        <div className="actions"><a className="button" href="#/verify">{t('验证任务')}</a><a className="button" href="#/hpo">{t('调参任务')}</a></div></div>
      <div className="scenario-grid">{SCENARIOS.map((item) => <a key={item.id} href={item.href} className={`scenario-card${scenario === item.id ? ' selected' : ''}`} aria-current={scenario === item.id ? 'page' : undefined}>
        <strong>{t(item.name)}</strong>
      </a>)}</div>
    </>}
    {current?.demo ? <div className="note note-warn">{t('演示项目（只读）')}</div> : !current?.connected && <div className="note note-warn">{t('执行环境未连接')} <a href="#/project/settings">{t('项目设置')} →</a></div>}
    {!current?.demo && <ProjectReadiness compact onReady={setReady} />}
    {ready && (current?.connected || (scenario === 'rsi' && !current?.demo)) && <div className="scenario-form" key={scenario}>{scenario === 'rsi' ? <ResearchForm key={current?.id} /> : scenario === 'refine' ? <Refine /> : scenario === 'verify' ? <VerifyNew /> : <HpoNew />}</div>}
  </section>;
}
