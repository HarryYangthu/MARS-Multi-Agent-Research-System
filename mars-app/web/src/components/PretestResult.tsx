import type { Pretest } from '../api';
import { useT } from '../prefs';
import { num } from './ui';

export function pretestLabel(test?: Pretest | null) {
  return test?.status === 'passed' ? '小测通过' : test?.status === 'repaired' ? '修复后通过' : test ? '小测未过' : '—';
}

export function PretestResult({ test }: { test?: Pretest | null }) {
  const t = useT();
  return <span className={test ? test.passed ? 'tone-good-text' : 'tone-bad-text' : undefined}>
    {t(pretestLabel(test))}{typeof test?.improvement === 'number' && ` · ${num(test.improvement)}`}
  </span>;
}
