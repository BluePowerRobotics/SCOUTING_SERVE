import { useCallback, useEffect, useRef, useState } from 'react';
import type { NormPoint } from '../api/types';
import { roundCoord } from '../lib/fields';

const FIELD_IMAGE_URL = `${import.meta.env.BASE_URL}field.png`;
const LINE_COLORS = ['#0b57d0', '#c026d3', '#059669', '#d97706', '#7c3aed'];
const HIT_RADIUS_PX = 26;

/**
 * D-159：画布大小三档。手机上满宽正方形会把整屏占住，页面上下滑不动；
 * 默认「小」（70%）让右侧留出滑动区，需要精细打点时再调大。
 */
const SCALE_STEPS = [
  { key: 'sm', label: '小', ratio: 0.7 },
  { key: 'md', label: '中', ratio: 0.85 },
  { key: 'lg', label: '大', ratio: 1 },
] as const;
type ScaleKey = (typeof SCALE_STEPS)[number]['key'];

function initialScale(): ScaleKey {
  if (typeof window === 'undefined' || typeof window.matchMedia !== 'function') return 'lg';
  return window.matchMedia('(max-width: 768px)').matches ? 'sm' : 'lg';
}

interface DrawingCanvasProps {
  /** 每条线 = 一条路径；tap_dots 传 [points] */
  lines: NormPoint[][];
  activeIndex: number;
  onChange: (lines: NormPoint[][]) => void;
  /** 当前线最多点数 */
  maxPoints: number;
  ariaLabel: string;
  /** 只读展示（管理员裁决里看各热区图/候选点集，不能改点）。 */
  readOnly?: boolean;
}

/**
 * 手绘控件：坐标内部/对外**一律 0–1 归一化浮点**（D-004 / B-41），
 * 只在绘制时乘以容器实际像素尺寸。手指点、拖、撤销、清空都在外层按钮里。
 */
