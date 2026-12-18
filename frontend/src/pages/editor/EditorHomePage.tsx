import { Link } from 'react-router-dom';
import { logout } from '../../api/client';
import type { EditorFormType, OverviewReportConfig, TacticReportConfig } from '../../api/types';
import { PageShell } from '../../components/PageShell';
import { clearAuth, getAuthMember, isAdmin } from '../../lib/auth';
import { EDITOR_FORM_TYPES, EDITOR_FORM_FALLBACK_LABEL, diffFields } from '../../lib/editor';
import { formatEditorSavedAt, loadEditorDraft } from '../../lib/editorDraft';
import { REPORT_TYPES, REPORT_TYPE_LABEL, diffReportConfig } from '../../lib/reportConfig';
import { loadReportDraft } from '../../lib/reportDraft';
import { useForms } from '../../state/forms';
import { useReports } from '../../state/reports';

interface EditorHomeEntry {
  testId: string;
  to: string;
  icon: string;
  /** 固定文案（已发布 label 与回退值一致时使用） */
  defaultText: string;
  /** 表单中文名的回退值 */
  fallbackLabel?: string;
  /** 表单中文名来自 GET /api/config/forms 的 label，接口失败时回退固定中文名 */
  label?: string;
  /** 固定文案的后缀（动态 label 时用 `${label}${suffix}`） */
  suffix?: string;
  desc: string;
  formType?: EditorFormType;
}

/**
 * 编辑器首页（docs/29 §4.1）：5 个按钮，顺序和文案固定：
 * 赛中观察表单预览 → 赛中观察表单编辑 → 赛前观察表单预览 → 赛前观察表单编辑 → 表单设置全局同步。
 * 中文名取 GET /api/config/forms 的 label，失败时回退硬编码「赛中观察 / 赛前观察」。
 */
