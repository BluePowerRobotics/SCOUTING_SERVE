import type { FieldDef, FieldValue } from '../../api/types';
import { normalizeDotsValue, normalizePathValue } from '../../lib/fields';
import { BooleanField } from '../fields/BooleanField';
import { MultiChoiceField } from '../fields/MultiChoiceField';
import { NumberField } from '../fields/NumberField';
import { PathListField } from '../fields/PathListField';
import { SingleChoiceField } from '../fields/SingleChoiceField';
import { TapDotsField } from '../fields/TapDotsField';
import { TextField } from '../fields/TextField';

interface Props {
  field: FieldDef;
  value: FieldValue;
  onChange: (value: FieldValue) => void;
}

/**
 * 「其他」裁决输入：按冲突字段的原类型复用填写页控件。
 * tap_dots 用 TapDotsField 让管理员自己打点画一份；path_list 可自己画路径；
 * 其余类型用同类型输入控件。image 类型不支持手填。
 */
export function VerdictValueEditor({ field, value, onChange }: Props) {
  switch (field.type) {
    case 'boolean':
      return <BooleanField field={field} value={value} onChange={(next) => onChange(next)} />;
    case 'single_choice':
      return <SingleChoiceField field={field} value={value} onChange={(next) => onChange(next)} />;
    case 'multi_choice':
      return <MultiChoiceField field={field} value={value} onChange={(next) => onChange(next)} />;
    case 'number':
      return <NumberField field={field} value={value} onChange={(next) => onChange(next)} />;
    case 'text':
      return <TextField field={field} value={value} onChange={(next) => onChange(next)} />;
    case 'tap_dots':
      return (
        <TapDotsField
          field={field}
          value={normalizeDotsValue(value)}
          onChange={(next) => onChange(next)}
        />
      );
    case 'path_list':
      return (
        <PathListField
          field={field}
          value={normalizePathValue(value)}
          onChange={(next) => onChange(next)}
        />
      );
    case 'image':
      return (
        <p className="field-hint admin-custom-unsupported">
          图片字段不支持手填裁决值。请直接选择一个已有选项；如果确实无法裁决，可先保留冲突。
        </p>
      );
    default:
      return <TextField field={field} value={value} onChange={(next) => onChange(next)} />;
  }
}
