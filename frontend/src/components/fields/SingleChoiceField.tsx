import type { FieldDef } from '../../api/types';

interface Props {
  field: FieldDef;
  value: unknown;
  onChange: (value: string | undefined) => void;
  disabled?: boolean;
}

export function SingleChoiceField({ field, value, onChange, disabled }: Props) {
  const selected = typeof value === 'string' ? value : '';
  const options = field.options ?? [];

  return (
    <div className="choice-list" role="group" aria-label={field.label}>
      {options.map((option) => {
        const active = selected === option.key;
        return (
          <button
            key={option.key}
            type="button"
            className={`choice-btn${active ? ' is-selected' : ''}`}
            aria-pressed={active}
            disabled={disabled}
            data-testid={`option-${field.key}-${option.key}`}
            onClick={() => onChange(active ? undefined : option.key)}
          >
            <span className="choice-dot" aria-hidden="true" />
            <span>{option.label}</span>
          </button>
        );
      })}
      {selected ? (
        <button
          type="button"
          className="link-btn"
          disabled={disabled}
          onClick={() => onChange(undefined)}
        >
          清除选择（记为未观察）
        </button>
      ) : null}
    </div>
  );
}
