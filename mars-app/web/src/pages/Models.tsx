import { formatNumber, formatDuration, formatPercent } from '../format';
import { useEffect, useRef, useState } from 'react';
import { api, type ModelCheck, type ModelRole, type ModelsView, type ProbeResult } from '../api';
import { ErrorNote } from '../components/ui';
import { useT } from '../prefs';
import { useConfirm } from '../components/Confirm';

type Tri = '' | 'true' | 'false';
type RoleForm = {
  provider: string; model: string; max_tokens: string; timeout: string; idle_timeout: string; concurrency: string;
  supports_images?: boolean; context_length: string; tier: 'auto' | 'strong' | 'weak'; stream: 'auto' | 'true' | 'false';
  json_mode: Tri; thinking: Tri; single_user: Tri; reasoning_effort: string; extra_body: string;
};
type ProviderForm = { name: string; api_base: string; api_key_env: string; vendor: string };
const tri = (v: unknown): Tri => (v === true ? 'true' : v === false ? 'false' : '');
const fromTri = (v: Tri): boolean | null => (v === 'true' ? true : v === 'false' ? false : null);
const str = (v: unknown) => (v === undefined || v === null ? '' : String(v));

export function toRoleForm(role: ModelRole): RoleForm {
  return {
    provider: str(role.provider), model: str(role.model), max_tokens: str(role.max_tokens), timeout: str(role.timeout),
    idle_timeout: str(role.idle_timeout), concurrency: str(role.concurrency), stream: tri(role.stream) || 'auto',
    supports_images: Boolean(role.supports_images), context_length: str(role.context_length), tier: role.tier ?? 'auto', json_mode: tri(role.json_mode),
    thinking: tri(role.thinking), single_user: tri(role.single_user), reasoning_effort: str(role.reasoning_effort),
    extra_body: role.extra_body ? JSON.stringify(role.extra_body, null, 2) : '',
  };
}

function toRole(form: RoleForm, name: string, t: ReturnType<typeof useT>): Record<string, unknown> {
  const int = (label: string, value: string) => {
    if (!value.trim()) return null;
    const n = Number(value);
    if (!Number.isInteger(n) || n <= 0) throw new Error(t('{name}：{label} 必须是正整数', { name, label }));
    return n;
  };
  let extra: Record<string, unknown> | null = null;
  if (form.extra_body.trim()) {
    try { extra = JSON.parse(form.extra_body); }
    catch { throw new Error(t('{name}：extra_body 不是合法的 JSON', { name })); }
    if (typeof extra !== 'object' || extra === null || Array.isArray(extra)) throw new Error(t('{name}：extra_body 必须是 JSON 对象', { name }));
  }
  return {
    provider: form.provider, model: form.model.trim(), max_tokens: int('max_tokens', form.max_tokens),
    timeout: int('timeout', form.timeout), idle_timeout: int('idle_timeout', form.idle_timeout),
    concurrency: int('concurrency', form.concurrency), context_length: int('context_length', form.context_length),
    supports_images: form.supports_images, tier: form.tier, stream: form.stream === 'auto' ? 'auto' : fromTri(form.stream), json_mode: fromTri(form.json_mode),
    single_user: fromTri(form.single_user), thinking: fromTri(form.thinking),
    reasoning_effort: form.reasoning_effort.trim() || null, extra_body: extra,
  };
}

function Probe({ label, result }: { label: string; result?: ProbeResult }) {
  const t = useT();
  if (!result) return null;
  return <tr><td>{label}</td><td className={result.ok ? 'tone-good-text' : 'tone-bad-text'}>{t(result.ok ? '可用' : '不可用')}</td>
    <td className="small">{result.error ?? (result.seconds === undefined ? '' : formatDuration(result.seconds, t))}</td></tr>;
}

