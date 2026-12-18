import type { FieldDef } from '../api/types';

/**
 * 编辑器本地草稿（docs/29 §5.1）：只存在这台电脑的这个浏览器里，绝不发服务器。
 * 键：`scouting.editor.draft.v1:${formType}`；值：
 * `{"v":1,"formType":"on_field","baseConfigVer":"0.2.0","savedAt":"2026-12-18T...","fields":[...]}`
 *
 * 与队员草稿不同：不因 config_ver 变化自动丢弃（编辑者自己的草稿优先，同步即覆盖），
 * 读取时容错：坏 JSON / 结构不对 / 未知 formType 一律当无草稿处理并清理该键。
 */
export const EDITOR_DRAFT_KEY_PREFIX = 'scouting.editor.draft.v1';

export interface EditorDraftRecord {
  v: 1;
  formType: string;
  baseConfigVer: string;
  savedAt: string;
  fields: FieldDef[];
}

export interface LoadedEditorDraft {
  key: string;
  formType: string;
  baseConfigVer: string;
  savedAt: string;
  fields: FieldDef[];
}

export function editorDraftKey(formType: string): string {
  return `${EDITOR_DRAFT_KEY_PREFIX}:${formType}`;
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

function isFieldLike(value: unknown): value is FieldDef {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return false;
  const field = value as Record<string, unknown>;
  return (
    typeof field.key === 'string' &&
    typeof field.type === 'string' &&
    typeof field.label === 'string'
  );
}

/** 读编辑器草稿；结构不对/未知 formType 时清理该键并返回 null。 */
export function loadEditorDraft(formType: string): LoadedEditorDraft | null {
  const key = editorDraftKey(formType);
  const raw = safeGet(key);
  if (!raw) return null;
  let parsed: unknown;
  try {
    parsed = JSON.parse(raw);
  } catch {
    safeRemove(key);
    return null;
  }
  if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
    safeRemove(key);
    return null;
  }
  const record = parsed as Partial<EditorDraftRecord>;
  if (
    record.v !== 1 ||
    record.formType !== formType ||
    typeof record.savedAt !== 'string' ||
    !record.savedAt ||
    !Array.isArray(record.fields) ||
    !record.fields.every(isFieldLike) ||
    (record.baseConfigVer !== undefined && typeof record.baseConfigVer !== 'string')
  ) {
    safeRemove(key);
    return null;
  }
  return {
    key,
    formType,
    baseConfigVer: typeof record.baseConfigVer === 'string' ? record.baseConfigVer : '',
    savedAt: record.savedAt,
    fields: record.fields as FieldDef[],
  };
}

/** 立即写入编辑器草稿；失败（配额满/隐私模式）返回 null。 */
export function saveEditorDraft(
  formType: string,
  baseConfigVer: string,
  fields: FieldDef[],
  now = new Date(),
): EditorDraftRecord | null {
  const record: EditorDraftRecord = {
    v: 1,
    formType,
    baseConfigVer,
    savedAt: now.toISOString(),
    fields,
  };
  try {
    window.localStorage.setItem(editorDraftKey(formType), JSON.stringify(record));
    return record;
  } catch {
    return null;
  }
}

export function clearEditorDraft(formType: string) {
  safeRemove(editorDraftKey(formType));
}

/** ISO 时间 → 本地「MM-DD HH:MM:SS」，非法值原样返回。 */
export function formatEditorSavedAt(value: string): string {
  if (!value) return '';
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  const pad = (n: number) => String(n).padStart(2, '0');
  return `${pad(date.getMonth() + 1)}-${pad(date.getDate())} ${pad(date.getHours())}:${pad(
    date.getMinutes(),
  )}:${pad(date.getSeconds())}`;
}