export function EditorHomePage() {
  const { data: formsData, loading, error, reload } = useForms();
  const {
    data: reportsData,
    loading: reportsLoading,
    error: reportsError,
    reload: reloadReports,
  } = useReports();
  const identity = getAuthMember();
  const admin = isAdmin();
  const forms = formsData?.forms ?? {};

  const labelOf = (formType: EditorFormType): string => {
    const label = forms[formType]?.label;
    return typeof label === 'string' && label.trim() ? label.trim() : EDITOR_FORM_FALLBACK_LABEL[formType];
  };
  const onLabel = labelOf('on_field');
  const offLabel = labelOf('off_field');

  const entries: EditorHomeEntry[] = [
    {
      testId: 'editor-nav-preview-on_field',
      to: '/editor/preview/on_field',
      icon: '👁',
      formType: 'on_field',
      defaultText: '赛中观察表单预览',
      fallbackLabel: '赛中观察',
      label: onLabel,
      suffix: '表单预览',
      desc: '按当前草稿体验队员填表；测试提交只做校验，不写数据库、不上传图片',
    },
    {
      testId: 'editor-nav-edit-on_field',
      to: '/editor/edit/on_field',
      icon: '✏️',
      formType: 'on_field',
      defaultText: '赛中观察表单编辑',
      fallbackLabel: '赛中观察',
      label: onLabel,
      suffix: '表单编辑',
      desc: '增删改题目、调整顺序、编辑字段的全部定义属性',
    },
    {
      testId: 'editor-nav-preview-off_field',
      to: '/editor/preview/off_field',
      icon: '💬',
      formType: 'off_field',
      defaultText: '赛前观察表单预览',
      fallbackLabel: '赛前观察',
      label: offLabel,
      suffix: '表单预览',
      desc: '按当前草稿体验队员填表；测试提交只做校验，不写数据库、不上传图片',
    },
    {
      testId: 'editor-nav-edit-off_field',
      to: '/editor/edit/off_field',
      icon: '📝',
      formType: 'off_field',
      defaultText: '赛前观察表单编辑',
      fallbackLabel: '赛前观察',
      label: offLabel,
      suffix: '表单编辑',
      desc: '增删改题目、调整顺序、编辑字段的全部定义属性',
    },
    {
      testId: 'editor-nav-sync',
      to: '/editor/sync',
      icon: '🔄',
      defaultText: '表单设置全局同步',
      desc: '对比本地草稿与已发布 fields，只同步有差异的表；支持恢复上一版',
    },
  ];

  function tableStatus(formType: EditorFormType): { text: string; dirty: boolean } {
    const published = forms[formType];
    const draft = loadEditorDraft(formType);
    if (!draft) return { text: '无本地草稿', dirty: false };
    const savedAt = formatEditorSavedAt(draft.savedAt);
    if (!published) return { text: `有本地草稿（${savedAt}）`, dirty: true };
    const changed = diffFields(published.fields ?? [], draft.fields).changed;
    return changed
      ? { text: `有本地未同步修改（保存于 ${savedAt}）`, dirty: true }
      : { text: '本地草稿与已发布一致', dirty: false };
  }

  /** 报告分组 4 个按钮（docs/30 §6.1 顺序：战术简报预览 → 战术简报编辑 → 总览报告预览 → 总览报告编辑）。 */
  const reportEntries = [
    {
      testId: 'editor-nav-report-preview-tactic',
      to: '/editor/report/preview/tactic',
      icon: '📋',
      title: '战术简报预览',
      desc: '用本地草稿只读计算战术简报；可选场次，不写数据库/不写文件',
    },
    {
      testId: 'editor-nav-report-edit-tactic',
      to: '/editor/report/edit/tactic',
      icon: '🛠',
      title: '战术简报编辑',
      desc: '增删改战术块、排序、来源多选颜色/别名、processor 白名单（含公式/内置计算器）与上限',
    },
    {
      testId: 'editor-nav-report-preview-overview',
      to: '/editor/report/preview/overview',
      icon: '👁',
      title: '总览报告预览',
      desc: '用本地草稿只读计算总览报告；沿用分类筛选/排序/CSV，不写数据库/不写文件',
    },
    {
      testId: 'editor-nav-report-edit-overview',
      to: '/editor/report/edit/overview',
      icon: '📝',
      title: '总览报告编辑',
      desc: '编辑总览列（固定列只读来源）、label/格式/备注、来源与 processor',
    },
  ];

  function reportStatus(reportType: 'overview' | 'tactic'): { text: string; dirty: boolean } {
    const draft = loadReportDraft(reportType);
    if (!draft) return { text: '无本地草稿', dirty: false };
    const savedAt = formatEditorSavedAt(draft.savedAt);
    const published = reportsData
      ? reportType === 'overview'
        ? reportsData.reports.overview
        : reportsData.reports.tactic
      : null;
    if (!published) return { text: `有本地草稿（${savedAt}）`, dirty: true };
    const changed = diffReportConfig(
      reportType,
      published as unknown as Record<string, unknown>,
      draft.report as unknown as Record<string, unknown>,
    ).changed;
    return changed
      ? { text: `有本地未同步修改（保存于 ${savedAt}）`, dirty: true }
      : { text: '本地草稿与已发布一致', dirty: false };
  }

  function handleLogout() {
    void logout().catch(() => undefined);
    clearAuth();
  }

  return (
    <PageShell
      title="表单编辑器"
      subtitle={`当前身份：${identity?.name ?? '未知'}${admin ? '（管理员）' : ''}`}
      backTo="/"
      actions={
        <button
          type="button"
          className="btn btn-secondary btn-small"
          data-testid="editor-logout"
          onClick={handleLogout}
        >
          退出
        </button>
      }
    >
      <div className="editor-identity" data-testid="editor-identity">
        <span>
          当前身份：<strong>{identity?.name ?? '未知'}</strong>
          {admin ? '（管理员，可使用编辑器接口）' : '（表单编辑）'}
        </span>
        <span className="editor-identity-note">
          已发布 config_ver：<strong data-testid="editor-config-ver">{formsData?.config_ver ?? '—'}</strong>
          {loading ? '（正在刷新…）' : ''}
        </span>
      </div>

      <section className="card editor-home-status" data-testid="editor-home-status">
        <h2 className="section-title">已发布表单状态</h2>
        {error ? (
          <div className="banner banner-error" role="alert">
            <p>{error}</p>
            <button type="button" className="btn btn-secondary btn-small" onClick={reload}>
              重试加载题目
            </button>
          </div>
        ) : null}
        <div className="editor-status-grid">
          {EDITOR_FORM_TYPES.map((formType) => {
            const def = forms[formType];
            const status = tableStatus(formType);
            return (
              <div
                className="editor-status-card"
                key={formType}
                data-testid={`editor-home-status-${formType}`}
              >
                <h3>
                  {labelOf(formType)} <code>{formType}</code>
                </h3>
                <p>
                  已发布 config_ver：<strong>{formsData?.config_ver ?? '—'}</strong>
                </p>
                <p>字段数：{def ? (def.fields?.length ?? 0) : loading ? '…' : '—'}</p>
                <p className={status.dirty ? 'field-warning' : undefined}>
                  本地草稿：{status.text}
                </p>
              </div>
            );
          })}
        </div>
        <p className="field-hint">
          本地草稿只在这台电脑的这个浏览器里（键 scouting.editor.draft.v1:formType）；多人编辑互不同步，
          后同步的人覆盖先同步的人（按表）。
        </p>
      </section>

      <nav className="editor-nav" aria-label="表单编辑器入口">
        {entries.map((entry) => {
          const text =
            entry.label && entry.fallbackLabel && entry.label !== entry.fallbackLabel && entry.suffix
              ? `${entry.label}${entry.suffix}`
              : entry.defaultText;
          return (
            <Link
              key={entry.testId}
              to={entry.to}
              className="big-btn editor-nav-btn"
              data-testid={entry.testId}
            >
              <span className="big-btn-icon" aria-hidden="true">
                {entry.icon}
              </span>
              <span className="big-btn-text">
                <span className="big-btn-title">{text}</span>
                <span className="big-btn-desc">{entry.desc}</span>
              </span>
              <span className="big-btn-count" aria-hidden="true">
                →
              </span>
            </Link>
          );
        })}
      </nav>

      <section className="card editor-home-status" data-testid="editor-home-report-status">
        <h2 className="section-title">已发布报告状态</h2>
        {reportsError ? (
          <div className="banner banner-error" role="alert">
            <p>{reportsError}</p>
            <button type="button" className="btn btn-secondary btn-small" onClick={reloadReports}>
              重试加载报告配置
            </button>
          </div>
        ) : null}
        <div className="editor-status-grid">
          {REPORT_TYPES.map((reportType) => {
            const status = reportStatus(reportType);
            const published = reportsData
              ? reportType === 'overview'
                ? reportsData.reports.overview
                : reportsData.reports.tactic
              : null;
            return (
              <div
                className="editor-status-card"
                key={reportType}
                data-testid={`editor-home-report-status-${reportType}`}
              >
                <h3>
                  {REPORT_TYPE_LABEL[reportType]} <code>{reportType}</code>
                </h3>
                <p>
                  已发布 report_ver：
                  <strong>{reportsData?.report_ver ?? (reportsLoading ? '…' : '—')}</strong>
                </p>
                <p>
                  {reportType === 'overview'
                    ? `列数：${
                        published
                          ? ((published as OverviewReportConfig).columns?.length ?? 0)
                          : reportsLoading
                            ? '…'
                            : '—'
                      }`
                    : `块数：${
                        published
                          ? ((published as TacticReportConfig).blocks?.length ?? 0)
                          : reportsLoading
                            ? '…'
                            : '—'
                      }`}
                </p>
                <p className={status.dirty ? 'field-warning' : undefined}>
                  本地草稿：{status.text}
                </p>
              </div>
            );
          })}
        </div>
        <p className="field-hint">
          本地报告草稿只在这台电脑的这个浏览器里（键 scouting.editor.report.draft.v1:reportType）；
          报告与表单共用同一个同步页 /editor/sync，报告有独立的 report_ver。
        </p>
      </section>

      <h2 className="section-title" data-testid="editor-report-group-title">
        报告
      </h2>
      <nav className="editor-nav" aria-label="报告编辑器入口" data-testid="editor-report-nav">
        {reportEntries.map((entry) => (
          <Link
            key={entry.testId}
            to={entry.to}
            className="big-btn editor-nav-btn"
            data-testid={entry.testId}
          >
            <span className="big-btn-icon" aria-hidden="true">
              {entry.icon}
            </span>
            <span className="big-btn-text">
              <span className="big-btn-title">{entry.title}</span>
              <span className="big-btn-desc">{entry.desc}</span>
            </span>
            <span className="big-btn-count" aria-hidden="true">
              →
            </span>
          </Link>
        ))}
      </nav>

      <p className="field-hint editor-page-foot">
        编辑页修改会立即保存到本地草稿（未同步）；同步页只同步有差异的表。同步/恢复都按表覆盖，
        不做锁或合并；被停用的 key 只影响新表单显示，历史数据仍保留在数据库。
        <Link className="link-btn" to="/">
          返回队员首页
        </Link>
      </p>
    </PageShell>
  );
}
