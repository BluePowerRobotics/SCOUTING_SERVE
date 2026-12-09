import { useEffect, useMemo, useState } from 'react';
import type { FieldDef, FieldValue, NormPoint, PathValue } from '../../api/types';
import { normalizePathValue } from '../../lib/fields';
import { DrawingCanvas } from '../DrawingCanvas';

interface Props {
  field: FieldDef;
  value: FieldValue;
  onChange: (value: PathValue[] | undefined) => void;
  disabled?: boolean;
}

export function PathListField({ field, value, onChange, disabled }: Props) {
  const paths = useMemo(() => normalizePathValue(value), [value]);
  const effective = useMemo<PathValue[]>(
    () => (paths.length > 0 ? paths : [{ points: [] }]),
    [paths],
  );
  const maxPaths = field.allow_multiple_paths === false ? 1 : (field.max_paths ?? 5);
  const maxPoints = field.max_points_per_path ?? 4;
  const [active, setActive] = useState(0);

  useEffect(() => {
    setActive((current) => Math.min(current, Math.max(effective.length - 1, 0)));
  }, [effective.length]);

  const activeIndex = Math.min(active, Math.max(effective.length - 1, 0));
  const activePoints = effective[activeIndex]?.points ?? [];

  const apply = (lines: NormPoint[][]) => {
    onChange(lines.map((points) => ({ points })));
  };

  const updateActive = (points: NormPoint[]) => {
    const next = effective.map((path, index) =>
      index === activeIndex ? { points } : path,
    );
    onChange(next);
  };

  const addPath = () => {
    if (disabled || effective.length >= maxPaths) return;
    onChange([...effective, { points: [] }]);
    setActive(effective.length);
  };

  const deleteActive = () => {
    if (disabled) return;
    if (effective.length <= 1) {
      onChange(undefined);
      setActive(0);
      return;
    }
    const next = effective.filter((_, index) => index !== activeIndex);
    onChange(next);
    setActive(Math.max(0, activeIndex - 1));
  };

  const undo = () => {
    if (disabled || activePoints.length === 0) return;
    updateActive(activePoints.slice(0, -1));
  };

  const clearActive = () => {
    if (disabled) return;
    updateActive([]);
  };

  return (
    <div className="path-field">
      <div className="path-tabs" role="tablist" aria-label="路径列表">
        {effective.map((path, index) => (
          <button
            key={index}
            type="button"
            role="tab"
            aria-selected={index === activeIndex}
            className={`path-tab${index === activeIndex ? ' is-active' : ''}`}
            disabled={disabled}
            data-testid={`path-tab-${index}`}
            onClick={() => setActive(index)}
          >
            路径 {index + 1}
            <span className="path-tab-count">{path.points.length}</span>
          </button>
        ))}
        <button
          type="button"
          className="path-tab path-add"
          disabled={disabled || effective.length >= maxPaths}
          data-testid="path-add"
          onClick={addPath}
        >
          ＋ 加一条
        </button>
      </div>

      <DrawingCanvas
        lines={effective.map((path) => path.points)}
        activeIndex={activeIndex}
        onChange={apply}
        maxPoints={maxPoints}
        ariaLabel={`${field.label}：路径 ${activeIndex + 1}，可点按或拖动`}
      />

      <div className="draw-actions">
        <button type="button" className="btn btn-secondary btn-small" disabled={disabled || activePoints.length === 0} onClick={undo} data-testid="path-undo">
          撤销上一点
        </button>
        <button type="button" className="btn btn-secondary btn-small" disabled={disabled} onClick={clearActive} data-testid="path-clear">
          清空本路径
        </button>
        <button
          type="button"
          className="btn btn-danger btn-small"
          disabled={disabled || (effective.length === 1 && activePoints.length === 0)}
          onClick={deleteActive}
          data-testid="path-delete"
        >
          删除本路径
        </button>
      </div>
      <p className="field-hint">
        当前路径 {activePoints.length}/{maxPoints} 个点 · 最多 {maxPaths} 条路径（1 个点也可以提交）
      </p>
    </div>
  );
}
