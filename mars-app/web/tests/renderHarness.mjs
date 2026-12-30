import { createRequire } from 'node:module';
import { readFileSync, existsSync } from 'node:fs';
import { dirname, resolve } from 'node:path';
import vm from 'node:vm';
import ts from 'typescript';
import * as React from 'react';
import ReactMarkdown from 'react-markdown';
import remarkGfm from 'remark-gfm';
import { renderToStaticMarkup } from 'react-dom/server';
const require = createRequire(import.meta.url);
export function harness({ lang = 'zh', api = {}, workbench = {}, reports = {}, current = {}, notifications = {}, markdown = ReactMarkdown, remark = remarkGfm, transport, projects = [], group = null, datasets = [], research, localValues = {}, clipboard = { writeText: async () => {} }, confirm = async () => true } = {}) {
  const cache = new Map(), states = [], deps = [], effects = [], cleanups = [], listeners = new Map();
  let cursor = 0, rendering = false;
  const initial = (v) => typeof v === 'function' ? v() : v;
  const hooks = { ...React,
    useState(v) { if (!rendering) return [initial(v), () => {}]; const i = cursor++; if (!(i in states)) states[i] = initial(v);
      return [states[i], (value) => { states[i] = typeof value === 'function' ? value(states[i]) : value; }]; },
    useRef(v) { return hooks.useState({ current: v })[0]; }, useMemo(fn, next) { if (!rendering) return fn(); const i = cursor++;
      if (!deps[i] || !next || next.some((value, j) => value !== deps[i][j])) { deps[i] = next; states[i] = fn(); }
      return states[i]; },
    useCallback(fn, next) { if (!rendering) return fn; const i = cursor++;
      if (!deps[i] || !next || next.some((value, j) => value !== deps[i][j])) { deps[i] = next; states[i] = fn; }
      return states[i]; },
    useContext(context) { return context._currentValue; },
    useEffect(fn, next) { if (!rendering) return; const i = cursor++;
      if (!next || !deps[i] || next.some((value, j) => value !== deps[i][j])) { deps[i] = next; effects.push(() => { cleanups[i]?.(); cleanups[i] = fn(); }); } },
  };
  const load = (path) => {
    if (!existsSync(path)) path = existsSync(path + '.tsx') ? path + '.tsx' : path + '.ts';
    if (path.endsWith('.json')) return { __esModule: true, default: JSON.parse(readFileSync(path, 'utf8')) };
    if (cache.has(path)) return cache.get(path);
    const exports = {}; cache.set(path, exports);
    const code = ts.transpileModule(readFileSync(path, 'utf8').replaceAll('import.meta.env.DEV', 'false'), { compilerOptions: {
      module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX, target: ts.ScriptTarget.ES2022,
    } }).outputText;
    const env = loadEnv();
    vm.runInNewContext(code, { exports, require: (name) => {
      if (name === 'react') return hooks;
      if (/\/prefs$/.test(name)) return { useT: () => t, usePrefs: () => ({ lang, theme: 'light', setLang() {}, setTheme() {} }) };
      if (transport && /\/(api|workbench|commandClient)$/.test(name)) return load(resolve('src', name.split('/').at(-1) + '.ts'));
      if (/\/projects$/.test(name)) {
        const actual = () => load(resolve('src/projects.tsx'));
        return {
          useProjects: () => ({ current: { id: 'copy', connected: true, ...current }, projects, group, datasets, research, defaultParent: '', reload: async () => {}, select() {}, saveGroup() {} }),
          readLocal: (key, fallback) => localValues[key] ?? fallback,
          writeLocal(key, value) { localValues[key] = value; },
          markSeen() {}, visitKey: () => '',
          projectIdentity: p => actual().projectIdentity(p),
          projectPageHref: (hash, id) => actual().projectPageHref(hash, id),
          overviewHash: hash => actual().overviewHash(hash),
          linkedProjectGroup: hash => actual().linkedProjectGroup(hash),
          groupHref: value => actual().groupHref(value),
        };
      }
      if (/\/api$/.test(name)) return { api: { jobs: async () => ({ tasks: [] }), discussionCurrent: async () => null, ...api }, studyHref: (run) => load(resolve('src/api.ts')).studyHref(run), projectUrl: (s) => s, setApiProject: () => {}, request: api.request ?? (async (path) => {
        if (path === '/api/dashboard') {
          const tasks = (await api.jobs?.())?.tasks ?? [];
          return { active: tasks.filter((task) => ['running', 'waiting_model'].includes(task.state)),
            recent: tasks.filter((task) => task.state === 'completed' && ['research', 'refine', 'verify', 'batch', 'hpo'].includes(task.kind)), baseline_progress: [] };
        }
        if (path === '/api/project/readiness') return { ready: true, checks: [], problems: [], baseline: [] };
        if (path === '/api/datasets') return ((await api.declaration?.())?.datasets ?? []).map((name) => ({ name, data: name }));
        if (path.startsWith('/api/activity/')) return [];
        throw new Error('Unmocked request ' + path);
      }) };
      if (/\/workbench$/.test(name)) return { workbench: { presets: async () => [], memoryQuery: async () => ({ items: [], total: 0, offset: 0, limit: 24, next_offset: null }), memoryRead: async () => ({ items: [], total: 0, offset: 0, limit: 24, next_offset: null }), ...workbench } };
      if (/\/commandClient$/.test(name)) return { reports, commands: api.commands ?? {} };
      if (/\/activity$/.test(name)) return { useInbox: () => ({ items: [], dismiss() {} }), markSeen() {}, needsAttention: () => false };
      if (/\/notify$/.test(name)) return { useAlertNotifications() {}, useNotificationPermission: () => ({ permission: 'denied', canRequest: true, request() {}, ...notifications }) };
      if (/\/ExecutionEnvironment$/.test(name)) return { useExecutionEnvironment: () => ({ ready: true, environment: 'local', options: [] }), ExecutionEnvironmentPicker: () => null };
      if (/\/Confirm$/.test(name)) return { useConfirm: () => confirm };
      if (name === 'react-markdown') return { __esModule: true, default: markdown };
      if (name === 'remark-gfm') return { __esModule: true, default: remark };
      if (name.endsWith('.css')) return {};
      if (name.startsWith('.')) return load(resolve(dirname(path), name));
      return require(name);
    }, ...env });
    return exports;
  };
  const en = load(resolve('src/en.ts')).EN;
  const t = (key, params = {}) => {
    const value = typeof key === 'object' ? key[lang] : lang === 'en' ? en[key] ?? key : key;
    return String(value ?? '—').replace(/\{(\w+)\}/g, (_, name) => params[name] ?? '—');
  };
  function loadEnv() {
    const storage = { getItem: () => null, setItem() {} };
    const win = { location: { hash: '' }, localStorage: storage, innerWidth: 1600, setInterval: () => 1, clearInterval() {}, setTimeout: () => 1, clearTimeout() {}, addEventListener(type, fn) { if (!listeners.has(type)) listeners.set(type, new Set()); listeners.get(type).add(fn); }, removeEventListener(type, fn) { listeners.get(type)?.delete(fn); } };
    return { fetch: transport, Headers, window: win, location: win.location, localStorage: storage, innerWidth: 1600, navigator: { clipboard },
      matchMedia: () => ({ matches: false, addEventListener() {}, removeEventListener() {} }),
      setInterval: () => 1, clearInterval() {}, setTimeout, clearTimeout, URLSearchParams, EventSource: class { close() {} },
      console, document: { documentElement: { lang } } };
  }
  return { load: (path) => load(resolve('src', path)), t, fireWindow: (type, event = {}) => listeners.get(type)?.forEach((fn) => fn(event)), listenerCount: () => [...listeners.values()].reduce((sum, value) => sum + value.size, 0),
    async mount(component, props = {}) {
      let tree;
      const draw = () => { cursor = 0; rendering = true; tree = component(props); rendering = false; return tree; };
      draw();
      for (let i = 0; i < 5; i++) { effects.splice(0).forEach((fn) => fn()); await new Promise(setImmediate); draw(); }
      return { get tree() { return tree; }, unmount() { cleanups.forEach((fn) => fn?.()); }, html: () => renderToStaticMarkup(tree), async update(next = props) { props = next; draw(); effects.splice(0).forEach((fn) => fn()); await new Promise(setImmediate); draw(); return tree; } };
    },
  };
}
export const nodes = (node) => !node || typeof node !== 'object' ? [] : [node, ...[node.props?.children].flat(Infinity).flatMap(nodes)];
export function visibleText(html) {
  const details = [], parts = [];
  for (const token of html.match(/<[^>]+>|[^<]+/g) ?? []) {
    if (/^<details\b/.test(token)) details.push({ open: /\bopen(?:=|\s|>)/.test(token), summary: false });
    else if (/^<\/details/.test(token)) details.pop();
    else if (/^<summary\b/.test(token) && details.length) details.at(-1).summary = true;
    else if (/^<\/summary/.test(token) && details.length) details.at(-1).summary = false;
    else if (!token.startsWith('<') && details.every((item) => item.open || item.summary)) parts.push(token);
  }
  return parts.join(' ').replace(/\s+/g, ' ');
}
