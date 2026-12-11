/**
 * 简报（docs/03 §10.6）里与 React 无关的纯函数：最近 5 场去重、场次标签、
 * 点集/路径形状兼容解析。
 *
 * 拆出来的唯一理由是可测：`_picks_of()` 曾经返回扁平对象而不是数组，
 * 这种形状差异必须能靠 node 断言复现，而不是等简报页打白才发现。
 */
import type { NormPoint, TacticPick } from '../api/types';

/** 把任意点集洗成 0–1 的 `[x, y][]`：非法项丢弃、越界夹紧。 */
export function sanitizePoints(points: unknown): NormPoint[] {
  if (!Array.isArray(points)) return [];
  const clean: NormPoint[] = [];
  for (const item of points) {
    if (!Array.isArray(item) || item.length < 2) continue;
    const x = Number(item[0]);
    const y = Number(item[1]);
    if (!Number.isFinite(x) || !Number.isFinite(y)) continue;
    clean.push([Math.min(1, Math.max(0, x)), Math.min(1, Math.max(0, y))]);
  }
  return clean;
}

export function numberOrNull(value: unknown): number | null {
  return typeof value === 'number' && Number.isFinite(value) ? value : null;
}

export function isYes(value: unknown): boolean {
  return value === true || value === 'true' || value === 'yes' || value === 1;
}

/**
 * §10.6 `picks[]` 只有「最近 5 场」，且后端已按时间倒序。
 * 这里再排一次纯属防御：旧数据可能没排序，排完稳定保持后端顺序。
 */
export function recentPicks(picks: TacticPick[] | undefined): TacticPick[] {
  if (!Array.isArray(picks)) return [];
  const seen = new Set<string>();
  const unique = picks.filter((pick) => {
    if (!pick || typeof pick !== 'object') return false;
    const key =
      typeof pick.response_id === 'number'
        ? `r${pick.response_id}`
        : `${pick.match_label ?? ''}\u0000${pick.created_at ?? ''}`;
    if (seen.has(key)) return false;
    seen.add(key);
    return true;
  });
  return unique
    .sort((a, b) => String(b.created_at ?? '').localeCompare(String(a.created_at ?? '')))
    .slice(0, 5);
}

export function pickLabel(pick: TacticPick, index: number): string {
  const label = typeof pick.match_label === 'string' ? pick.match_label.trim() : '';
  return label || `第 ${index + 1} 场`;
}

/**
 * 点集形状双向容错（docs/03 §10.6）：
 * - 契约：`[{points:[[x,y],…]}, …]`；
 * - 后端 `_picks_of()` 曾把单场点集包成扁平对象 `{points:[…]}`。
 * 两种都认——形状差异不该把简报页打白。
 */
export function dotSets(value: unknown): NormPoint[][] {
  const raw = Array.isArray(value) ? value : value ? [value] : [];
  const sets: NormPoint[][] = [];
  for (const item of raw) {
    const points = sanitizePoints((item as { points?: unknown } | null)?.points);
    if (points.length) sets.push(points);
  }
  return sets;
}

/** 路径点集与点集同形（`PathValue` = `{points:[[x,y],…]}`），直接复用。 */
export function pathSets(value: unknown): NormPoint[][] {
  return dotSets(value);
}

export function uniqueLabels(labels: string[]): string[] {
  return Array.from(new Set(labels));
}
