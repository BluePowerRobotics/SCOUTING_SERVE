import { useCallback, useEffect, useMemo, useState } from 'react';
import { Link } from 'react-router-dom';
import {
  ApiError,
  getEditorFieldKeys,
  getEditorHistory,
  getEditorReportHistory,
  restoreEditorForm,
  restoreEditorReport,
  syncEditorForm,
  syncEditorReport,
} from '../../api/client';
import type {
  EditorFieldKeysResponse,
  EditorFormType,
  EditorHistoryResponse,
  EditorSyncResponse,
  FieldDef,
  OverviewReportConfig,
  ReportHistoryResponse,
  ReportSyncResponse,
  ReportType,
  TacticReportConfig,
} from '../../api/types';
import { PageShell } from '../../components/PageShell';
import { ErrorBlock, LoadingBlock } from '../../components/StateBlocks';
import {
  EDITOR_FORM_FALLBACK_LABEL,
  EDITOR_FORM_TYPES,
  diffFields,
  fieldTypeLabel,
  historicalKeySet,
  type FormDiff,
} from '../../lib/editor';
import {
  clearEditorDraft,
  formatEditorSavedAt,
  loadEditorDraft,
  type LoadedEditorDraft,
} from '../../lib/editorDraft';
import { toUserMessage } from '../../lib/fields';
import {
  REPORT_TYPES,
  REPORT_TYPE_LABEL,
  collectReportWarnings,
  diffReportConfig,
} from '../../lib/reportConfig';
import {
  clearReportDraft,
  loadReportDraft,
  type LoadedReportDraft,
} from '../../lib/reportDraft';
import { loadForms, useForms } from '../../state/forms';
import { loadReports, useReports } from '../../state/reports';

interface TableMeta {
  history: EditorHistoryResponse | null;
  historyError: string;
  fieldKeys: EditorFieldKeysResponse | null;
  keysError: string;
}

interface SyncFailure {
  kind: 'sync' | 'restore';
  error?: string;
  code?: string;
  errors?: string[];
}

interface TableResult extends SyncFailure {
  response?: EditorSyncResponse;
}

/** 报告同步/恢复结果（§14.7～§14.9 的响应形状与表单不同）。 */
interface ReportTableResult extends SyncFailure {
  response?: ReportSyncResponse;
}

const EMPTY_META: TableMeta = {
  history: null,
  historyError: '',
  fieldKeys: null,
  keysError: '',
};

interface ReportMeta {
  history: ReportHistoryResponse | null;
  historyError: string;
}

const EMPTY_REPORT_META: ReportMeta = { history: null, historyError: '' };

function readDrafts(): Record<EditorFormType, LoadedEditorDraft | null> {
  return {
    on_field: loadEditorDraft('on_field'),
    off_field: loadEditorDraft('off_field'),
  };
}

function readReportDrafts(): Record<ReportType, LoadedReportDraft | null> {
  return {
    overview: loadReportDraft('overview'),
    tactic: loadReportDraft('tactic'),
  };
}

/** 报告当前发布定义（与编辑页/预览页同构）：无发布配置时返回空骨架。 */
function publishedReportOf(
  reportsData: ReturnType<typeof useReports>['data'],
  reportType: ReportType,
): OverviewReportConfig | TacticReportConfig {
  if (reportType === 'overview') {
    return { columns: reportsData?.reports.overview?.columns ?? [] };
  }
  return {
    blocks: reportsData?.reports.tactic?.blocks ?? [],
    settings: reportsData?.reports.tactic?.settings ?? {},
  };
}

function historyActionLabel(action: string): string {
  if (action === 'sync') return '同步';
  if (action === 'restore') return '恢复';
  if (action === 'snapshot') return '快照';
  return action;
}

function errorResult(kind: 'sync' | 'restore', error: unknown): SyncFailure {
  if (error instanceof ApiError) {
    const details = error.details && typeof error.details === 'object' ? error.details : {};
    const raw = details.errors;
    const errors = Array.isArray(raw) ? raw.map((item) => String(item)) : [];
    return { kind, code: error.code, error: error.message, errors };
  }
  return { kind, error: toUserMessage(error), errors: [] };
}

/**
 * 「表单设置全局同步」（docs/29 §4.4）：对比本地编辑器草稿与服务器已发布 fields，
 * 只允许同步有差异的表（两张表各自展示差异计数与新增/停用 key 列表）；
 * 支持查看该表 history 并「恢复上一版」；多人最后写入者胜出，不做锁/合并。
 */
