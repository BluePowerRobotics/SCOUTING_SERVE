import type { FieldDef } from '../../api/types';

interface Props {
  field: FieldDef;
  value: unknown;
  onChange: (value: string | undefined) => void;
  disabled?: boolean;
}

export function TextField({ field, value, onChange, disabled }: Props) {
  const text = typeof value === 'string' ? value : '';
  const maxLength = field.max_length ?? 500;
  const multiline = maxLength > 200;

  return (
    <div className="text-field">
      {multiline ? (
        <textarea
          className="text-input text-area"
          value={text}
          rows={4}
          maxLength={maxLength}
          disabled={disabled}
          placeholder="可不填；写你确定看到/听到的就行"
          data-testid={`text-${field.key}`}
          aria-label={field.label}
          onChange={(event) => onChange(event.target.value)}
        />
      ) : (
        <input
          className="text-input"
          type="text"
          value={text}
          maxLength={maxLength}
          disabled={disabled}
          enterKeyHint="next"
          placeholder="可不填"
          data-testid={`text-${field.key}`}
          aria-label={field.label}
          onChange={(event) => onChange(event.target.value)}
        />
      )}
      <p className={`char-count${text.length > maxLength * 0.9 ? ' is-near' : ''}`}>
        {text.length} / {maxLength}
      </p>
    </div>
  );
}
