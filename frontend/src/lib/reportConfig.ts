import type {
  BuiltinProcessorName,
  FormsResponse,
  OverviewColumn,
  OverviewColumnKind,
  ReportFormat,
  ReportProcessor,
  ReportSource,
  ReportType,
  ScalarProcessorType,
  TacticBlock,
  TacticBlockKind,
  TacticSettings,
} from '../api/types';

/**
 * 报告配置编辑器（docs/03 §14.2～§14.3 / docs/30 §6）的纯函数与常量：
 * 报告类型/kind/processor 选项、默认配置工厂、稳定签名与差异、来源 key 警告、粗校验提示。
 * 真正的完整校验以服务端为准（sync/preview 返回 REPORT_CONFIG_INVALID + errors）。
 */
export const REPORT_TYPES: ReportType[] = ['overview', 'tactic'];

export const REPORT_TYPE_LABEL: Record<ReportType, string> = {
  overview: '总览报告',
  tactic: '战术简报',
};

export function isReportType(value: string | null | undefined): value is ReportType {
  return value === 'overview' || value === 'tactic';
}

export const REPORT_COLOR_PALETTE = [
  '#0b57d0',
  '#c026d3',
  '#059669',
  '#d97706',
  '#7c3aed',
  '#dc2626',
  '#0891b2',
  '#65a30d',
  '#db2777',
  '#475569',
];

export function pickColor(index: number): string {
  return REPORT_COLOR_PALETTE[index % REPORT_COLOR_PALETTE.length];
}

export const REPORT_FORMAT_OPTIONS: Array<{ value: ReportFormat; label: string }> = [
  { value: 'number', label: '数字（number）' },
  { value: 'percent', label: '百分比（percent，0–1）' },
  { value: 'score', label: '评分（score）' },
  { value: 'boolean', label: '是否（boolean）' },
  { value: 'text', label: '文本（text）' },
];

export function formatLabel(format: string | undefined): string {
  return REPORT_FORMAT_OPTIONS.find((item) => item.value === format)?.label ?? format ?? 'number';
}

export const OVERVIEW_COLUMN_KIND_OPTIONS: Array<{ value: OverviewColumnKind; label: string }> = [
  { value: 'metric', label: '数据列（metric）' },
  { value: 'team_key', label: '队号（固定列）' },
  { value: 'photo', label: '照片（固定列）' },
  { value: 'pick', label: '建议选盟（固定列）' },
  { value: 'rp', label: 'RP贡献（固定列）' },
];

export function columnKindLabel(kind: string): string {
  return OVERVIEW_COLUMN_KIND_OPTIONS.find((item) => item.value === kind)?.label ?? kind;
}

export const TACTIC_BLOCK_KIND_OPTIONS: Array<{ value: TacticBlockKind; label: string }> = [
  { value: 'tap_dots', label: '打点 / 热区（tap_dots）' },
  { value: 'paths', label: '路径（paths）' },
  { value: 'rate', label: '比例（rate）' },
  { value: 'collision', label: '耐撞评分（collision）' },
  { value: 'metric', label: '指标（metric）' },
];

export function blockKindLabel(kind: string): string {
  return TACTIC_BLOCK_KIND_OPTIONS.find((item) => item.value === kind)?.label ?? kind;
}

export const SCALAR_PROCESSOR_OPTIONS: Array<{ value: ScalarProcessorType; label: string }> = [
  { value: 'mean', label: 'mean · 均值' },
  { value: 'sum', label: 'sum · 合计' },
  { value: 'min', label: 'min · 最小' },
  { value: 'max', label: 'max · 最大' },
  { value: 'median', label: 'median · 中位数' },
  { value: 'count', label: 'count · 非空个数' },
  { value: 'count_distinct', label: 'count_distinct · 去重个数' },
  { value: 'rate', label: 'rate · 比例' },
  { value: 'latest', label: 'latest · 最近一条' },
  { value: 'first', label: 'first · 最早一条' },
  { value: 'all', label: 'all · 全部值' },
  { value: 'unique_all', label: 'unique_all · 去重全部值' },
  { value: 'first_non_empty', label: 'first_non_empty · 第一个非空来源' },
  { value: 'formula', label: 'formula · 公式' },
  { value: 'builtin', label: 'builtin · 内置计算器' },
];

