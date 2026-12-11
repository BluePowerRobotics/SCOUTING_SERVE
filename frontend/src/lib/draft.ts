import type { FieldDef, FieldNotes, FormValues } from '../api/types';

/**
 * 填写中草稿：只存 localStorage，绝不发后端（离线也要能用）。
 * key 必须带 formType / teamKey / member 三个维度，避免不同人不同队互相覆盖。
 */
export const DRAFT_KEY_PREFIX = 'scouting.draft.v1';
export const DRAFT_TTL_MS = 24 * 60 * 60 * 1000;

interface DraftRecord {
  v: 1;
  savedAt: number;
  values: FormValues;
  /** 用户碰过、但当前为空的字段；可选，兼容没有该字段的旧 v:1 草稿 */
  cleared?: string[];
  matchLabel?: string;
  /** 每题「+」补充文字（D-139）；可选，兼容旧草稿 */
  fieldNotes?: FieldNotes;
}

export interface LoadedDraft {
  key: string;
  savedAt: number;
  values: FormValues;
  /** 草稿里显式清空的字段：应用时必须从服务器档案基底里删掉 */
  cleared: string[];
  /** 有值的题数（不含 cleared；UI 的「N 项」= 恢复的有值题） */
  count: number;
  matchLabel?: string;
  /** 每题「+」补充文字，无则空对象。 */
  fieldNotes: FieldNotes;
}

export function makeDraftKey(formType: string, teamKey: string, member: string): string {
  return `${DRAFT_KEY_PREFIX}:${formType}:${teamKey.trim()}:${member.trim()}`;
}

function safeGet(key: string): string | null {
  try {
    return window.localStorage.getItem(key);
  } catch {
    return null;
  }
}

function safeSet(key: string, value: string): boolean {
  try {
    window.localStorage.setItem(key, value);
    return true;
  } catch {
    // 配额满 / 隐私模式：静默失败，不能打断填表
    return false;
  }
}

function safeRemove(key: string) {
  try {
    window.localStorage.removeItem(key);
  } catch {
    // 忽略
  }
}

function isNonEmptyString(value: unknown): value is string {
  return typeof value === 'string' && value.trim() !== '';
}

/** 按字段类型判断是否算「填了」。false 和 0 都算有效值，空数组 / 空路径不算。 */
export function hasDraftValue(field: FieldDef, value: unknown): boolean {
  if (value === undefined || value === null) return false;
  switch (field.type) {
    case 'number':
      // 数字输入框在表单 state 里是字符串（NumberField 直接回传 event.target.value），
      // 恢复后也会以字符串回填；只有能解析成有限数字才算「填了」。
      if (typeof value === 'number') return Number.isFinite(value);
      return typeof value === 'string' && value.trim() !== '' && Number.isFinite(Number(value));
    case 'boolean':
      return typeof value === 'boolean';
    case 'single_choice':
    case 'text':
      return isNonEmptyString(value);
    case 'multi_choice':
      return Array.isArray(value) && value.some((item) => isNonEmptyString(item));
    case 'path_list':
      return (
        Array.isArray(value) &&
        value.some(
          (path) =>
            path &&
            typeof path === 'object' &&
            Array.isArray((path as { points?: unknown }).points) &&
            ((path as { points: unknown[] }).points.length ?? 0) > 0,
        )
      );
    case 'tap_dots': {
      const points = (value as { points?: unknown }).points;
      return Array.isArray(points) && points.length > 0;
    }
    default:
      // image 不存草稿
      return false;
  }
}

/** 只保留当前表单里可存、且确实有内容的题；图片永远排除。 */
export function pickDraftValues(fields: FieldDef[], values: FormValues): FormValues {
  const picked: FormValues = {};
  for (const field of fields) {
    if (field.type === 'image') continue;
    const value = values[field.key];
    if (hasDraftValue(field, value)) picked[field.key] = value;
  }
  return picked;
}

/**
 * 只保留当前表单里存在、且内容非空的补充文字（`{"字段key":"文字"}`）。
 * 空字符串不存，避免草稿里堆一堆空 key。
 */
export function pickDraftFieldNotes(fields: FieldDef[], fieldNotes: FieldNotes | undefined): FieldNotes {
  const picked: FieldNotes = {};
  if (!fieldNotes) return picked;
  const known = new Set(fields.map((field) => field.key));
  for (const [key, text] of Object.entries(fieldNotes)) {
    if (!known.has(key)) continue;
    if (typeof text !== 'string') continue;
    if (text.trim() === '') continue;
    picked[key] = text;
  }
  return picked;
}

