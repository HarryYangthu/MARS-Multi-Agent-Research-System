import { useT } from '../prefs';

// Both the live and the read-only viewers pass the recorded iteration. Older,
// non-patch runs have no tuning policy and should not inherit the current one.
type Row = Record<string, unknown>;
const dict = (v: unknown): Row => v && typeof v === 'object' && !Array.isArray(v) ? v as Row : {};
const rows = (v: unknown) => Array.isArray(v) ? v.map(dict) : [];
const present = (v: unknown) => Array.isArray(v) ? v.length > 0 :
  typeof v === 'object' ? Object.keys(dict(v)).length > 0 : v !== undefined && v !== null && v !== '';
const show = (v: unknown): string => Array.isArray(v) ? v.map(show).join(' · ') :
  v && typeof v === 'object' ? Object.entries(v).map(([k, val]) => k + ' = ' + show(val)).join(' · ') : String(v ?? '—');

export function TuningDetails({ record }: { record: Row }) {
  const t = useT();
  const impl = dict(record.implementation);
  const ctx = dict(impl.context);
  const fixed = dict(ctx.immutable);
  const options = dict(ctx.optimizable);
  const discovery = dict(ctx.discovery);
  const state = dict(ctx.training_state);
  const selected = dict(impl.selection);
  const feedback = dict(record.task).training_feedback;
  const choices = Object.entries(dict(options.choices));
  const planned = rows(options.planned);
  const attempts = rows(options.tried);
  const found = Object.entries(dict(discovery.variables));
  const rejected = Object.entries(dict(discovery.rejected));
  const training = rows(dict(dict(record.evidence).training).attempts);
  const phase: Record<string,string> = {
    implement: t({zh:'首次实现',en:'Implementation'}), repair:t({zh:'报错修复',en:'Repair'}),
    optimize:t({zh:'实测后调优',en:'Measured tuning'}),
  };
  if (!present(fixed) && !present(options) && !present(state) && !present(discovery) && !present(selected) && !present(feedback)) return null;
  const mode = (value: unknown) => value === 'after_probe' ? t({zh:'短测后生效',en:'After probe'})
    : value === 'full' || value === 'always' || value === 'all' ? t({zh:'全程生效',en:'Throughout'}) : show(value);
  const chosen = (r: Row) => show(r.variable) + (r.factor != null ? ' × ' + show(r.factor) : ' = ' + show(r.value));
  const test = (r: Row) => [r.commit && String(r.commit).slice(0,9),
    r.steps != null && t({zh:'{n} 步',en:'{n} steps'},{n:String(r.steps)}), r.stopped_at, r.metrics && show(r.metrics)].filter(Boolean).join(' · ');
  const pairs = (source: Row) => Object.entries(source).filter(([,v])=>present(v));
  return <section className="tuning-details">
    <h3>Step 2{ctx.mode ? ' · ' + (phase[String(ctx.mode)] ?? show(ctx.mode)) : ''}</h3>
    <dl className="kv">
      {present(selected) && <><dt>{t({zh:'本轮选择',en:'Selection'})}</dt>
        <dd>{chosen(selected)}{selected.phase ? ' · ' + mode(selected.phase) : ''}</dd></>}
      {typeof impl.ok === 'boolean' && <><dt>{t({zh:'改码检查',en:'Patch checks'})}</dt>
        <dd>{impl.ok ? t('通过') : t({zh:'未通过',en:'Failed'})}</dd></>}
      {present(impl.error) && <><dt>{t({zh:'未完成原因',en:'Reason'})}</dt><dd className="tone-warn-text">{show(impl.error)}</dd></>}
      {present(impl.reason) && <><dt>{t({zh:'选择依据',en:'Rationale'})}</dt><dd>{show(impl.reason)}</dd></>}
      {present(impl.expected) && <><dt>{t({zh:'预期变化',en:'Expected change'})}</dt><dd>{show(impl.expected)}</dd></>}
      {present(impl.changed_files) && <><dt>{t({zh:'改动文件',en:'Changed files'})}</dt><dd>{show(impl.changed_files)}</dd></>}
      {present(impl.training_overrides) && <><dt>{t({zh:'训练覆盖值',en:'Training overrides'})}</dt><dd>{show(impl.training_overrides)}</dd></>}
      {options.after_step != null && <><dt>{t({zh:'短测步数',en:'Probe steps'})}</dt><dd>{show(options.after_step)}</dd></>}
      {present(options.reference_result) && <><dt>{t({zh:'参考实测',en:'Reference measurement'})}</dt><dd>{test(dict(options.reference_result))}</dd></>}
      {choices.length > 0 && <><dt>{t({zh:'本轮可选',en:'Allowed options'})}</dt><dd>{choices.map(([key,v]) =>
        <div key={key}>{dict(v).variable ? chosen(dict(v)) : key}{dict(v).phase ? ' · ' + mode(dict(v).phase) : ''}</div>)}</dd></>}
      {present(options.override_keys) && <><dt>{t({zh:'可覆盖参数',en:'Override keys'})}</dt><dd>{show(options.override_keys)}</dd></>}
      {attempts.length > 0 && <><dt>{t({zh:'已试值与实测',en:'Prior attempts'})}</dt>
        <dd>{attempts.map((r,i) => <div key={i}>{chosen(r)} · {test(r) || '—'}</div>)}</dd></>}
    </dl>
    {planned.length > 0 && <details>
      <summary>{t({zh:'模型提出的变量',en:'Proposed variables'})} · {planned.length}</summary>
      {planned.map((v,i) => <div key={i}>{show(v.name)} · {mode(v.phase)} · {show(v.initial)} → {show(v.values)}
        <div className="small muted">{show(v.basis)}</div></div>)}
    </details>}
    {!!(found.length || rejected.length) && <details open>
      <summary>{t({zh:'自动发现与源码核验',en:'Discovery and source checks'})}</summary>
      {found.map(([key,v]) => <div key={key}>{key} · {mode(dict(v).phase)} · {show(dict(v).initial)} → {show(dict(v).values)}
        <div className="small muted">{show(dict(v).basis)}</div></div>)}
      {rejected.map(([key,v]) => <div key={key} className="tone-warn-text">{key} · {t({zh:'核验未通过',en:'Rejected'})} · {show(v)}</div>)}
    </details>}
    {pairs(fixed).length > 0 && <details><summary>{t({zh:'固定约束',en:'Fixed constraints'})}</summary>
      {pairs(fixed).map(([k,v]) => <div key={k}><strong>{k}</strong> · {show(v)}</div>)}</details>}
    {present(state) && <details><summary>{t({zh:'训练状态',en:'Training state'})}</summary>
      {Object.entries(state).map(([k,v]) => <div key={k}><strong>{k}</strong> · {show(v)}</div>)}</details>}
    {present(feedback) && <details><summary>{t({zh:'上轮反馈',en:'Previous feedback'})}</summary>
      <pre className="code-block">{JSON.stringify(feedback,null,2)}</pre></details>}
    {training.length > 0 && <details><summary>{t({zh:'本轮训练读数',en:'Iteration measurements'})}</summary>
      {training.map((r,i) => <div key={i}>{r.steps != null && t({zh:'{n} 步',en:'{n} steps'}, {n:String(r.steps)})}
        {Object.entries(dict(r.datasets)).map(([name,data]) => <div key={name}>{name} · {show(dict(data).metrics ?? dict(data).error)}</div>)}</div>)}</details>}
  </section>;
}
