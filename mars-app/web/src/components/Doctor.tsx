import { useEffect, useState } from 'react';
import { api, type DoctorReport } from '../api';
import { useT } from '../prefs';
import { ErrorNote, OperationProgress } from './ui';

const LABELS: Record<string, string> = { 'Python / dependencies': 'Python / 依赖', 'Model configuration': '模型配置',
  'System sandbox': '系统沙箱', 'Coding agent': '编码代理', 'Project / code / data': '项目 / 代码 / 数据', 'Project smoke': '评测冒烟',
  'Model strong': '强模型', 'Model fast': '快模型', 'Model coder': '编码模型', 'Model judge': '评审模型' };

export function Doctor() {
  const t = useT();
  const [report, setReport] = useState<DoctorReport | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const fix = (item: DoctorReport['checks'][number]) => item.name.startsWith('Model ') && item.name !== 'Model configuration'
    ? t('修正此角色连接后运行 {command}', { command: `mars models check --role ${item.name.slice(6)} --yes` }) : t(item.fix);
  useEffect(() => { api.doctorReport().then(setReport, (e: Error) => setError(e.message)); }, []);
  return <div className="card stack"><div className="section-head"><h2>{t('安装自检')}</h2>
    <button disabled={busy} onClick={async () => {
      setBusy(true); setError('');
      try { setReport(await api.doctorRun()); }
      catch (e) { setError((e as Error).message); }
      finally { setBusy(false); }
    }}>{t(busy ? '检查中…' : '运行自检')}</button></div>
    {error && <ErrorNote error={error} />}
    {busy && <OperationProgress title={t('安装自检')} stage="检查中…" />}
    {Boolean(report?.checked_at) && report && <><span>{new Date(report.checked_at * 1000).toLocaleString()}</span>
      <div className="table-wrap"><table><tbody>{report.checks.map((item) => <tr key={item.name}>
        <td>{item.label ? t(item.label) : LABELS[item.name] ? t(LABELS[item.name]) : t('模型 {role}', { role: item.name.replace('Model ', '') })}</td><td className={item.ok ? 'tone-good-text' : 'tone-bad-text'}>{t(item.ok ? '通过' : '失败')}</td>
        <td>{item.detail}{!item.ok && <div>{fix(item)}</div>}</td>
      </tr>)}</tbody></table></div></>}
  </div>;
}
