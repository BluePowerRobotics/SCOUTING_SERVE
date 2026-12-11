import { useEffect, useLayoutEffect, useMemo, useRef } from 'react';
import type { FieldDef } from '../../api/types';

/** 一格的像素高度，与 global.css 中 `.number-wheel-item` 保持一致（D-121） */
const ITEM_HEIGHT = 36;

export interface NumberWheelProps {
  field: FieldDef;
  value: unknown;
  onChange: (next: string | undefined) => void;
  disabled?: boolean;
  /** 配置里的 `step`：只决定滚轮一格跳多少，不影响输入框能填什么（docs/03 §10.1） */
  step?: number;
}

/**
 * 滚轮步长：范围太宽时 1 → 5 → 25 … 放大，保证最多约 101 格。
 * 0–100（命中率）保持逐 1；0–500（得分）每格 5，精确值用旁边输入框填（D-121）。
 * 配置里显式给了 `step`（v0.2，docs/03 §10.1）就以它为准；只有它会撑出 >101 格时才继续放大，
 * 免得手机上滚出几百格。**这个值只影响滚轮，输入框永远接受任意数值。**
 */
export function wheelStep(min: number, max: number, configuredStep?: number): number {
  const span = max - min;
  const explicit =
    typeof configuredStep === 'number' && Number.isFinite(configuredStep) && configuredStep > 0
      ? configuredStep
      : null;
  let step = explicit ?? 1;
  while (Math.floor(span / step) + 1 > 101) step *= explicit ? 2 : 5;
  return step;
}

function rawNumber(value: unknown): string {
  if (value === undefined || value === null || value === '') return '';
  return String(value);
}

/** 密码箱式滚轮：上下滑动选数字，首格「未填」表示未观察（D-121） */
export function NumberWheel({ field, value, onChange, disabled, step: configuredStep }: NumberWheelProps) {
  const trackRef = useRef<HTMLDivElement | null>(null);
  const settleTimer = useRef<number | null>(null);

  const min = typeof field.min === 'number' ? field.min : null;
  const max = typeof field.max === 'number' ? field.max : null;

  const options = useMemo(() => {
    if (min === null || max === null || max < min) return [];
    const step = wheelStep(min, max, configuredStep);
    const list: number[] = [];
    for (let n = min; n <= max; n += step) list.push(n);
    return list;
  }, [min, max, configuredStep]);

  /** 当前值落在第几格：0 = 未填，i = options[i-1]（不在刻度上的值取最近一格） */
  const activeIndex = useMemo(() => {
    const raw = rawNumber(value);
    if (raw === '' || options.length === 0) return 0;
    const num = Number(raw);
    if (!Number.isFinite(num)) return 0;
    let bestIndex = 1;
    let bestDiff = Number.POSITIVE_INFINITY;
    options.forEach((option, index) => {
      const diff = Math.abs(option - num);
      if (diff < bestDiff) {
        bestDiff = diff;
        bestIndex = index + 1;
      }
    });
    return bestIndex;
  }, [value, options]);

  // 值被外部改动（草稿恢复、旁边输入框手填）时，把滚轮滚到对应格
  useLayoutEffect(() => {
    const track = trackRef.current;
    if (!track) return;
    const target = activeIndex * ITEM_HEIGHT;
    if (Math.abs(track.scrollTop - target) > 1) track.scrollTop = target;
  }, [activeIndex]);

  useEffect(
    () => () => {
      if (settleTimer.current !== null) window.clearTimeout(settleTimer.current);
    },
    [],
  );

  if (options.length === 0) return null;

  const commitIndex = (index: number) => {
    onChange(index <= 0 ? undefined : String(options[index - 1]));
  };

  const pickIndex = (index: number) => {
    const track = trackRef.current;
    if (!track) return;
    track.scrollTop = index * ITEM_HEIGHT;
    commitIndex(index);
  };

  // 手机滑动结束后（110ms 无滚动）才落值，避免滑动途中反复触发重渲染
  const handleScroll = () => {
    if (disabled) return;
    if (settleTimer.current !== null) window.clearTimeout(settleTimer.current);
    settleTimer.current = window.setTimeout(() => {
      settleTimer.current = null;
      const track = trackRef.current;
      if (!track) return;
      const index = Math.max(0, Math.min(options.length, Math.round(track.scrollTop / ITEM_HEIGHT)));
      commitIndex(index);
    }, 110);
  };

  return (
    <div className={`number-wheel${disabled ? ' is-disabled' : ''}`} data-testid={`wheel-${field.key}`}>
      <div className="number-wheel-band" aria-hidden="true" />
      <div
        ref={trackRef}
        className="number-wheel-track"
        role="listbox"
        aria-label={`${field.label}，上下滑动选择，或直接在右侧输入`}
        tabIndex={disabled ? -1 : 0}
        onScroll={handleScroll}
      >
        <div
          className="number-wheel-item is-empty"
          role="option"
          aria-selected={activeIndex === 0}
          onClick={() => pickIndex(0)}
        >
          未填
        </div>
        {options.map((option, index) => (
          <div
            key={option}
            className="number-wheel-item"
            role="option"
            aria-selected={activeIndex === index + 1}
            onClick={() => pickIndex(index + 1)}
          >
            {option}
          </div>
        ))}
      </div>
    </div>
  );
}
