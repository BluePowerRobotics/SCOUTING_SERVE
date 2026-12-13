/**
 * 报告总表（docs/03 §10.4，16 列）的纯函数：表头映射、单元格文本、排序、分类筛选、当前表 CSV。
 *
 * 拆出来是为了能在 node 里直接喂假数据断言（排序空值沉底、CSV 列序、n 角标），
 * 免得「只有肉眼点页面」才知道对不对。
 */
import type { PickStatus, ReportOverview, ReportPick, ReportRow } from '../api/types';

export type ReportColumnKind =
  | 'team'
  | 'photo'
  | 'text'
  | 'score'
  | 'number'
  | 'rate'
  | 'flower'
  | 'rp'
  | 'pick';

export interface ReportColumnSpec {
  /** rows[] 里的英文字段名。 */
  key: string;
  kind: ReportColumnKind;
  /** 该格参与统计的场次数（docs/03 §10.4 的 `*_n`）。 */
  nKey?: string;
}

export interface ReportColumn extends ReportColumnSpec {
  id: string;
  label: string;
}

export type ReportCategoryFilter = 'all' | 'ally' | 'rival';
export type SortDirection = 'asc' | 'desc';

export interface ReportSort {
  /** 列 key（不是中文表头）。 */
  key: string;
  dir: SortDirection;
}

/** docs/03 §10.4 的 16 个中文表头（后端 columns 与此同序，前端不重排）。 */
export const REPORT_COLUMNS: ReadonlyArray<{ label: string; spec: ReportColumnSpec }> = [
  { label: '队号', spec: { key: 'team_key', kind: 'team' } },
  { label: '照片', spec: { key: 'photo', kind: 'photo' } },
  { label: '底盘类型', spec: { key: 'drivetrain', kind: 'text' } },
  { label: '自动稳定', spec: { key: 'auto_stability', kind: 'score', nKey: 'auto_stability_n' } },
  {
    label: '循环数',
    spec: { key: 'avg_teleop_cycles', kind: 'number', nKey: 'avg_teleop_cycles_n' },
  },
  {
    label: '末60s花区',
    spec: { key: 'last60_flower', kind: 'flower', nKey: 'last60_flower_n' },
  },
  {
    label: '小球命中率',
    spec: { key: 'avg_pollen_accuracy', kind: 'rate', nKey: 'avg_pollen_accuracy_n' },
  },
  {
    label: '大球命中率',
    spec: { key: 'avg_nectar_accuracy', kind: 'rate', nKey: 'avg_nectar_accuracy_n' },
  },
  { label: '总命中率', spec: { key: 'avg_total_accuracy', kind: 'rate', nKey: 'avg_total_accuracy_n' } },
  {
    label: '耐撞(1-5)',
    spec: { key: 'collision_score', kind: 'score', nKey: 'collision_score_n' },
  },
  {
    label: '防守强度(1-5)',
    spec: { key: 'defense_score', kind: 'score', nKey: 'defense_score_n' },
  },
  {
    label: '速度印象(1-5)',
    spec: { key: 'speed_score', kind: 'score', nKey: 'speed_score_n' },
  },
  { label: 'RP贡献', spec: { key: 'rp_estimate', kind: 'rp' } },
  { label: '建议选盟', spec: { key: 'pick', kind: 'pick' } },
  { label: '近端命中', spec: { key: 'avg_near_accuracy', kind: 'rate', nKey: 'avg_near_accuracy_n' } },
  { label: '远端命中', spec: { key: 'avg_far_accuracy', kind: 'rate', nKey: 'avg_far_accuracy_n' } },
];

/** 表头可能被写成全角括号或带空格，先归一化再查表。 */
function normalizeLabel(label: string): string {
  return label.replace(/\s+/g, '').replace(/（/g, '(').replace(/）/g, ')');
}

const SPEC_BY_LABEL = new Map<string, ReportColumnSpec>(
  REPORT_COLUMNS.map((item) => [normalizeLabel(item.label), item.spec]),
);
const SPEC_BY_KEY = new Map<string, ReportColumnSpec>(
  REPORT_COLUMNS.map((item) => [item.spec.key, item.spec]),
);

function specFor(label: string): ReportColumnSpec {
  return (
    SPEC_BY_LABEL.get(normalizeLabel(label)) ??
    // 后端若某天回的是英文字段名而不是中文表头，也认得出来。
    SPEC_BY_KEY.get(label) ?? { key: label, kind: 'text' }
  );
}

/**
 * 表头**完全由接口 columns 驱动**（顺序就是后端给的顺序）；
 * 只在接口没给 columns 时才退回契约里的 16 列。
 */
export function buildReportColumns(data: ReportOverview | null): ReportColumn[] {
  const raw =
    Array.isArray(data?.columns) && data.columns.length > 0
      ? data.columns
      : REPORT_COLUMNS.map((item) => item.label);
  return raw.map((label) => {
    const spec = specFor(label);
    return { id: spec.key, label, ...spec };
  });
}

