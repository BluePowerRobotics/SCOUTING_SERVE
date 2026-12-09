import { useCallback, useEffect, useState } from 'react';
import { getMembers } from '../api/client';
import { toUserMessage } from '../lib/fields';

let membersPromise: Promise<string[]> | null = null;

export function loadMembers(force = false): Promise<string[]> {
  if (!membersPromise || force) {
    membersPromise = getMembers().catch((error) => {
      membersPromise = null;
      throw error;
    });
  }
  return membersPromise;
}

interface MembersState {
  members: string[];
  loading: boolean;
  error: string | null;
  reload: () => void;
}

/** 队员名单：App 内共享一次请求；失败时允许手动输入（MemberPicker 已处理）。 */
export function useMembers(): MembersState {
  const [members, setMembers] = useState<string[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [nonce, setNonce] = useState(0);

  useEffect(() => {
    let alive = true;
    setLoading(true);
    setError(null);
    loadMembers(nonce > 0)
      .then((names) => {
        if (!alive) return;
        setMembers(names);
        if (names.length === 0) {
          setError('队员名单是空的，请联系管理员检查 backend/config/members.json。');
        }
      })
      .catch((err) => {
        if (!alive) return;
        setMembers([]);
        setError(`队员名单加载失败：${toUserMessage(err)}。可以先直接输名字。`);
      })
      .finally(() => {
        if (alive) setLoading(false);
      });
    return () => {
      alive = false;
    };
  }, [nonce]);

  const reload = useCallback(() => setNonce((n) => n + 1), []);
  return { members, loading, error, reload };
}
