import vocabulary from '../../../mars-core/mars/vocabulary.json';
import type { Label } from './prefs';

const stages: Record<string, { zh: string; en: string; aliases: string[] }> = vocabulary.stages;
const aliases = Object.fromEntries(Object.values(stages).flatMap((entry) => entry.aliases.map((alias) => [alias.toLowerCase(), entry])));
const pattern = new RegExp(`(?<![A-Za-z0-9_/.])(?:${Object.keys(aliases).sort((a, b) => b.length - a.length).map((key) => key.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')).join('|')})(?![A-Za-z0-9_/])`, 'gi');
export function publicText(text: string, lang = typeof document === 'undefined' ? 'zh' : document.documentElement.lang): string {
  return String(text ?? '').split(/(\]\([^)]*\)|https?:\/\/[^\s<>]+)/).map((part, i) => i % 2 ? part : part.replace(pattern, (term) => aliases[term.toLowerCase()][lang.startsWith('en') ? 'en' : 'zh'])).join('');
}
export function stageLabel(key: string): Label { return stages[key] ?? aliases[key?.toLowerCase()] ?? publicText(key); }
export function userStopped(reason?: string | null): boolean { return reason === 'gate:stop' || reason === 'user_stop'; }
export const stageStatus = (status?: string) => ({ running: '进行中', completed: '完成', skipped: '已跳过', degraded: '已降级', unmodified: '已降级', unrevised: '已降级', interrupted: '已中断', failed: '失败' } as Record<string, string>)[status ?? ''] ?? '未开始';