/* ------------------------------------------------------------------ */
/* 单元格格式化                                                        */
/* ------------------------------------------------------------------ */

function toNumber(value: unknown): number | null {
  if (typeof value === 'number') return Number.isFinite(value) ? value : null;
  if (typeof value === 'string' && value.trim()) {
    const parsed = Number(value);
    return Number.isFinite(parsed) ? parsed : null;
  }
  return null;
}

/** 1–5 评分/个数：整数原样，小数留一位。 */
export function formatReportNumber(value: unknown): string {
  const num = toNumber(value);
  if (num === null) return '—';
  return Number.isInteger(num) ? String(num) : String(Math.round(num * 10) / 10);
}

/** 命中率：库里是 0–1 的比例，显示成百分比；容忍后端误传 0–100。 */
export function formatReportRate(value: unknown): string {
  const num = toNumber(value);
  if (num === null) return '—';
  if (num >= 0 && num <= 1) return `${Math.round(num * 100)}%`;
  return `${Math.round(num)}%`;
}

/** 官方场均 RP（docs/04 §14，D-164）：官网排行榜口径是两位小数（5.50 / 4.17）。 */
export function formatReportRp(value: unknown): string {
  const num = toNumber(value);
  if (num === null) return '—';
  return num.toFixed(2);
}

const PICK_STATUS_TEXT: Record<PickStatus, string> = {
  candidate: '候选',
  picked: '已选',
  excluded: '排除',
};

export function pickStatusLabel(status: PickStatus | null | undefined): string {
  return status ? PICK_STATUS_TEXT[status] : '未评价';
}

export function pickStarsText(stars: number | null | undefined): string {
  if (typeof stars !== 'number' || !Number.isFinite(stars)) return '';
  const filled = Math.max(0, Math.min(5, Math.round(stars)));
  return `${'★'.repeat(filled)}${'☆'.repeat(5 - filled)}`;
}

/** 「建议选盟」单元格的文字（下拉里另有一套控件，这里只用于 CSV/无障碍）。 */
export function formatPickText(pick: ReportPick | null | undefined): string {
  if (!pick || (!pick.status && !pick.stars)) return '未评价';
  const parts = [pickStatusLabel(pick.status)];
  const stars = pickStarsText(pick.stars);
  if (stars) parts.push(stars);
  if (pick.note) parts.push(pick.note);
  return parts.join(' · ');
}

export function hasPhoto(row: ReportRow): boolean {
  return Boolean(row.photo?.rel_path || row.photo?.thumb_rel_path);
}

/** 单元格显示文本；`—` 表示「还没有人观察到」，不是 0（D-009）。 */
export function cellText(row: ReportRow, column: ReportColumn): string {
  switch (column.kind) {
    case 'team':
      return row.team_key?.trim() || '—';
    case 'photo':
      return hasPhoto(row) ? '' : '—';
    case 'text': {
      const value = row[column.key];
      return typeof value === 'string' && value.trim() ? value.trim() : '—';
    }
    case 'score':
    case 'number':
      return formatReportNumber(row[column.key]);
    case 'rate':
      return formatReportRate(row[column.key]);
    case 'flower': {
      const value = row.last60_flower;
      if (typeof value === 'boolean') return value ? '会' : '不会';
      const rate = toNumber(value);
      return rate === null ? '—' : formatReportRate(rate);
    }
    case 'rp':
      // 官方场均 RP 快照（后台导入）；没导入显示占位，调用方负责加 title。
      return formatReportRp(row[column.key]);
    case 'pick':
      return formatPickText(row.pick);
    default:
      return '—';
  }
}

/** 该格参与统计的场次数；没有 nKey 的列返回 null。 */
export function cellN(row: ReportRow, column: ReportColumn): number | null {
  if (!column.nKey) return null;
  return toNumber(row[column.nKey]);
}

/** 样本 <2（含 0）时数字不可信，格子要加淡黄底 + 「样本少」提示（D-097）。 */
export function isThinCell(row: ReportRow, column: ReportColumn): boolean {
  const n = cellN(row, column);
  if (n === null) return false;
  return n < 2;
}

/* ------------------------------------------------------------------ */
/* 分类筛选 / 排序                                                     */
/* ------------------------------------------------------------------ */

export function filterReportRows(rows: ReportRow[], filter: ReportCategoryFilter): ReportRow[] {
  if (filter === 'all') return rows;
  return rows.filter((row) => row.category === filter);
}

export function countReportRows(rows: ReportRow[]): Record<ReportCategoryFilter, number> {
  return {
    all: rows.length,
    ally: rows.filter((row) => row.category === 'ally').length,
    rival: rows.filter((row) => row.category === 'rival').length,
  };
}

/** 点表头三态：无 → 升序 → 降序 → 无（回到默认比赛顺序）。 */
export function nextSort(current: ReportSort | null, key: string): ReportSort | null {
  if (!current || current.key !== key) return { key, dir: 'asc' };
  if (current.dir === 'asc') return { key, dir: 'desc' };
  return null;
}

