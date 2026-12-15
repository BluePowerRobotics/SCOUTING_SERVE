import { useMemo } from 'react';
import type { DotsValue, FieldDef, FieldValue, NormPoint } from '../../api/types';
import { normalizeDotsValue } from '../../lib/fields';
import { DrawingCanvas } from '../DrawingCanvas';

interface Props {
  field: FieldDef;
  value: FieldValue;
  onChange: (value: DotsValue | undefined) => void;
  disabled?: boolean;
  /** 只读展示：只画点集，不给编辑按钮，点画布不响应。 */
  readOnly?: boolean;
}

/** tap_dots = 无序点集（D-088），只打点、不连线 */
export function TapDotsField({ field, value, onChange, disabled, readOnly = false }: Props) {
  const dots = useMemo(() => normalizeDotsValue(value), [value]);
  const maxPoints = field.max_points ?? 10;

  const apply = (lines: NormPoint[][]) => {
    if (readOnly) return;
    const points = lines[0] ?? [];
    onChange(points.length > 0 ? { points } : undefined);
  };

  const undo = () => {
    if (disabled || dots.points.length === 0) return;
    onChange(
      dots.points.length > 1 ? { points: dots.points.slice(0, -1) } : undefined,
    );
  };

  return (
    <div className="path-field">
      <DrawingCanvas
        lines={[dots.points]}
        activeIndex={readOnly ? -1 : 0}
        onChange={apply}
        maxPoints={maxPoints}
        ariaLabel={`${field.label}：点按场地打点，最多 ${maxPoints} 个`}
        readOnly={readOnly}
      />
      {readOnly ? null : (
        <div className="draw-actions">
        <button
          type="button"
          className="btn btn-secondary btn-small"
          disabled={disabled || dots.points.length === 0}
          onClick={undo}
          data-testid="dots-undo"
        >
          撤销上一点
        </button>
        <button
          type="button"
          className="btn btn-secondary btn-small"
          disabled={disabled || dots.points.length === 0}
          onClick={() => onChange(undefined)}
          data-testid="dots-clear"
        >
          清空全部
        </button>
      </div>
      )}
      <p className="field-hint">
        已打 {dots.points.length}/{maxPoints} 个点 · 只记录位置，不连线
      </p>
    </div>
  );
}