export const BUILTIN_OPTIONS: Array<{
  value: BuiltinProcessorName;
  label: string;
  aliases: string;
  hint: string;
}> = [
  {
    value: 'auto_stability',
    label: 'auto_stability · 自动稳定',
    aliases: 'park, balls, attempts',
    hint: 'sources 必须含别名 park（布尔）、balls（数字）、attempts（数字）；按实际存在分量 0.5 权重归一。',
  },
  {
    value: 'collision_score',
    label: 'collision_score · 耐撞评分',
    aliases: 'collision_effect',
    hint: 'sources 含别名 collision_effect；每行取 mapping 中有效症状的最低分再取均值。',
  },
  {
    value: 'interference_score',
    label: 'interference_score · 干扰评分',
    aliases: 'score, legacy',
    hint: 'sources 含 score（interference_score）与 legacy（interference_effect，旧映射 no_interference=1/no_effect=2/slight=3/heavy=4/blocked=5）。',
  },
  {
    value: 'last60_flower',
    label: 'last60_flower · 末60s花区',
    aliases: 'score_focus',
    hint: 'sources 含 score_focus；equals 缺省 "flower"，任意样本命中记为 true。',
  },
];

export const BUILTIN_HINT: Record<string, string> = Object.fromEntries(
  BUILTIN_OPTIONS.map((item) => [item.value, item.hint]),
);

export const BUILTIN_ALIASES: Record<string, string> = Object.fromEntries(
  BUILTIN_OPTIONS.map((item) => [item.value, item.aliases]),
);

export const PROCESSOR_HINT: Record<string, string> = {
  mean: '统计数值均值；dropOutOfRange 缺省 true（按 forms.json 当前字段 min/max 剔除越界），legacyRating=true 时把 >5 的旧 0–10 评分换算后再统计。',
  sum: '统计数值合计；无样本返回 null。',
  min: '统计最小值；无样本返回 null。',
  max: '统计最大值；无样本返回 null。',
  median: '统计中位数；无样本返回 null。',
  count: '非空值个数（整数，无样本 0）。',
  count_distinct: '去重后非空值个数（整数，无样本 0）。',
  rate: '返回 0–1 比例；window.mode=latest 时只取最近 count 行（count 为空=全部已有行）；equals 给定时相等记成功，否则真值/非空记成功；样本为 0 返回 null。',
  latest: '最近一条非空值（按现有行顺序/created_at,id 语义）；无样本 null。',
  first: '最早一条非空值；无样本 null。',
  all: '所有非空值数组；无样本返回空数组。',
  unique_all: '去重后的非空值数组；无样本返回空数组。',
  first_non_empty: 'sources 按数组顺序，取第一个存在非空值的来源的 latest 值；n 为 1（找到）或 0（未找到）。',
  formula: '安全公式：数字、括号、+ - * /、一元 -、比较、and/or/not、if(cond,a,b)、round(x,n)、abs(x)、coalesce(...) 与聚合函数 mean/sum/min/max/median/rate/latest/first/count/count_distinct(alias)。别名只能在聚合函数参数位置使用。',
  builtin: '内置计算器：按 name 选用固定口径，sources 别名必须满足右侧提示。',
  merge_dedup: '合并去重：每来源一层；limit 为该来源最多点数，空=不限；verdictOverride=true 时有有效裁决则只用裁决点集。',
  all_records: '每行每来源一层（带场次/提交人标签便于区分）。',
  dedup_all: '所有来源合并去重路径；limit 为所有来源合计最多条数，空=不限。',
  tactic_all: 'paths/all · 每次出现一条（带场次/提交人标签）。',
  tactic_latest: 'paths/latest · 每来源最新一条。',
  collision_score: '每行取 mapping 中有效症状的最低分，取均值（保留一位小数）与样本数；limit 只限制返回 items 条数（空=不限）。',
  rate_tactic: '窗口内参与行的比例；window.mode=latest 时只取最近 count 行（空=全部已有行）。',
};

