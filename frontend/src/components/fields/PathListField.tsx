import { useEffect, useMemo, useState } from 'react';
import type { FieldDef, FieldPreset, FieldValue, NormPoint, PathValue } from '../../api/types';
import { normalizePathValue } from '../../lib/fields';
import { DrawingCanvas } from '../DrawingCanvas';

interface Props {
  field: FieldDef;
  value: FieldValue;
  onChange: (value: PathValue[] | undefined) => void;
  disabled?: boolean;
  /** 选中预设时把 `fills` 交给 FormPage；目标题已填则不覆盖（由 FormPage 判断）。 */
  onPresetFill?: (fills: Record<string, boolean | number>) => void;
}

/** 预设点与手画点的比较容差：JSON 往返与 0.01 取整造成的误差远小于它。 */
const POINT_EPSILON = 0.0005;

function samePoints(a: NormPoint[], b: NormPoint[]): boolean {
  if (a.length !== b.length) return false;
  return a.every(
    (point, index) =>
      Math.abs(point[0] - b[index][0]) <= POINT_EPSILON &&
      Math.abs(point[1] - b[index][1]) <= POINT_EPSILON,
  );
}

/** 预设卡片缩略图：场地图 + 路线折线，坐标与 DrawingCanvas 同一套（y 向下）。 */
function PresetThumb({ points }: { points: NormPoint[] }) {
  const polyline = points.map(([x, y]) => `${(x * 100).toFixed(1)},${(y * 100).toFixed(1)}`).join(' ');
  return (
    <span className="path-preset-thumb" aria-hidden="true">
      <img src={`${import.meta.env.BASE_URL}field.png`} alt="" loading="lazy" />
      <svg viewBox="0 0 100 100" preserveAspectRatio="none">
        <polyline points={polyline} vectorEffect="non-scaling-stroke" />
        {points.length > 0 ? (
          <circle
            className="path-preset-start"
            cx={points[0][0] * 100}
            cy={points[0][1] * 100}
            r={2}
          />
        ) : null}
        {points.length > 0 ? (
          <circle
            className="path-preset-end"
            cx={points[points.length - 1][0] * 100}
            cy={points[points.length - 1][1] * 100}
            r={2}
          />
        ) : null}
      </svg>
    </span>
  );
}

/**
 * path_list 输入：一张场地图上按顺序点若干点。
 * D-156：只画点、不连线（顺序靠编号表达）；D-155：自动路径 `allow_multiple_paths=false`，
 * 一张表只填 1 条、每条最多 20 个点；手动路径仍是 5 条 × 5 点（D-138）。
 *
 * 预设（docs/03 §10.1）：`field.presets` 有值时先给 2×2 预设卡片 +「其他」；
 * 选预设 = 一次写完整条路线（并把 fills 交给 FormPage 预填关联题），
 * 「其他」= 展开原来的打点画布。预设只是填表加速，选中结果仍存进 auto_paths 本身。
 */
export function PathListField({ field, value, onChange, disabled, onPresetFill }: Props) {
  const paths = useMemo(() => normalizePathValue(value), [value]);
  const maxPaths = field.allow_multiple_paths === false ? 1 : (field.max_paths ?? 5);
  const maxPoints = field.max_points_per_path ?? 20;
  const singlePath = maxPaths === 1;
  const presets = useMemo<FieldPreset[]>(() => field.presets ?? [], [field.presets]);
  const hasPresets = singlePath && presets.length > 0;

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

  const matched = useMemo<FieldPreset | undefined>(() => {
    if (!hasPresets || activePoints.length === 0) return undefined;
    return presets.find((preset) => samePoints(preset.points, activePoints));
  }, [activePoints, hasPresets, presets]);

  // 有预设的字段：默认先选预设；草稿里已经是一条不匹配任何预设的手画路径时，直接展开画布。
  const [canvasOpen, setCanvasOpen] = useState(
    () => !hasPresets || (activePoints.length > 0 && !matched),
  );

  // 草稿/旧记录异步回填：值到了之后若是手画路径，补开画布，避免界面空白。
  useEffect(() => {
    if (hasPresets && activePoints.length > 0 && !matched) setCanvasOpen(true);
  }, [activePoints.length, hasPresets, matched]);

  const write = (lines: PathValue[]) => {
    onChange(lines);
  };

  const apply = (lines: NormPoint[][]) => {
    write(lines.map((points) => ({ points })));
  };

  const updateActive = (points: NormPoint[]) => {
    write(shown.map((path, index) => (index === activeIndex ? { points } : path)));
  };

  const choosePreset = (preset: FieldPreset) => {
    if (disabled) return;
    write([{ points: preset.points.map(([x, y]) => [x, y]) }]);
    setActive(0);
    setCanvasOpen(false);
    if (preset.fills) onPresetFill?.(preset.fills);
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

  const showCanvas = !hasPresets || canvasOpen;

  return (
    <div className="path-field">
      {hasPresets ? (
        <div className="path-preset-block">
          <div className="path-preset-grid" role="radiogroup" aria-label={field.label}>
            {presets.map((preset) => {
              const selected = !canvasOpen && matched?.key === preset.key;
              return (
                <button
                  key={preset.key}
                  type="button"
                  role="radio"
                  aria-checked={selected}
                  className={`path-preset-card${selected ? ' is-active' : ''}`}
                  disabled={disabled}
                  onClick={() => choosePreset(preset)}
                  data-testid={`path-preset-${preset.key}`}
                >
                  <PresetThumb points={preset.points} />
                  <span className="path-preset-name">{preset.label}</span>
                  {preset.note ? (
                    <span className="path-preset-note" title={preset.note}>
                      {preset.note}
                    </span>
                  ) : null}
                </button>
              );
            })}
            <button
              type="button"
              role="radio"
              aria-checked={canvasOpen}
              className={`path-preset-card path-preset-other${canvasOpen ? ' is-active' : ''}`}
              disabled={disabled}
              onClick={() => setCanvasOpen(true)}
              data-testid="path-preset-other"
            >
              <span className="path-preset-other-title">其他</span>
              <span className="path-preset-note">都不是上面这些，手动画路径</span>
            </button>
          </div>
          {canvasOpen ? null : matched ? (
            <div className="path-preset-chosen">
              <span>
                已选预设：{matched.label}
                {matched.note ? ` · ${matched.note}` : ''}
              </span>
              <button
                type="button"
                className="btn btn-secondary btn-small path-preset-edit"
                disabled={disabled}
                onClick={() => setCanvasOpen(true)}
                data-testid="path-preset-edit"
              >
                手动微调
              </button>
            </div>
          ) : null}
        </div>
      ) : null}

      {showCanvas ? (
        <>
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
        </>
      ) : null}
    </div>
  );
}
