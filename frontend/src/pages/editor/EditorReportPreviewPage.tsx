import { useEffect, useMemo, useRef, useState } from 'react';
import { Link, useParams } from 'react-router-dom';
import { getScheduleMatches, previewEditorReport } from '../../api/client';
import type {
  OverviewReportConfig,
  ReportOverview,
  ReportType,
  TacticReport,
  TacticReportConfig,
} from '../../api/types';
import { PageShell } from '../../components/PageShell';
import { ErrorBlock, LoadingBlock } from '../../components/StateBlocks';
import { toUserMessage } from '../../lib/fields';
import {
  REPORT_TYPE_LABEL,
  collectReportWarnings,
  isReportType,
} from '../../lib/reportConfig';
import { loadReportDraft, type LoadedReportDraft } from '../../lib/reportDraft';
import { ReportPage } from '../ReportPage';
import { TacticPage } from '../TacticPage';
import { useForms } from '../../state/forms';
import { useReports } from '../../state/reports';

type ReportConfig = OverviewReportConfig | TacticReportConfig;

interface MatchOption {
  match_label: string;
}

/**
 * /editor/report/preview/:reportType —— 预览页（docs/03 §14.6 / docs/30 §6.3）。
 * - 配置优先用本地草稿（`scouting.editor.report.draft.v1:${reportType}`），无草稿用已发布配置；
 * - 通过 POST /api/editor/reports/{overview|tactic}/preview 只读计算（不写库/不写文件/不生成历史）；
 * - 复用正式报告视图组件（ReportPage / TacticPage 预览模式）；战术可选场次；总览沿用分类筛选/排序/CSV；
 * - 已发布配置在后台更新时：有草稿不被覆盖（草稿优先）；无草稿则跟随最新发布配置重新预览。
 */
export function EditorReportPreviewPage() {
  const { reportType } = useParams();
  if (!isReportType(reportType)) {
    return (
      <PageShell title="报告预览" subtitle="未知的报告类型">
        <div className="card">
          <p>未知的报告类型「{reportType ?? ''}」。报告类型只能是 overview（总览）或 tactic（战术简报）。</p>
          <Link className="btn btn-secondary" to="/editor">
            回编辑器首页
          </Link>
        </div>
      </PageShell>
    );
  }
  return <EditorReportPreviewInner key={reportType} reportType={reportType} />;
}

