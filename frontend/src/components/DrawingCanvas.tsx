import { useCallback, useEffect, useRef, useState } from 'react';
import type { NormPoint } from '../api/types';
import { roundCoord } from '../lib/fields';

const FIELD_IMAGE_URL = `${import.meta.env.BASE_URL}field.png`;
const LINE_COLORS = ['#0b57d0', '#c026d3', '#059669', '#d97706', '#7c3aed'];
const HIT_RADIUS_PX = 26;

interface DrawingCanvasProps {
  /** 每条线 = 一条路径；tap_dots 传 [points] */
  lines: NormPoint[][];
  activeIndex: number;
  onChange: (lines: NormPoint[][]) => void;
  /** 当前线最多点数 */
  maxPoints: number;
  ariaLabel: string;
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
}: DrawingCanvasProps) {
  const wrapRef = useRef<HTMLDivElement | null>(null);
  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const imageRef = useRef<HTMLImageElement | null>(null);
  const dragRef = useRef<{ lineIndex: number; pointIndex: number } | null>(null);
  const [size, setSize] = useState({ width: 0, height: 0 });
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

      if (points.length > 1) {
        ctx.beginPath();
        points.forEach((point, index) => {
          const x = clamp01(point[0]) * scaleX;
          const y = clamp01(point[1]) * scaleY;
          if (index === 0) ctx.moveTo(x, y);
          else ctx.lineTo(x, y);
        });
        ctx.lineCap = 'round';
        ctx.lineJoin = 'round';
        // 白色描边打底，保证在任何底图上都看得见
        ctx.strokeStyle = 'rgba(255,255,255,0.9)';
        ctx.lineWidth = isActive ? 7 : 5;
        ctx.stroke();
        ctx.strokeStyle = color;
        ctx.lineWidth = isActive ? 4 : 3;
        ctx.stroke();
      }

      points.forEach((point) => {
        const x = clamp01(point[0]) * scaleX;
        const y = clamp01(point[1]) * scaleY;
        ctx.beginPath();
        ctx.arc(x, y, isActive ? 7 : 5.5, 0, Math.PI * 2);
        ctx.fillStyle = '#ffffff';
        ctx.fill();
        ctx.lineWidth = 2.5;
        ctx.strokeStyle = color;
        ctx.stroke();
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

  return (
    <div className="draw-wrap">
      <div className="draw-canvas-box" ref={wrapRef}>
        <canvas
          ref={canvasRef}
          className="draw-canvas"
          data-testid="draw-canvas"
          role="application"
          aria-label={ariaLabel}
          tabIndex={0}
          onPointerDown={handlePointerDown}
          onPointerMove={handlePointerMove}
          onPointerUp={endDrag}
          onPointerCancel={endDrag}
          onContextMenu={(event) => event.preventDefault()}
        />
        {bgState === 'failed' ? (
          <span className="draw-badge">底图未加载 · 已用网格代替</span>
        ) : null}
        {notice ? <span className="draw-notice">{notice}</span> : null}
      </div>
      <p className="draw-tip">点一下加一个点，按住点可以拖动。坐标按场地比例保存，换手机也不会偏。</p>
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
