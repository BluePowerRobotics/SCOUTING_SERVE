import type { EditorFormType, FieldDef, FieldType } from '../api/types';
import { formSig } from './draft';

/** 编辑器固定支持的两张表（docs/03 §13.2：`direct` 已删除）。 */
export const EDITOR_FORM_TYPES: EditorFormType[] = ['on_field', 'off_field'];

export const EDITOR_FORM_FALLBACK_LABEL: Record<EditorFormType, string> = {
  on_field: '赛中观察',
  off_field: '赛前观察',
};

/** 新题 key 规则（docs/29 §4.2）：小写字母开头，只含小写字母/数字/下划线。 */
export const FIELD_KEY_PATTERN = /^[a-z][a-z0-9_]*$/;

export const FIELD_TYPE_OPTIONS: Array<{ value: FieldType; label: string }> = [
  { value: 'single_choice', label: '单选' },
  { value: 'multi_choice', label: '多选' },
  { value: 'boolean', label: '是否（观察项）' },
  { value: 'number', label: '数字' },
  { value: 'text', label: '文本' },
  { value: 'image', label: '图片' },
  { value: 'path_list', label: '路径' },
  { value: 'tap_dots', label: '打点' },
];

export const FIELD_TYPES: FieldType[] = FIELD_TYPE_OPTIONS.map((option) => option.value);

export function isEditorFormType(value: string | null | undefined): value is EditorFormType {
  return value === 'on_field' || value === 'off_field';
}

export function fieldTypeLabel(type: string): string {
  return FIELD_TYPE_OPTIONS.find((option) => option.value === type)?.label ?? type;
}

export interface AddedKeyInfo {
  key: string;
  /** key 在历史 key 集合里（可复用，有旧数据） */
  historical: boolean;
}

export interface TypeChangeInfo {
  key: string;
  from: FieldType;
  to: FieldType;
}

/** 本地草稿与已发布 fields 的差异摘要（编辑页顶部 / 同步页卡片 / 同步前确认共用）。 */
export interface FormDiff {
  /** 有任何差异（含顺序、label、属性变化；用稳定签名判断） */
  changed: boolean;
  added: AddedKeyInfo[];
  removed: string[];
  typeChanged: TypeChangeInfo[];
  addedKeys: string[];
  removedKeys: string[];
  typeChangedKeys: string[];
}

export function diffFields(
  published: FieldDef[],
  draft: FieldDef[],
  historicalKeys: Iterable<string> = [],
): FormDiff {
  const historical = new Set(historicalKeys);
  const publishedMap = new Map(published.map((field) => [field.key, field] as const));
  const draftMap = new Map(draft.map((field) => [field.key, field] as const));

  const added: AddedKeyInfo[] = [];
  for (const field of draft) {
    if (!publishedMap.has(field.key)) {
      added.push({ key: field.key, historical: historical.has(field.key) });
    }
  }
  const removed: string[] = [];
  for (const field of published) {
    if (!draftMap.has(field.key)) removed.push(field.key);
  }
  const typeChanged: TypeChangeInfo[] = [];
  for (const field of draft) {
    const previous = publishedMap.get(field.key);
    if (previous && previous.type !== field.type) {
      typeChanged.push({ key: field.key, from: previous.type, to: field.type });
    }
  }
  return {
    changed: formSig(published) !== formSig(draft),
    added,
    removed,
    typeChanged,
    addedKeys: added.map((item) => item.key),
    removedKeys: removed,
    typeChangedKeys: typeChanged.map((item) => item.key),
  };
}

/** 哪些字段还引用着 targetKey（extras / hidden_when.field / presets[].fills）。 */
export function findKeyReferences(fields: FieldDef[], targetKey: string): string[] {
  const refs: string[] = [];
  for (const field of fields) {
    if (field.key === targetKey) continue;
    let hit = false;
    if (Array.isArray(field.extras) && field.extras.includes(targetKey)) hit = true;
    if (field.hidden_when && field.hidden_when.field === targetKey) hit = true;
    if (Array.isArray(field.presets)) {
      for (const preset of field.presets) {
        if (preset && preset.fills && Object.prototype.hasOwnProperty.call(preset.fills, targetKey)) {
          hit = true;
          break;
        }
      }
    }
    if (hit) refs.push(field.key);
  }
  return refs;
}

/** 某个 key 是否在某张表的历史 key 集合里（field-keys 不可用时退化为已发布 key）。 */
export function historicalKeySet(
  historicalKeys: string[] | null | undefined,
  publishedKeys: string[],
): Set<string> {
  if (Array.isArray(historicalKeys) && historicalKeys.length > 0) {
    return new Set([...historicalKeys, ...publishedKeys]);
  }
  return new Set(publishedKeys);
}

/**
 * 深拷贝字段（编辑面板用）：未知旧属性、help、visible 等全部带上，
 * 面板保存时用「合并到原对象」而不是重建，保证原样保留。
 */
export function cloneField<T>(field: T): T {
  return JSON.parse(JSON.stringify(field)) as T;
}