export function DrawingCanvas({
  lines,
  activeIndex,
  onChange,
  maxPoints,
  ariaLabel,
  readOnly = false,
}: DrawingCanvasProps) {
  const wrapRef = useRef<HTMLDivElement | null>(null);
  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const imageRef = useRef<HTMLImageElement | null>(null);
  const dragRef = useRef<{ lineIndex: number; pointIndex: number } | null>(null);
  const [size, setSize] = useState({ width: 0, height: 0 });
  const [scale, setScale] = useState<ScaleKey>(initialScale);
  const [bgState, setBgState] = useState<'loading' | 'ok' | 'failed'>('loading');
  const [notice, setNotice] = useState('');
  const noticeTimer = useRef<number | undefined>(undefined);

  const showNotice = useCallback((text: string) => {
    setNotice(text);
    window.clearTimeout(noticeTimer.current);
    noticeTimer.current = window.setTimeout(() => setNotice(''), 2600);
  }, []);

  useEffect(() => () => window.clearTimeout(noticeTimer.current), []);

  // 容器尺寸 → canvas 像素尺寸（手机旋转、键盘弹起都能自适应）
  useEffect(() => {
    const node = wrapRef.current;
    if (!node) return;
    const measure = () => {
      const rect = node.getBoundingClientRect();
      setSize({ width: Math.max(1, Math.round(rect.width)), height: Math.max(1, Math.round(rect.height)) });
    };
    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(node);
    window.addEventListener('orientationchange', measure);
    return () => {
      observer.disconnect();
      window.removeEventListener('orientationchange', measure);
    };
  }, []);

  // 底图加载失败也绝不能崩：退化成空白网格（D-092）
  useEffect(() => {
    const image = new Image();
    image.onload = () => {
      imageRef.current = image;
      setBgState('ok');
    };
    image.onerror = () => {
      imageRef.current = null;
      setBgState('failed');
    };
    image.src = FIELD_IMAGE_URL;
    return () => {
      image.onload = null;
      image.onerror = null;
    };
  }, []);

  // 绘制
  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas || size.width < 2 || size.height < 2) return;
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    canvas.width = Math.round(size.width * dpr);
    canvas.height = Math.round(size.height * dpr);
    const ctx = canvas.getContext('2d');
    if (!ctx) return;
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, size.width, size.height);

    if (bgState === 'ok' && imageRef.current) {
      ctx.drawImage(imageRef.current, 0, 0, size.width, size.height);
    } else {
      drawGrid(ctx, size.width, size.height);
    }

    lines.forEach((points, lineIndex) => {
      if (!Array.isArray(points) || points.length === 0) return;
      const color = LINE_COLORS[lineIndex % LINE_COLORS.length];
      const isActive = lineIndex === activeIndex;
      const scaleX = size.width;
      const scaleY = size.height;

      // D-156：只画点、不连线。顺序靠编号表达（1、2、3…），20 个点也不会糊成一片线。
      points.forEach((point, pointIndex) => {
        const x = clamp01(point[0]) * scaleX;
        const y = clamp01(point[1]) * scaleY;
        const radius = isActive ? 9 : 7.5;
        ctx.beginPath();
        ctx.arc(x, y, radius, 0, Math.PI * 2);
        ctx.fillStyle = '#ffffff';
        ctx.fill();
        ctx.lineWidth = 2.5;
        ctx.strokeStyle = color;
        ctx.stroke();

        const label = String(pointIndex + 1);
        ctx.fillStyle = color;
        ctx.font = `700 ${label.length > 1 ? 9 : 10}px -apple-system, "PingFang SC", "Microsoft YaHei", sans-serif`;
        ctx.textAlign = 'center';
        ctx.textBaseline = 'middle';
        ctx.fillText(label, x, y + 0.5);
      });
    });
  }, [size, lines, activeIndex, bgState]);

  const eventToNorm = useCallback((event: React.PointerEvent<HTMLCanvasElement>): NormPoint | null => {
    const canvas = canvasRef.current;
    if (!canvas) return null;
    const rect = canvas.getBoundingClientRect();
    if (rect.width < 1 || rect.height < 1) return null;
    return [
      roundCoord((event.clientX - rect.left) / rect.width),
      roundCoord((event.clientY - rect.top) / rect.height),
    ];
  }, []);

  const findNearestPoint = useCallback(
    (lineIndex: number, point: NormPoint): number => {
      const canvas = canvasRef.current;
      if (!canvas) return -1;
      const rect = canvas.getBoundingClientRect();
      if (rect.width < 1) return -1;
      const line = lines[lineIndex] ?? [];
      const thresholdX = HIT_RADIUS_PX / rect.width;
      const thresholdY = HIT_RADIUS_PX / rect.height;
      let best = -1;
      let bestDistance = Number.POSITIVE_INFINITY;
      line.forEach((candidate, index) => {
        const dx = Math.abs(candidate[0] - point[0]) / Math.max(thresholdX, 0.0001);
        const dy = Math.abs(candidate[1] - point[1]) / Math.max(thresholdY, 0.0001);
        const distance = dx * dx + dy * dy;
        if (distance <= 1 && distance < bestDistance) {
          bestDistance = distance;
          best = index;
        }
      });
      return best;
    },
    [lines],
  );

  const handlePointerDown = (event: React.PointerEvent<HTMLCanvasElement>) => {
    if (readOnly) return;
    if (event.pointerType === 'mouse' && event.button !== 0) return;
    event.preventDefault();
    const point = eventToNorm(event);
    if (!point) return;
    const canvas = canvasRef.current;
    canvas?.setPointerCapture?.(event.pointerId);

    const lineIndex = Math.min(Math.max(activeIndex, 0), Math.max(lines.length - 1, 0));
    const line = lines[lineIndex] ?? [];
    const existing = findNearestPoint(lineIndex, point);
    if (existing >= 0) {
      dragRef.current = { lineIndex, pointIndex: existing };
      return;
    }
    if (line.length >= maxPoints) {
      showNotice(`这一组最多 ${maxPoints} 个点，先撤销或清空再加。`);
      return;
    }
    const next = lines.map((item, index) =>
      index === lineIndex ? [...item, point] : item,
    );
    if (lines.length === 0) next.push([point]);
    onChange(next);
    dragRef.current = { lineIndex, pointIndex: line.length };
  };

  const handlePointerMove = (event: React.PointerEvent<HTMLCanvasElement>) => {
    if (readOnly) return;
    const drag = dragRef.current;
    if (!drag) return;
    event.preventDefault();
    const point = eventToNorm(event);
    if (!point) return;
    onChange(
      lines.map((line, lineIndex) =>
        lineIndex === drag.lineIndex
          ? line.map((item, pointIndex) => (pointIndex === drag.pointIndex ? point : item))
          : line,
      ),
    );
  };

  const endDrag = (event: React.PointerEvent<HTMLCanvasElement>) => {
    if (!dragRef.current) return;
    dragRef.current = null;
    try {
      canvasRef.current?.releasePointerCapture?.(event.pointerId);
    } catch {
      // 指针已经释放，忽略
    }
  };

  const zoomRatio = SCALE_STEPS.find((step) => step.key === scale)?.ratio ?? 1;

  return (
    <div className="draw-wrap">
      <div className="draw-zoom" role="group" aria-label="画布大小">
        <span className="draw-zoom-label">画布大小</span>
        {SCALE_STEPS.map((step) => (
          <button
            key={step.key}
            type="button"
            className={`draw-zoom-btn${step.key === scale ? ' is-active' : ''}`}
            aria-pressed={step.key === scale}
            data-testid={`draw-zoom-${step.key}`}
            onClick={() => setScale(step.key)}
          >
            {step.label}
          </button>
        ))}
      </div>
      <div
        className="draw-canvas-box"
        ref={wrapRef}
        style={{ width: `${Math.round(zoomRatio * 100)}%` }}
      >
        <canvas
          ref={canvasRef}
          className={`draw-canvas${readOnly ? ' is-readonly' : ''}`}
          data-testid="draw-canvas"
          role="application"
          aria-label={ariaLabel}
          aria-readonly={readOnly || undefined}
          tabIndex={readOnly ? -1 : 0}
          onPointerDown={readOnly ? undefined : handlePointerDown}
          onPointerMove={readOnly ? undefined : handlePointerMove}
          onPointerUp={readOnly ? undefined : endDrag}
          onPointerCancel={readOnly ? undefined : endDrag}
          onContextMenu={(event) => event.preventDefault()}
        />
        {bgState === 'failed' ? (
          <span className="draw-badge">底图未加载 · 已用网格代替</span>
        ) : null}
        {notice && !readOnly ? <span className="draw-notice">{notice}</span> : null}
      </div>
      {readOnly ? (
        <p className="draw-tip">只读热区图：编号就是打点顺序，坐标按场地比例保存。</p>
      ) : (
        <p className="draw-tip">点一下加一个点，编号就是顺序；按住点可以拖动微调。坐标按场地比例保存，换手机也不会偏。</p>
      )}
    </div>
  );
}

function clamp01(value: number): number {
  if (!Number.isFinite(value)) return 0;
  return Math.min(1, Math.max(0, value));
}

function drawGrid(ctx: CanvasRenderingContext2D, width: number, height: number) {
  ctx.fillStyle = '#eef3fa';
  ctx.fillRect(0, 0, width, height);
  ctx.strokeStyle = '#c9d7ea';
  ctx.lineWidth = 1;
  const steps = 10;
  for (let i = 1; i < steps; i += 1) {
    const x = (width / steps) * i;
    const y = (height / steps) * i;
    ctx.beginPath();
    ctx.moveTo(x, 0);
    ctx.lineTo(x, height);
    ctx.stroke();
    ctx.beginPath();
    ctx.moveTo(0, y);
    ctx.lineTo(width, y);
    ctx.stroke();
  }
  ctx.strokeStyle = '#0b57d0';
  ctx.lineWidth = 2;
  ctx.strokeRect(1, 1, width - 2, height - 2);
}
