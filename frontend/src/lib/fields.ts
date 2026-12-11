import { ApiError } from '../api/client';
import type {
  ChoiceOption,
  DotsValue,
  FieldDef,
  FieldValue,
  FormValues,
  NormPoint,
  PathValue,
} from '../api/types';

/** FastAPI 的英文 detail 一律不进 UI（任务硬要求） */
export function toUserMessage(error: unknown): string {
  if (error instanceof ApiError) return error.message;
  if (error instanceof Error && /[\u4e00-\u9fff]/.test(error.message)) return error.message;
  return '操作没有成功，请检查网络后重试；连续失败请找管理员。';
}

/** 选项为空数组 → 隐藏该题（契约 §1 / D-026）；visible:false 也隐藏 */
export function isFieldVisible(field: FieldDef): boolean {
  if (field.visible === false) return false;
  if (
    (field.type === 'single_choice' || field.type === 'multi_choice') &&
    (!field.options || field.options.length === 0)
  ) {
    return false;
  }
  return true;
}

export function visibleFields(fields: FieldDef[]): FieldDef[] {
  return fields.filter(isFieldVisible);
}

/** 取值比较用：多选排序后拼串，其余直接比。 */
function normalizeForCompare(value: FieldValue): string {
  if (value === undefined || value === null) return '';
  if (Array.isArray(value)) {
    const items = (value as unknown[]).map((item) => {
      if (item && typeof item === 'object' && 'points' in (item as Record<string, unknown>)) {
        return JSON.stringify((item as PathValue).points);
      }
      return String(item);
    });
    return items.slice().sort().join('|');
  }
  if (typeof value === 'boolean') return value ? 'true' : 'false';
  return String(value);
}

function matchesAny(value: FieldValue, candidates: unknown[]): boolean {
  const mine = normalizeForCompare(value);
  if (mine === '') return false;
  return candidates.some((candidate) => normalizeForCompare(candidate as FieldValue) === mine);
}

/**
 * 联动隐藏（docs/03 §10.1 `hidden_when`）：**只由前端执行**。
 * - `in`：被引用字段的当前值落在数组里 → 隐藏
 * - `not_in`：被引用字段的当前值不在数组里 → 隐藏
 * - 两个都给时按「任一命中即隐藏」（OR）处理，后端不会同时给，按最保守的语义实现。
 * - 被引用字段本身没填（未观察）时：`in` 不隐藏、`not_in` 隐藏——
 *   因为 `not_in` 的语义是「只有这些取值时才显示」，空值不属于任何取值。
 */
export function isHiddenByLinkage(field: FieldDef, values: FormValues): boolean {
  const rule = field.hidden_when;
  if (!rule || !rule.field) return false;
  const current = values[rule.field];
  const empty = current === undefined || current === null || current === '';

  if (Array.isArray(rule.in) && rule.in.length > 0) {
    if (!empty && matchesAny(current, rule.in)) return true;
  }
  if (Array.isArray(rule.not_in) && rule.not_in.length > 0) {
    if (empty || !matchesAny(current, rule.not_in)) return true;
  }
  return false;
}

/**
 * 该字段此刻是否应该渲染：`visible:false` / 选项为空 / 被 `hidden_when` 收起，都算不渲染。
 * 注意：隐藏 ≠ 清空。已填的值保留在 `values` 里，只是**不发送**（见 `buildPayload`）。
 */
export function isFieldRenderable(field: FieldDef, values: FormValues): boolean {
  return isFieldVisible(field) && !isHiddenByLinkage(field, values);
}

/** 按联动条件过滤出此刻可渲染的字段。 */
export function renderableFields(fields: FieldDef[], values: FormValues): FieldDef[] {
  return fields.filter((field) => isFieldRenderable(field, values));
}

export function roundCoord(value: number): number {
  const clamped = Math.min(1, Math.max(0, value));
  return Math.round(clamped * 10000) / 10000;
}

export function sanitizePoints(points: NormPoint[] | undefined): NormPoint[] {
  if (!Array.isArray(points)) return [];
  return points
    .filter(
      (point): point is NormPoint =>
        Array.isArray(point) &&
        point.length >= 2 &&
        Number.isFinite(Number(point[0])) &&
        Number.isFinite(Number(point[1])),
    )
    .map((point) => [roundCoord(Number(point[0])), roundCoord(Number(point[1]))] as NormPoint);
}