export const TACTIC_PROCESSOR_TYPE_OPTIONS: Record<
  Exclude<TacticBlockKind, 'metric'>,
  Array<{ value: string; label: string }>
> = {
  tap_dots: [
    { value: 'merge_dedup', label: 'merge_dedup · 合并去重' },
    { value: 'all_records', label: 'all_records · 每行一层' },
    { value: 'latest', label: 'latest · 每来源最新一条' },
  ],
  paths: [
    { value: 'dedup_all', label: 'dedup_all · 全部去重路径' },
    { value: 'all', label: 'all · 每次出现一条' },
    { value: 'latest', label: 'latest · 每来源最新一条' },
  ],
  rate: [{ value: 'rate', label: 'rate · 比例' }],
  collision: [{ value: 'collision_score', label: 'collision_score · 耐撞评分' }],
};

export function processorTypeLabel(type: string | undefined): string {
  if (!type) return '—';
  return SCALAR_PROCESSOR_OPTIONS.find((item) => item.value === type)?.label ?? type;
}

export function createMetricProcessor(): ReportProcessor {
  return { type: 'mean', dropOutOfRange: true, legacyRating: false };
}

export function createDefaultProcessor(kind: TacticBlockKind | 'metric'): ReportProcessor {
  switch (kind) {
    case 'tap_dots':
      return { type: 'merge_dedup', limit: null, verdictOverride: true };
    case 'paths':
      return { type: 'dedup_all', limit: null };
    case 'rate':
      return { type: 'rate', window: { mode: 'all', count: null }, dropOutOfRange: true };
    case 'collision':
      return {
        type: 'collision_score',
        mapping: { tip_over: 1, drop: 2, yaw: 2, fine: 4 },
        limit: null,
      };
    case 'metric':
    default:
      return createMetricProcessor();
  }
}

export function isFixedColumnKind(kind: string): boolean {
  return kind === 'team_key' || kind === 'photo' || kind === 'pick' || kind === 'rp';
}

export function nextId(prefix: string, existing: Iterable<string>): string {
  const taken = new Set(existing);
  for (let i = 1; i < 10000; i += 1) {
    const id = `${prefix}_${i}`;
    if (!taken.has(id)) return id;
  }
  return `${prefix}_x`;
}

export function createOverviewColumn(kind: OverviewColumnKind, existingIds: Iterable<string>): OverviewColumn {
  const id = nextId(kind === 'metric' ? 'metric' : kind, existingIds);
  if (kind === 'metric') {
    return {
      id,
      label: '新数据列',
      kind: 'metric',
      visible: true,
      format: 'number',
      show_n: true,
      note: '',
      sources: [],
      processor: createMetricProcessor(),
    };
  }
  const label =
    OVERVIEW_COLUMN_KIND_OPTIONS.find((item) => item.value === kind)?.label.split('（')[0] ?? id;
  return { id, label, kind, visible: true };
}

export function createTacticBlock(kind: TacticBlockKind, existingIds: Iterable<string>): TacticBlock {
  const id = nextId(kind, existingIds);
  const base: TacticBlock = {
    id,
    kind,
    title: '新块',
    visible: true,
    note: '',
    sources: [],
    processor: createDefaultProcessor(kind),
  };
  if (kind === 'metric') {
    base.format = 'number';
    base.show_n = true;
  }
  if (kind === 'paths') base.allyOnly = false;
  return base;
}

/* ------------------------------------------------------------------ */
/* 稳定签名 / 差异                                                     */
/* ------------------------------------------------------------------ */

