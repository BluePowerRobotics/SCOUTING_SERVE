import type { FieldDef } from '../../api/types';

interface Props {
  field: FieldDef;
  value: unknown;
  onChange: (value: string[] | undefined) => void;
  disabled?: boolean;
}

export function MultiChoiceField({ field, value, onChange, disabled }: Props) {
  const selected = Array.isArray(value) ? (value as string[]) : [];
  const options = field.options ?? [];

  const toggle = (key: string) => {
    if (selected.includes(key)) {
      const next = selected.filter((item) => item !== key);
      onChange(next.length > 0 ? next : undefined);
    } else {
      // 按选项定义顺序保存，避免点击顺序影响数据
      const nextSet = new Set([...selected, key]);
      onChange(options.filter((option) => nextSet.has(option.key)).map((option) => option.key));
    }
  };

  return (
    <div className="choice-list" role="group" aria-label={field.label}>
      {options.map((option) => {
        const active = selected.includes(option.key);
        return (
          <button
            key={option.key}
            type="button"
            className={`choice-btn${active ? ' is-selected' : ''}`}
            aria-pressed={active}
            disabled={disabled}
            data-testid={`option-${field.key}-${option.key}`}
            onClick={() => toggle(option.key)}
          >
            <span className="choice-check" aria-hidden="true">
              {active ? '✓' : ''}
            </span>
            <span>{option.label}</span>
          </button>
        );
      })}
      {selected.length > 0 ? (
        <button type="button" className="link-btn" disabled={disabled} onClick={() => onChange(undefined)}>
          清空多选（记为未观察）
        </button>
      ) : null}
    </div>
  );
}
