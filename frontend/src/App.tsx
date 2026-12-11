import { BrowserRouter, Route, Routes } from 'react-router-dom';
import { ErrorBoundary } from './components/ErrorBoundary';
import { OfflineBanner } from './components/OfflineBanner';
import { AdminPage } from './pages/AdminPage';
import { FormPage, type FormType } from './pages/FormPage';
import { HomePage } from './pages/HomePage';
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
      <MemberProvider>
        <OfflineBanner />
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
            <Route path="/admin" element={<AdminPage />} />
            <Route path="*" element={<NotFoundPage />} />
          </Routes>
        </ErrorBoundary>
      </MemberProvider>
    </BrowserRouter>
  );
}