/** 稳定 stringify：对象 key 排序（不受属性顺序影响），数组保留顺序（顺序变化算变化）。 */
export function stableStringify(value: unknown): string {
  if (value === null || typeof value !== 'object') return JSON.stringify(value) ?? 'null';
  if (Array.isArray(value)) return `[${value.map((item) => stableStringify(item)).join(',')}]`;
  const record = value as Record<string, unknown>;
  const keys = Object.keys(record)
    .filter((key) => record[key] !== undefined)
    .sort();
  return `{${keys.map((key) => `${JSON.stringify(key)}:${stableStringify(record[key])}`).join(',')}}`;
}

export interface ReportDiff {
  changed: boolean;
  addedIds: string[];
  removedIds: string[];
  changedIds: string[];
  /** overview=列数；tactic=块数。 */
  itemCount: number;
}

interface IdItem {
  id: string;
  [key: string]: unknown;
}

/** 按 id 对比：新增/移除/定义变化（含顺序变化，顺序变化只体现在 changed，不制造假 changedIds）。 */
export function diffReportItems(published: IdItem[], draft: IdItem[]): ReportDiff {
  const publishedMap = new Map(published.map((item) => [item.id, item] as const));
  const draftMap = new Map(draft.map((item) => [item.id, item] as const));
  const addedIds: string[] = [];
  for (const item of draft) {
    if (!publishedMap.has(item.id)) addedIds.push(item.id);
  }
  const removedIds: string[] = [];
  for (const item of published) {
    if (!draftMap.has(item.id)) removedIds.push(item.id);
  }
  const changedIds: string[] = [];
  for (const item of draft) {
    const previous = publishedMap.get(item.id);
    if (previous && stableStringify(previous) !== stableStringify(item)) changedIds.push(item.id);
  }
  const changed =
    addedIds.length > 0 ||
    removedIds.length > 0 ||
    changedIds.length > 0 ||
    stableStringify(published) !== stableStringify(draft);
  return { changed, addedIds, removedIds, changedIds, itemCount: draft.length };
}

export function diffReportConfig(
  reportType: ReportType,
  published: Record<string, unknown> | null | undefined,
  draft: Record<string, unknown>,
): ReportDiff {
  if (reportType === 'overview') {
    return diffReportItems(
      (Array.isArray(published?.columns) ? published.columns : []) as IdItem[],
      (Array.isArray(draft.columns) ? draft.columns : []) as IdItem[],
    );
  }
  const diff = diffReportItems(
    (Array.isArray(published?.blocks) ? published.blocks : []) as IdItem[],
    (Array.isArray(draft.blocks) ? draft.blocks : []) as IdItem[],
  );
  // 战术 settings 单独变化时块列表不变，同样算有差异（否则只改上限就无法同步）。
  // 比较前套用缺省值：发布里省略 settings 与草稿写出默认 10/10/6 视为相同。
  const publishedSettings = normalizeSettings(
    (published?.settings ?? undefined) as TacticSettings | undefined,
  );
  const draftSettings = normalizeSettings(draft.settings as TacticSettings | undefined);
  const settingsChanged = stableStringify(publishedSettings) !== stableStringify(draftSettings);
  return { ...diff, changed: diff.changed || settingsChanged };
}

/* ------------------------------------------------------------------ */
/* 来源 key / 粗校验提示                                               */
/* ------------------------------------------------------------------ */

/** 当前 forms.json 两张表的字段 key（仅当前字段；历史/不存在 key 只 warning 不拒绝）。 */
export function currentFieldKeys(forms: FormsResponse | null): Record<'on_field' | 'off_field', string[]> {
  const result: Record<'on_field' | 'off_field', string[]> = { on_field: [], off_field: [] };
  const all = forms?.forms ?? {};
  for (const formType of ['on_field', 'off_field'] as const) {
    const fields = all[formType]?.fields ?? [];
    result[formType] = fields.map((field) => field.key).filter(Boolean);
  }
  return result;
}

export function reportSourcesOf(
  reportType: ReportType,
  report: Record<string, unknown>,
): Array<{ owner: string; source: ReportSource }> {
  const items = reportType === 'overview' ? report.columns : report.blocks;
  const list: Array<{ owner: string; source: ReportSource }> = [];
  if (!Array.isArray(items)) return list;
  for (const item of items as Array<{ id?: string; sources?: ReportSource[] }>) {
    if (!item || !Array.isArray(item.sources)) continue;
    for (const source of item.sources) {
      if (source && typeof source === 'object') list.push({ owner: item.id ?? '', source });
    }
  }
  return list;
}

