import { formatMetric } from '../format';
import { api, type Followup } from '../api';
import { useT } from '../prefs';

const metricNames = (experiment: Followup) => [...new Set((experiment.rows ?? []).filter(Boolean).flatMap((row) => Object.keys(row.metrics ?? {})))];

export function FollowupExperiments({ experiments, onSelect }: {
  experiments: Followup[]; onSelect: (route: string, iteration: number) => void;
}) {
  const t = useT();
  return <div className="stack">{experiments.map((experiment, i) => {
    const search = experiment.kind === 'search';
    const paired = experiment.kind === 'paired';
    const title = paired ? '独立配对复核' : search ? '超参对比' : '多种子复核';
    return <details className="card" key={`${experiment.kind}:${experiment.route}:${experiment.iteration}:${experiment.source?.file ?? i}`} open={i === 0}>
      <summary>{experiment.title?.trim() || <>{experiment.route} · {t('第 {k} 轮', { k: experiment.iteration })} · {t(title)}
        {experiment.dataset ? ` · ${experiment.dataset}` : ''}{experiment.epochs ? ` · ${experiment.epochs} epoch` : ''}{experiment.steps ? ` · ${t('{n} 步', { n: experiment.steps })}` : ''}</>}</summary>
      {!paired && <div className="actions" style={{ marginBlock: 12 }}>
        <button type="button" onClick={() => onSelect(experiment.route, experiment.iteration)}>{t('查看对应轮次')}</button>
      </div>}
      <div style={{ overflowX: 'auto' }}><table>
        <thead><tr>{[search ? '数据集' : '对象', search ? '参数' : '种子'].map((label) => <th key={label}>{t(label)}</th>)}
          {metricNames(experiment).map((m) => <th key={m}>{m}</th>)}
          {search && metricNames(experiment).map((m) => <th key={`b-${m}`}>{t('基线')} {m}</th>)}</tr></thead>
        <tbody>{(experiment.rows ?? []).filter(Boolean).map((row, j) => <tr key={j}>
          {search ? <><td>{row.dataset}</td><td className="mono small">{Object.entries(row.params ?? {}).map(([k, v]) => `${k}=${String(v)}`).join(' ')}</td></>
            : <><td>{t(row.role === 'baseline' ? '基线' : '候选')}</td><td>{typeof row.seed === 'string' ? t(row.seed) : row.seed}</td></>}
          {metricNames(experiment).map((m) => {
            const value = row.metrics?.[m];
            return <td key={m}>{paired && typeof value === 'number' ? Number(value.toPrecision(8)).toString() : formatMetric(value, m)}</td>;
          })}
          {search && metricNames(experiment).map((m) => <td key={`b-${m}`}>{formatMetric(row.baseline_metrics?.[m], m)}</td>)}
        </tr>)}</tbody>
      </table></div>
      {Boolean(experiment.files?.length) && <div className="actions">{experiment.files?.map(file =>
        <a key={file.artifact_id} href={api.artifactUrl(file.artifact_id)} target="_blank" rel="noreferrer">{file.title}</a>
      )}</div>}
      {(experiment.figures ?? []).map(figure => <figure key={figure.artifact_id}>
        <figcaption>{figure.title}</figcaption>
        <a href={api.artifactUrl(figure.artifact_id)} target="_blank" rel="noreferrer">
          <img className="artifact-image" loading="lazy" src={api.artifactUrl(figure.artifact_id)} alt={figure.title} />
        </a>
      </figure>)}
      <details className="small" style={{ marginTop: 12, overflowWrap: 'anywhere' }}><summary>{t('来源')}</summary>
        <p className="mono">{experiment.source?.file}</p>
        <p className="mono">SHA256 {experiment.source?.sha256}</p>
        <p className="mono">{t('代码版本')} {experiment.commit}</p>
      </details>
    </details>;
  })}</div>;
}