function CheckReport({ check }: { check: ModelCheck }) {
  const t = useT();
  if (check.status === 'running') return <p className="muted small">{t(check.full ? '正在检查模型连接与调用能力…' : '正在测试连接…')}</p>;
  if (check.status === 'failed' || !check.report) return <ErrorNote error={check.error ?? t('没有产出报告')} />;
  const report = check.report;
  if (report.mode === 'ping') return <div className="check-report">
    <p className={report.ok ? 'tone-good-text' : 'tone-bad-text'}>{t(report.ok ? '已连通' : '未连通')}{report.ok && report.transport ? ` · ${t(report.transport === 'stream' ? '流式' : '非流式')} · ${formatDuration(report.seconds ?? 0, t)}` : ''}</p>
    {report.error && <ErrorNote error={report.error} />}
  </div>;
  const profile = report.profile;
  return <div className="check-report">
    <p className={check.passed ? 'tone-good-text' : 'tone-bad-text'}>{t(check.passed ? '角色调用验证通过' : '未通过')}</p>
    {report.error && <ErrorNote error={report.error} />}
    <table><tbody>
      {Object.entries(report.probes ?? {}).map(([mode, probes]) => <Probe key={mode} label={t(mode === 'stream' ? '流式' : '非流式')} result={probes?.text} />)}
      {Object.entries(report.probes ?? {}).map(([mode, probes]) => <Probe key={`${mode}-json`} label={`${t(mode === 'stream' ? '流式' : '非流式')} · JSON`} result={probes?.json} />)}
      {Object.entries(report.probes ?? {}).map(([mode, probes]) => <Probe key={`${mode}-tools`} label={`${t(mode === 'stream' ? '流式' : '非流式')} · ${t('工具调用')}`} result={probes?.tools} />)}
    </tbody></table>
    {profile && <dl className="kv">
      <dt>{t('上下文长度')}</dt><dd>{formatNumber(profile.context_length)}</dd>
      <dt>{t('JSON 成功')}</dt><dd>{profile.json_successes ?? 0}/5</dd>
      <dt>{t('首字时间')}</dt><dd>{profile.first_token_s == null ? '—' : formatDuration(profile.first_token_s, t)}</dd>
      <dt>{t('吞吐')}</dt><dd>{profile.tokens_per_second == null ? '—' : `${formatNumber(profile.tokens_per_second)} token/s`}</dd>
      <dt>{t('调用成功率')}</dt><dd>{formatPercent(profile.call_success_rate == null ? null : profile.call_success_rate * 100)}</dd>
      <dt>{t('思考输出')}</dt><dd>{t(profile.thinking_output ? '有' : '无')}</dd>
    </dl>}
  </div>;
}

