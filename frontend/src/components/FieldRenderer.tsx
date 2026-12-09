import type { FieldDef, FieldValue, FormImages } from '../api/types';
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
}

/** 题型 → 组件的唯一分发表（题型枚举来自契约，题目本身来自服务器） */
export function FieldRenderer({
  field,
  value,
  images,
  onValueChange,
  onImagesChange,
  disabled,
}: FieldRendererProps) {
  const required = field.required === true;

  return (
    <section
      className="field-card"
      data-testid={`field-${field.key}`}
      data-field-type={field.type}
      data-core={field.core === true ? 'true' : 'false'}
    >
      <div className="field-head">
        <h3 className="field-label">{field.label}</h3>
        {required ? <span className="required-tag">必填</span> : null}
      </div>
      {field.note ? <p className="field-note">{field.note}</p> : null}

      {field.type === 'single_choice' ? (
        <SingleChoiceField
          field={field}
          value={value}
          disabled={disabled}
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
        <ImageField
          field={field}
          files={images}
          disabled={disabled}
          onChange={(next) => onImagesChange(field.key, next)}
        />
      ) : null}

      {field.type === 'path_list' ? (
        <PathListField
          field={field}
          value={value}
          disabled={disabled}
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
