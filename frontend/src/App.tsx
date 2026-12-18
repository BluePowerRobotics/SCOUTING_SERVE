import { useEffect, useState } from 'react';
import type { ReactNode } from 'react';
import { BrowserRouter, Navigate, Route, Routes } from 'react-router-dom';
import { ErrorBoundary } from './components/ErrorBoundary';
import { OfflineBanner } from './components/OfflineBanner';
import { TimeOffsetBanner } from './components/TimeOffsetBanner';
import { AUTH_EVENT, isAdmin, isEditorOrAdmin, isLoggedIn } from './lib/auth';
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
import { EditorEditPage } from './pages/editor/EditorEditPage';
import { EditorHomePage } from './pages/editor/EditorHomePage';
import { EditorPreviewPage } from './pages/editor/EditorPreviewPage';
import { EditorReportEditPage } from './pages/editor/EditorReportEditPage';
import { EditorReportPreviewPage } from './pages/editor/EditorReportPreviewPage';
import { EditorSyncPage } from './pages/editor/EditorSyncPage';
import { loadForms, useFormRevision } from './state/forms';
import { loadReports } from './state/reports';
import { MemberProvider } from './state/member';

export function App() {
  return (
    <BrowserRouter>
      <AuthGate>
        <MemberProvider>
          <FormsHotSync />
          <ReportsHotSync />
          <OfflineBanner />
          <TimeOffsetBanner />
          <ErrorBoundary>
            <Routes>
              <Route path="/" element={<HomePage />} />
              {/* 契约 §8 用连字符，任务书用下划线；两种都注册，站内链接统一用下划线。 */}
              <Route path="/form/on_field" element={<FormRoute formType="on_field" />} />
              <Route path="/form/on-field" element={<FormRoute formType="on_field" />} />
              <Route path="/form/off_field" element={<FormRoute formType="off_field" />} />
              <Route path="/form/off-field" element={<FormRoute formType="off_field" />} />
              {/* 契约 §10.8 / D-124：`/form/direct` 已删除（旧书签会落到 NotFound，页面里给了回首页的路） */}
              <Route path="/report" element={<ReportPage />} />
              <Route path="/schedule" element={<SchedulePage />} />
              <Route path="/tactic" element={<TacticPage />} />
              <Route path="/teams" element={<TeamsPage />} />
              <Route path="/memo" element={<MemoPage />} />
              {/* 管理员后台仅管理员可用：普通队员访问直接送回首页，不渲染后台。 */}
              <Route path="/admin" element={<AdminRoute />} />
              {/* 在线表单编辑器（docs/03 §13 / docs/29）：仅 editor / admin 可进。 */}
              <Route
                path="/editor"
                element={
                  <EditorRoute>
                    <EditorHomePage />
                  </EditorRoute>
                }
              />
              <Route
                path="/editor/edit/:formType"
                element={
                  <EditorRoute>
                    <EditorEditPage />
                  </EditorRoute>
                }
              />
              <Route
                path="/editor/preview/:formType"
                element={
                  <EditorRoute>
                    <EditorPreviewPage />
                  </EditorRoute>
                }
              />
              <Route
                path="/editor/sync"
                element={
                  <EditorRoute>
                    <EditorSyncPage />
                  </EditorRoute>
                }
              />
              {/* 报告编辑器（docs/03 §14.10 / docs/30 §6）：reportType = overview | tactic。 */}
              <Route
                path="/editor/report/edit/:reportType"
                element={
                  <EditorRoute>
                    <EditorReportEditPage />
                  </EditorRoute>
                }
              />
              <Route
                path="/editor/report/preview/:reportType"
                element={
                  <EditorRoute>
                    <EditorReportPreviewPage />
                  </EditorRoute>
                }
              />
              <Route
                path="/editor/*"
                element={
                  <EditorRoute>
                    <Navigate to="/editor" replace />
                  </EditorRoute>
                }
              />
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

/**
 * 表单编辑器路由守卫（docs/03 §13.1）：仅 editor / admin 可进；其他身份（含公共口令登录）重定向 `/`。
 */
function EditorRoute({ children }: { children: ReactNode }) {
  return isEditorOrAdmin() ? <>{children}</> : <Navigate to="/" replace />;
}

/**
 * 队员填表路由（docs/29 §5.2 热更新）：按该表 fields 签名版本重挂载 FormPage。
 * 仅当该表 fields 签名变化时 useFormRevision 才会变；另一张表、config_ver 单独变化都不会重置。
 */
function FormRoute({ formType }: { formType: FormType }) {
  const revision = useFormRevision(formType);
  return <FormPage key={`${formType}:${revision}`} formType={formType} />;
}

/**
 * 表单热更新检测（docs/29 §5.2）：登录后的应用外壳每 30 秒 + 页面重新可见 + 窗口聚焦时
 * 重新请求 GET /api/config/forms。state/forms 会比较各表 fields 的 formSig：只有签名变化的表
 * 更新缓存并通知页面；config_ver 变化但 fields 未变（如改 my_team_keys）不作废草稿、不重置。
 */
function FormsHotSync() {
  useEffect(() => {
    const refresh = () => {
      // 弱网/失败保持现有缓存不动，等下一次触发
      void loadForms(true).catch(() => undefined);
    };
    const timer = window.setInterval(refresh, 30_000);
    const onVisible = () => {
      if (document.visibilityState === 'visible') refresh();
    };
    const onFocus = () => refresh();
    document.addEventListener('visibilitychange', onVisible);
    window.addEventListener('focus', onFocus);
    return () => {
      window.clearInterval(timer);
      document.removeEventListener('visibilitychange', onVisible);
      window.removeEventListener('focus', onFocus);
    };
  }, []);
  return null;
}

/**
 * 报告配置热更新检测（docs/03 §14.10 / docs/30 §6.5）：与表单热更新同样 30 秒 + 可见 + 聚焦
 * 重新请求 GET /api/config/reports；report_ver 变化会通知编辑器页；报告页自身轮询报告响应里的 report_ver。
 * 失败保持现有缓存；预览与本地草稿不受影响（草稿优先级更高，不会被缓存覆盖）。
 */
function ReportsHotSync() {
  useEffect(() => {
    const refresh = () => {
      void loadReports(true).catch(() => undefined);
    };
    const timer = window.setInterval(refresh, 30_000);
    const onVisible = () => {
      if (document.visibilityState === 'visible') refresh();
    };
    const onFocus = () => refresh();
    document.addEventListener('visibilitychange', onVisible);
    window.addEventListener('focus', onFocus);
    return () => {
      window.clearInterval(timer);
      document.removeEventListener('visibilitychange', onVisible);
      window.removeEventListener('focus', onFocus);
    };
  }, []);
  return null;
}
