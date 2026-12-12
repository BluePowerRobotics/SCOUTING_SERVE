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

/**
 * path_list 输入：一张场地图上按顺序点若干点。
 * D-156：只画点、不连线（顺序靠编号表达）；D-155：自动路径 `allow_multiple_paths=false`，
 * 一张表只填 1 条、每条最多 20 个点；手动路径仍是 5 条 × 5 点（D-138）。
 */
export function PathListField({ field, value, onChange, disabled }: Props) {
  const paths = useMemo(() => normalizePathValue(value), [value]);
  const maxPaths = field.allow_multiple_paths === false ? 1 : (field.max_paths ?? 5);
  const maxPoints = field.max_points_per_path ?? 20;
  const singlePath = maxPaths === 1;

  // 单条模式：历史记录里可能存着多条（旧表单允许多条），这里只编辑第一条；
  // 不动它就直接提交会被 FormPage.validate 拦下并提示，不会静默丢数据。
  const shown = useMemo<PathValue[]>(() => {
    if (paths.length === 0) return [{ points: [] }];
    return singlePath ? paths.slice(0, 1) : paths;
  }, [paths, singlePath]);

  const [active, setActive] = useState(0);

  useEffect(() => {
    setActive((current) => Math.min(current, Math.max(shown.length - 1, 0)));
  }, [shown.length]);

  const activeIndex = Math.min(active, Math.max(shown.length - 1, 0));
  const activePoints = shown[activeIndex]?.points ?? [];
  const legacyExtra = singlePath ? Math.max(0, paths.length - 1) : 0;

  const write = (lines: PathValue[]) => {
    onChange(lines);
  };

  const apply = (lines: NormPoint[][]) => {
    write(lines.map((points) => ({ points })));
  };

  const updateActive = (points: NormPoint[]) => {
    write(shown.map((path, index) => (index === activeIndex ? { points } : path)));
  };

  const addPath = () => {
    if (disabled || shown.length >= maxPaths) return;
    write([...shown, { points: [] }]);
    setActive(shown.length);
  };

  const deleteActive = () => {
    if (disabled) return;
    if (shown.length <= 1) {
      onChange(undefined);
      setActive(0);
      return;
    }
    write(shown.filter((_, index) => index !== activeIndex));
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
      {singlePath ? (
        <p className="path-hint-top">
          {activePoints.length === 0
            ? `按顺序点：出发点 → 途中要经过的位置 → 终点（最多 ${maxPoints} 个点，1 个点也能交）`
            : `已点 ${activePoints.length}/${maxPoints} 个点 · 点得越细路线越清楚（1 个点也能交）`}
        </p>
      ) : (
        <div className="path-tabs" role="tablist" aria-label="路径列表">
          {shown.map((path, index) => (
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
            disabled={disabled || shown.length >= maxPaths}
            data-testid="path-add"
            onClick={addPath}
          >
            ＋ 加一条
          </button>
        </div>
      )}

      <DrawingCanvas
        lines={shown.map((path) => path.points)}
        activeIndex={activeIndex}
        onChange={apply}
        maxPoints={maxPoints}
        ariaLabel={
          singlePath
            ? `${field.label}：最多 ${maxPoints} 个点，按顺序点，可点按或拖动`
            : `${field.label}：路径 ${activeIndex + 1}，可点按或拖动`
        }
      />

      {legacyExtra > 0 ? (
        <p className="field-hint">
          旧记录里存了 {paths.length} 条路径，本表只填 1 条；点一下画布或按撤销/清空后，只保留当前这条。
        </p>
      ) : null}

      <div className="draw-actions">
        <button
          type="button"
          className="btn btn-secondary btn-small"
          disabled={disabled || activePoints.length === 0}
          onClick={undo}
          data-testid="path-undo"
        >
          撤销上一点
        </button>
        <button
          type="button"
          className="btn btn-secondary btn-small"
          disabled={disabled}
          onClick={clearActive}
          data-testid="path-clear"
        >
          清空本路径
        </button>
        {singlePath ? null : (
          <button
            type="button"
            className="btn btn-danger btn-small"
            disabled={disabled || (shown.length === 1 && activePoints.length === 0)}
            onClick={deleteActive}
            data-testid="path-delete"
          >
            删除本路径
          </button>
        )}
      </div>

      {singlePath ? null : (
        <p className="field-hint">
          当前路径 {activePoints.length}/{maxPoints} 个点 · 最多 {maxPaths} 条路径（1 个点也可以提交）
        </p>
      )}
    </div>
  );
}