/**
 * 草稿是「叠加」到服务器档案上的：只覆盖草稿里真实存在的 key，
 * 再把用户显式清空的 key 删掉。绝不能整体替换 values，否则服务器上
 * 有、草稿里没碰过的字段会在编辑态提交时被 null 删除。
 */
export function applyDraft(base: FormValues, draft: LoadedDraft): FormValues {
  const merged: FormValues = { ...base, ...draft.values };
  for (const key of draft.cleared) delete merged[key];
  return merged;
}

export function formatDraftTime(timestamp: number): string {
  const date = new Date(timestamp);
  if (Number.isNaN(date.getTime())) return '';
  const pad = (value: number) => String(value).padStart(2, '0');
  return `${pad(date.getHours())}:${pad(date.getMinutes())}`;
}

/**
 * 写入草稿；失败返回 false（调用方可保持 dirty，下次改动再试）。
 * 没有可存内容时删除草稿，避免留下空记录。
 */
export function saveDraft(
  formType: string,
  teamKey: string,
  member: string,
  fields: FieldDef[],
  values: FormValues,
  matchLabel?: string,
  touchedKeys: Iterable<string> = [],
  fieldNotes?: FieldNotes,
): boolean {
  const key = makeDraftKey(formType, teamKey, member);
  const picked = pickDraftValues(fields, values);
  const pickedNotes = pickDraftFieldNotes(fields, fieldNotes);
  const touched = new Set(touchedKeys);
  const cleared: string[] = [];
  for (const field of fields) {
    if (field.type === 'image') continue;
    if (touched.has(field.key) && !hasDraftValue(field, values[field.key])) {
      cleared.push(field.key);
    }
  }
  if (Object.keys(picked).length === 0 && cleared.length === 0 && Object.keys(pickedNotes).length === 0) {
    safeRemove(key);
    return true;
  }
  const record: DraftRecord = { v: 1, savedAt: Date.now(), values: picked };
  if (cleared.length > 0) record.cleared = cleared;
  if (matchLabel && matchLabel.trim()) record.matchLabel = matchLabel.trim();
  if (Object.keys(pickedNotes).length > 0) record.fieldNotes = pickedNotes;
  try {
    return safeSet(key, JSON.stringify(record));
  } catch {
    return false;
  }
}

/**
 * 读取草稿：过期 / 损坏 / 空草稿直接删除并返回 null。
 * now 参数只为测试；正常调用用当前时间。
 */
export function loadDraft(
  formType: string,
  teamKey: string,
  member: string,
  fields: FieldDef[],
  now = Date.now(),
): LoadedDraft | null {
  const key = makeDraftKey(formType, teamKey, member);
  const raw = safeGet(key);
  if (!raw) return null;

  let parsed: unknown;
  try {
    parsed = JSON.parse(raw);
  } catch {
    safeRemove(key);
    return null;
  }

  const record = parsed as Partial<DraftRecord> | null;
  if (
    !record ||
    typeof record !== 'object' ||
    typeof record.savedAt !== 'number' ||
    !Number.isFinite(record.savedAt) ||
    !record.values ||
    typeof record.values !== 'object'
  ) {
    safeRemove(key);
    return null;
  }

  // 超过 24 小时视为昨天残留，直接清掉
  if (now - record.savedAt > DRAFT_TTL_MS) {
    safeRemove(key);
    return null;
  }

  const picked = pickDraftValues(fields, record.values as FormValues);
  const pickedNotes = pickDraftFieldNotes(
    fields,
    (record.fieldNotes ?? undefined) as FieldNotes | undefined,
  );
  const knownKeys = new Set(fields.filter((field) => field.type !== 'image').map((field) => field.key));
  const rawCleared = Array.isArray(record.cleared) ? record.cleared : [];
  // 只认当前表单里存在、且没有同时被写入 values 的 key；旧草稿没有 cleared 也兼容。
  const cleared = rawCleared.filter(
    (item): item is string =>
      typeof item === 'string' && knownKeys.has(item) && !(item in picked),
  );
  const count = Object.keys(picked).length;
  if (count === 0 && cleared.length === 0 && Object.keys(pickedNotes).length === 0) {
    safeRemove(key);
    return null;
  }

  return {
    key,
    savedAt: record.savedAt,
    values: picked,
    cleared,
    count,
    matchLabel:
      typeof record.matchLabel === 'string' && record.matchLabel.trim()
        ? record.matchLabel.trim()
        : undefined,
    fieldNotes: pickedNotes,
  };
}

export function clearDraft(formType: string, teamKey: string, member: string) {
  safeRemove(makeDraftKey(formType, teamKey, member));
}