export function normalizePathValue(value: FieldValue): PathValue[] {
  if (!Array.isArray(value)) return [];
  return value.map((path) => ({
    points: sanitizePoints((path as PathValue | undefined)?.points),
  }));
}

export function normalizeDotsValue(value: FieldValue): DotsValue {
  const maybe = value as DotsValue | undefined;
  return { points: sanitizePoints(maybe?.points) };
}

/**
 * 只把「用户真的回答过」的字段放进 payload。
 * - 未观察（undefined / 空字符串 / 空数组）→ 不出现 key（D-009，绝不写 0/false/""）
 * - number 的 0 是有效回答，保留
 * - boolean 的 false 是有效回答，保留
 * - image 不进 payload（走两阶段上传，契约 §5）
 * - 编辑赛前观察档案时 includeEmptyAsNull=true：显式 null 用于把旧值清回「未观察」（D-084）
 *
 * **联动隐藏口径（docs/03 §10.1 / D-124）**：被 `hidden_when` 收起的字段，
 * 即使之前填过值也**一律不发送**（连 includeEmptyAsNull 的 null 也不发）——
 * 用户已经用联动条件声明了「这种情况不适用」，再送上去会污染统计；
 * 但值仍留在表单状态里，改回条件后原样恢复。
 */
export function buildPayload(
  fields: FieldDef[],
  values: FormValues,
  options: { includeEmptyAsNull?: boolean } = {},
): Record<string, unknown> {
  const out: Record<string, unknown> = {};

  for (const field of visibleFields(fields)) {
    // 联动隐藏的题：不发送（含 null），口径见上方注释
    if (isHiddenByLinkage(field, values)) continue;
    const value = values[field.key];
    const empty = isEmptyValue(field, value);
    if (empty) {
      if (options.includeEmptyAsNull && field.type !== 'image') out[field.key] = null;
      continue;
    }

    switch (field.type) {
      case 'single_choice':
        out[field.key] = String(value);
        break;
      case 'multi_choice':
        out[field.key] = Array.isArray(value) ? value.slice() : [];
        break;
      case 'number': {
        const num = typeof value === 'number' ? value : Number(value);
        if (Number.isFinite(num)) out[field.key] = num;
        break;
      }
      case 'boolean':
        if (typeof value === 'boolean') out[field.key] = value;
        break;
      case 'text':
        if (typeof value === 'string' && value.trim() !== '') out[field.key] = value.trim();
        break;
      case 'path_list': {
        const paths = normalizePathValue(value).filter((path) => path.points.length > 0);
        if (paths.length > 0) out[field.key] = paths;
        break;
      }
      case 'tap_dots': {
        const dots = normalizeDotsValue(value);
        if (dots.points.length > 0) out[field.key] = dots;
        break;
      }
      case 'image':
        // 图片单独上传
        break;
      default:
        break;
    }
  }
  return out;
}

function isEmptyValue(field: FieldDef, value: FieldValue): boolean {
  if (value === undefined || value === null) return true;
  switch (field.type) {
    case 'text':
      return typeof value !== 'string' || value.trim() === '';
    case 'number':
      return value === '' || (typeof value === 'number' && !Number.isFinite(value));
    case 'multi_choice':
      return !Array.isArray(value) || value.length === 0;
    case 'path_list':
      return normalizePathValue(value).every((path) => path.points.length === 0);
    case 'tap_dots':
      return normalizeDotsValue(value).points.length === 0;
    default:
      return false;
  }
}

/**
 * 把服务端 payload 反填到表单控件。
 * number 控件内部用字符串，避免 0 和「空」混淆。
 */
export function payloadToValues(fields: FieldDef[], payload: unknown): FormValues {
  const values: FormValues = {};
  if (!payload || typeof payload !== 'object') return values;
  const raw = payload as Record<string, unknown>;

  for (const field of visibleFields(fields)) {
    if (!(field.key in raw)) continue;
    const value = raw[field.key];
    if (value === null || value === undefined) continue;

    switch (field.type) {
      case 'single_choice':
        if (typeof value === 'string') values[field.key] = value;
        break;
      case 'multi_choice':
        if (Array.isArray(value)) values[field.key] = value.filter((v): v is string => typeof v === 'string');
        break;
      case 'number':
        if (typeof value === 'number' || typeof value === 'string') values[field.key] = String(value);
        break;
      case 'boolean':
        if (typeof value === 'boolean') values[field.key] = value;
        break;
      case 'text':
        if (typeof value === 'string') values[field.key] = value;
        break;
      case 'path_list':
        values[field.key] = normalizePathValue(value as FieldValue);
        break;
      case 'tap_dots':
        values[field.key] = normalizeDotsValue(value as FieldValue);
        break;
      default:
        break;
    }
  }
  return values;
}