export function EditorSyncPage() {
  const { data: formsData, loading: formsLoading, error: formsError, reload: reloadForms } = useForms();
  const {
    data: reportsData,
    loading: reportsLoading,
    error: reportsError,
    reload: reloadReports,
  } = useReports();
  const forms = formsData?.forms ?? {};

  const [metas, setMetas] = useState<Record<EditorFormType, TableMeta>>(() => ({
    on_field: { ...EMPTY_META },
    off_field: { ...EMPTY_META },
  }));
  const [metaLoading, setMetaLoading] = useState<Record<EditorFormType, boolean>>({
    on_field: true,
    off_field: true,
  });
  const [drafts, setDrafts] = useState<Record<EditorFormType, LoadedEditorDraft | null>>(readDrafts);
  const [busy, setBusy] = useState<Record<EditorFormType, 'sync' | 'restore' | null>>({
    on_field: null,
    off_field: null,
  });
  const [results, setResults] = useState<Record<EditorFormType, TableResult | null>>({
    on_field: null,
    off_field: null,
  });
  const [globalBusy, setGlobalBusy] = useState(false);
  const [globalNote, setGlobalNote] = useState('');
  const [refreshing, setRefreshing] = useState(false);

  // 报告同步分组（docs/03 §14.7～§14.9 / docs/30 §6.4）：两张卡片，与表单同步共用本页。
  const [reportMetas, setReportMetas] = useState<Record<ReportType, ReportMeta>>(() => ({
    overview: { ...EMPTY_REPORT_META },
    tactic: { ...EMPTY_REPORT_META },
  }));
  const [reportMetaLoading, setReportMetaLoading] = useState<Record<ReportType, boolean>>({
    overview: true,
    tactic: true,
  });
  const [reportDrafts, setReportDrafts] =
    useState<Record<ReportType, LoadedReportDraft | null>>(readReportDrafts);
  const [reportBusy, setReportBusy] = useState<Record<ReportType, 'sync' | 'restore' | null>>({
    overview: null,
    tactic: null,
  });
  const [reportResults, setReportResults] = useState<Record<ReportType, ReportTableResult | null>>({
    overview: null,
    tactic: null,
  });

  const refreshMeta = useCallback(async (formType: EditorFormType) => {
    setMetaLoading((prev) => ({ ...prev, [formType]: true }));
    const [historyRes, keysRes] = await Promise.allSettled([
      getEditorHistory(formType, 20),
      getEditorFieldKeys(formType),
    ]);
    setMetas((prev) => ({
      ...prev,
      [formType]: {
        history: historyRes.status === 'fulfilled' ? historyRes.value : null,
        historyError: historyRes.status === 'rejected' ? toUserMessage(historyRes.reason) : '',
        fieldKeys: keysRes.status === 'fulfilled' ? keysRes.value : null,
        keysError: keysRes.status === 'rejected' ? toUserMessage(keysRes.reason) : '',
      },
    }));
    setMetaLoading((prev) => ({ ...prev, [formType]: false }));
  }, []);

  const refreshReportMeta = useCallback(async (reportType: ReportType) => {
    setReportMetaLoading((prev) => ({ ...prev, [reportType]: true }));
    try {
      const history = await getEditorReportHistory(reportType, 20);
      setReportMetas((prev) => ({
        ...prev,
        [reportType]: { history, historyError: '' },
      }));
    } catch (error) {
      setReportMetas((prev) => ({
        ...prev,
        [reportType]: {
          history: prev[reportType].history,
          historyError: toUserMessage(error),
        },
      }));
    } finally {
      setReportMetaLoading((prev) => ({ ...prev, [reportType]: false }));
    }
  }, []);

  useEffect(() => {
    void refreshMeta('on_field');
    void refreshMeta('off_field');
    void refreshReportMeta('overview');
    void refreshReportMeta('tactic');
  }, [refreshMeta, refreshReportMeta]);

  // 进入同步页时强制拉一次最新已发布表单/报告：差异对比以服务器当前版本为准（弱网失败保持缓存）。
  useEffect(() => {
    void loadForms(true).catch(() => undefined);
    void loadReports(true).catch(() => undefined);
  }, []);

  const labelOf = (formType: EditorFormType): string => {
    const label = forms[formType]?.label;
    return typeof label === 'string' && label.trim()
      ? label.trim()
      : EDITOR_FORM_FALLBACK_LABEL[formType];
  };

  function tableInfo(formType: EditorFormType) {
    const def = forms[formType];
    const publishedFields: FieldDef[] = def?.fields ?? [];
    const draft = drafts[formType];
    const meta = metas[formType];
    const publishedKeys = publishedFields.map((field) => field.key);
    const historical = historicalKeySet(meta.fieldKeys?.historical_keys, publishedKeys);
    // 没有本地草稿 = 没有待同步改动：拿已发布字段和自身比（全 0 差异），不能把已发布题误报成「停用」。
    const diff: FormDiff = diffFields(publishedFields, draft ? draft.fields : publishedFields, historical);
    return {
      def,
      publishedFields,
      draft,
      meta,
      publishedKeys,
      diff,
      hasChanges: Boolean(draft) && diff.changed,
      previousAvailable: meta.history?.previous_available === true,
    };
  }

  const infos = useMemo(
    () => ({
      on_field: tableInfo('on_field'),
      off_field: tableInfo('off_field'),
    }),
    // tableInfo 只依赖这些状态；直接展开依赖便于看出刷新时机
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [forms, drafts, metas],
  );
  const anyChanges = EDITOR_FORM_TYPES.some((type) => infos[type].hasChanges);
  const anyBusy = busy.on_field !== null || busy.off_field !== null;

  function reportInfo(reportType: ReportType) {
    const published = publishedReportOf(reportsData, reportType);
    const draft = reportDrafts[reportType];
    const meta = reportMetas[reportType];
    const current = draft
      ? (draft.report as OverviewReportConfig | TacticReportConfig)
      : published;
    // 没有本地草稿 = 没有待同步改动：拿已发布配置和自身比（全 0 差异）。
    const diff = diffReportConfig(
      reportType,
      published as unknown as Record<string, unknown>,
      current as unknown as Record<string, unknown>,
    );
    return {
      published,
      draft,
      meta,
      diff,
      hasChanges: Boolean(draft) && diff.changed,
      previousAvailable: meta.history?.previous_available === true,
      current,
    };
  }

  const reportInfos = useMemo(
    () => ({
      overview: reportInfo('overview'),
      tactic: reportInfo('tactic'),
    }),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [reportsData, reportDrafts, reportMetas],
  );
  const anyReportChanges = REPORT_TYPES.some((type) => reportInfos[type].hasChanges);
  const anyReportBusy = reportBusy.overview !== null || reportBusy.tactic !== null;
  const anyChangesCombined = anyChanges || anyReportChanges;
  const anyBusyAll = anyBusy || anyReportBusy;

  function describeChanges(formType: EditorFormType): string {
    const info = infos[formType];
    const added = info.diff.added.length
      ? info.diff.added
          .map((item) => `${item.key}（${item.historical ? '复用历史 key' : '新 key 无历史数据'}）`)
          .join('、')
      : '无';
    const removed = info.diff.removed.length ? info.diff.removed.join('、') : '无';
    const typeChanged = info.diff.typeChanged.length
      ? info.diff.typeChanged
          .map((item) => `${item.key}（${fieldTypeLabel(item.from)} → ${fieldTypeLabel(item.to)}）`)
          .join('、')
      : '无';
    return [
      `【${labelOf(formType)}】`,
      `新增 key：${added}`,
      `停用 key：${removed}`,
      `改类型 key：${typeChanged}`,
    ].join('\n');
  }

  async function afterChange(formType: EditorFormType) {
    try {
      await loadForms(true);
    } catch (error) {
      setGlobalNote(
        `已写入服务器，但刷新已发布表单失败：${toUserMessage(error)}。页面数据可能仍是旧的，请稍后点「刷新已发布与历史」。`,
      );
    }
    await refreshMeta(formType);
  }

  function reportItemWord(reportType: ReportType): string {
    return reportType === 'overview' ? '列' : '块';
  }

  function describeReportChanges(reportType: ReportType): string {
    const info = reportInfos[reportType];
    const word = reportItemWord(reportType);
    const ids = (list: string[]) => (list.length ? list.join('、') : '无');
    return [
      `【${REPORT_TYPE_LABEL[reportType]}】`,
      `新增${word}：${ids(info.diff.addedIds)}`,
      `删除${word}：${ids(info.diff.removedIds)}`,
      `修改${word}：${ids(info.diff.changedIds)}`,
    ].join('\n');
  }

  async function afterReportChange(reportType: ReportType) {
    try {
      await loadReports(true);
    } catch (error) {
      setGlobalNote(
        `已写入服务器，但刷新已发布报告配置失败：${toUserMessage(error)}。页面数据可能仍是旧的，请稍后点「刷新已发布与历史」。`,
      );
    }
    await refreshReportMeta(reportType);
  }

  /** 同步一份报告；返回 ok=成功、cancel=用户取消、fail=接口失败（已写入结果面板）。 */
  async function syncReport(reportType: ReportType): Promise<'ok' | 'cancel' | 'fail'> {
    const info = reportInfos[reportType];
    if (!info.draft || !info.hasChanges) return 'cancel';
    if (reportBusy[reportType] || globalBusy || anyBusy) return 'cancel';
    const localWarnings =
      formsData && info.draft
        ? collectReportWarnings(
            reportType,
            info.current as unknown as Record<string, unknown>,
            formsData,
          )
        : [];
    const confirmed = window.confirm(
      `即将把本地草稿同步到服务器，覆盖已发布的「${REPORT_TYPE_LABEL[reportType]}」配置（只影响这份报告，表单不变）。\n` +
        `报告版本 report_ver 会变化，全队报告页会按新配置自动刷新；多人编辑互不同步，后同步的人覆盖先同步的人。\n\n` +
        `${describeReportChanges(reportType)}\n` +
        (localWarnings.length ? `\n来源提醒：\n${localWarnings.map((line) => `· ${line}`).join('\n')}\n` : '') +
        `\n确定同步这份报告吗？`,
    );
    if (!confirmed) return 'cancel';

    setReportBusy((prev) => ({ ...prev, [reportType]: 'sync' }));
    setReportResults((prev) => ({ ...prev, [reportType]: null }));
    setGlobalNote('');
    try {
      const response = await syncEditorReport(
        reportType,
        info.draft.report as OverviewReportConfig | TacticReportConfig,
      );
      clearReportDraft(reportType);
      setReportDrafts(readReportDrafts());
      setReportResults((prev) => ({ ...prev, [reportType]: { kind: 'sync', response } }));
      await afterReportChange(reportType);
      return 'ok';
    } catch (error) {
      setReportResults((prev) => ({ ...prev, [reportType]: errorResult('sync', error) }));
      return 'fail';
    } finally {
      setReportBusy((prev) => ({ ...prev, [reportType]: null }));
    }
  }

  async function restoreReport(reportType: ReportType) {
    const info = reportInfos[reportType];
    if (!info.previousAvailable || reportBusy[reportType] || globalBusy || anyBusy) return;
    const confirmed = window.confirm(
      `恢复上一版：将用「${REPORT_TYPE_LABEL[reportType]}」最近一版历史配置覆盖当前已发布配置（只影响这份报告）。\n\n` +
        `report_ver 会变化，全队报告页会按恢复后的配置自动刷新；本机该报告的本地草稿会被清除。\n\n确定恢复上一版吗？`,
    );
    if (!confirmed) return;
    setReportBusy((prev) => ({ ...prev, [reportType]: 'restore' }));
    setReportResults((prev) => ({ ...prev, [reportType]: null }));
    setGlobalNote('');
    try {
      const response = await restoreEditorReport(reportType);
      clearReportDraft(reportType);
      setReportDrafts(readReportDrafts());
      setReportResults((prev) => ({ ...prev, [reportType]: { kind: 'restore', response } }));
      await afterReportChange(reportType);
    } catch (error) {
      setReportResults((prev) => ({ ...prev, [reportType]: errorResult('restore', error) }));
    } finally {
      setReportBusy((prev) => ({ ...prev, [reportType]: null }));
    }
  }

  /** 同步单表；返回 ok=成功、cancel=用户取消、fail=接口失败（已写入结果面板）。 */
  async function syncTable(formType: EditorFormType): Promise<'ok' | 'cancel' | 'fail'> {
    const info = infos[formType];
    if (!info.draft || !info.hasChanges) return 'cancel';
    if (busy[formType] || globalBusy || anyReportBusy) return 'cancel';
    const confirmed = window.confirm(
      `即将把本地草稿的 fields 同步到服务器（只影响这张表：${labelOf(formType)} ${formType}）。\n` +
        `多人编辑互不同步，后同步的人覆盖先同步的人。\n\n` +
        `${describeChanges(formType)}\n\n` +
        `停用后新表单不再显示、历史数据保留；简报/总报告数据源暂未调整。\n\n` +
        `确定同步这张表吗？`,
    );
    if (!confirmed) return 'cancel';

    setBusy((prev) => ({ ...prev, [formType]: 'sync' }));
    setResults((prev) => ({ ...prev, [formType]: null }));
    setGlobalNote('');
    try {
      const response = await syncEditorForm(formType, info.draft.fields);
      clearEditorDraft(formType);
      setDrafts(readDrafts());
      setResults((prev) => ({ ...prev, [formType]: { kind: 'sync', response } }));
      await afterChange(formType);
      return 'ok';
    } catch (error) {
      setResults((prev) => ({ ...prev, [formType]: errorResult('sync', error) }));
      return 'fail';
    } finally {
      setBusy((prev) => ({ ...prev, [formType]: null }));
    }
  }

  async function restoreTable(formType: EditorFormType) {
    const info = infos[formType];
    if (!info.previousAvailable || busy[formType] || globalBusy || anyReportBusy) return;
    const confirmed = window.confirm(
      `恢复上一版：将用该表最近一版历史 fields 覆盖当前已发布的「${labelOf(formType)}」fields（只影响这张表）。\n\n` +
        `覆盖后队员端草稿会作废（需重新填写）；历史数据不变。\n\n确定恢复上一版吗？`,
    );
    if (!confirmed) return;
    setBusy((prev) => ({ ...prev, [formType]: 'restore' }));
    setResults((prev) => ({ ...prev, [formType]: null }));
    setGlobalNote('');
    try {
      const response = await restoreEditorForm(formType);
      clearEditorDraft(formType);
      setDrafts(readDrafts());
      setResults((prev) => ({ ...prev, [formType]: { kind: 'restore', response } }));
      await afterChange(formType);
    } catch (error) {
      setResults((prev) => ({ ...prev, [formType]: errorResult('restore', error) }));
    } finally {
      setBusy((prev) => ({ ...prev, [formType]: null }));
    }
  }

  async function syncAll() {
    if (globalBusy || anyBusyAll) return;
    const plan = EDITOR_FORM_TYPES.filter((formType) => infos[formType].hasChanges);
    const reportPlan = REPORT_TYPES.filter((reportType) => reportInfos[reportType].hasChanges);
    if (plan.length === 0 && reportPlan.length === 0) {
      setGlobalNote('两张表和两份报告都没有本地修改，无需同步。');
      return;
    }
    setGlobalBusy(true);
    setGlobalNote('');
    try {
      for (const formType of plan) {
        const outcome = await syncTable(formType);
        if (outcome === 'cancel') {
          setGlobalNote(
            `全局同步已停止：你取消了【${labelOf(formType)}】的同步确认（后续表/报告未处理；已成功的项已清草稿并刷新）。`,
          );
          return;
        }
        if (outcome === 'fail') {
          setGlobalNote(
            `全局同步已停止：【${labelOf(formType)}】同步失败（错误见上方结果），后续表/报告未处理；已成功的项已清草稿并刷新。`,
          );
          return;
        }
      }
      for (const reportType of reportPlan) {
        const outcome = await syncReport(reportType);
        if (outcome === 'cancel') {
          setGlobalNote(
            `全局同步已停止：你取消了【${REPORT_TYPE_LABEL[reportType]}】的同步确认（后续报告未处理；已成功的项已清草稿并刷新）。`,
          );
          return;
        }
        if (outcome === 'fail') {
          setGlobalNote(
            `全局同步已停止：【${REPORT_TYPE_LABEL[reportType]}】同步失败（错误见上方结果），后续报告未处理；已成功的项已清草稿并刷新。`,
          );
          return;
        }
      }
      setGlobalNote('全局同步完成：所有有本地修改的表单与报告都已同步。');
    } finally {
      setGlobalBusy(false);
    }
  }

  async function refreshAll() {
    if (refreshing) return;
    setRefreshing(true);
    setGlobalNote('');
    setDrafts(readDrafts());
    setReportDrafts(readReportDrafts());
    try {
      await Promise.all([
        refreshMeta('on_field'),
        refreshMeta('off_field'),
        refreshReportMeta('overview'),
        refreshReportMeta('tactic'),
        loadForms(true).catch((error) => {
          setGlobalNote(`刷新已发布表单失败：${toUserMessage(error)}`);
        }),
        loadReports(true).catch((error) => {
          setGlobalNote(`刷新已发布报告失败：${toUserMessage(error)}`);
        }),
      ]);
    } finally {
      setRefreshing(false);
    }
  }

  if (formsLoading && !formsData) {
    return (
      <PageShell title="表单设置全局同步" backTo="/editor">
        <LoadingBlock text="正在加载已发布表单…" />
      </PageShell>
    );
  }

  if (formsError || !formsData) {
    return (
      <PageShell title="表单设置全局同步" backTo="/editor">
        <ErrorBlock
          message={formsError ?? '服务器没有返回表单配置，请联系管理员检查 backend/config/forms.json。'}
          onRetry={reloadForms}
        />
        <Link className="btn btn-secondary" to="/editor">
          返回编辑器首页
        </Link>
      </PageShell>
    );
  }

  return (
    <PageShell
      title="表单设置全局同步"
      subtitle="只同步有差异的表；按表覆盖，后同步者胜出"
      backTo="/editor"
      actions={
        <Link className="btn btn-secondary btn-small" to="/editor" data-testid="editor-back-home">
          编辑器首页
        </Link>
      }
    >
      <div className="editor-top-links">
        <span>
          已发布 config_ver：<strong>{formsData.config_ver ?? '—'}</strong>
        </span>
        <button
          type="button"
          className="btn btn-secondary btn-small"
          data-testid="editor-sync-refresh"
          disabled={refreshing || globalBusy || anyBusyAll}
          onClick={() => void refreshAll()}
        >
          {refreshing ? '刷新中…' : '刷新已发布与历史'}
        </button>
      </div>

      <div className="banner banner-info" data-testid="editor-sync-hint">
        本地草稿只在这台电脑的这个浏览器里；多人同时编辑互不同步，
        <strong>后同步的人覆盖先同步的人（按表）</strong>。同步/恢复都只影响该表的 fields，
        表单级设置与另一张表保持不变；不做锁或合并。
      </div>

      {globalNote ? (
        <p className="editor-global-note" role="status" data-testid="editor-global-note">
          {globalNote}
        </p>
      ) : null}

      <div className="editor-sync-actions">
        <button
          type="button"
          className="btn btn-primary"
          data-testid="editor-sync-all"
          disabled={!anyChangesCombined || globalBusy || anyBusyAll}
          onClick={() => void syncAll()}
        >
          {globalBusy ? '正在同步…' : '全局同步（只同步有本地修改的表单与报告）'}
        </button>
        {!anyChangesCombined ? (
          <span className="field-hint">
            两张表和两份报告都没有本地修改：先到编辑页改题/改配置并自动保存本地草稿，再回来同步。
          </span>
        ) : (
          <span className="field-hint">
            将按固定顺序处理有本地修改的表单（on_field → off_field）与报告（overview → tactic）；
            某项失败或取消确认则停止后续并展示原因。
          </span>
        )}
      </div>

      {EDITOR_FORM_TYPES.map((formType) => {
        const info = infos[formType];
        const meta = info.meta;
        const loadingMeta = metaLoading[formType];
        const busyKind = busy[formType];
        const result = results[formType];
        const item = meta.history;
        return (
          <section
            className="card editor-sync-card"
            key={formType}
            data-testid={`editor-sync-card-${formType}`}
          >
            <div className="editor-sync-head">
              <h2 className="section-title">
                {labelOf(formType)} <code>{formType}</code>
              </h2>
              <span className="editor-sync-ver">
                已发布 config_ver：{formsData.config_ver ?? '—'} · 字段数 {info.publishedFields.length}
              </span>
            </div>

            <p data-testid={`editor-sync-draft-${formType}`}>
              <strong>本地草稿：</strong>
              {!info.draft
                ? '无草稿'
                : info.diff.changed
                  ? `有本地修改（保存于 ${formatEditorSavedAt(info.draft.savedAt)}，基准 config_ver ${info.draft.baseConfigVer || '—'}）`
                  : `已存在但与已发布一致（保存于 ${formatEditorSavedAt(info.draft.savedAt)}）`}
            </p>

            <div className="editor-sync-diff" data-testid={`editor-sync-diff-${formType}`}>
              <p>
                <strong>差异计数：</strong>
                新增 {info.diff.added.length} · 停用 {info.diff.removed.length} · 改类型{' '}
                {info.diff.typeChanged.length}
                {info.diff.changed ? ' · 其它属性/顺序有变化' : ''}
              </p>
              <p>
                <strong>新增 key：</strong>
                {info.diff.added.length === 0
                  ? '无'
                  : info.diff.added
                      .map(
                        (added) =>
                          `${added.key}（${added.historical ? '复用历史 key' : '新 key 无历史数据'}）`,
                      )
                      .join('、')}
              </p>
              <p>
                <strong>停用 key：</strong>
                {info.diff.removed.length === 0 ? '无' : info.diff.removed.join('、')}
              </p>
              <p>
                <strong>改类型 key：</strong>
                {info.diff.typeChanged.length === 0
                  ? '无'
                  : info.diff.typeChanged
                      .map(
                        (change) =>
                          `${change.key}（${fieldTypeLabel(change.from)} → ${fieldTypeLabel(change.to)}）`,
                      )
                      .join('、')}
              </p>
              {info.diff.removed.length > 0 || info.diff.typeChanged.length > 0 ? (
                <p className="field-warning">
                  停用后新表单不再显示、历史数据保留；简报/总报告数据源暂未调整。
                  {info.diff.typeChanged.length > 0 ? ' 同 key 改类型：历史数据保留，旧值可能无法按新类型解释。' : ''}
                </p>
              ) : null}
            </div>

            <div className="editor-row-actions">
              <button
                type="button"
                className="btn btn-primary btn-small"
                data-testid={`editor-sync-${formType}`}
                disabled={!info.hasChanges || Boolean(busyKind) || globalBusy}
                onClick={() => void syncTable(formType)}
              >
                {busyKind === 'sync' ? '同步中…' : '同步这张表'}
              </button>
              <button
                type="button"
                className="btn btn-secondary btn-small"
                data-testid={`editor-restore-${formType}`}
                disabled={!info.previousAvailable || Boolean(busyKind) || globalBusy}
                onClick={() => void restoreTable(formType)}
              >
                {busyKind === 'restore' ? '恢复中…' : '恢复上一版'}
              </button>
              {!info.hasChanges ? (
                <span className="field-hint">
                  {info.draft ? '本地草稿与已发布一致，无需同步。' : '这张表没有本地草稿。'}
                </span>
              ) : null}
              {!info.previousAvailable && !loadingMeta ? (
                <span className="field-hint">
                  {meta.historyError
                    ? `历史读取失败：${meta.historyError}`
                    : '没有可恢复的上一版。'}
                </span>
              ) : null}
            </div>

            {result ? (
              result.response ? (
                <div
                  className="editor-result"
                  data-testid={`editor-result-${formType}`}
                  role="status"
                >
                  <h3>
                    {result.kind === 'restore' ? '恢复上一版成功' : '同步成功'}（
                    {labelOf(formType)}）
                  </h3>
                  <p>
                    config_ver：<strong>{result.response.config_ver ?? '—'}</strong> · 字段数{' '}
                    {result.response.fields_count ?? '—'} · changed：
                    {String(result.response.changed)} · synced_at：
                    {result.response.synced_at ?? '—'}
                    {result.response.history_id ? ` · history_id：${result.response.history_id}` : ''}
                  </p>
                  {result.response.restored_from ? (
                    <p data-testid={`editor-restored-from-${formType}`}>
                      restored_from：id {result.response.restored_from.id}
                      {result.response.restored_from.saved_at
                        ? ` · 保存于 ${formatEditorSavedAt(result.response.restored_from.saved_at)}`
                        : ''}
                      {result.response.restored_from.config_ver_after
                        ? ` · config_ver_after ${result.response.restored_from.config_ver_after}`
                        : ''}
                    </p>
                  ) : null}
                  <p>
                    <strong>新增 key：</strong>
                    {result.response.added_keys && result.response.added_keys.length > 0
                      ? result.response.added_keys.join('、')
                      : '无'}
                  </p>
                  <p>
                    <strong>停用 key：</strong>
                    {result.response.removed_keys && result.response.removed_keys.length > 0
                      ? result.response.removed_keys.join('、')
                      : '无'}
                  </p>
                  <p>
                    <strong>warnings：</strong>
                  </p>
                  {result.response.warnings && result.response.warnings.length > 0 ? (
                    <ul className="editor-warning-list">
                      {result.response.warnings.map((warning, index) => (
                        <li key={index}>{warning}</li>
                      ))}
                    </ul>
                  ) : (
                    <p className="field-hint">无</p>
                  )}
                  {result.response.changed === false ? (
                    <p className="field-hint">
                      fields 与已发布完全一致：未写文件、未升版本、未记历史。
                    </p>
                  ) : null}
                </div>
              ) : (
                <div
                  className="banner banner-error"
                  role="alert"
                  data-testid={`editor-result-${formType}`}
                >
                  <p>
                    {result.kind === 'restore' ? '恢复上一版失败' : '同步失败'}：{result.error}
                    {result.code ? `（${result.code}）` : ''}
                  </p>
                  {result.errors && result.errors.length > 0 ? (
                    <ul className="editor-error-list" data-testid={`editor-result-errors-${formType}`}>
                      {result.errors.map((line, index) => (
                        <li key={index}>{line}</li>
                      ))}
                    </ul>
                  ) : null}
                </div>
              )
            ) : null}

            <div className="editor-history" data-testid={`editor-history-${formType}`}>
              <h3>发布历史（最近 20 条）</h3>
              {meta.historyError ? (
                <p className="field-error">
                  历史读取失败：{meta.historyError}（不影响本地草稿与编辑；页面不会崩溃）
                </p>
              ) : null}
              {meta.keysError ? (
                <p className="field-hint">
                  field-keys 读取失败（{meta.keysError}）；新增 key 的历史/新 key 标注已降级为仅按当前已发布 key 判断。
                </p>
              ) : null}
              {loadingMeta && !item ? (
                <LoadingBlock text="正在加载该表发布历史…" />
              ) : item ? (
                <>
                  <p className="field-hint">
                    可恢复上一版：{item.previous_available ? '是' : '否'}
                    {item.current_config_ver ? ` · 当前已发布 config_ver：${item.current_config_ver}` : ''}
                  </p>
                  {item.items && item.items.length > 0 ? (
                    <ul className="editor-history-list">
                      {item.items.map((historyItem) => (
                        <li key={historyItem.id} data-testid={`editor-history-item-${historyItem.id}`}>
                          <span className="editor-history-action">
                            {historyActionLabel(historyItem.action)}
                          </span>
                          <span>{formatEditorSavedAt(historyItem.saved_at)}</span>
                          <span>{historyItem.saved_by ?? '—'}</span>
                          <span>
                            {historyItem.config_ver_before ?? '—'} →{' '}
                            {historyItem.config_ver_after ?? '—'}
                          </span>
                          <span>{historyItem.field_count ?? '—'} 题</span>
                        </li>
                      ))}
                    </ul>
                  ) : (
                    <p className="field-hint">暂无发布历史。</p>
                  )}
                </>
              ) : !meta.historyError ? (
                <p className="field-hint">暂无发布历史。</p>
              ) : null}
            </div>
          </section>
        );
      })}

      <h2 className="section-title" data-testid="editor-report-sync-title">
        报告同步
      </h2>
      {reportsError ? (
        <div className="banner banner-error" role="alert" data-testid="report-sync-load-error">
          <p>报告配置读取失败：{reportsError}</p>
          <button type="button" className="btn btn-secondary btn-small" onClick={reloadReports}>
            重试加载报告配置
          </button>
        </div>
      ) : null}

      {REPORT_TYPES.map((reportType) => {
        const info = reportInfos[reportType];
        const meta = info.meta;
        const loadingMeta = reportMetaLoading[reportType];
        const busyKind = reportBusy[reportType];
        const result = reportResults[reportType];
        const item = meta.history;
        const itemLabel = reportItemWord(reportType);
        const localWarnings =
          formsData && info.draft
            ? collectReportWarnings(
                reportType,
                info.current as unknown as Record<string, unknown>,
                formsData,
              )
            : [];
        const idList = (list: string[] | undefined) =>
          list && list.length > 0 ? list.join('、') : '无';
        return (
          <section
            className="card editor-sync-card"
            key={reportType}
            data-testid={`report-sync-card-${reportType}`}
          >
            <div className="editor-sync-head">
              <h2 className="section-title">
                {REPORT_TYPE_LABEL[reportType]} <code>{reportType}</code>
              </h2>
              <span className="editor-sync-ver" data-testid={`report-sync-ver-${reportType}`}>
                已发布 report_ver：{reportsData?.report_ver ?? (reportsLoading ? '…' : '—')} ·{' '}
                {reportType === 'overview'
                  ? `列数 ${(info.published as OverviewReportConfig).columns?.length ?? 0}`
                  : `块数 ${(info.published as TacticReportConfig).blocks?.length ?? 0}`}
              </span>
            </div>

            <p data-testid={`report-sync-draft-${reportType}`}>
              <strong>本地草稿：</strong>
              {!info.draft
                ? '无草稿'
                : info.diff.changed
                  ? `有本地修改（保存于 ${formatEditorSavedAt(info.draft.savedAt)}，基准 report_ver ${info.draft.baseReportVer || '—'}）`
                  : `已存在但与已发布一致（保存于 ${formatEditorSavedAt(info.draft.savedAt)}）`}
            </p>

            <div className="editor-sync-diff" data-testid={`report-sync-diff-${reportType}`}>
              <p>
                <strong>差异计数：</strong>
                新增{itemLabel} {info.diff.addedIds.length} · 删除{itemLabel}{' '}
                {info.diff.removedIds.length} · 修改{itemLabel} {info.diff.changedIds.length}
                {info.diff.changed ? ' · 其它属性/顺序/设置有变化' : ''}
              </p>
              <p>
                <strong>新增{itemLabel}：</strong>
                {idList(info.diff.addedIds)}
              </p>
              <p>
                <strong>删除{itemLabel}：</strong>
                {idList(info.diff.removedIds)}
              </p>
              <p>
                <strong>修改{itemLabel}：</strong>
                {idList(info.diff.changedIds)}
              </p>
              {localWarnings.length > 0 ? (
                <div data-testid={`report-sync-warnings-${reportType}`}>
                  <p>
                    <strong>来源/配置提醒（本地粗检查，同步时服务端也会校验）：</strong>
                  </p>
                  <ul className="editor-warning-list">
                    {localWarnings.map((warning, index) => (
                      <li key={index}>{warning}</li>
                    ))}
                  </ul>
                </div>
              ) : null}
            </div>

            <div className="editor-row-actions">
              <button
                type="button"
                className="btn btn-primary btn-small"
                data-testid={`report-sync-${reportType}`}
                disabled={!info.hasChanges || Boolean(busyKind) || globalBusy || anyBusy}
                onClick={() => void syncReport(reportType)}
              >
                {busyKind === 'sync' ? '同步中…' : '同步这份报告'}
              </button>
              <button
                type="button"
                className="btn btn-secondary btn-small"
                data-testid={`report-restore-${reportType}`}
                disabled={!info.previousAvailable || Boolean(busyKind) || globalBusy || anyBusy}
                onClick={() => void restoreReport(reportType)}
              >
                {busyKind === 'restore' ? '恢复中…' : '恢复上一版'}
              </button>
              {!info.hasChanges ? (
                <span className="field-hint">
                  {info.draft
                    ? '本地草稿与已发布一致，无需同步。'
                    : '这份报告没有本地草稿：先到编辑页改配置并自动保存本地草稿。'}
                </span>
              ) : null}
              {!info.previousAvailable && !loadingMeta ? (
                <span className="field-hint">
                  {meta.historyError
                    ? `历史读取失败：${meta.historyError}`
                    : '没有可恢复的上一版。'}
                </span>
              ) : null}
            </div>

            {result ? (
              result.response ? (
                <div
                  className="editor-result"
                  data-testid={`report-result-${reportType}`}
                  role="status"
                >
                  <h3>
                    {result.kind === 'restore' ? '恢复上一版成功' : '同步成功'}（
                    {REPORT_TYPE_LABEL[reportType]}）
                  </h3>
                  <p>
                    report_ver：<strong>{result.response.report_ver ?? '—'}</strong> ·{' '}
                    {itemLabel}数 {result.response.item_count ?? '—'} · changed：
                    {String(result.response.changed)} · synced_at：
                    {result.response.synced_at ?? '—'}
                    {result.response.history_id
                      ? ` · history_id：${result.response.history_id}`
                      : ''}
                  </p>
                  {result.response.restored_from ? (
                    <p data-testid={`report-restored-from-${reportType}`}>
                      restored_from：id {result.response.restored_from.id}
                      {result.response.restored_from.saved_at
                        ? ` · 保存于 ${formatEditorSavedAt(result.response.restored_from.saved_at)}`
                        : ''}
                      {result.response.restored_from.report_ver_after
                        ? ` · report_ver_after ${result.response.restored_from.report_ver_after}`
                        : ''}
                    </p>
                  ) : null}
                  <p>
                    <strong>新增{itemLabel}：</strong>
                    {idList(result.response.added_ids)}
                  </p>
                  <p>
                    <strong>删除{itemLabel}：</strong>
                    {idList(result.response.removed_ids)}
                  </p>
                  <p>
                    <strong>修改{itemLabel}：</strong>
                    {idList(result.response.changed_ids)}
                  </p>
                  <p>
                    <strong>warnings：</strong>
                  </p>
                  {result.response.warnings && result.response.warnings.length > 0 ? (
                    <ul className="editor-warning-list">
                      {result.response.warnings.map((warning, index) => (
                        <li key={index}>{warning}</li>
                      ))}
                    </ul>
                  ) : (
                    <p className="field-hint">无</p>
                  )}
                  {result.response.changed === false ? (
                    <p className="field-hint">
                      配置与已发布完全一致：未写文件、未升 report_ver、未记历史。
                    </p>
                  ) : null}
                </div>
              ) : (
                <div
                  className="banner banner-error"
                  role="alert"
                  data-testid={`report-result-${reportType}`}
                >
                  <p>
                    {result.kind === 'restore' ? '恢复上一版失败' : '同步失败'}：{result.error}
                    {result.code ? `（${result.code}）` : ''}
                  </p>
                  {result.errors && result.errors.length > 0 ? (
                    <ul
                      className="editor-error-list"
                      data-testid={`report-result-errors-${reportType}`}
                    >
                      {result.errors.map((line, index) => (
                        <li key={index}>{line}</li>
                      ))}
                    </ul>
                  ) : null}
                </div>
              )
            ) : null}

            <div className="editor-history" data-testid={`report-history-${reportType}`}>
              <h3>发布历史（最近 20 条）</h3>
              {meta.historyError ? (
                <p className="field-error">
                  历史读取失败：{meta.historyError}（不影响本地草稿与编辑；页面不会崩溃）
                </p>
              ) : null}
              {loadingMeta && !item ? (
                <LoadingBlock text="正在加载该报告发布历史…" />
              ) : item ? (
                <>
                  <p className="field-hint">
                    可恢复上一版：{item.previous_available ? '是' : '否'}
                    {item.current_report_ver
                      ? ` · 当前已发布 report_ver：${item.current_report_ver}`
                      : ''}
                  </p>
                  {item.items && item.items.length > 0 ? (
                    <ul className="editor-history-list">
                      {item.items.map((historyItem) => (
                        <li
                          key={historyItem.id}
                          data-testid={`report-history-item-${historyItem.id}`}
                        >
                          <span className="editor-history-action">
                            {historyActionLabel(historyItem.action)}
                          </span>
                          <span>{formatEditorSavedAt(historyItem.saved_at)}</span>
                          <span>{historyItem.saved_by ?? '—'}</span>
                          <span>
                            {historyItem.report_ver_before ?? '—'} →{' '}
                            {historyItem.report_ver_after ?? '—'}
                          </span>
                          <span>
                            {historyItem.item_count ?? '—'} {itemLabel}
                          </span>
                        </li>
                      ))}
                    </ul>
                  ) : (
                    <p className="field-hint">暂无发布历史。</p>
                  )}
                </>
              ) : !meta.historyError ? (
                <p className="field-hint">暂无发布历史。</p>
              ) : null}
            </div>
          </section>
        );
      })}

      <p className="field-hint editor-page-foot">
        同步/恢复成功后会自动清除该表的本地编辑器草稿、刷新已发布缓存与该表历史；
        报告同步/恢复成功后同样会清除该报告的本地草稿并刷新 report_ver 与历史（报告与表单互不影响）。
        被停用的 key 只影响新表单显示，历史数据仍保留在数据库。表单级设置（label/title/description/sections 等）不在此处修改。
      </p>
    </PageShell>
  );
}
