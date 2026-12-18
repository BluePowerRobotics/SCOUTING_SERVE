import { useState } from 'react';
import type { FieldDef, FieldNotes, FieldValue, FormImages, FormValues } from '../api/types';
import { FieldRenderer } from './FieldRenderer';

interface FieldExtrasProps {
  /** 父题 key，仅用于 aria-controls / data-testid */
  parentKey: string;
  fields: FieldDef[];
  values: FormValues;
  images: FormImages;
  onValueChange: (key: string, value: FieldValue) => void;
  onImagesChange: (key: string, files: File[]) => void;
  disabled?: boolean;
  /** 子题的「+」补充文字，与主表同源（`field_notes`） */
  fieldNotes?: FieldNotes;
  onNoteChange?: (key: string, text: string) => void;
  /** 单选「其他」展开按钮文字（form 级 `other_group_label`） */
  otherGroupLabel?: string;
  /** 预览模式：图片子题同样禁用上传并提示（docs/29 §4.3） */
  imageDisabled?: boolean;
}

/**
 * D-118：题目下方可展开的「更多（可选）」附加子题。
 * D-157：**默认展开**（题目直接可见，不用先点一下），想收起仍可点。
 * 折叠状态只活在当前填写页，和顶层「更多」同一思路，不写 localStorage。
 */
export function FieldExtras({
  parentKey,
  fields,
  values,
  images,
  onValueChange,
  onImagesChange,
  disabled,
  fieldNotes,
  onNoteChange,
  otherGroupLabel,
  imageDisabled,
}: FieldExtrasProps) {
  const [open, setOpen] = useState(true);

  if (fields.length === 0) return null;

  return (
    <div className="field-extras" data-testid={`extras-${parentKey}`}>
      <button
        type="button"
        className={`extras-toggle${open ? ' is-open' : ''}`}
        aria-expanded={open}
        aria-controls={`extras-body-${parentKey}`}
        data-testid={`extras-toggle-${parentKey}`}
        disabled={disabled}
        onClick={() => setOpen((previous) => !previous)}
      >
        <span className="extras-toggle-label">更多（可选）</span>
        <span className="extras-count">{fields.length} 项</span>
        <span className="extras-chevron" aria-hidden="true">
          ▾
        </span>
      </button>
      <div
        id={`extras-body-${parentKey}`}
        className="extras-body"
        data-testid={`extras-body-${parentKey}`}
        hidden={!open}
      >
        {open
          ? fields.map((field) => (
              <FieldRenderer
                key={field.key}
                field={field}
                value={values[field.key]}
                images={images[field.key] ?? []}
                onValueChange={onValueChange}
                onImagesChange={onImagesChange}
                disabled={disabled}
                noteText={fieldNotes?.[field.key]}
                onNoteChange={onNoteChange}
                otherGroupLabel={otherGroupLabel}
                imageDisabled={imageDisabled}
              />
            ))
          : null}
      </div>
    </div>
  );
}
