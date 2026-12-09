import type { FieldDef } from '../../api/types';
import { checkNumber } from '../../lib/fields';

interface Props {
  field: FieldDef;
  value: unknown;
  onChange: (value: string | undefined) => void;
  disabled?: boolean;
}

export function NumberField({ field, value, onChange, disabled }: Props) {
  const raw = value === undefined || value === null ? '' : String(value);
  const check = checkNumber(field, raw);
  const hasRange = field.min !== undefined || field.max !== undefined;
  const rangeText =
    field.min !== undefined && field.max !== undefined
      ? `${field.min}–${field.max}`
      : field.min !== undefined
        ? `≥ ${field.min}`
        : field.max !== undefined
          ? `≤ ${field.max}`
          : '';

  return (
    <div className="number-field">
      <input
        className={`text-input${check.invalid || check.negative ? ' has-error' : check.outOfRange ? ' has-warning' : ''}`}
        type="text"
        inputMode="decimal"
        enterKeyHint="next"
        autoComplete="off"
        value={raw}
        disabled={disabled}
        placeholder={hasRange ? `可不填，范围 ${rangeText}` : '可不填'}
        data-testid={`number-${field.key}`}
        aria-label={field.label}
        aria-invalid={check.invalid || check.negative}
        onChange={(event) => {
          const next = event.target.value;
          // 只允许数字、小数点、负号（负号交给下方校验拦，输入时别强行吞掉）
          if (next !== '' && !/^-?\d*\.?\d*$/.test(next)) return;
          onChange(next);
        }}
      />
      {hasRange ? (
        <p className="field-hint">建议范围 {rangeText}；超出也能提交，服务端会标「待复核」，不会丢数据。</p>
      ) : null}
      {check.invalid ? <p className="field-error">这里只能填数字（可以留空表示未观察）。</p> : null}
      {check.negative ? <p className="field-error">不能填负数。</p> : null}
      {!check.invalid && !check.negative && check.outOfRange ? (
        <p className="field-warning">超出建议范围，仍可提交；服务端会标记这条记录。</p>
      ) : null}
    </div>
  );
}
