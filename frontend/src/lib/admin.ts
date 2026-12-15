import type { FieldDef, FormsResponse, NormPoint } from '../api/types';
import { sanitizePoints } from './fields';

/** form_type → 中文展示名（与首页/报告页口径一致）。 */
export const FORM_TYPE_LABELS: Record<string, string> = {
  on_field: '赛中观察',
  off_field: '场前观察',
};

export function formTypeLabel(formType: string | null | undefined): string {
  if (!formType) return '—';
  return FORM_TYPE_LABELS[formType] ?? formType;
}

/** 汇总三种表单配置里的字段定义（同 key 取第一个），用于把英文 key 翻成中文 label。 */
export function buildFieldMap(forms: FormsResponse | null | undefined): Map<string, FieldDef> {
  const map = new Map<string, FieldDef>();
  const allForms = forms?.forms ?? {};
  for (const form of Object.values(allForms)) {
    for (const field of form?.fields ?? []) {
      if (!field?.key) continue;
      if (!map.has(field.key)) map.set(field.key, field);
    }
  }
  return map;
}

export function optionLabel(field: FieldDef | undefined, key: string): string {
  return field?.options?.find((option) => option.key === key)?.label ?? key;
}

/** 从 `{points:[...]}` / 点集数组 里提取归一化点集，非法值一律丢弃。 */
export function extractDotSets(value: unknown): NormPoint[][] {
  if (value === null || value === undefined) return [];
  const fromSingle = (item: unknown): NormPoint[] => {
    if (!item) return [];
    if (Array.isArray(item)) {
      // 纯点数组 [[x,y], ...] 或 [{points}] 数组
      if (item.length > 0 && Array.isArray(item[0]) && typeof item[0][0] === 'number') {
        return sanitizePoints(item as NormPoint[]);
      }
      return [];
    }
    if (typeof item === 'object' && Array.isArray((item as { points?: unknown }).points)) {
      return sanitizePoints((item as { points: NormPoint[] }).points);
    }
    return [];
  };
  const direct = fromSingle(value);
  if (direct.length > 0) return [direct];
  if (!Array.isArray(value)) return [];
  const sets: NormPoint[][] = [];
  for (const item of value) {
    const points = fromSingle(item);
    if (points.length > 0) sets.push(points);
  }
  return sets;
}

/** 从 `[{points}]` / `{points}` 里提取路径点集。 */
export function extractPathSets(value: unknown): NormPoint[][] {
  if (value === null || value === undefined) return [];
  if (Array.isArray(value)) {
    const sets: NormPoint[][] = [];
    for (const item of value) {
      if (item && typeof item === 'object' && Array.isArray((item as { points?: unknown }).points)) {
        const points = sanitizePoints((item as { points: NormPoint[] }).points);
        if (points.length > 0) sets.push(points);
      } else if (Array.isArray(item) && item.length > 0 && Array.isArray(item[0])) {
        const points = sanitizePoints(item as NormPoint[]);
        if (points.length > 0) sets.push(points);
      }
    }
    return sets;
  }
  if (typeof value === 'object' && Array.isArray((value as { points?: unknown }).points)) {
    const points = sanitizePoints((value as { points: NormPoint[] }).points);
    return points.length > 0 ? [points] : [];
  }
  return [];
}

/** 冲突选项/已裁决值的纯文字展示（热区等图形值交给 FieldValueView 画图）。 */
export function formatFieldValueText(field: FieldDef | undefined, value: unknown): string {
  if (value === null || value === undefined) return '—';
  if (typeof value === 'boolean') return value ? '是' : '否';
  if (typeof value === 'number') return Number.isFinite(value) ? String(value) : '—';
  if (typeof value === 'string') {
    if (!value.trim()) return '—';
    if (field && (field.type === 'single_choice' || field.type === 'multi_choice')) {
      return optionLabel(field, value);
    }
    return value;
  }
  if (Array.isArray(value)) {
    if (field?.type === 'path_list') {
      const sets = extractPathSets(value);
      if (sets.length === 0) return '—';
      return `路径：${sets.map((points) => `${points.length} 个点`).join(' / ')}`;
    }
    if (value.length === 0) return '—';
    return value.map((item) => formatFieldValueText(field, item)).join(' / ');
  }
  if (typeof value === 'object') {
    const dots = extractDotSets(value);
    if (dots.length > 0) {
      return `热区点集：${dots.map((points) => `${points.length} 个点`).join(' / ')}`;
    }
    const paths = extractPathSets(value);
    if (paths.length > 0) {
      return `路径：${paths.map((points) => `${points.length} 个点`).join(' / ')}`;
    }
    try {
      return JSON.stringify(value);
    } catch {
      return '—';
    }
  }
  return String(value);
}

/** 冲突列表的稳定 key（同一队伍+表单+场次+字段唯一）。 */
export function conflictFieldKey(
  conflict: { team_key: string; form_type: string; match_label?: string | null },
  fieldKey: string,
): string {
  return `${conflict.team_key}|${conflict.form_type}|${conflict.match_label ?? ''}|${fieldKey}`;
}

/** 后端时间（UTC ISO）→ 本地 `YYYY-MM-DD HH:mm`。 */
export function formatAdminTime(raw: string | null | undefined): string {
  if (!raw) return '—';
  const normalized = raw.includes('T') ? raw : raw.replace(' ', 'T');
  const withZone = /[zZ]|[+-]\d{2}:?\d{2}$/.test(normalized) ? normalized : `${normalized}Z`;
  const date = new Date(withZone);
  if (Number.isNaN(date.getTime())) return raw;
  const pad = (value: number) => String(value).padStart(2, '0');
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())} ${pad(
    date.getHours(),
  )}:${pad(date.getMinutes())}`;
}

export const FIELD_TYPE_LABELS: Record<string, string> = {
  single_choice: '单选',
  multi_choice: '多选',
  number: '数字',
  boolean: '是/否',
  text: '文字',
  image: '图片',
  path_list: '路径',
  tap_dots: '热区打点',
};

export function fieldTypeLabel(type: string | null | undefined): string {
  if (!type) return '文字';
  return FIELD_TYPE_LABELS[type] ?? type;
}
