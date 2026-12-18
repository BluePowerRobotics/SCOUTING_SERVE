import { useCallback, useEffect, useState, useSyncExternalStore } from 'react';
import { getForms } from '../api/client';
import type { FormDef, FormsResponse } from '../api/types';
import { toUserMessage } from '../lib/fields';
import { formSig } from '../lib/draft';

/**
 * 表单配置缓存 + 热更新（docs/29 §5.2 / docs/03 §13.8）。
 *
 * - 现场弱网：切页不重复请求（缓存命中时直接返回）；失败时清掉在途请求，页面「重试」会重新请求。
 * - 登录后的外壳定时/回到前台/聚焦刷新（force=true）：每张表按 fields 的稳定签名 formSig 比较，
 *   **只有签名变化的表**才替换缓存并让 `useFormRevision` 自增（填表页据此重挂载为新表单）；
 *   config_ver 变化但 fields 签名未变（如 my_team_keys 改动）只更新版本号，不作废草稿、不重置页面。
 * - 保留 loadForms(force) 与 useForms().reload 的既有用法。
 */
let cache: FormsResponse | null = null;
let cacheSigs: Record<string, string> = {};
let formsPromise: Promise<FormsResponse> | null = null;
/** 每张表 fields 签名变化次数（单调递增，用作填表页的 React key）。 */
const revisions: Record<string, number> = {};
/** 上一次实际发起请求的序号：后发请求的结果优先，防止慢响应覆盖新数据。 */
let requestSeq = 0;
const listeners = new Set<() => void>();

function notify() {
  for (const listener of [...listeners]) {
    try {
      listener();
    } catch {
      // 某个订阅者出错不影响其他页面收到更新
    }
  }
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

function isValidFormsResponse(response: unknown): response is FormsResponse {
  if (!response || typeof response !== 'object') return false;
  const forms = (response as { forms?: unknown }).forms;
  return Boolean(forms && typeof forms === 'object' && !Array.isArray(forms));
}

/**
 * 把新拉到的配置合并进缓存：签名未变的表保留旧 FormDef 引用（依赖它的组件不重置），
 * 签名变化的表替换并自增 revision。返回合并后的缓存。
 */
function applyFormsResponse(response: FormsResponse): FormsResponse {
  const previous = cache;
  const previousForms: Record<string, FormDef> = previous?.forms ?? {};
  const nextForms: Record<string, FormDef> = {};
  const nextSigs: Record<string, string> = {};
  const nextTypes = new Set<string>();
  let replacedTable = false;

  for (const [formType, formDef] of Object.entries(response.forms)) {
    nextTypes.add(formType);
    const sig = formSig(Array.isArray(formDef?.fields) ? formDef.fields : []);
    nextSigs[formType] = sig;
    const previousDef = previousForms[formType];
    const previousSig = cacheSigs[formType];
    if (previousDef && previousSig !== undefined && previousSig === sig) {
      // 签名没变：保留旧对象，页面不重挂载
      nextForms[formType] = previousDef;
    } else {
      nextForms[formType] = formDef;
      replacedTable = true;
      if (previousDef && previousSig !== undefined && previousSig !== sig) {
        revisions[formType] = (revisions[formType] ?? 0) + 1;
      }
    }
  }
  let removedTable = false;
  for (const formType of Object.keys(previousForms)) {
    if (!nextTypes.has(formType)) removedTable = true;
  }

  const changed =
    previous === null ||
    previous.config_ver !== response.config_ver ||
    replacedTable ||
    removedTable;
  if (!changed && previous) return previous;

  const next: FormsResponse = { ...response, forms: nextForms };
  cache = next;
  cacheSigs = nextSigs;
  notify();
  return next;
}

/**
 * 拉取表单配置。force=true 强制重新请求；并发调用共用同一个在途请求。
 * 之前已有缓存时，签名未变的表继续沿用缓存里的对象。
 */
export function loadForms(force = false): Promise<FormsResponse> {
  if (!formsPromise || force) {
    const seq = ++requestSeq;
    let pending: Promise<FormsResponse>;
    pending = getForms()
      .then((response) => {
        if (!isValidFormsResponse(response)) {
          throw new Error('表单配置为空或格式不对，请联系管理员检查 backend/config/forms.json。');
        }
        // 已有更新的请求发出：这次结果只作兜底，不覆盖新数据
        if (seq !== requestSeq) return cache ?? response;
        return applyFormsResponse(response);
      })
      .catch((error) => {
        if (formsPromise === pending) formsPromise = null;
        throw error;
      });
    formsPromise = pending;
  }
  return formsPromise;
}

interface FormsState {
  data: FormsResponse | null;
  loading: boolean;
  error: string | null;
  reload: () => void;
}

export function useForms(): FormsState {
  const [data, setData] = useState<FormsResponse | null>(() => cache);
  const [loading, setLoading] = useState<boolean>(() => cache === null);
  const [error, setError] = useState<string | null>(null);
  const [nonce, setNonce] = useState(0);

  useEffect(() => {
    let alive = true;
    // 热更新（外壳定时刷新/其他页面 reload）把新缓存推给本组件
    const unsubscribe = subscribe(() => {
      if (alive && cache) setData(cache);
    });
    if (!cache) setLoading(true);
    setError(null);
    loadForms(nonce > 0)
      .then((response) => {
        if (!alive) return;
        setData(response);
        setError(null);
        setLoading(false);
      })
      .catch((err) => {
        if (!alive) return;
        setError(`表单配置加载失败：${toUserMessage(err)}`);
        setLoading(false);
      });
    return () => {
      alive = false;
      unsubscribe();
    };
  }, [nonce]);

  const reload = useCallback(() => setNonce((n) => n + 1), []);
  return { data, loading, error, reload };
}

/**
 * 该表 fields 签名变化次数；填表页把它放进 React key，签名变化时整页重挂载为新表单，
 * 签名未变的另一张表不受影响。
 */
export function useFormRevision(formType: string): number {
  return useSyncExternalStore(
    subscribe,
    () => revisions[formType] ?? 0,
    () => 0,
  );
}