export interface NumberCheck {
  /** 非空但不是数字：必须拦住 */
  invalid: boolean;
  /** 负数：契约 §4.3 唯一硬拒绝项 */
  negative: boolean;
  /** 超出 min/max：提示但允许提交，服务端会 flagged（D-063） */
  outOfRange: boolean;
}

export function checkNumber(field: FieldDef, rawValue: FieldValue): NumberCheck {
  const empty = rawValue === undefined || rawValue === null || rawValue === '';
  if (empty) return { invalid: false, negative: false, outOfRange: false };
  const num = typeof rawValue === 'number' ? rawValue : Number(rawValue);
  if (!Number.isFinite(num)) return { invalid: true, negative: false, outOfRange: false };
  const negative = num < 0;
  const outOfRange =
    (field.min !== undefined && field.min !== null && num < field.min) ||
    (field.max !== undefined && field.max !== null && num > field.max);
  return { invalid: false, negative, outOfRange };
}

/* ------------------------------------------------------------------ */
/* 分区 / 折叠组 / 选项分组（docs/03 §10.1）                            */
/* ------------------------------------------------------------------ */

export interface FormSectionLike {
  key: string;
  title: string;
  hint?: string;
}

export const DEFAULT_MORE_GROUP_LABEL = '更多（可选）';
export const DEFAULT_OTHER_GROUP_LABEL = '其他';

/** 表单分区：没配 `sections` 时退化成单区（key 固定，前端内部用）。 */
export function resolveSections(sections: FormSectionLike[] | undefined): FormSectionLike[] {
  if (Array.isArray(sections) && sections.length > 0) {
    return sections.filter((section) => section && typeof section.key === 'string' && section.key);
  }
  return [{ key: 'default', title: '' }];
}

/** 字段归属的区 key：没写 `section` 或写了个不存在的区 → 第一区。 */
export function sectionKeyOf(field: FieldDef, sections: FormSectionLike[]): string {
  const first = sections[0]?.key ?? 'default';
  if (!field.section) return first;
  return sections.some((section) => section.key === field.section) ? field.section : first;
}

/**
 * 「+」补充文字的上送形状（D-139）：`{"字段key":"补充文字"}`。
 * - 空白内容不发送（空字符串等同删除，见 docs/03 §10.2）
 * - 超过 2000 字符按 2000 截断（服务端硬限制 `note_too_long`）
 * - 只保留当前表单里存在、且没被联动隐藏的字段 key
 */
export const FIELD_NOTE_MAX_LENGTH = 2000;

export function buildFieldNotes(
  fields: FieldDef[],
  notes: Record<string, string> | undefined,
  values?: FormValues,
): Record<string, string> {
  const out: Record<string, string> = {};
  if (!notes) return out;
  for (const field of visibleFields(fields)) {
    if (values && isHiddenByLinkage(field, values)) continue;
    const raw = notes[field.key];
    if (typeof raw !== 'string') continue;
    const text = raw.trim();
    if (text === '') continue;
    out[field.key] = text.slice(0, FIELD_NOTE_MAX_LENGTH);
  }
  return out;
}

/** 选项分组：`primary:true` 平铺一级；`group:"other"` 收进「其他」；其余也是普通一级选项。 */
export interface OptionGroups {
  /** 一级按钮：primary 或普通选项，按配置顺序。 */
  top: ChoiceOption[];
  /** 收进「其他」展开区的选项。 */
  other: ChoiceOption[];
}

export function groupChoiceOptions(options: ChoiceOption[] | undefined): OptionGroups {
  const top: ChoiceOption[] = [];
  const other: ChoiceOption[] = [];
  for (const option of options ?? []) {
    if (option.group === 'other' && !option.primary) other.push(option);
    else top.push(option);
  }
  return { top, other };
}