function EditorReportPreviewInner({ reportType }: { reportType: ReportType }) {
  const reportLabel = REPORT_TYPE_LABEL[reportType];
  const { data: reportsData, loading: configLoading, error: configError, reload } = useReports();
  const { data: formsData } = useForms();
  const [draft, setDraft] = useState<LoadedReportDraft | null>(null);
  const [draftChecked, setDraftChecked] = useState(false);
  const [previewData, setPreviewData] = useState<ReportOverview | TacticReport | null>(null);
  const [previewLoading, setPreviewLoading] = useState(true);
  const [previewError, setPreviewError] = useState<string | null>(null);
  const [matchLabel, setMatchLabel] = useState('');
  const [matches, setMatches] = useState<MatchOption[]>([]);
  const [nonce, setNonce] = useState(0);
  const seqRef = useRef(0);

  // 一进页面读一次草稿快照：草稿优先级最高，后台缓存刷新不会覆盖它。
  useEffect(() => {
    setDraft(loadReportDraft(reportType));
    setDraftChecked(true);
  }, [reportType]);

  // 战术：可选场次来自赛程（失败静默降级为只有「默认下一场」）。
  useEffect(() => {
    if (reportType !== 'tactic') return;
    let alive = true;
    getScheduleMatches()
      .then((list) => {
        if (!alive) return;
        const seen = new Set<string>();
        const options: MatchOption[] = [];
        for (const item of list) {
          if (!item?.match_label || seen.has(item.match_label)) continue;
          seen.add(item.match_label);
          options.push({ match_label: item.match_label });
        }
        setMatches(options);
      })
      .catch(() => {
        // 赛程没导入/接口失败：只能预览默认下一场
      });
    return () => {
      alive = false;
    };
  }, [reportType]);

  const published = useMemo<ReportConfig | null>(() => {
    if (!reportsData) return null;
    if (reportType === 'overview') {
      return { columns: reportsData.reports.overview?.columns ?? [] };
    }
    return {
      blocks: reportsData.reports.tactic?.blocks ?? [],
      settings: reportsData.reports.tactic?.settings ?? {},
    };
  }, [reportsData, reportType]);

  const config = draft ? (draft.report as ReportConfig) : published;
  const origin = draft ? '本地草稿（尚未同步）' : '使用已发布配置';

  // 配置或场次变化时重新调 preview 接口；旧响应作废（seq 保护）。
  useEffect(() => {
    if (!config) return;
    const seq = ++seqRef.current;
    setPreviewLoading(true);
    setPreviewError(null);
    setPreviewData(null);
    const request =
      reportType === 'overview'
        ? previewEditorReport('overview', config as OverviewReportConfig)
        : previewEditorReport('tactic', config as TacticReportConfig, matchLabel || undefined);
    request
      .then((response) => {
        if (seq !== seqRef.current) return;
        setPreviewData(response);
        setPreviewLoading(false);
      })
      .catch((error) => {
        if (seq !== seqRef.current) return;
        setPreviewError(toUserMessage(error));
        setPreviewLoading(false);
      });
  }, [config, reportType, matchLabel, nonce]);

  // 本地粗警告（服务器 warnings 已在响应里）：来源 key 不在当前表单配置中 / 草案基于旧发布版本。
  const localWarnings = useMemo(() => {
    if (!config || !formsData) return [];
    const base = collectReportWarnings(
      reportType,
      config as unknown as Record<string, unknown>,
      formsData,
    );
    if (draft && reportsData?.report_ver && draft.baseReportVer && draft.baseReportVer !== reportsData.report_ver) {
      base.push(
        `本地草稿基于发布版本 ${draft.baseReportVer}，当前已发布版本是 ${reportsData.report_ver}（同步会以草稿覆盖发布配置）。`,
      );
    }
    return base;
  }, [config, formsData, reportType, draft, reportsData?.report_ver]);

  const warnings = useMemo(() => {
    const server = Array.isArray(previewData?.warnings) ? previewData.warnings : [];
    return Array.from(new Set([...server, ...localWarnings]));
  }, [previewData, localWarnings]);

  if (!draftChecked) {
    return (
      <PageShell title={`${reportLabel}预览`} subtitle="预览模式 · 只读计算" wide>
        <LoadingBlock text="正在读取预览配置…" />
      </PageShell>
    );
  }

  if (!config) {
    return (
      <PageShell title={`${reportLabel}预览`} subtitle="预览模式 · 只读计算" wide>
        {configLoading ? <LoadingBlock text="正在读取报告配置…" /> : null}
        {!configLoading && configError ? (
          <ErrorBlock message={configError} onRetry={reload} />
        ) : null}
        {!configLoading && !configError ? (
          <ErrorBlock
            message="没有读到报告配置，也没有本地草稿。请先到编辑页保存草稿，或联系管理员检查 reports.json。"
            onRetry={reload}
          />
        ) : null}
      </PageShell>
    );
  }

  if (!previewData && previewLoading) {
    return (
      <PageShell
        title={`${reportLabel}预览`}
        subtitle={`预览模式 · ${origin} · 只读计算`}
        wide
      >
        <LoadingBlock text="正在只读计算预览（不写数据库/不写文件）…" />
      </PageShell>
    );
  }

  if (!previewData && previewError) {
    return (
      <PageShell
        title={`${reportLabel}预览`}
        subtitle={`预览模式 · ${origin} · 只读计算`}
        wide
        actions={
          <Link className="icon-btn" to={`/editor/report/edit/${reportType}`} aria-label="返回编辑">
            编辑
          </Link>
        }
      >
        <ErrorBlock message={previewError} onRetry={() => setNonce((value) => value + 1)} />
        <p className="field-hint">
          预览是只读计算，不会写入任何数据。若提示配置非法（REPORT_CONFIG_INVALID），请回到编辑页按提示修正草稿；
          若提示来源 key 缺失只会在 warnings 里提醒，不会阻止预览。
        </p>
      </PageShell>
    );
  }

  if (reportType === 'overview' && previewData) {
    return (
      <ReportPage
        preview={{
          data: previewData as ReportOverview,
          origin,
          warnings,
        }}
      />
    );
  }

  return (
    <TacticPage
      preview={{
        data: previewData as TacticReport,
        origin,
        warnings,
        matchLabel,
        matches,
        onMatchLabelChange: (value) => setMatchLabel(value),
      }}
    />
  );
}
