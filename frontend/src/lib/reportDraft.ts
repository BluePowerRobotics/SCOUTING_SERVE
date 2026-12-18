import type {
  OverviewColumn,
  ReportType,
  TacticBlock,
  TacticSettings,
} from '../api/types';

/**
 * 报告编辑器本地草稿（docs/03 §14.10 / docs/30 §6.2）：
 * 键 `scouting.editor.report.draft.v1:${reportType}`，值：
 * `{"v":1,"reportType":"overview","baseReportVer":"1.0.0","savedAt":"...","report":{"columns":[...]}}`
 * （tactic 的 report 为 `{blocks:[...], settings:{...}}`）。
 *
 * 与队员草稿不同：不因 report_ver 变化自动丢弃（编辑者自己的草稿优先，同步即覆盖）；
 * 读取容错：坏 JSON / 结构不对 / 未知 reportType 一律当无草稿处理并清理该键。
 */
export const REPORT_DRAFT_KEY_PREFIX = 'scouting.editor.report.draft.v1';

export interface ReportDraftRecord {
  v: 1;
  reportType: ReportType;
  baseReportVer: string;
  savedAt: string;
  report: OverviewReportConfigLike | TacticReportConfigLike;
}

export interface OverviewReportConfigLike {
  columns: OverviewColumn[];
}

export interface TacticReportConfigLike {
  blocks: TacticBlock[];
  settings?: TacticSettings;
}

export interface LoadedReportDraft {
  key: string;
  reportType: ReportType;
  baseReportVer: string;
  savedAt: string;
  report: OverviewReportConfigLike | TacticReportConfigLike;
}

export function reportDraftKey(reportType: ReportType): string {
  return `${REPORT_DRAFT_KEY_PREFIX}:${reportType}`;
}

function safeGet(key: string): string | null {
  try {
    return window.localStorage.getItem(key);
  } catch {
    return null;
  }
}

function safeRemove(key: string) {
  try {
    window.localStorage.removeItem(key);
  } catch {
    // 忽略：localStorage 不可用不影响页面
  }
}

function isObject(value: unknown): value is Record<string, unknown> {
  return Boolean(value) && typeof value === 'object' && !Array.isArray(value);
}

function isColumnLike(value: unknown): value is OverviewColumn {
  if (!isObject(value)) return false;
  return typeof value.id === 'string' && typeof value.label === 'string' && typeof value.kind === 'string';
}

function isBlockLike(value: unknown): value is TacticBlock {
  if (!isObject(value)) return false;
  return typeof value.id === 'string' && typeof value.title === 'string' && typeof value.kind === 'string';
}

function isValidReport(reportType: ReportType, report: unknown): boolean {
  if (!isObject(report)) return false;
  if (reportType === 'overview') {
    return Array.isArray(report.columns) && report.columns.every(isColumnLike);
  }
  if (!Array.isArray(report.blocks) || !report.blocks.every(isBlockLike)) return false;
  if (report.settings !== undefined && !isObject(report.settings)) return false;
  return true;
}

/** 读报告草稿；结构不对/未知 reportType 时清理该键并返回 null。 */
export function loadReportDraft(reportType: ReportType): LoadedReportDraft | null {
  const key = reportDraftKey(reportType);
  const raw = safeGet(key);
  if (!raw) return null;
  let parsed: unknown;
  try {
    parsed = JSON.parse(raw);
  } catch {
    safeRemove(key);
    return null;
  }
  if (!isObject(parsed)) {
    safeRemove(key);
    return null;
  }
  const record = parsed as Partial<ReportDraftRecord>;
  if (
    record.v !== 1 ||
    record.reportType !== reportType ||
    typeof record.savedAt !== 'string' ||
    !record.savedAt ||
    !isValidReport(reportType, record.report) ||
    (record.baseReportVer !== undefined && typeof record.baseReportVer !== 'string')
  ) {
    safeRemove(key);
    return null;
  }
  return {
    key,
    reportType,
    baseReportVer: typeof record.baseReportVer === 'string' ? record.baseReportVer : '',
    savedAt: record.savedAt,
    report: record.report as OverviewReportConfigLike | TacticReportConfigLike,
  };
}

/** 立即写入报告草稿；失败（配额满/隐私模式）返回 null。 */
export function saveReportDraft(
  reportType: ReportType,
  baseReportVer: string,
  report: OverviewReportConfigLike | TacticReportConfigLike,
  now = new Date(),
): ReportDraftRecord | null {
  const record: ReportDraftRecord = {
    v: 1,
    reportType,
    baseReportVer,
    savedAt: now.toISOString(),
    report,
  };
  try {
    window.localStorage.setItem(reportDraftKey(reportType), JSON.stringify(record));
    return record;
  } catch {
    return null;
  }
}

export function clearReportDraft(reportType: ReportType) {
  safeRemove(reportDraftKey(reportType));
}

/** 深拷贝报告配置（编辑状态与已发布/草稿解耦）。 */
export function cloneReport<T>(report: T): T {
  return JSON.parse(JSON.stringify(report)) as T;
}
