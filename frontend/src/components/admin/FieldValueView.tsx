import type { FieldDef, FieldType, NormPoint } from '../../api/types';
import { assetUrl } from '../../lib/media';
import { extractDotSets, extractPathSets, formatFieldValueText } from '../../lib/admin';
import { DrawingCanvas } from '../DrawingCanvas';

const FIELD_IMAGE_URL = `${import.meta.env.BASE_URL}field.png`;
const PATH_COLORS = ['#0b57d0', '#c026d3', '#059669', '#d97706', '#7c3aed'];

interface Props {
  fieldKey: string;
  field?: FieldDef;
  type?: string;
  label?: string;
  value: unknown;
  className?: string;
}

function asFieldDef(fieldKey: string, field: FieldDef | undefined, type: string, label?: string): FieldDef {
  if (field) return field;
  return { key: fieldKey, type: type as FieldType, label: label ?? fieldKey };
}

function looksLikePoints(value: unknown): boolean {
  if (!value || typeof value !== 'object') return false;
  return Array.isArray((value as { points?: unknown }).points);
}

function PathPreview({ points, label, color }: { points: NormPoint[]; label: string; color: string }) {
  return (
    <svg className="admin-path-preview" viewBox="0 0 100 100" role="img" aria-label={label}>
      <image href={FIELD_IMAGE_URL} x="0" y="0" width="100" height="100" preserveAspectRatio="xMidYMid meet" />
      <polyline
        points={points.map(([x, y]) => `${(x * 100).toFixed(2)},${(y * 100).toFixed(2)}`).join(' ')}
        fill="none"
        stroke={color}
        strokeWidth="1.6"
        strokeLinejoin="round"
        strokeLinecap="round"
      />
      {points.length > 0 ? (
        <>
          <circle
            cx={points[0][0] * 100}
            cy={points[0][1] * 100}
            r="2.2"
            fill="#ffffff"
            stroke={color}
            strokeWidth="1.2"
          />
          <circle
            cx={points[points.length - 1][0] * 100}
            cy={points[points.length - 1][1] * 100}
            r="2.2"
            fill={color}
          />
        </>
      ) : null}
    </svg>
  );
}

/**
 * 只读字段值展示：按字段类型画热区图（tap_dots 每张图一个 DrawingCanvas 只读实例）、
 * 路径预览（path_list）、图片链接，其余用中文文字/选项 label 展示。
 * 冲突裁决的「选项值」「已裁决值」和填写日志的 payload 都用它。
 */
export function FieldValueView({ fieldKey, field, type, label, value, className }: Props) {
  const resolvedType = type ?? field?.type ?? (looksLikePoints(value) ? 'tap_dots' : 'text');
  const textLabel = label ?? field?.label ?? fieldKey;
  const mergedClass = className ? `admin-field-value ${className}` : 'admin-field-value';

  if (resolvedType === 'tap_dots') {
    const sets = extractDotSets(value);
    if (sets.length === 0) {
      return <span className="admin-value-text admin-value-empty">（未打点）</span>;
    }
    const fieldDef = asFieldDef(fieldKey, field, resolvedType, label);
    return (
      <div className={`${mergedClass} admin-dot-sets`} data-testid={`field-dots-${fieldKey}`}>
        {sets.map((points, index) => (
          <div className="admin-dot-set" key={index}>
            <DrawingCanvas
              lines={[points]}
              activeIndex={-1}
              onChange={() => undefined}
              maxPoints={Math.max(fieldDef.max_points ?? 10, points.length)}
              ariaLabel={`${textLabel} 热区图${sets.length > 1 ? ` ${index + 1}` : ''}（${points.length} 个点）`}
              readOnly
            />
            <p className="admin-dot-caption">
              {sets.length > 1 ? `图 ${index + 1} · ` : ''}
              {points.length} 个点
            </p>
          </div>
        ))}
      </div>
    );
  }

  if (resolvedType === 'path_list') {
    const sets = extractPathSets(value);
    if (sets.length === 0) {
      return <span className="admin-value-text admin-value-empty">（无路径）</span>;
    }
    return (
      <div className={`${mergedClass} admin-path-sets`} data-testid={`field-paths-${fieldKey}`}>
        {sets.map((points, index) => (
          <div className="admin-path-set" key={index}>
            <PathPreview
              points={points}
              color={PATH_COLORS[index % PATH_COLORS.length]}
              label={`${textLabel} 路径${sets.length > 1 ? ` ${index + 1}` : ''}（${points.length} 个点）`}
            />
            <p className="admin-dot-caption">
              {sets.length > 1 ? `路径 ${index + 1} · ` : ''}
              {points.length} 个点
            </p>
          </div>
        ))}
      </div>
    );
  }

  if (resolvedType === 'image') {
    const candidates = Array.isArray(value) ? value : [value];
    const paths = candidates.filter((item): item is string => typeof item === 'string' && item.length > 0);
    if (paths.length === 0) {
      return <span className="admin-value-text admin-value-empty">（无图片）</span>;
    }
    return (
      <span className={`${mergedClass} admin-image-links`}>
        {paths.map((path, index) => (
          <a key={`${path}-${index}`} href={assetUrl(path)} target="_blank" rel="noreferrer">
            查看图片{paths.length > 1 ? ` ${index + 1}` : ''}
          </a>
        ))}
      </span>
    );
  }

  const fieldDef = asFieldDef(fieldKey, field, resolvedType, label);
  const text = formatFieldValueText(fieldDef, value);
  return (
    <span className={`${mergedClass} admin-value-text${text === '—' ? ' admin-value-empty' : ''}`}>{text}</span>
  );
}