export function Models() {
  const confirm = useConfirm();
  const t = useT();
  const [view, setView] = useState<ModelsView | null>(null);
  const [version, setVersion] = useState('');
  const [providers, setProviders] = useState<ProviderForm[]>([]);
  const [roles, setRoles] = useState<Record<string, RoleForm>>({});
  const [fallbacks, setFallbacks] = useState<Record<string, string>>({});
  const [windowMinutes, setWindowMinutes] = useState('30');
  const [keyInput, setKeyInput] = useState<Record<string, string>>({});
  const [checks, setChecks] = useState<Record<string, ModelCheck>>({});
  const [skipThinking, setSkipThinking] = useState<Record<string, boolean>>({});
  const [dirty, setDirty] = useState(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const [busy, setBusy] = useState(false);
  const polls = useRef<Record<string, number>>({});

  const load = (v: ModelsView) => {
    setView(v);
    setProviders(Object.entries(v.providers).map(([name, provider]) => ({ name, api_base: str(provider.api_base),
      api_key_env: str(provider.api_key_env), vendor: str(provider.vendor) })));
    setRoles(Object.fromEntries(Object.entries(v.roles).map(([name, role]) => [name, toRoleForm(role)])));
    setFallbacks(v.fallbacks);
    setWindowMinutes(str(v.retry_window_minutes ?? 30));
    setChecks(v.checks);
    setDirty(false);
  };

  useEffect(() => {
    api.health().then((health) => setVersion(health?.version ?? ''), () => {});
    api.models().then(load, (e: Error) => setError(e.message));
    const timers = polls.current;
    return () => Object.values(timers).forEach((timer) => window.clearInterval(timer));
  }, []);

  if (!view) return error ? <ErrorNote error={error} /> : <p className="muted">{t('正在读取模型配置…')}</p>;
  const readOnly = !view.editable;
  const touch = () => { setDirty(true); setNotice(''); };
  const updateRole = (name: string, change: Partial<RoleForm>) => { setRoles((rs) => ({ ...rs, [name]: { ...rs[name], ...change } })); touch(); };
  const updateProvider = (index: number, change: Partial<ProviderForm>) => { setProviders((ps) => ps.map((p, i) => (i === index ? { ...p, ...change } : p))); touch(); };
  const addJudge = () => {
    let provider = 'judge';
    while (providers.some((p) => p.name === provider)) provider += '_';
    setProviders((ps) => [...ps, { name: provider, api_base: '', api_key_env: 'MARS_JUDGE_API_KEY', vendor: '' }]);
    setRoles((rs) => ({ ...rs, judge: toRoleForm({ provider, model: '', max_tokens: 8000, timeout: 900 }) }));
    touch();
  };

  const save = async () => {
    setError('');
    try {
      const minutes = Number(windowMinutes);
      if (!windowMinutes.trim() || !Number.isFinite(minutes) || minutes < 0) throw new Error(t('重试时间窗必须是非负数'));
      const body = {
        providers: Object.fromEntries(providers.map((p) => [p.name, { api_base: p.api_base.trim(), api_key_env: p.api_key_env.trim(), vendor: p.vendor.trim() }])),
        roles: Object.fromEntries(Object.entries(roles).map(([name, form]) => [name, toRole(form, name, t)])),
        fallbacks: Object.fromEntries(Object.entries(fallbacks).filter(([, value]) => value)), retry_window_minutes: minutes,
      };
      if (!(await confirm(t('保存到 {p}？', { p: view.path })))) return;
      setBusy(true);
      let saved = await api.modelsSave(body);
      for (const provider of providers) {
        const value = keyInput[provider.api_key_env];
        if (value) saved = { ...saved, keys: (await api.modelsKey(provider.api_key_env, value)).keys };
      }
      setKeyInput({}); load(saved); setNotice(t('已保存'));
    } catch (e) { setError((e as Error).message); }
    finally { setBusy(false); }
  };

  const check = async (role: string, full = false) => {
    if (dirty) { setError(t('请先保存当前的地址、模型和 Key，再测试连接。')); return; }
    setError('');
    try {
      const { id } = await api.modelsCheck(role, Boolean(skipThinking[role]), full);
      let result = await api.modelsCheckStatus(id);
      setChecks((c) => ({ ...c, [role]: result }));
      while (result.status === 'running') {
        await new Promise<void>((resolve) => { polls.current[role] = window.setTimeout(resolve, full ? 3000 : 500); });
        result = await api.modelsCheckStatus(id);
        setChecks((c) => ({ ...c, [role]: result }));
      }
      setView(await api.models());
    } catch (e) { setError((e as Error).message); }
  };

  return <section>
    <div className="page-head">
      <div><h1>{t('模型连接')}</h1><p className="muted small mono">{view.path}{readOnly ? t('（只读）') : ''}</p></div>
      {!readOnly && <div className="actions">
        <button disabled={busy || Object.values(checks).some((c) => c.status === 'running')} onClick={async () => {
          if (dirty) { setError(t('请先保存当前的地址、模型和 Key，再测试连接。')); return; }
          setBusy(true);
          try { for (const role of Object.keys(roles)) await check(role); }
          finally { setBusy(false); }
        }}>{t('测试全部连接')}</button>
        {!roles.judge && <button onClick={addJudge}>{t('添加评审模型')}</button>}
        <button className="primary" disabled={busy || !dirty} onClick={save}>{t(busy ? '正在保存…' : '保存配置')}</button>
      </div>}
    </div>
    {version && <span className="small muted">{t('当前版本')} · {version}</span>}
    {view.same_vendor && <div className="alert alert-warn">{t('评审与提案为同一厂商')}</div>}
    {(view.error || error) && <ErrorNote error={error || view.error!} />}
    {notice && <div className="alert alert-info">{notice}</div>}
    {Object.entries(roles).map(([name, form]) => {
      const index = providers.findIndex((p) => p.name === form.provider);
      const provider = providers[index];
      const key = provider?.api_key_env ?? '';
      const profile = view.profiles?.[name];
      const tier = form.tier === 'auto' ? profile?.automatic_tier : form.tier;
      return <div key={name} className="card">
        <div className="run-card-head"><h2>{name === 'coder' ? 'coding' : name}</h2>
          <span>{tier ? t(tier === 'strong' ? '强档' : '弱档') : t('档位未测')}</span>
          {name === 'judge' && !readOnly && <button onClick={() => {
            setRoles((rs) => Object.fromEntries(Object.entries(rs).filter(([role]) => role !== 'judge')));
            setFallbacks((fs) => Object.fromEntries(Object.entries(fs).filter(([from, to]) => from !== 'judge' && to !== 'judge')));
            touch();
          }}>{t('移除')}</button>}
        </div>
        {profile?.available === false && <ErrorNote error={profile.error ?? t('不可用')} />}
        <div className="form role-form"><div className="form-row">
          <label>{t('服务地址')}<input className="mono" value={provider?.api_base ?? ''} disabled={readOnly} onChange={(e) => updateProvider(index, { api_base: e.target.value })} /></label>
          <label>{t('模型 ID（区分大小写）')}<input className="mono" list={`models-${name}`} value={form.model} disabled={readOnly} onChange={(e) => updateRole(name, { model: e.target.value })} />
            <datalist id={`models-${name}`}>{(view.providers[view.roles[name]?.provider ?? '']?.models ?? []).map((model) => <option key={model} value={model} />)}</datalist></label>
          <label>API Key<div className="key-row"><input type="password" autoComplete="off" placeholder={t(view.keys[key]?.set ? '已保存；填写新 Key 可替换' : '填写此角色的 Key')}
            value={keyInput[key] ?? ''} disabled={readOnly} onChange={(e) => { setKeyInput((k) => ({ ...k, [key]: e.target.value })); touch(); }} />
            <span className="badge">{t(view.keys[key]?.set ? '已设置' : '未设置')}</span></div></label>
        </div><div className="form-row">
          <label>{t('流式')}<select value={form.stream} disabled={readOnly} onChange={(e) => updateRole(name, { stream: e.target.value as RoleForm['stream'] })}>
            <option value="auto">{t('自动')}</option><option value="true">{t('流式')}</option><option value="false">{t('非流式')}</option></select></label>
          <label className="inline"><input type="checkbox" checked={form.supports_images ?? false} disabled={readOnly} onChange={(e) => updateRole(name, { supports_images: e.target.checked })} />{t('支持图像输入')}</label>
          <label>{t('能力档位')}<select value={form.tier} disabled={readOnly} onChange={(e) => updateRole(name, { tier: e.target.value as RoleForm['tier'] })}>
            <option value="auto">{t('自动')}</option><option value="strong">{t('强档')}</option><option value="weak">{t('弱档')}</option></select></label>
          <label>{t('上下文长度')}<input type="number" min={1} placeholder={str(profile?.context_length)} value={form.context_length} disabled={readOnly} onChange={(e) => updateRole(name, { context_length: e.target.value })} /></label>
          <label>{t('厂商')}<input value={provider?.vendor ?? ''} disabled={readOnly} onChange={(e) => updateProvider(index, { vendor: e.target.value })} /></label>
        </div><details><summary>{t('高级参数')}</summary><div className="form-row">
          {(['max_tokens', 'timeout', 'idle_timeout', 'concurrency'] as const).map((field) => <label key={field}>{field}<input type="number" min={1} value={form[field]} disabled={readOnly} onChange={(e) => updateRole(name, { [field]: e.target.value })} /></label>)}
        </div><div className="form-row">
          {(['json_mode', 'thinking', 'single_user'] as const).map((field) => <label key={field}>{field}<select value={form[field]} disabled={readOnly} onChange={(e) => updateRole(name, { [field]: e.target.value })}>
            <option value="">{t('不设置')}</option><option value="true">true</option><option value="false">false</option></select></label>)}
          <label>reasoning_effort<input value={form.reasoning_effort} disabled={readOnly} onChange={(e) => updateRole(name, { reasoning_effort: e.target.value })} /></label>
        </div><label>extra_body<textarea className="mono" rows={3} value={form.extra_body} disabled={readOnly} onChange={(e) => updateRole(name, { extra_body: e.target.value })} /></label></details></div>
        <div className="approval-foot">
          <button className="primary" disabled={!view.check_available || checks[name]?.status === 'running'} onClick={() => check(name)}>{checks[name]?.status === 'running' ? t('检查中…') : t('测试 {role} 连接', { role: name })}</button>
          <details><summary>{t('完整体检')}</summary><label className="inline"><input type="checkbox" checked={!skipThinking[name]} onChange={(e) => setSkipThinking((s) => ({ ...s, [name]: !e.target.checked }))} />{t('思考开关探测')}</label>
            <button disabled={!view.check_available || checks[name]?.status === 'running'} onClick={() => check(name, true)}>{t('开始完整体检')}</button></details></div>
        {checks[name] && <CheckReport check={checks[name]} />}
      </div>;
    })}
    <div className="card"><h2>{t('降级与重试')}</h2><div className="form-row">
      {Object.keys(roles).map((name) => <label key={name}>{name} {t('失败后降级到')}<select value={fallbacks[name] ?? ''} disabled={readOnly} onChange={(e) => { setFallbacks((f) => ({ ...f, [name]: e.target.value })); touch(); }}>
        <option value="">{t('不降级')}</option>{Object.keys(roles).filter((role) => role !== name).map((role) => <option key={role} value={role}>{role}</option>)}</select></label>)}
      <label>{t('重试时间窗（分钟）')}<input type="number" min={0} value={windowMinutes} disabled={readOnly} onChange={(e) => { setWindowMinutes(e.target.value); touch(); }} /></label>
    </div></div>
  </section>;
}
