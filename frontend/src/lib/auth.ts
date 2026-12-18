/**
 * 登录令牌（D-122）：口令换 1 小时有效的 Bearer 令牌，存在 localStorage。
 *
 * - 只存令牌与到期时间，**口令不落地**（LoginPage 成功后就清空输入框）。
 * - `AUTH_EVENT` 广播给 App 门禁：登录成功/过期/被撤销都会切换回登录页。
 */

const STORAGE_KEY = 'scouting.auth.v1';

export const AUTH_EVENT = 'scouting-auth-changed';

/** 队员身份（D-154）：用队员码登录时由服务端下发，公共口令登录时为 null。 */
export interface Identity {
  key: string;
  name: string;
}

export interface AuthState {
  token: string;
  expiresAt: number;
  member: Identity | null;
}

/** localStorage 不可用时的内存兜底（到过期为止，刷新页面即需重登）。 */
let memory: AuthState | null = null;

function notify(): void {
  window.dispatchEvent(new Event(AUTH_EVENT));
}

/** 读令牌；过期或格式坏了一律当未登录并就地清掉。 */
export function loadAuth(): AuthState | null {
  try {
    const raw = window.localStorage.getItem(STORAGE_KEY);
    if (!raw) return null;
    const parsed = JSON.parse(raw) as Partial<AuthState>;
    if (typeof parsed.token !== 'string' || !parsed.token || typeof parsed.expiresAt !== 'number') {
      window.localStorage.removeItem(STORAGE_KEY);
      return null;
    }
    // 提前 30 秒算过期，避免请求正好卡在令牌失效的边界上
    if (parsed.expiresAt <= Date.now() + 30_000) {
      window.localStorage.removeItem(STORAGE_KEY);
      return null;
    }
    const member =
      parsed.member && typeof parsed.member === 'object' && typeof parsed.member.name === 'string'
        ? { key: String(parsed.member.key ?? ''), name: parsed.member.name }
        : null;
    return { token: parsed.token, expiresAt: parsed.expiresAt, member };
  } catch {
    return null;
  }
}

export function saveAuth(token: string, expiresIn: number, member: Identity | null = null): void {
  const expiresAt = Date.now() + Math.max(60, expiresIn) * 1000;
  try {
    window.localStorage.setItem(STORAGE_KEY, JSON.stringify({ token, expiresAt, member }));
  } catch {
    // localStorage 被禁用（隐私模式）时退化为「本次会话内有效」：内存兜底
    memory = { token, expiresAt, member };
  }
  notify();
}

export function clearAuth(): void {
  memory = null;
  try {
    window.localStorage.removeItem(STORAGE_KEY);
  } catch {
    // 忽略
  }
  notify();
}

/** localStorage 不可用时的内存兜底。 */
export function isLoggedIn(): boolean {
  return loadAuth() !== null || (memory !== null && memory.expiresAt > Date.now() + 30_000);
}

export function authHeaders(): Record<string, string> {
  const auth = loadAuth() ?? memory;
  if (!auth || auth.expiresAt <= Date.now() + 30_000) return {};
  return { Authorization: `Bearer ${auth.token}` };
}

/** 当前令牌对应的队员身份；公共口令登录或未登录时为 null。 */
export function getAuthMember(): Identity | null {
  return loadAuth()?.member ?? null;
}

/** 当前登录身份是否是管理员（管理员账号的登录码 key 固定为 "admin"）。 */
export function isAdmin(): boolean {
  return getAuthMember()?.key === 'admin';
}

/** 当前登录身份是否是表单编辑（docs/03 §13.1：登录码 key 固定为 "editor"）。 */
export function isEditor(): boolean {
  return getAuthMember()?.key === 'editor';
}

/** 表单编辑器入口（/editor*）：仅 editor / admin 可进，普通队员与公共口令登录都不行。 */
export function isEditorOrAdmin(): boolean {
  const key = getAuthMember()?.key;
  return key === 'editor' || key === 'admin';
}
