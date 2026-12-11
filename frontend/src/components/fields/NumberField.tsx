import type { FieldDef } from '../../api/types';
import { checkNumber } from '../../lib/fields';
import { NumberWheel, wheelStep } from './NumberWheel';

interface Props {
  field: FieldDef;
  value: unknown;
  onChange: (value: string | undefined) => void;
  disabled?: boolean;
}

export function NumberField({ field, value, onChange, disabled }: Props) {
  const raw = value === undefined || value === null ? '' : String(value);
  const check = checkNumber(field, raw);
  const hasMin = typeof field.min === 'number';
  const hasMax = typeof field.max === 'number';
  const hasRange = hasMin && hasMax;
  const rangeText =
    hasMin && hasMax
      ? `${field.min}–${field.max}`
      : hasMin
        ? `≥ ${field.min}`
        : hasMax
          ? `≤ ${field.max}`
          : '';
  // 只有 min/max 都给全的题才上滚轮；否则退回纯输入框（D-121）
  // v0.2：配置里的 `step` 只决定滚轮一格跳多少，输入框始终接受任意数值（不 clamp）
  const configuredStep =
    typeof field.step === 'number' && Number.isFinite(field.step) && field.step > 0
      ? field.step
      : undefined;
  const step = hasRange ? wheelStep(field.min as number, field.max as number, configuredStep) : 1;

  return (
    <div className="number-field">
      <div className="number-row">
        {hasRange ? (
          <NumberWheel
            field={field}
            value={value}
            onChange={onChange}
            disabled={disabled}
            step={configuredStep}
          />
        ) : null}
        <input
          className={`text-input number-input${check.invalid || check.negative ? ' has-error' : check.outOfRange ? ' has-warning' : ''}`}
          type="text"
          inputMode="decimal"
          enterKeyHint="next"
          autoComplete="off"
          value={raw}
          disabled={disabled}
          placeholder={hasRange ? `范围 ${rangeText}` : '可不填'}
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
      </div>
      {hasRange && step > 1 ? (
        <p className="field-hint">
          滚轮每格 {step}，精确值填右侧框（填几就是几，不会被改成步长的整数倍）；范围 {rangeText}
          ；超出也能提交，服务端会标「待复核」，不会丢数据。
        </p>
      ) : hasRange ? (
        <p className="field-hint">
          建议范围 {rangeText}；超出也能提交，服务端会标「待复核」，不会丢数据。
        </p>
      ) : null}
      {check.invalid ? <p className="field-error">这里只能填数字（可以留空表示未观察）。</p> : null}
      {check.negative ? <p className="field-error">不能填负数。</p> : null}
      {!check.invalid && !check.negative && check.outOfRange ? (
        <p className="field-warning">超出建议范围，仍可提交；服务端会标记这条记录。</p>
      ) : null}
    </div>
  );
}
