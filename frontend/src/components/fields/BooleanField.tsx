import type { FieldDef } from '../../api/types';

interface Props {
  field: FieldDef;
  value: unknown;
  onChange: (value: boolean | undefined) => void;
  disabled?: boolean;
}

/**
 * 三态：是 / 否 / 未观察。
 * 未观察 = 不传该 key（D-009），绝不写 false。
 */
export function BooleanField({ field, value, onChange, disabled }: Props) {
  const current = typeof value === 'boolean' ? value : undefined;
  const options: Array<{ key: string; label: string; value: boolean | undefined }> = [
    { key: 'yes', label: '是', value: true },
    { key: 'no', label: '否', value: false },
    { key: 'unknown', label: '未观察', value: undefined },
  ];

  return (
    <div className="tri-list" role="group" aria-label={field.label}>
      {options.map((option) => {
        const active = option.value === current;
        return (
          <button
            key={option.key}
            type="button"
            className={`tri-btn${active ? ' is-selected' : ''}`}
            aria-pressed={active}
            disabled={disabled}
            data-testid={`tri-${field.key}-${option.key}`}
            onClick={() => onChange(option.value)}
          >
            {option.label}
          </button>
        );
      })}
    </div>
  );
}
