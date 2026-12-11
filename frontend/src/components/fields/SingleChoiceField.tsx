import { useEffect, useState } from 'react';
import type { FieldDef } from '../../api/types';
import { DEFAULT_OTHER_GROUP_LABEL, groupChoiceOptions } from '../../lib/fields';

interface Props {
  field: FieldDef;
  value: unknown;
  onChange: (value: string | undefined) => void;
  disabled?: boolean;
  /** 「其他」展开按钮的文字，来自 form 级 `other_group_label`（docs/03 §10.1） */
  otherLabel?: string;
}

/**
 * 单选（docs/14 §5.2）：
 * - `options[].primary:true` 平铺成一级按钮（配置顺序即展示顺序）
 * - `options[].group:"other"` 的选项收进「其他」按钮里展开，文字取 `other_group_label`
 * - 已选中的是「其他」里的选项时，默认把这一组摊开，否则用户看不到自己选了什么
 */
export function SingleChoiceField({ field, value, onChange, disabled, otherLabel }: Props) {
  const selected = typeof value === 'string' ? value : '';
  const { top, other } = groupChoiceOptions(field.options);
  const selectedInOther = other.some((option) => option.key === selected);
  const [otherOpen, setOtherOpen] = useState(selectedInOther);

  useEffect(() => {
    if (selectedInOther) setOtherOpen(true);
  }, [selectedInOther]);

  const renderOption = (optionKey: string, label: string) => {
    const active = selected === optionKey;
    return (
      <button
        key={optionKey}
        type="button"
        className={`choice-btn${active ? ' is-selected' : ''}`}
        aria-pressed={active}
        disabled={disabled}
        data-testid={`option-${field.key}-${optionKey}`}
        onClick={() => onChange(active ? undefined : optionKey)}
      >
        <span className="choice-dot" aria-hidden="true" />
        <span>{label}</span>
      </button>
    );
  };

  return (
    <div className="choice-list" role="group" aria-label={field.label}>
      {top.map((option) => renderOption(option.key, option.label))}

      {other.length > 0 ? (
        <div className="choice-other" data-testid={`other-group-${field.key}`}>
          <button
            type="button"
            className={`choice-btn choice-other-toggle${otherOpen ? ' is-open' : ''}${
              selectedInOther ? ' is-selected' : ''
            }`}
            aria-expanded={otherOpen}
            disabled={disabled}
            data-testid={`other-toggle-${field.key}`}
            onClick={() => setOtherOpen((previous) => !previous)}
          >
            <span className="choice-other-sign" aria-hidden="true">
              {otherOpen ? '−' : '+'}
            </span>
            <span>
              {otherLabel && otherLabel.trim() ? otherLabel.trim() : DEFAULT_OTHER_GROUP_LABEL}
            </span>
            <span className="choice-other-count">{other.length}</span>
          </button>
          <div className="choice-other-body" hidden={!otherOpen}>
            {otherOpen
              ? other.map((option) => renderOption(option.key, option.label))
              : null}
          </div>
        </div>
      ) : null}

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