function pickRank(pick: ReportPick | null | undefined): number {
  if (!pick) return 0;
  switch (pick.status) {
    case 'picked':
      return 4;
    case 'candidate':
      return 3;
    case 'excluded':
      return 1;
    default:
      return pick.stars ? 2 : 0;
  }
}

/** 参与排序的标量；null/空串视为「没有数据」，永远排最后。 */
function sortValue(row: ReportRow, column: ReportColumn): number | string | null {
  switch (column.kind) {
    case 'team':
      return row.team_key?.trim() || null;
    case 'photo': {
      const path = row.photo?.rel_path ?? row.photo?.thumb_rel_path;
      return path || null;
    }
    case 'pick':
      return pickRank(row.pick);
    case 'flower': {
      if (typeof row.last60_flower === 'boolean') return row.last60_flower ? 1 : 0;
      return toNumber(row.last60_flower);
    }
    case 'score':
    case 'number':
    case 'rate':
      return toNumber(row[column.key]);
    case 'rp':
      return toNumber(row[column.key]);
    default: {
      const value = row[column.key];
      if (typeof value === 'string') return value.trim() || null;
      if (typeof value === 'number') return Number.isFinite(value) ? value : null;
      return null;
    }
  }
}

function compareValues(a: number | string | null, b: number | string | null): number {
  if (typeof a === 'number' && typeof b === 'number') return a - b;
  return String(a).localeCompare(String(b), 'zh-CN', { numeric: true });
}

/**
 * 排序：空值**永远沉底**（与升/降方向无关）；同值时按队号排，避免每次刷新顺序乱跳。
 * `sort` 为 null 时用默认口径：比赛顺序（match_order）升序，无记录的排最后。
 */
export function sortReportRows(
  rows: ReportRow[],
  columns: ReportColumn[],
  sort: ReportSort | null,
): ReportRow[] {
  const byKey = new Map(columns.map((column) => [column.key, column]));
  const compareTeam = (a: ReportRow, b: ReportRow) =>
    String(a.team_key ?? '').localeCompare(String(b.team_key ?? ''), 'zh-CN', { numeric: true });

  const column = sort ? byKey.get(sort.key) ?? null : null;

  return [...rows].sort((a, b) => {
    if (!sort || !column) {
      const aOrder = toNumber(a.match_order);
      const bOrder = toNumber(b.match_order);
      if (aOrder === null && bOrder === null) return compareTeam(a, b);
      if (aOrder === null) return 1;
      if (bOrder === null) return -1;
      if (aOrder !== bOrder) return aOrder - bOrder;
      return compareTeam(a, b);
    }

    const aValue = sortValue(a, column);
    const bValue = sortValue(b, column);
    // 空值不参与「方向」翻转：升序降序都把「—」放在最后一行。
    if (aValue === null && bValue === null) return compareTeam(a, b);
    if (aValue === null) return 1;
    if (bValue === null) return -1;
    const diff = compareValues(aValue, bValue);
    if (diff !== 0) return sort.dir === 'asc' ? diff : -diff;
    return compareTeam(a, b);
  });
}

/* ------------------------------------------------------------------ */
/* 当前表 CSV                                                          */
/* ------------------------------------------------------------------ */

function escapeCsv(value: string): string {
  if (/[",\n\r]/.test(value)) return `"${value.replace(/"/g, '""')}"`;
  return value;
}

function csvCell(row: ReportRow, column: ReportColumn): string {
  switch (column.kind) {
    case 'team':
      return row.team_key ?? '';
    case 'photo':
      return row.photo?.rel_path ?? '';
    case 'flower': {
      const value = row.last60_flower;
      if (typeof value === 'boolean') return value ? '会' : '不会';
      const rate = toNumber(value);
      return rate === null ? '' : formatReportRate(rate);
    }
    case 'rp': {
      const num = toNumber(row[column.key]);
      return num === null ? '' : String(num);
    }
    case 'pick':
      return row.pick ? formatPickText(row.pick) : '';
    case 'rate': {
      const num = toNumber(row[column.key]);
      // 导出保留 API 原值（0–1 比例），方便在表格软件里自己算均值。
      return num === null ? '' : String(num);
    }
    case 'score':
    case 'number': {
      const num = toNumber(row[column.key]);
      return num === null ? '' : String(num);
    }
    default: {
      const value = row[column.key];
      return typeof value === 'string' ? value.trim() : value === null || value === undefined ? '' : String(value);
    }
  }
}

/** 当前筛选 + 排序后的表导出：表头就是接口给的（16 列）表头，缺失留空。 */
export function buildCurrentCsv(columns: ReportColumn[], rows: ReportRow[]): string {
  const lines = [columns.map((column) => escapeCsv(column.label)).join(',')];
  for (const row of rows) {
    lines.push(columns.map((column) => escapeCsv(csvCell(row, column))).join(','));
  }
  return lines.join('\r\n');
}
