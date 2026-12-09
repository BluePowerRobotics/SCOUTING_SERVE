import { useCallback, useEffect, useState } from 'react';
import { getForms } from '../api/client';
import type { FormsResponse } from '../api/types';
import { toUserMessage } from '../lib/fields';

/**
 * 表单配置在 App 生命周期内只拉一次（现场弱网，切页不重复请求）。
 * 失败时清空缓存，页面上的「重试」会重新请求。
 */
let formsPromise: Promise<FormsResponse> | null = null;

export function loadForms(force = false): Promise<FormsResponse> {
  if (!formsPromise || force) {
    formsPromise = getForms().catch((error) => {
      formsPromise = null;
      throw error;
    });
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
  const [data, setData] = useState<FormsResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [nonce, setNonce] = useState(0);

  useEffect(() => {
    let alive = true;
    setLoading(true);
    setError(null);
    loadForms(nonce > 0)
      .then((response) => {
        if (!alive) return;
        if (!response || typeof response !== 'object' || !response.forms) {
          setError('表单配置为空或格式不对，请联系管理员检查 backend/config/forms.json。');
          setData(null);
          return;
        }
        setData(response);
      })
      .catch((err) => {
        if (alive) setError(`表单配置加载失败：${toUserMessage(err)}`);
      })
      .finally(() => {
        if (alive) setLoading(false);
      });
    return () => {
      alive = false;
    };
  }, [nonce]);

  const reload = useCallback(() => setNonce((n) => n + 1), []);
  return { data, loading, error, reload };
}