export function collectReportWarnings(
  reportType: ReportType,
  report: Record<string, unknown>,
  forms: FormsResponse | null,
): string[] {
  if (!forms) return [];
  const keys = currentFieldKeys(forms);
  const warnings: string[] = [];
  const seen = new Set<string>();
  for (const { source } of reportSourcesOf(reportType, report)) {
    const formKeys = keys[source.form] ?? [];
    if (source.key && !formKeys.includes(source.key)) {
      const text = `数据来源 key ${source.key} 不在当前表单配置中，报告中将为空`;
      if (!seen.has(text)) {
        seen.add(text);
        warnings.push(text);
      }
    }
  }
  return warnings;
}

/** 编辑器里的本地粗校验提示（完整校验以服务端为准）。 */
export function localReportIssues(
  reportType: ReportType,
  report: Record<string, unknown>,
): string[] {
  const issues: string[] = [];
  const idPattern = /^[a-z][a-z0-9_]*$/;
  if (reportType === 'overview') {
    const columns = (Array.isArray(report.columns) ? report.columns : []) as OverviewColumn[];
    const teamKeys = columns.filter((column) => column && column.kind === 'team_key');
    if (teamKeys.length !== 1) {
      issues.push('总览必须恰好包含 1 个 kind:"team_key" 的列。');
    } else if (teamKeys[0].visible === false) {
      issues.push('team_key 列不可隐藏（visible 不得为 false）。');
    }
    const ids = new Set<string>();
    for (const column of columns) {
      if (ids.has(column.id)) issues.push(`列 id 重复：${column.id}`);
      ids.add(column.id);
      if (!idPattern.test(column.id || '')) issues.push(`列 id 不合法：${column.id || '（空）'}`);
      if (!String(column.label ?? '').trim()) issues.push(`列 ${column.id} 的 label 不能为空。`);
      if (Array.isArray(column.sources) && column.sources.length > 20) {
        issues.push(`列 ${column.id} 的来源超过 20 个。`);
      }
    }
  } else {
    const blocks = (Array.isArray(report.blocks) ? report.blocks : []) as TacticBlock[];
    const ids = new Set<string>();
    for (const block of blocks) {
      if (ids.has(block.id)) issues.push(`块 id 重复：${block.id}`);
      ids.add(block.id);
      if (!idPattern.test(block.id || '')) issues.push(`块 id 不合法：${block.id || '（空）'}`);
      if (!String(block.title ?? '').trim()) issues.push(`块 ${block.id} 的 title 不能为空。`);
      if (Array.isArray(block.sources) && block.sources.length > 20) {
        issues.push(`块 ${block.id} 的来源超过 20 个。`);
      }
    }
  }
  return issues;
}

/** 默认 tactics.settings（null=不限）。 */
export function normalizeSettings(settings: TacticSettings | undefined): {
  conflicts_limit: number | null;
  summaries_limit: number | null;
  photos_limit: number | null;
} {
  return {
    conflicts_limit:
      typeof settings?.conflicts_limit === 'number' && Number.isFinite(settings.conflicts_limit)
        ? settings.conflicts_limit
        : settings?.conflicts_limit === null
          ? null
          : 10,
    summaries_limit:
      typeof settings?.summaries_limit === 'number' && Number.isFinite(settings.summaries_limit)
        ? settings.summaries_limit
        : settings?.summaries_limit === null
          ? null
          : 10,
    photos_limit:
      typeof settings?.photos_limit === 'number' && Number.isFinite(settings.photos_limit)
        ? settings.photos_limit
        : settings?.photos_limit === null
          ? null
          : 6,
  };
}

export function isFormSourceValid(source: ReportSource): boolean {
  return source.form === 'on_field' || source.form === 'off_field';
}
