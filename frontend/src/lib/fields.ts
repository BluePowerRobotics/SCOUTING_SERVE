import { ApiError } from '../api/client';
import type {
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
 * - 编辑场下沟通档案时 includeEmptyAsNull=true：显式 null 用于把旧值清回「未观察」（D-084）
 */
export function buildPayload(
  fields: FieldDef[],
  values: FormValues,
  options: { includeEmptyAsNull?: boolean } = {},
): Record<string, unknown> {
  const out: Record<string, unknown> = {};

  for (const field of visibleFields(fields)) {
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
