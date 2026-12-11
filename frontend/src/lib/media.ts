/**
 * 图片地址工具（报告页 / 战术简报页共用）。
 *
 * 后端落盘时固定写一对文件：`<uuid>.jpg` + `<uuid>_thumb.jpg`
 * （见 backend/app/core/images.py）。库里存的是相对路径（`uploads/xxx.jpg`）：
 * 直接拿去当列表缩略图，一张 1600px 的原图会顶掉整页加载预算——
 * 看台上用手机流量刷简报时这是实打实的代价。
 *
 * 安全约束（docs/15 的 A11）：库里的字段归队伍自己填，但万一有人把
 * `javascript:` / `data:` / 外链塞进图片路径，页面不能把它当 `<img src>` 直接用。
 * 所以这里只放行 `uploads/<...>` 站内相对路径，其余一律返回空串（img 不渲染）。
 */

/** 把原图路径换成缩略图路径；已经是缩略图或非 jpg 时原样返回。 */
export function thumbUrlOf(path: string): string {
  const trimmed = path.trim();
  if (!trimmed) return '';
  if (!isRelativeUploadPath(trimmed)) return '';
  if (trimmed.endsWith('_thumb.jpg')) return trimmed;
  if (!trimmed.toLowerCase().endsWith('.jpg')) return trimmed;
  return `${trimmed.slice(0, -4)}_thumb.jpg`;
}

/** 相对路径 → 可直接放进 `<img src>` 的站内地址；不安全的写法返回空串。 */
export function assetUrl(path: string | null | undefined): string {
  if (!path) return '';
  const trimmed = path.trim();
  if (!trimmed) return '';
  const relative = trimmed.replace(/^\/+/, '');
  if (!isRelativeUploadPath(relative)) return '';
  return `/${relative}`;
}

/**
 * 只接受 `uploads/...`：
 * - 有协议头（`http://`、`javascript:`、`data:`）→ 拒绝
 * - 协议相对地址（`//host/x`）→ 拒绝
 * - 其它目录（`/media/`、`../xx`）→ 拒绝
 */
function isRelativeUploadPath(path: string): boolean {
  if (/^[a-z][a-z0-9+.-]*:/i.test(path)) return false;
  if (path.startsWith('//')) return false;
  const relative = path.replace(/^\.?\//, '');
  return relative.startsWith('uploads/') && !relative.split('/').includes('..');
}
