/**
 * 图片地址工具（报告页 / 战术简报页共用）。
 *
 * 后端落盘时固定写一对文件：`<uuid>.jpg` + `<uuid>_thumb.jpg`
 * （见 backend/app/core/images.py）。库里存的是相对路径（`uploads/xxx.jpg`）：
 * 直接拿去当列表缩略图，一张 1600px 的原图会顶掉整页加载预算——
 * 看台上用手机流量刷简报时这是实打实的代价。
 */

/** 把原图路径换成缩略图路径；已经是缩略图或非 jpg 时原样返回。 */
export function thumbUrlOf(path: string): string {
  const trimmed = path.trim();
  if (!trimmed) return '';
  if (/^https?:\/\//i.test(trimmed) || trimmed.startsWith('data:')) return trimmed;
  if (trimmed.endsWith('_thumb.jpg')) return trimmed;
  if (!trimmed.toLowerCase().endsWith('.jpg')) return trimmed;
  return `${trimmed.slice(0, -4)}_thumb.jpg`;
}

/** 相对路径 → 可直接放进 `<img src>` 的地址；绝对地址/data URI 不动。 */
export function assetUrl(path: string | null | undefined): string {
  if (!path) return '';
  const trimmed = path.trim();
  if (!trimmed) return '';
  if (/^https?:\/\//i.test(trimmed) || trimmed.startsWith('data:') || trimmed.startsWith('/')) {
    return trimmed;
  }
  return `/${trimmed.replace(/^\.?\//, '')}`;
}
