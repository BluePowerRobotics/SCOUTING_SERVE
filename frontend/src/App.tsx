import { useEffect, useState } from 'react';
import type { ReactNode } from 'react';
import { BrowserRouter, Navigate, Route, Routes } from 'react-router-dom';
import { ErrorBoundary } from './components/ErrorBoundary';
import { OfflineBanner } from './components/OfflineBanner';
import { TimeOffsetBanner } from './components/TimeOffsetBanner';
import { AUTH_EVENT, isAdmin, isLoggedIn } from './lib/auth';
import { AdminPage } from './pages/AdminPage';
import { FormPage, type FormType } from './pages/FormPage';
import { HomePage } from './pages/HomePage';
import { LoginPage } from './pages/LoginPage';
import { MemoPage } from './pages/MemoPage';
import { NotFoundPage } from './pages/NotFoundPage';
import { ReportPage } from './pages/ReportPage';
import { SchedulePage } from './pages/SchedulePage';
import { TacticPage } from './pages/TacticPage';
import { TeamsPage } from './pages/TeamsPage';
import { MemberProvider } from './state/member';

export function App() {
  return (
    <BrowserRouter>
      <AuthGate>
        <MemberProvider>
          <OfflineBanner />
          <TimeOffsetBanner />
          <ErrorBoundary>
            <Routes>
              <Route path="/" element={<HomePage />} />
              {/* 契约 §8 用连字符，任务书用下划线；两种都注册，站内链接统一用下划线。 */}
              <Route path="/form/on_field" element={<FormPage formType="on_field" />} />
              <Route path="/form/on-field" element={<FormPage formType="on_field" />} />
              <Route path="/form/off_field" element={<FormPage formType="off_field" />} />
              <Route path="/form/off-field" element={<FormPage formType="off_field" />} />
              {/* 契约 §10.8 / D-124：`/form/direct` 已删除（旧书签会落到 NotFound，页面里给了回首页的路） */}
              <Route path="/report" element={<ReportPage />} />
              <Route path="/schedule" element={<SchedulePage />} />
              <Route path="/tactic" element={<TacticPage />} />
              <Route path="/teams" element={<TeamsPage />} />
              <Route path="/memo" element={<MemoPage />} />
              {/* 管理员后台仅管理员可用：普通队员访问直接送回首页，不渲染后台。 */}
              <Route path="/admin" element={<AdminRoute />} />
              <Route path="*" element={<NotFoundPage />} />
            </Routes>
          </ErrorBoundary>
        </MemberProvider>
      </AuthGate>
    </BrowserRouter>
  );
}

/**
 * 登录门禁（D-122）：没有有效令牌就只渲染登录页。
 * 令牌过期（任何请求 401）或被撤销时，client 会清令牌并广播 AUTH_EVENT，
 * 这里自动切回登录页——队员不用自己找刷新按钮。
 */
function AuthGate({ children }: { children: ReactNode }) {
  const [authed, setAuthed] = useState(() => isLoggedIn());

  useEffect(() => {
    const sync = () => setAuthed(isLoggedIn());
    window.addEventListener(AUTH_EVENT, sync);
    // 手机锁屏几分钟再回来时令牌可能已过期：回到前台对一次状态
    const onVisible = () => {
      if (document.visibilityState === 'visible') sync();
    };
    document.addEventListener('visibilitychange', onVisible);
    return () => {
      window.removeEventListener(AUTH_EVENT, sync);
      document.removeEventListener('visibilitychange', onVisible);
    };
  }, []);

  return authed ? <>{children}</> : <LoginPage />;
}

/**
 * 管理员路由守卫：在渲染时判断身份（而不是在 App 首次渲染时固化），
 * 这样管理员在登录页登录后跳转 /admin 时能立刻进入后台；普通队员被送回首页。
 */
function AdminRoute() {
  return isAdmin() ? <AdminPage /> : <Navigate to="/" replace />;
}
