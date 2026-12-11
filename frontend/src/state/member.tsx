import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useState,
  type ReactNode,
} from 'react';
import { AUTH_EVENT, getAuthMember } from '../lib/auth';

const STORAGE_KEY = 'scouting.member.v1';

function readStoredMember(): string {
  try {
    return window.localStorage.getItem(STORAGE_KEY) ?? '';
  } catch {
    return '';
  }
}

function storeMember(name: string) {
  try {
    if (name) window.localStorage.setItem(STORAGE_KEY, name);
    else window.localStorage.removeItem(STORAGE_KEY);
  } catch {
    // 隐私模式下 localStorage 可能不可写：不阻塞现场使用
  }
}

interface MemberContextValue {
  member: string;
  /** 身份由登录码固定（D-154）时为 true：页面不能再改「我是」。 */
  fixed: boolean;
  setMember: (name: string) => void;
}

const MemberContext = createContext<MemberContextValue>({
  member: '',
  fixed: false,
  setMember: () => undefined,
});

export function MemberProvider({ children }: { children: ReactNode }) {
  const [member, setMemberState] = useState<string>(() => getAuthMember()?.name ?? readStoredMember());

  // 登录身份是一等事实（D-154）：有码就跟着令牌走，没码才回到"选名字"。
  useEffect(() => {
    const sync = () => {
      const identity = getAuthMember();
      setMemberState(identity ? identity.name : readStoredMember());
    };
    window.addEventListener(AUTH_EVENT, sync);
    return () => window.removeEventListener(AUTH_EVENT, sync);
  }, []);

  const setMember = useCallback((name: string) => {
    // 登录码已经确定身份后，不允许在页面上改（服务端本来也会强制提交人）
    if (getAuthMember()) return;
    const trimmed = name.trim();
    setMemberState(trimmed);
    storeMember(trimmed);
  }, []);

  const fixed = getAuthMember() !== null;
  const value = useMemo(() => ({ member, fixed, setMember }), [member, fixed, setMember]);
  return <MemberContext.Provider value={value}>{children}</MemberContext.Provider>;
}

export function useMember(): MemberContextValue {
  return useContext(MemberContext);
}
