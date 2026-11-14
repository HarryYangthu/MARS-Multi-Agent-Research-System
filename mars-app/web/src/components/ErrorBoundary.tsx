import { Component, Fragment, useState, type ErrorInfo, type ReactNode } from 'react';
import { useT } from '../prefs';

function Failure({ error, retry }: { error: string; retry: () => void }) {
  const t = useT();
  const [copied, setCopied] = useState(false);
  const [copyError, setCopyError] = useState('');
  return <section className="card stack region-error" role="alert">
    <strong>{t('此区域加载出错')}</strong><button type="button" onClick={retry}>{t('重新加载')}</button>
    <details><summary>{t('错误详情')}</summary><pre className="code-block">{error}</pre>
      <button type="button" onClick={async () => { try { await navigator.clipboard.writeText(error); setCopied(true); } catch { setCopyError(t('复制失败')); } }}>{t(copied ? '已复制' : '复制')}</button>
      {copyError && <span>{copyError}</span>}</details>
  </section>;
}

/** Each retry remounts only this region, including its data subscriptions. */
export class ErrorBoundary extends Component<{ children: ReactNode; resetKey?: string }, { error: string; generation: number }> {
  state = { error: '', generation: 0 };
  static getDerivedStateFromError(error: unknown) { return { error: error instanceof Error ? error.stack || error.message : String(error) }; }
  componentDidCatch(_error: Error, info: ErrorInfo) { this.setState((state) => ({ error: state.error + (info.componentStack || '') })); }
  componentDidUpdate(previous: Readonly<{ resetKey?: string }>) {
    if (previous.resetKey !== this.props.resetKey && this.state.error) this.retry();
  }
  retry = () => this.setState((state) => ({ error: '', generation: state.generation + 1 }));
  render() { return this.state.error ? <Failure error={this.state.error} retry={this.retry} /> : <Fragment key={this.state.generation}>{this.props.children}</Fragment>; }
}
