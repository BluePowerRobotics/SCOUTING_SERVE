import { BrowserRouter, Route, Routes } from 'react-router-dom';
import { ErrorBoundary } from './components/ErrorBoundary';
import { OfflineBanner } from './components/OfflineBanner';
import { FormPage, type FormType } from './pages/FormPage';
import { HomePage } from './pages/HomePage';
import { NotFoundPage, PlaceholderPage } from './pages/NotFoundPage';
import { ReportPage } from './pages/ReportPage';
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
            <Route path="/form/direct" element={<FormPage formType="direct" />} />
            <Route path="/report" element={<ReportPage />} />
            <Route path="/teams" element={<TeamsPage />} />
            <Route
              path="/memo"
              element={
                <PlaceholderPage
                  title="队伍备忘录"
                  note="备忘录（现场战术笔记）本期测试版还没有做。"
                />
              }
            />
            <Route
              path="/admin"
              element={
                <PlaceholderPage
                  title="后台"
                  note="CSV 导入、队伍信息编辑等后台功能本期测试版还没有做。"
                />
              }
            />
            <Route path="*" element={<NotFoundPage />} />
          </Routes>
        </ErrorBoundary>
      </MemberProvider>
    </BrowserRouter>
  );
}
