import { useEffect, useId, useRef, useState } from 'react';
import type { FieldDef, FieldValue, FormImages } from '../api/types';
import { FIELD_NOTE_MAX_LENGTH } from '../lib/fields';
import { BooleanField } from './fields/BooleanField';
import { ImageField } from './fields/ImageField';
import { MultiChoiceField } from './fields/MultiChoiceField';
import { NumberField } from './fields/NumberField';
import { PathListField } from './fields/PathListField';
import { SingleChoiceField } from './fields/SingleChoiceField';
import { TapDotsField } from './fields/TapDotsField';
import { TextField } from './fields/TextField';

interface FieldRendererProps {
  field: FieldDef;
  value: FieldValue;
  images: File[];
  onValueChange: (key: string, value: FieldValue) => void;
  onImagesChange: (key: string, files: File[]) => void;
  disabled?: boolean;
  /** 该题「+」补充文字（D-139）。不传 = 不显示「+」按钮。 */
  noteText?: string;
  /** 补充文字改动回调；不传则不显示「+」按钮（例如 FieldExtras 里的子题）。 */
  onNoteChange?: (key: string, text: string) => void;
  /** 单选「其他」展开按钮的文字，来自 form 级 `other_group_label`（docs/03 §10.1）。 */
  otherGroupLabel?: string;
  /** path_list 预设选中后要自动填的关联题（docs/03 §10.1）。 */
  onPresetFill?: (fills: Record<string, boolean | number>) => void;
  /** 预览模式（docs/29 §4.3）：图片题禁用选择/上传并提示「预览模式不实际上传照片」。 */
  imageDisabled?: boolean;
}

/**
 * 题型 → 组件的唯一分发表（题型枚举来自契约，题目本身来自服务器）。
 * 右上角的「+」（30×30）是每题补充文字入口（D-139）：内容存 `field_notes[fieldKey]`，
 * **不进 payload**；`field.notes === false` 时由配置显式关掉。
 */
export function FieldRenderer({
  field,
  value,
  images,
  onValueChange,
  onImagesChange,
  disabled,
  noteText,
  onNoteChange,
  otherGroupLabel,
  onPresetFill,
  imageDisabled,
}: FieldRendererProps) {
  // 照片不强制（docs/03 §10.1 / D-144）：图片走独立上传端点，连「必填」标签都不该出现
  const required = field.required === true && field.type !== 'image';
  const notesEnabled = field.notes !== false && typeof onNoteChange === 'function';
  const note = typeof noteText === 'string' ? noteText : '';
  const hasNote = note.trim() !== '';
  // 默认收起；已有内容时默认展开，避免「写了却看不见」。
  const [open, setOpen] = useState(hasNote);
  const areaRef = useRef<HTMLTextAreaElement | null>(null);
  const noteId = useId();

  // 从草稿/服务器档案回填出补充文字时，把已写的内容摊开显示
  useEffect(() => {
    if (hasNote) setOpen(true);
  }, [hasNote]);

  return (
    <section
      className="field-card"
      data-testid={`field-${field.key}`}
      data-field-type={field.type}
      data-core={field.core === false ? 'false' : 'true'}
    >
      <div className="field-head">
        <h3 className="field-label">{field.label}</h3>
        {required ? <span className="required-tag">必填</span> : null}
        {notesEnabled ? (
          <button
            type="button"
            className={`field-note-toggle${open ? ' is-open' : ''}${hasNote ? ' has-note' : ''}`}
            aria-expanded={open}
            aria-controls={noteId}
            aria-label={hasNote ? `补充说明（已写 ${note.length} 字）` : '给这题加一句补充'}
            title={hasNote ? '展开/收起补充说明' : '补充说明（可选）'}
            data-testid={`note-toggle-${field.key}`}
            disabled={disabled}
            onClick={() => setOpen((previous) => !previous)}
          >
            {hasNote ? '＋' : '+'}
          </button>
        ) : null}
      </div>
      {field.note ? <p className="field-note">{field.note}</p> : null}

      {notesEnabled && open ? (
        <div className="field-note-box">
          <label className="field-note-label" htmlFor={noteId}>
            补充说明（可选，不进统计）
          </label>
          <textarea
            id={noteId}
            ref={areaRef}
            className="text-input field-note-input"
            rows={1}
            maxLength={FIELD_NOTE_MAX_LENGTH}
            value={note}
            disabled={disabled}
            placeholder="例：最后一分钟没电了，只跑了半场"
            data-testid={`note-input-${field.key}`}
            onChange={(event) => onNoteChange?.(field.key, event.target.value)}
            onBlur={(event) => onNoteChange?.(field.key, event.target.value)}
          />
          <p className="field-hint">
            {note.trim() ? `已写 ${note.length} 字，提交时随这条记录一起保存。` : '写不写都行；空着不会提交这一项。'}
          </p>
        </div>
      ) : null}

      {field.type === 'single_choice' ? (
        <SingleChoiceField
          field={field}
          value={value}
          disabled={disabled}
          otherLabel={otherGroupLabel}
          onChange={(next) => onValueChange(field.key, next)}
        />
      ) : null}

      {field.type === 'multi_choice' ? (
        <MultiChoiceField
          field={field}
          value={value}
          disabled={disabled}
          onChange={(next) => onValueChange(field.key, next)}
        />
      ) : null}

      {field.type === 'number' ? (
        <NumberField
          field={field}
          value={value}
          disabled={disabled}
          onChange={(next) => onValueChange(field.key, next)}
        />
      ) : null}

      {field.type === 'boolean' ? (
        <>
          <BooleanField
            field={field}
            value={value}
            disabled={disabled}
            onChange={(next) => onValueChange(field.key, next)}
          />
          <p className="field-hint">「未观察」= 这一项不提交，不会记成「否」或 0。</p>
        </>
      ) : null}

      {field.type === 'text' ? (
        <TextField
          field={field}
          value={value}
          disabled={disabled}
          onChange={(next) => onValueChange(field.key, next)}
        />
      ) : null}

      {field.type === 'image' ? (
        <>
          <ImageField
            field={field}
            files={images}
            disabled={disabled || imageDisabled}
            onChange={(next) => onImagesChange(field.key, next)}
          />
          {imageDisabled ? (
            <p className="field-hint" data-testid={`preview-image-disabled-${field.key}`}>
              预览模式不实际上传照片
            </p>
          ) : null}
        </>
      ) : null}

      {field.type === 'path_list' ? (
        <PathListField
          field={field}
          value={value}
          disabled={disabled}
          onPresetFill={onPresetFill}
          onChange={(next) => onValueChange(field.key, next)}
        />
      ) : null}

      {field.type === 'tap_dots' ? (
        <TapDotsField
          field={field}
          value={value}
          disabled={disabled}
          onChange={(next) => onValueChange(field.key, next)}
        />
      ) : null}

      {!['single_choice', 'multi_choice', 'number', 'boolean', 'text', 'image', 'path_list', 'tap_dots'].includes(
        field.type,
      ) ? (
        <p className="field-error">未知题型「{String(field.type)}」，前端未实现，请联系管理员检查配置。</p>
      ) : null}
    </section>
  );
}

/** 便于 FormPage 计算图片总张数（契约 §5：累计 >5 张会被拒） */
export function countImages(images: FormImages): number {
  return Object.values(images).reduce((sum, files) => sum + files.length, 0);
}
