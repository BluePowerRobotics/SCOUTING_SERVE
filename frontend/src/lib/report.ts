/**
 * 报告总表（docs/03 §10.4，16 列）的纯函数：表头映射、单元格文本、排序、分类筛选、当前表 CSV。
 *
 * 拆出来是为了能在 node 里直接喂假数据断言（排序空值沉底、CSV 列序、n 角标），
 * 免得「只有肉眼点页面」才知道对不对。
 */
import type {
  OverviewColumn,
  PickStatus,
  ReportFormat,
  ReportOverview,
  ReportPick,
  ReportRow,
  ReportPhoto,
} from '../api/types';

export type ReportColumnKind =
  | 'team'
  | 'photo'
  | 'text'
  | 'score'
  | 'number'
  | 'rate'
  | 'flower'
  | 'boolean'
  | 'rp'
  | 'pick';

export interface ReportColumnSpec {
  /** rows[] 里的英文字段名（旧列）/ column.id（§14.4 动态列）。 */
  key: string;
  kind: ReportColumnKind;
  /** 该格参与统计的场次数（docs/03 §10.4 的 `*_n`）。 */
  nKey?: string;
}

export interface ReportColumn extends ReportColumnSpec {
  id: string;
  label: string;
  /** §14.4 动态列：数据读 row.metrics[column.key] / metric_n[column.key]，不读旧字段。 */
  metric?: boolean;
  /** show_n：false 时不显示 n 角标（缺省 true）。 */
  showN?: boolean;
  /** metric 列原始格式（percent/score/number/boolean/text）。 */
  format?: ReportFormat;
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

/** 动态列 kind：metric 的 format → 渲染 kind；固定列按 kind 直映。 */
function dynamicColumnKind(spec: OverviewColumn): ReportColumnKind {
  switch (spec.kind) {
    case 'team_key':
      return 'team';
    case 'photo':
      return 'photo';
    case 'pick':
      return 'pick';
    case 'rp':
      return 'rp';
    case 'metric':
    default:
      switch (spec.format ?? 'number') {
        case 'percent':
          return 'rate';
        case 'score':
          return 'score';
        case 'boolean':
          return 'boolean';
        case 'text':
          return 'text';
        case 'number':
        default:
          return 'number';
      }
  }
}

/**
 * §14.4 动态列：优先用接口的 `column_specs`（可见列、按配置序，数据读 metrics/metric_n）；
 * 旧后端没有 column_specs 时退回「columns 中文表头 → 固定 16 列」的旧逻辑。
 */
export function buildReportColumns(data: ReportOverview | null): ReportColumn[] {
  const specs = Array.isArray(data?.column_specs) ? data.column_specs : [];
  if (specs.length > 0) {
    return specs
      .filter((spec) => spec && typeof spec.id === 'string' && spec.visible !== false)
      .map((spec) => ({
        id: spec.id,
        key: spec.id,
        label: typeof spec.label === 'string' && spec.label ? spec.label : spec.id,
        kind: dynamicColumnKind(spec),
        metric: true,
        showN: spec.show_n !== false,
        format: spec.format,
      }));
  }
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

/**
 * 列值读取（§14.4）：动态列（metric=true）优先读 `row.metrics[column.key]`；
 * 旧列继续读旧字段（team_key/photo/pick/rp_estimate/last60_flower 或 row[column.key]）。
 */
function rawValue(row: ReportRow, column: ReportColumn): unknown {
  if (column.metric) {
    if (row.metrics && Object.prototype.hasOwnProperty.call(row.metrics, column.key)) {
      return row.metrics[column.key];
    }
    // metrics 缺失时尽量退回旧字段，页面不白
    switch (column.kind) {
      case 'team':
        return row.team_key;
      case 'photo':
        return row.photo;
      case 'pick':
        return row.pick;
      case 'rp':
        return row.rp_estimate ?? row[column.key];
      default:
        return row[column.key];
    }
  }
  switch (column.kind) {
    case 'team':
      return row.team_key;
    case 'photo':
      return row.photo;
    case 'pick':
      return row.pick;
    case 'rp':
      return row.rp_estimate;
    case 'flower':
      return row.last60_flower;
    default:
      return row[column.key];
  }
}

/** 该列对应的照片对象（动态 photo 列读 metrics[column.id]）。 */
export function rowPhoto(row: ReportRow, column?: ReportColumn): ReportPhoto | null {
  if (!column) return row.photo ?? null;
  const value = rawValue(row, column);
  if (value && typeof value === 'object' && !Array.isArray(value)) return value as ReportPhoto;
  if (value === null || value === undefined) return null;
  return row.photo ?? null;
}

/** 该列对应的选盟对象（动态 pick 列读 metrics[column.id]）。 */
export function rowPick(row: ReportRow, column?: ReportColumn): ReportPick | null {
  if (!column) return row.pick ?? null;
  const value = rawValue(row, column);
  if (value && typeof value === 'object' && !Array.isArray(value)) return value as ReportPick;
  if (value === null) return null;
  return row.pick ?? null;
}

export function hasPhoto(row: ReportRow, column?: ReportColumn): boolean {
  const photo = rowPhoto(row, column);
  return Boolean(photo?.rel_path || photo?.thumb_rel_path);
}

/** 单元格显示文本；`—` 表示「还没有人观察到」，不是 0（D-009）。 */
export function cellText(row: ReportRow, column: ReportColumn): string {
  switch (column.kind) {
    case 'team': {
      const value = rawValue(row, column);
      return typeof value === 'string' && value.trim() ? value.trim() : '—';
    }
    case 'photo':
      return hasPhoto(row, column) ? '' : '—';
    case 'text': {
      const value = rawValue(row, column);
      if (typeof value === 'string') return value.trim() || '—';
      if (typeof value === 'number') return formatReportNumber(value);
      return '—';
    }
    case 'boolean': {
      const value = rawValue(row, column);
      return typeof value === 'boolean' ? (value ? '是' : '否') : '—';
    }
    case 'score':
    case 'number':
      return formatReportNumber(rawValue(row, column));
    case 'rate':
      return formatReportRate(rawValue(row, column));
    case 'flower': {
      const value = rawValue(row, column);
      if (typeof value === 'boolean') return value ? '会' : '不会';
      const rate = toNumber(value);
      return rate === null ? '—' : formatReportRate(rate);
    }
    case 'rp':
      // 官方场均 RP 快照（后台导入）；没导入显示占位，调用方负责加 title。
      return formatReportRp(rawValue(row, column));
    case 'pick':
      return formatPickText(rowPick(row, column));
    default:
      return '—';
  }
}

/** 该格参与统计的场次数；没有 nKey 的列返回 null；show_n=false 也不显示。 */
export function cellN(row: ReportRow, column: ReportColumn): number | null {
  if (column.showN === false) return null;
  if (column.metric) {
    const n = row.metric_n?.[column.key];
    return typeof n === 'number' && Number.isFinite(n) ? n : null;
  }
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
    case 'team': {
      const value = rawValue(row, column);
      return typeof value === 'string' && value.trim() ? value.trim() : null;
    }
    case 'photo': {
      const photo = rowPhoto(row, column);
      const path = photo?.rel_path ?? photo?.thumb_rel_path;
      return path || null;
    }
    case 'pick':
      return pickRank(rowPick(row, column));
    case 'flower': {
      const value = rawValue(row, column);
      if (typeof value === 'boolean') return value ? 1 : 0;
      return toNumber(value);
    }
    case 'boolean': {
      const value = rawValue(row, column);
      if (typeof value === 'boolean') return value ? 1 : 0;
      return null;
    }
    case 'score':
    case 'number':
    case 'rate':
    case 'rp':
      return toNumber(rawValue(row, column));
    default: {
      const value = rawValue(row, column);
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
    case 'team': {
      const value = rawValue(row, column);
      return typeof value === 'string' ? value : '';
    }
    case 'photo':
      return rowPhoto(row, column)?.rel_path ?? '';
    case 'boolean': {
      const value = rawValue(row, column);
      return typeof value === 'boolean' ? (value ? '是' : '否') : '';
    }
    case 'flower': {
      const value = rawValue(row, column);
      if (typeof value === 'boolean') return value ? '会' : '不会';
      const rate = toNumber(value);
      return rate === null ? '' : formatReportRate(rate);
    }
    case 'rp': {
      const num = toNumber(rawValue(row, column));
      return num === null ? '' : String(num);
    }
    case 'pick': {
      const pick = rowPick(row, column);
      return pick ? formatPickText(pick) : '';
    }
    case 'rate': {
      const num = toNumber(rawValue(row, column));
      // 导出保留 API 原值（0–1 比例），方便在表格软件里自己算均值。
      return num === null ? '' : String(num);
    }
    case 'score':
    case 'number': {
      const num = toNumber(rawValue(row, column));
      return num === null ? '' : String(num);
    }
    default: {
      const value = rawValue(row, column);
      if (Array.isArray(value)) return value.map((item) => String(item)).join('、');
      if (typeof value === 'string') return value.trim();
      return value === null || value === undefined ? '' : String(value);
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
