import {
  createContext,
  useCallback,
  useContext,
  useMemo,
  useState,
  type ReactNode,
} from 'react';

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
  setMember: (name: string) => void;
}

const MemberContext = createContext<MemberContextValue>({
  member: '',
  setMember: () => undefined,
});

export function MemberProvider({ children }: { children: ReactNode }) {
  const [member, setMemberState] = useState<string>(() => readStoredMember());

  const setMember = useCallback((name: string) => {
    const trimmed = name.trim();
    setMemberState(trimmed);
    storeMember(trimmed);
  }, []);

  const value = useMemo(() => ({ member, setMember }), [member, setMember]);
  return <MemberContext.Provider value={value}>{children}</MemberContext.Provider>;
}

export function useMember(): MemberContextValue {
  return useContext(MemberContext);
}
