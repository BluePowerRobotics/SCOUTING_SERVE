import { useCallback, useEffect, useState } from 'react';
import { getReportsConfig } from '../api/client';
import type { ReportsConfigResponse } from '../api/types';
import { toUserMessage } from '../lib/fields';

/**
 * 报告配置缓存（docs/03 §14.5 / docs/30 §6）：
 * - 编辑器首页/编辑页/预览页/同步页共用同一份 GET /api/config/reports 缓存，切页不重复请求；
 * - 外壳每 30 秒 + 回到前台 + 聚焦时强制刷新（force=true），report_ver 变化会通知所有订阅者；
 * - 编辑页草稿优先级高于缓存：缓存更新不会覆盖本地草稿。
 */
let cache: ReportsConfigResponse | null = null;
let reportsPromise: Promise<ReportsConfigResponse> | null = null;
/** 上一次实际发起请求的序号：后发请求的结果优先，防止慢响应覆盖新数据。 */
let requestSeq = 0;
const listeners = new Set<() => void>();

function notify() {
  for (const listener of [...listeners]) {
    try {
      listener();
    } catch {
      // 某个订阅者出错不影响其他页面
    }
  }
}

function isValidReportsResponse(response: unknown): response is ReportsConfigResponse {
  if (!response || typeof response !== 'object') return false;
  const reports = (response as { reports?: unknown }).reports;
  if (!reports || typeof reports !== 'object' || Array.isArray(reports)) return false;
  const overview = (reports as Record<string, unknown>).overview;
  const tactic = (reports as Record<string, unknown>).tactic;
  return Boolean(
    overview &&
      typeof overview === 'object' &&
      Array.isArray((overview as { columns?: unknown }).columns) &&
      tactic &&
      typeof tactic === 'object' &&
      Array.isArray((tactic as { blocks?: unknown }).blocks),
  );
}

function applyReportsResponse(response: ReportsConfigResponse): ReportsConfigResponse {
  const changed =
    cache === null ||
    cache.report_ver !== response.report_ver ||
    JSON.stringify(cache.reports) !== JSON.stringify(response.reports);
  if (!changed && cache) return cache;
  cache = response;
  notify();
  return response;
}

/** 当前缓存（尚未加载时为 null）。 */
export function getCachedReports(): ReportsConfigResponse | null {
  return cache;
}

/**
 * 拉取报告配置。force=true 强制重新请求；并发调用共用同一个在途请求。
 */
export function loadReports(force = false): Promise<ReportsConfigResponse> {
  if (!reportsPromise || force) {
    const seq = ++requestSeq;
    let pending: Promise<ReportsConfigResponse>;
    pending = getReportsConfig()
      .then((response) => {
        if (!isValidReportsResponse(response)) {
          throw new Error(
            '报告配置为空或格式不对，请联系管理员检查 backend/config/reports.json。',
          );
        }
        // 已有更新的请求发出：这次结果只作兜底，不覆盖新数据
        if (seq !== requestSeq) return cache ?? response;
        return applyReportsResponse(response);
      })
      .catch((error) => {
        if (reportsPromise === pending) reportsPromise = null;
        throw error;
      });
    reportsPromise = pending;
  }
  return reportsPromise;
}

interface ReportsState {
  data: ReportsConfigResponse | null;
  loading: boolean;
  error: string | null;
  reload: () => void;
}

export function useReports(): ReportsState {
  const [data, setData] = useState<ReportsConfigResponse | null>(() => cache);
  const [loading, setLoading] = useState<boolean>(() => cache === null);
  const [error, setError] = useState<string | null>(null);
  const [nonce, setNonce] = useState(0);

  useEffect(() => {
    let alive = true;
    const unsubscribe = subscribe(() => {
      if (alive && cache) setData(cache);
    });
    if (!cache) setLoading(true);
    setError(null);
    loadReports(nonce > 0)
      .then((response) => {
        if (!alive) return;
        setData(response);
        setError(null);
        setLoading(false);
      })
      .catch((err) => {
        if (!alive) return;
        setError(`报告配置加载失败：${toUserMessage(err)}`);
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

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}
