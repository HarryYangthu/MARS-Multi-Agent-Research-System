import { useProjects } from '../projects';
import { useT } from '../prefs';
import { ResearchForm } from '../components/ResearchContract';
import { Refine } from './Refine';
import { VerifyNew } from './Verify';
import { HpoNew } from './Hpo';

export type Scenario = 'rsi' | 'refine' | 'verify' | 'hpo';
// Ordered by how quickly a first-time user sees a result; the rough durations are what the user waits for.
const SCENARIOS: { id: Scenario; when: string; name: string; what: string; time: string; href: string }[] = [
  { id: 'refine', when: '有一个粗略想法', name: '方案完善', what: '结构化你的想法，在方案附近短预算进化。', time: '约 2 分钟', href: '#/refine' },
  { id: 'verify', when: '方案已经成熟', name: '仿真验证', what: '实现候选，和基线在同样预算下训练对比。', time: '约 10–40 分钟', href: '#/verify/new' },
  { id: 'hpo', when: '结构不变，只调训练配置', name: '超参寻优', what: '在可修改的训练配置范围内搜索超参数。', time: '每次试验一次训练', href: '#/hpo/new' },
  { id: 'rsi', when: '只有目标和约束', name: '自主研究', what: '调研、提方案、辩论评审，再逐轮进化。', time: '1 小时以上', href: '#/research' },
];
export function NewRun({ scenario = 'refine' }: { scenario?: Scenario }) {
  const t = useT();
  const { current } = useProjects();
  return <section>
    <div className="page-head"><div><h1>{t('新建运行')}</h1></div>
      <div className="actions"><a className="button" href="#/verify">{t('验证任务')}</a><a className="button" href="#/hpo">{t('调参任务')}</a></div></div>
    <div className="scenario-grid">{SCENARIOS.map((item) => <a key={item.id} href={item.href} className={`scenario-card${scenario === item.id ? ' selected' : ''}`} aria-current={scenario === item.id ? 'page' : undefined}>
      <strong title={`${t(item.when)} · ${t(item.what)}`}>{t(item.name)}</strong><span className="tag">{t(item.time)}</span>
    </a>)}</div>
    {current?.demo ? <div className="note note-warn">{t('演示项目（只读）：请切换到自己的项目再新建运行。')}</div> : !current?.connected && <div className="note note-warn">{t('此项目尚未连接研究执行环境。')} <a href="#/project/settings">{t('项目设置')} →</a></div>}
    {(current?.connected || (scenario === 'rsi' && !current?.demo)) && <div className="scenario-form" key={scenario}>{scenario === 'rsi' ? <ResearchForm key={current?.id} /> : scenario === 'refine' ? <Refine /> : scenario === 'verify' ? <VerifyNew /> : <HpoNew />}</div>}
  </section>;
}
