import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import {
  fetchResponsesCsv,
  getForms,
  getReportOverview,
  getReportTeam,
  putReportPick,
} from '../api/client';
import type {
  FieldDef,
  FormsResponse,
  PickStatus,
  ReportOverview,
  ReportPick,
  ReportPickBody,
  ReportRow,
  ReportTeam,
} from '../api/types';
import { PageShell } from '../components/PageShell';
import { EmptyBlock, ErrorBlock, LoadingBlock } from '../components/StateBlocks';
import { toUserMessage } from '../lib/fields';
import { assetUrl, thumbUrlOf } from '../lib/media';
import {
  buildCurrentCsv,
  buildReportColumns,
  cellN,
  cellText,
  countReportRows,
  filterReportRows,
  formatReportNumber,
  formatReportRate,
  formatReportRp,
  hasPhoto,
  isThinCell,
  nextSort,
  pickStarsText,
  rowPhoto,
  rowPick,
  sortReportRows,
  type ReportCategoryFilter,
  type ReportColumn,
  type ReportSort,
} from '../lib/report';

/* ------------------------------------------------------------------ */
/* 小工具                                                              */
/* ------------------------------------------------------------------ */

/**
 * 后端还没上线报告端点时（404/501），说「后端未就绪」而不是丢一句看不懂的失败，
 * 现场队员至少知道不是自己的错、也不用反复重试。
 */
function notReadyText(err: unknown): string {
  const status = (err as { status?: number } | null)?.status;
  if (status === 404 || status === 501) {
    return '后端未就绪：报告接口还没上线（404/501），等后端更新后再刷新本页。';
  }
  return toUserMessage(err);
}

const THIN_SAMPLE = 2;

function num(value: unknown): number | null {
  return typeof value === 'number' && Number.isFinite(value) ? value : null;
}

function nBadge(value: unknown): string | null {
  const n = num(value);
  return n === null ? null : `n=${n}`;
}

function formatDateTime(value: string | null | undefined): string {
  if (!value) return '';
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  return date.toLocaleString('zh-CN', {
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
  });
}

function buildFieldMap(forms: FormsResponse | null): Map<string, FieldDef> {
  const map = new Map<string, FieldDef>();
  for (const form of Object.values(forms?.forms ?? {})) {
    for (const field of form?.fields ?? []) {
      if (!field?.key) continue;
      if (!map.has(field.key)) map.set(field.key, field);
    }
  }
  return map;
}

function fieldLabel(fieldMap: Map<string, FieldDef>, key: string): string {
  return fieldMap.get(key)?.label || key;
}

/** payload 里什么形状都可能（路径点集、图片路径、数组），详情里给一个能读的文本。 */
function formatPayloadValue(value: unknown): string {
  if (value === null || value === undefined) return '—';
  if (typeof value === 'boolean') return value ? '是' : '否';
  if (typeof value === 'number') return Number.isFinite(value) ? formatReportNumber(value) : '—';
  if (typeof value === 'string') return value.trim() || '—';
  if (Array.isArray(value)) {
    if (value.length === 0) return '—';
    if (value.every((item) => Array.isArray(item))) return `${value.length} 个点`;
    if (value.every((item) => item && typeof item === 'object' && 'points' in item)) {
      return `${value.length} 条路径/点集`;
    }
    return value.map((item) => formatPayloadValue(item)).join('、');
  }
  if (typeof value === 'object') {
    try {
      return JSON.stringify(value);
    } catch {
      return '—';
    }
  }
  return String(value);
}

function downloadCsv(filename: string, csv: string) {
  // UTF-8 BOM：Excel 双击打开中文表头才不会乱码。
  const blob = new Blob([`\ufeff${csv}`], { type: 'text/csv;charset=utf-8' });
  const url = URL.createObjectURL(blob);
  const anchor = document.createElement('a');
  anchor.href = url;
  anchor.download = filename;
  document.body.appendChild(anchor);
  anchor.click();
  document.body.removeChild(anchor);
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
}

const CATEGORY_TEXT: Record<string, string> = {
  ally: '队友',
  rival: '对手',
  unknown: '未标记',
};

function categoryText(category: string | undefined): string {
  return CATEGORY_TEXT[category ?? 'unknown'] ?? '未标记';
}

/* ------------------------------------------------------------------ */
/* 建议选盟控件                                                        */
/* ------------------------------------------------------------------ */

function PickControl({
  pick,
  onSave,
  compact = false,
  readOnly = false,
}: {
  pick: ReportPick | null | undefined;
  onSave: (patch: { status?: PickStatus | null; stars?: number | null }) => void;
  compact?: boolean;
  readOnly?: boolean;
}) {
  const status = pick?.status ?? '';
  const rawStars = typeof pick?.stars === 'number' ? pick.stars : 0;
  const stars = Math.max(0, Math.min(5, Math.round(rawStars)));

  return (
    <div
      className={`rpt-pick${compact ? ' is-compact' : ''}`}
      onClick={(event) => event.stopPropagation()}
    >
      <select
        className="rpt-pick-select"
        value={status}
        aria-label="建议选盟状态"
        disabled={readOnly}
        title={readOnly ? '预览模式：只读，不能修改选盟标记' : undefined}
        onChange={(event) =>
          onSave({ status: (event.target.value || null) as PickStatus | null })
        }
      >
        <option value="">未评价</option>
        <option value="candidate">候选</option>
        <option value="picked">已选</option>
        <option value="excluded">排除</option>
      </select>
      <div className="rpt-stars" role="group" aria-label="建议星数">
        {[1, 2, 3, 4, 5].map((star) => (
          <button
            key={star}
            type="button"
            className={`rpt-star${stars >= star ? ' is-on' : ''}`}
            aria-label={`${star} 星`}
            aria-pressed={stars === star}
            disabled={readOnly}
            onClick={() => onSave({ stars: stars === star ? null : star })}
          >
            ★
          </button>
        ))}
      </div>
      {pick?.note ? <p className="rpt-pick-note">{pick.note}</p> : null}
    </div>
  );
}

/* ------------------------------------------------------------------ */
/* 页面                                                                */
/* ------------------------------------------------------------------ */

export interface ReportPreviewInput {
  data: ReportOverview;
  /** 横幅里显示的配置来源说明，例如「本地草稿（尚未同步）」/「使用已发布配置」。 */
  origin?: string;
  warnings?: string[];
}

/**
 * 总览报告页（只读）。
 * - 正式模式：GET /api/report/overview，30 秒 + 回到前台 + 聚焦自动刷新（report_ver 变化随响应一起更新）。
 * - 预览模式（§14.6 / docs/30 §6.3）：不请求正式报告、不轮询，直接渲染编辑器预览接口返回的数据；
 *   选盟控件只读、不提供原始 CSV 导出；分类筛选/排序/当前表 CSV/队伍抽屉仍可用（抽屉走真实单队接口）。
 */
export function ReportPage({ preview }: { preview?: ReportPreviewInput } = {}) {
  const previewMode = Boolean(preview);
  const [data, setData] = useState<ReportOverview | null>(preview?.data ?? null);
  const [loading, setLoading] = useState<boolean>(() => !preview);
  const [error, setError] = useState<string | null>(null);
  const [stale, setStale] = useState(false);
  const [nonce, setNonce] = useState(0);
  const [updatedAt, setUpdatedAt] = useState<Date | null>(null);
  const hasData = useRef(Boolean(preview));

  const [category, setCategory] = useState<ReportCategoryFilter>('all');
  const [sort, setSort] = useState<ReportSort | null>(null);
  const [pickError, setPickError] = useState<string | null>(null);
  const [exporting, setExporting] = useState(false);
  const [fieldMap, setFieldMap] = useState<Map<string, FieldDef>>(() => new Map());
  const [drawerTeam, setDrawerTeam] = useState<string | null>(null);
  const [lightbox, setLightbox] = useState<{ src: string; alt: string } | null>(null);

  useEffect(() => {
    if (preview) return;
    let alive = true;
    if (!hasData.current) setLoading(true);
    setError(null);

    getReportOverview()
      .then((response) => {
        if (!alive) return;
        setData(response);
        hasData.current = true;
        setStale(false);
        setUpdatedAt(new Date());
      })
      .catch((err) => {
        if (!alive) return;
        if (hasData.current) setStale(true);
        else setError(notReadyText(err));
      })
      .finally(() => {
        if (alive) setLoading(false);
      });

    return () => {
      alive = false;
    };
  }, [nonce, preview]);

  // 预览数据更新（例如重新计算后）直接替换，不触发正式接口请求。
  useEffect(() => {
    if (!preview?.data) return;
    setData(preview.data);
    hasData.current = true;
    setLoading(false);
    setError(null);
    setStale(false);
  }, [preview]);

  // 详情抽屉要按字段中文名展示 field_notes / payload，字段表只拉一次。
  useEffect(() => {
    let alive = true;
    getForms()
      .then((forms) => {
        if (alive) setFieldMap(buildFieldMap(forms));
      })
      .catch(() => {
        // 字段表拿不到不影响总表：详情里退回显示英文 key，不能让整页白屏。
      });
    return () => {
      alive = false;
    };
  }, []);

  // §14.10 自动刷新：30 秒轮询 + 页面可见/聚焦时刷新；report_ver 变化随响应一起更新。
  // 预览模式不轮询、不覆盖预览结果。
  useEffect(() => {
    if (preview) return;
    const refresh = () => {
      if (document.visibilityState === 'visible') setNonce((value) => value + 1);
    };
    const onFocus = () => refresh();
    const timer = window.setInterval(refresh, 30000);
    document.addEventListener('visibilitychange', refresh);
    window.addEventListener('focus', onFocus);
    return () => {
      window.clearInterval(timer);
      document.removeEventListener('visibilitychange', refresh);
      window.removeEventListener('focus', onFocus);
    };
  }, [preview]);

  // 选盟保存失败提示 6 秒后自己消失，不用手动关。
  useEffect(() => {
    if (!pickError) return;
    const timer = window.setTimeout(() => setPickError(null), 6000);
    return () => window.clearTimeout(timer);
  }, [pickError]);

  const reload = useCallback(() => setNonce((value) => value + 1), []);

  const rows = useMemo<ReportRow[]>(() => (Array.isArray(data?.rows) ? data.rows : []), [data]);
  const columns = useMemo(() => buildReportColumns(data), [data]);
  const counts = useMemo(() => countReportRows(rows), [rows]);
  const filtered = useMemo(() => filterReportRows(rows, category), [rows, category]);
  const sorted = useMemo(
    () => sortReportRows(filtered, columns, sort),
    [filtered, columns, sort],
  );

  const applyPick = useCallback((teamKey: string, pick: ReportPick | null) => {
    setData((current) => {
      if (!current?.rows) return current;
      return {
        ...current,
        rows: current.rows.map((row) => (row.team_key === teamKey ? { ...row, pick } : row)),
      };
    });
  }, []);

  /**
   * 点一下就存：先乐观回填，失败再把这一行滚回原值并提示。
   * 三键全空 = 清除标记（docs/03 §10.7），所以「未评价 + 无星」也要照发。
   */
  const savePick = useCallback(
    (teamKey: string, patch: { status?: PickStatus | null; stars?: number | null }) => {
      // 预览只读：选盟接口不写库，预览模式禁止修改（控件也置灰）。
      if (previewMode) return;
      const previous = rows.find((row) => row.team_key === teamKey)?.pick ?? null;
      const next: ReportPick = {
        ...(previous ?? {}),
        ...patch,
        updated_by: '报告页',
        updated_at: new Date().toISOString(),
      };
      const body: ReportPickBody = {
        status: next.status ?? null,
        stars: typeof next.stars === 'number' ? next.stars : null,
        note: next.note ?? null,
        updated_by: '报告页',
      };
      applyPick(teamKey, next);
      putReportPick(teamKey, body)
        .then((result) => applyPick(teamKey, result.pick ?? null))
        .catch((err) => {
          applyPick(teamKey, previous);
          setPickError(`「${teamKey}」的选盟标记没保存成功：${toUserMessage(err)}`);
        });
    },
    [rows, applyPick, previewMode],
  );

  const handleSort = useCallback((key: string) => {
    setSort((current) => nextSort(current, key));
  }, []);

  const handleExportCurrent = useCallback(() => {
    const csv = buildCurrentCsv(columns, sorted);
    const stamp = new Date().toISOString().slice(0, 10);
    downloadCsv(`报告-当前表-${stamp}.csv`, csv);
  }, [columns, sorted]);

  /** 原始 CSV 也要带令牌，所以走 fetch 而不是 <a href>。 */
  const handleExportAll = useCallback(() => {
    if (exporting) return;
    setExporting(true);
    fetchResponsesCsv()
      .then(({ filename, csv }) => downloadCsv(filename, csv))
      .catch((err) => setPickError(`导出失败：${toUserMessage(err)}`))
      .finally(() => setExporting(false));
  }, [exporting]);

  const summary = useMemo(() => {
    if (typeof data?.summary === 'string' && data.summary.trim()) return data.summary.trim();
    if (!rows.length) return '数据库里还没有任何队伍观察记录。';
    const observed = rows.filter((row) => Number(row.record_count ?? 0) > 0).length;
    const records = rows.reduce((sum, row) => sum + (Number(row.record_count) || 0), 0);
    return `共 ${rows.length} 队，${observed} 队已观察，累计 ${records} 条记录。`;
  }, [data, rows]);

  const renderCell = (row: ReportRow, column: ReportColumn) => {
    if (column.kind === 'team') {
      return (
        <div className="rpt-team">
          <span className="rpt-team-key">{row.team_key ?? '—'}</span>
          {row.team_name ? <span className="rpt-team-name">{row.team_name}</span> : null}
        </div>
      );
    }

    if (column.kind === 'photo') {
      if (!hasPhoto(row, column)) {
        return (
          <span className="rpt-photo rpt-photo-empty" aria-label="没有照片">
            无
          </span>
        );
      }
      const photo = rowPhoto(row, column);
      const thumb = assetUrl(thumbUrlOf(photo?.thumb_rel_path || photo?.rel_path || ''));
      const full = assetUrl(photo?.rel_path || photo?.thumb_rel_path || '');
      const alt = `${row.team_key ?? '队伍'} 的照片`;
      return (
        <button
          type="button"
          className="rpt-photo"
          onClick={(event) => {
            event.stopPropagation();
            setLightbox({ src: full, alt });
          }}
          aria-label={`查看${alt}大图`}
        >
          <img src={thumb} alt={alt} loading="lazy" />
        </button>
      );
    }

    if (column.kind === 'pick') {
      return (
        <PickControl
          pick={rowPick(row, column)}
          readOnly={previewMode}
          onSave={(patch) => savePick(row.team_key ?? '', patch)}
        />
      );
    }

    if (column.kind === 'rp') {
      const rpText = cellText(row, column);
      return (
        <span
          className="rpt-rp"
          title={
            rpText !== '—'
              ? '官方场均 RP（后台导入的 FTCScout 官方数据）'
              : '还没有导入官方 RP：后台维护 → 导入官方 RP'
          }
        >
          {rpText}
        </span>
      );
    }

    const n = cellN(row, column);
    const thin = isThinCell(row, column);
    return (
      <span
        className={`rpt-cell${thin ? ' is-thin' : ''}`}
        title={thin ? '样本少，仅供参考' : undefined}
      >
        <span className="rpt-cell-value">{cellText(row, column)}</span>
        {n !== null ? <span className="rpt-n">{`n=${n}`}</span> : null}
      </span>
    );
  };

  const cardColumns = useMemo(() => {
    // §14.4 动态列：移动卡片展示全部可见数据列（跳过队号/照片/选盟三类，最多 12 个）。
    if (Array.isArray(data?.column_specs) && data.column_specs.length > 0) {
      return columns
        .filter(
          (column) => column.kind !== 'team' && column.kind !== 'photo' && column.kind !== 'pick',
        )
        .slice(0, 12);
    }
    const wanted = [
      'rp_estimate',
      'avg_total_accuracy',
      'avg_pollen_accuracy',
      'avg_nectar_accuracy',
      'auto_stability',
      'avg_teleop_cycles',
      'collision_score',
      'defense_score',
      'speed_score',
    ];
    return wanted
      .map((key) => columns.find((column) => column.key === key))
      .filter((column): column is ReportColumn => Boolean(column));
  }, [columns, data]);

  const photoColumn = useMemo(() => columns.find((column) => column.kind === 'photo'), [columns]);
  const pickColumn = useMemo(() => columns.find((column) => column.kind === 'pick'), [columns]);

  return (
    <PageShell
      title={previewMode ? '总览报告预览' : '报告'}
      subtitle={
        previewMode
          ? '预览模式 · 只读计算 · 与正式报告页同一套视图'
          : '只读 · 数据来自数据库实时聚合'
      }
      wide
      actions={
        <Link className="icon-btn" to="/editor" aria-label={previewMode ? '回编辑器' : '回首页'}>
          {previewMode ? '编辑' : '⌂'}
        </Link>
      }
    >
      {previewMode ? (
        <div className="banner banner-info" data-testid="report-preview-banner" role="status">
          <p>
            <strong>预览模式</strong> · {preview?.origin ?? '使用已发布配置'} ·
            只读计算：不写数据库、不写文件、不生成历史；选盟标记不可修改。
          </p>
          {preview?.warnings && preview.warnings.length > 0 ? (
            <ul className="editor-warning-list" data-testid="report-preview-warnings">
              {preview.warnings.map((warning, index) => (
                <li key={index}>{warning}</li>
              ))}
            </ul>
          ) : null}
        </div>
      ) : null}

      <section className="report-head card">
        <p className="sql-summary" data-testid="sql-summary">
          {summary}
        </p>
        <p className="report-sub">
          {updatedAt ? `更新于 ${updatedAt.toLocaleTimeString('zh-CN')}` : '正在读取…'}
          {stale ? ' · 最近一次刷新失败，显示的是上次数据' : ''}
        </p>
        <div className="report-toolbar">
          <button type="button" className="btn btn-secondary btn-small" onClick={reload}>
            刷新
          </button>
          <button
            type="button"
            className="btn btn-secondary btn-small"
            onClick={handleExportCurrent}
            data-testid="csv-current"
          >
            导出当前表（{columns.length} 列）
          </button>
          {!previewMode ? (
            <button
              type="button"
              className="btn btn-primary btn-small"
              onClick={handleExportAll}
              disabled={exporting}
              data-testid="csv-export"
            >
              {exporting ? '导出中…' : '导出原始 CSV'}
            </button>
          ) : null}
        </div>

        <div className="rpt-filters" role="group" aria-label="按角色筛选">
          {(['all', 'ally', 'rival'] as ReportCategoryFilter[]).map((value) => (
            <button
              key={value}
              type="button"
              className={`rpt-filter${category === value ? ' is-active' : ''}`}
              aria-pressed={category === value}
              onClick={() => setCategory(value)}
            >
              {value === 'all' ? '全部' : value === 'ally' ? '队友' : '对手'}
              <span className="rpt-filter-count">{counts[value]}</span>
            </button>
          ))}
          {counts.all - counts.ally - counts.rival > 0 ? (
            <span className="rpt-filter-note">
              未标记 {counts.all - counts.ally - counts.rival} 队只出现在「全部」
            </span>
          ) : null}
        </div>

        <div className="rpt-mobile-sort">
          <label className="rpt-mobile-sort-label" htmlFor="rpt-sort">
            排序
          </label>
          <select
            id="rpt-sort"
            className="rpt-pick-select"
            value={sort?.key ?? ''}
            onChange={(event) => {
              const key = event.target.value;
              setSort(key ? { key, dir: sort?.key === key ? sort.dir : 'asc' } : null);
            }}
          >
            <option value="">比赛顺序（默认）</option>
            {columns
              .filter((column) => column.kind !== 'photo')
              .map((column) => (
                <option key={column.id} value={column.key}>
                  {column.label}
                </option>
              ))}
          </select>
          <button
            type="button"
            className="btn btn-secondary btn-small"
            disabled={!sort}
            onClick={() =>
              setSort((current) =>
                current ? { key: current.key, dir: current.dir === 'asc' ? 'desc' : 'asc' } : null,
              )
            }
          >
            {sort ? (sort.dir === 'asc' ? '升序 ↑' : '降序 ↓') : '升序'}
          </button>
        </div>
      </section>

      {stale ? (
        <div className="banner banner-warn" role="status">
          自动刷新失败，可能网络不稳。下面是上次成功读取的数据。
        </div>
      ) : null}

      {pickError ? (
        <div className="banner banner-error" role="alert">
          {pickError}
        </div>
      ) : null}

      {loading && !data ? <LoadingBlock text="正在加载报告…" /> : null}

      {error && !data ? <ErrorBlock message={error} onRetry={reload} /> : null}

      {data && rows.length === 0 ? (
        <EmptyBlock message="还没有数据。等队友提交观察记录后，这张表会自动出现（每 30 秒刷新）。" />
      ) : null}

      {data && rows.length > 0 && filtered.length === 0 ? (
        <EmptyBlock
          message={`「${category === 'ally' ? '队友' : '对手'}」分类下还没有队伍——可能这些队还没被标记为队友/对手，切回「全部」能看到全部 ${rows.length} 队。`}
        />
      ) : null}

      {filtered.length > 0 ? (
        <>
          <p className="rpt-sorthint">
            {sort
              ? `排序：${columns.find((column) => column.key === sort.key)?.label ?? sort.key} ${
                  sort.dir === 'asc' ? '升序 ↑' : '降序 ↓'
                }`
              : '排序：比赛顺序（没有记录的队排在最后）'}
            {category !== 'all' ? ` · 只看${category === 'ally' ? '队友' : '对手'}` : ''}
            {' · 「—」表示还没有人观察到这一项，不是 0'}
          </p>

          <div className="table-scroll rpt-scroll" data-testid="report-table">
            <table className="report-table rpt-table">
              <thead>
                <tr>
                  {columns.map((column) => {
                    const active = sort?.key === column.key;
                    return (
                      <th
                        key={column.id}
                        scope="col"
                        className={`rpt-th-${column.kind}${active ? ' is-sorted' : ''}`}
                        aria-sort={active ? (sort?.dir === 'asc' ? 'ascending' : 'descending') : 'none'}
                      >
                        <button
                          type="button"
                          className="rpt-sort"
                          onClick={() => handleSort(column.key)}
                          title={`按「${column.label}」排序`}
                        >
                          <span>{column.label}</span>
                          <span className="rpt-sort-icon" aria-hidden="true">
                            {active ? (sort?.dir === 'asc' ? '↑' : '↓') : '↕'}
                          </span>
                        </button>
                      </th>
                    );
                  })}
                </tr>
              </thead>
              <tbody>
                {sorted.map((row, index) => (
                  <tr
                    key={row.team_key ?? index}
                    className="rpt-row"
                    onClick={() => setDrawerTeam(row.team_key ?? null)}
                  >
                    {columns.map((column) => (
                      <td
                        key={column.id}
                        className={`rpt-td-${column.kind}${isThinCell(row, column) ? ' is-thin' : ''}`}
                      >
                        {renderCell(row, column)}
                      </td>
                    ))}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>

          <div className="rpt-cards" data-testid="report-cards">
            {sorted.map((row, index) => (
              <article
                key={row.team_key ?? index}
                className="card rpt-card"
                onClick={() => setDrawerTeam(row.team_key ?? null)}
              >
                <header className="rpt-card-head">
                  {hasPhoto(row, photoColumn) ? (
                    <button
                      type="button"
                      className="rpt-card-photo"
                      onClick={(event) => {
                        event.stopPropagation();
                        const photo = rowPhoto(row, photoColumn);
                        setLightbox({
                          src: assetUrl(photo?.rel_path || photo?.thumb_rel_path || ''),
                          alt: `${row.team_key ?? '队伍'} 的照片`,
                        });
                      }}
                    >
                      <img
                        src={assetUrl(
                          thumbUrlOf(
                            rowPhoto(row, photoColumn)?.thumb_rel_path ||
                              rowPhoto(row, photoColumn)?.rel_path ||
                              '',
                          ),
                        )}
                        alt={`${row.team_key ?? '队伍'} 的照片`}
                        loading="lazy"
                      />
                    </button>
                  ) : (
                    <span className="rpt-card-photo rpt-photo-empty">无</span>
                  )}
                  <div className="rpt-card-title">
                    <h3>{row.team_key ?? '—'}</h3>
                    <p>{row.team_name || '未知队名'}</p>
                  </div>
                  <span className={`rpt-badge rpt-badge-${row.category ?? 'unknown'}`}>
                    {categoryText(row.category)}
                  </span>
                </header>

                <dl className="rpt-card-metrics">
                  {cardColumns.map((column) => {
                    const n = cellN(row, column);
                    const thin = isThinCell(row, column);
                    return (
                      <div
                        key={column.id}
                        className={`rpt-card-metric${thin ? ' is-thin' : ''}`}
                        title={thin ? '样本少，仅供参考' : undefined}
                      >
                        <dt>{column.label}</dt>
                        <dd>
                          {cellText(row, column)}
                          {n !== null ? <small>{`n=${n}`}</small> : null}
                        </dd>
                      </div>
                    );
                  })}
                  <div className="rpt-card-metric">
                    <dt>记录数</dt>
                    <dd>{Number(row.record_count ?? 0)}</dd>
                  </div>
                </dl>

                <div className="rpt-card-foot">
                  <PickControl
                    pick={rowPick(row, pickColumn)}
                    compact
                    readOnly={previewMode}
                    onSave={(patch) => savePick(row.team_key ?? '', patch)}
                  />
                  <button
                    type="button"
                    className="btn btn-secondary btn-small"
                    onClick={(event) => {
                      event.stopPropagation();
                      setDrawerTeam(row.team_key ?? null);
                    }}
                  >
                    详情
                  </button>
                </div>
              </article>
            ))}
          </div>

          <p className="report-note">
            表格可以左右滑动（共 {columns.length} 列）。右上角 <strong>n=几</strong>{' '}
            表示这一格统计了几场；{`n<${THIN_SAMPLE}`} 的格子是淡黄底，只作参考。
            「RP贡献」是官方场均 RP（两位小数），由后台导入 FTCScout 排行榜数据；没导入的队显示「—」。
          </p>
        </>
      ) : null}

      <div className="report-foot">
        <p className="field-hint">
          「导出原始 CSV」= 每条记录的全部字段（契约 §7）；「导出当前表」= 当前筛选 + 排序后的{' '}
          {columns.length} 列，缺失留空。报告页无鉴权，请勿外传链接。
        </p>
      </div>

      {drawerTeam ? (
        <TeamDrawer
          teamKey={drawerTeam}
          fieldMap={fieldMap}
          onClose={() => setDrawerTeam(null)}
          onPreview={(src, alt) => setLightbox({ src, alt })}
        />
      ) : null}

      {lightbox ? (
        <div
          className="rpt-lightbox"
          role="dialog"
          aria-modal="true"
          aria-label="照片大图"
          onClick={() => setLightbox(null)}
        >
          <img src={lightbox.src} alt={lightbox.alt} />
          <button
            type="button"
            className="rpt-lightbox-close"
            onClick={() => setLightbox(null)}
            aria-label="关闭大图"
          >
            ×
          </button>
        </div>
      ) : null}
    </PageShell>
  );
}

/* ------------------------------------------------------------------ */
/* 行详情抽屉                                                          */
/* ------------------------------------------------------------------ */

/** 抽屉照片项的局部形状：`image_items` 有缩略图，`images` 只有原图路径。 */
type DrawerPhoto = { rel_path?: string | null; thumb_rel_path?: string | null };

function TeamDrawer({
  teamKey,
  fieldMap,
  onClose,
  onPreview,
}: {
  teamKey: string;
  fieldMap: Map<string, FieldDef>;
  onClose: () => void;
  onPreview: (src: string, alt: string) => void;
}) {
  const [data, setData] = useState<ReportTeam | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [nonce, setNonce] = useState(0);

  useEffect(() => {
    let alive = true;
    setLoading(true);
    setError(null);
    getReportTeam(teamKey)
      .then((response) => {
        if (!alive) return;
        setData(response);
      })
      .catch((err) => {
        if (alive) setError(notReadyText(err));
      })
      .finally(() => {
        if (alive) setLoading(false);
      });
    return () => {
      alive = false;
    };
  }, [teamKey, nonce]);

  // Esc 关闭 + 锁背景滚动：抽屉是覆盖层，背后还能滚动会让人误以为点错了。
  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if (event.key === 'Escape') onClose();
    };
    document.addEventListener('keydown', onKey);
    const previous = document.body.style.overflow;
    document.body.style.overflow = 'hidden';
    return () => {
      document.removeEventListener('keydown', onKey);
      document.body.style.overflow = previous;
    };
  }, [onClose]);

  const matches = Array.isArray(data?.matches) ? data.matches : [];
  const aggregate = data?.aggregate ?? null;
  // 图片项两个来源（image_items / images）字段不同，统一成同一个局部形状再渲染。
  const photos = useMemo<DrawerPhoto[]>(() => {
    const items: DrawerPhoto[] = Array.isArray(data?.image_items) && data.image_items.length
      ? data.image_items
      : (Array.isArray(data?.images) ? data.images : []).map((relPath) => ({ rel_path: relPath }));
    return items.filter((item) => Boolean(item.rel_path || item.thumb_rel_path));
  }, [data]);
  const profileNotes = useMemo(() => {
    const notes = data?.profile_field_notes ?? data?.profile?.field_notes ?? {};
    return Object.entries(notes).filter(([, text]) => typeof text === 'string' && text.trim());
  }, [data]);
  const conflictEntries = useMemo(
    () => Object.entries(data?.field_conflicts ?? {}),
    [data],
  );
  const verdicts = useMemo(
    () => (Array.isArray(data?.verdicts) ? data.verdicts : []),
    [data],
  );

  const metrics: Array<{ label: string; value: string; n: number | null }> = [
    { label: '自动稳定', value: formatReportNumber(aggregate?.auto_stability), n: num(aggregate?.auto_stability_n) },
    { label: '循环数', value: formatReportNumber(aggregate?.avg_teleop_cycles), n: num(aggregate?.avg_teleop_cycles_n) },
    { label: '小球命中率', value: formatReportRate(aggregate?.['avg_pollen_accuracy']), n: num(aggregate?.['avg_pollen_accuracy_n']) },
    { label: '大球命中率', value: formatReportRate(aggregate?.['avg_nectar_accuracy']), n: num(aggregate?.['avg_nectar_accuracy_n']) },
    { label: '总命中率', value: formatReportRate(aggregate?.['avg_total_accuracy']), n: num(aggregate?.['avg_total_accuracy_n']) },
    { label: '耐撞(1-5)', value: formatReportNumber(aggregate?.collision_score), n: num(aggregate?.collision_score_n) },
    { label: '防守强度', value: formatReportNumber(aggregate?.defense_score), n: num(aggregate?.defense_score_n) },
    { label: '速度印象', value: formatReportNumber(aggregate?.speed_score), n: num(aggregate?.speed_score_n) },
    { label: '末60s花区', value: typeof aggregate?.last60_flower === 'boolean' ? (aggregate.last60_flower ? '会' : '不会') : '—', n: num(aggregate?.last60_flower_n) },
    { label: '近端命中', value: formatReportRate(aggregate?.avg_near_accuracy), n: num(aggregate?.avg_near_accuracy_n) },
    { label: '远端命中', value: formatReportRate(aggregate?.avg_far_accuracy), n: num(aggregate?.avg_far_accuracy_n) },
  ];

  return (
    <div className="rpt-drawer-backdrop" onClick={onClose} role="presentation">
      <aside
        className="rpt-drawer"
        role="dialog"
        aria-modal="true"
        aria-label={`${teamKey} 的观察明细`}
        onClick={(event) => event.stopPropagation()}
      >
        <header className="rpt-drawer-head">
          <div>
            <h2>{data?.team?.team_key ?? teamKey}</h2>
            <p>{data?.team?.team_name || '未知队名'}</p>
          </div>
          <div className="rpt-drawer-actions">
            <button
              type="button"
              className="btn btn-secondary btn-small"
              onClick={() => setNonce((value) => value + 1)}
            >
              刷新
            </button>
            <button type="button" className="icon-btn" onClick={onClose} aria-label="关闭详情">
              ×
            </button>
          </div>
        </header>

        <div className="rpt-drawer-body">
          {loading ? <LoadingBlock text="正在加载队伍明细…" /> : null}
          {error ? <ErrorBlock message={error} onRetry={() => setNonce((value) => value + 1)} /> : null}

          {!loading && !error ? (
            <>
              {photos.length ? (
                <section className="rpt-detail-block">
                  <h3>照片（{photos.length}）</h3>
                  <div className="rpt-thumbs">
                    {photos.slice(0, 10).map((photo, index) => {
                      const thumb = assetUrl(thumbUrlOf(photo.thumb_rel_path || photo.rel_path || ''));
                      const full = assetUrl(photo.rel_path || photo.thumb_rel_path || '');
                      if (!thumb || !full) return null;
                      const alt = `${teamKey} 照片 ${index + 1}`;
                      return (
                        <button
                          key={`${full}-${index}`}
                          type="button"
                          className="rpt-thumb"
                          onClick={() => onPreview(full, alt)}
                        >
                          <img src={thumb} alt={alt} loading="lazy" />
                        </button>
                      );
                    })}
                  </div>
                  {photos.length > 10 ? (
                    <p className="field-hint">另有 {photos.length - 10} 张未显示。</p>
                  ) : null}
                </section>
              ) : null}

              <section className="rpt-detail-block">
                <h3>数据明细（含样本数 n）</h3>
                <dl className="rpt-detail-metrics">
                  {metrics.map((metric) => (
                    <div
                      key={metric.label}
                      className={`rpt-detail-metric${
                        metric.n !== null && metric.n < THIN_SAMPLE ? ' is-thin' : ''
                      }`}
                    >
                      <dt>{metric.label}</dt>
                      <dd>{metric.value}</dd>
                      <small>{metric.n === null ? '无 n' : `n=${metric.n}`}</small>
                    </div>
                  ))}
                  <div className="rpt-detail-metric">
                    <dt>记录数</dt>
                    <dd>{matches.length}</dd>
                    <small>最近若干场</small>
                  </div>
                  <div className="rpt-detail-metric">
                    <dt>RP贡献</dt>
                    <dd>{formatReportRp(aggregate?.rp_estimate)}</dd>
                    <small>{aggregate?.rp_estimate == null ? '未导入官方数据' : '官方场均 RP'}</small>
                  </div>
                </dl>
              </section>

              {profileNotes.length ? (
                <section className="rpt-detail-block">
                  <h3>档案补充说明</h3>
                  <dl className="rpt-notes">
                    {profileNotes.map(([key, text]) => (
                      <div key={key}>
                        <dt>{fieldLabel(fieldMap, key)}</dt>
                        <dd>{text}</dd>
                      </div>
                    ))}
                  </dl>
                </section>
              ) : null}

              <section className="rpt-detail-block">
                <h3>逐场记录（{matches.length}）</h3>
                {matches.length ? (
                  <ol className="rpt-matches">
                    {matches.map((match, index) => {
                      const payload = match.payload ?? {};
                      const summaryText =
                        typeof payload.summary === 'string' ? payload.summary.trim() : '';
                      const notes = Object.entries(match.field_notes ?? {}).filter(
                        ([, text]) => typeof text === 'string' && text.trim(),
                      );
                      const otherEntries = Object.entries(payload).filter(
                        ([key]) => key !== 'summary',
                      );
                      return (
                        <li className="rpt-match" key={match.response_id ?? `${match.match_label}-${index}`}>
                          <header>
                            <strong>{match.match_label || `第 ${index + 1} 场`}</strong>
                            <span>{formatDateTime(match.created_at)}</span>
                            <span>{match.submitter || '未知记录人'}</span>
                          </header>
                          {summaryText ? (
                            <p className="rpt-match-summary">{summaryText}</p>
                          ) : (
                            <p className="field-hint">这场没有「现场一句话」。</p>
                          )}
                          {notes.length ? (
                            <dl className="rpt-notes">
                              {notes.map(([key, text]) => (
                                <div key={key}>
                                  <dt>{fieldLabel(fieldMap, key)}</dt>
                                  <dd>{text}</dd>
                                </div>
                              ))}
                            </dl>
                          ) : null}
                          {otherEntries.length ? (
                            <details className="rpt-match-details">
                              <summary>全部字段（{otherEntries.length}）</summary>
                              <dl className="rpt-notes">
                                {otherEntries.map(([key, value]) => (
                                  <div key={key}>
                                    <dt>{fieldLabel(fieldMap, key)}</dt>
                                    <dd>{formatPayloadValue(value)}</dd>
                                  </div>
                                ))}
                              </dl>
                            </details>
                          ) : null}
                        </li>
                      );
                    })}
                  </ol>
                ) : (
                  <p className="field-hint">还没有逐场记录。</p>
                )}
              </section>

              {verdicts.length ? (
                <section
                  className="rpt-detail-block rpt-detail-verdicts"
                  data-testid="report-team-verdicts"
                >
                  <h3>管理员裁决</h3>
                  <dl className="rpt-notes">
                    {verdicts.map((verdict, index) => (
                      <div key={`${verdict.field}-${index}`}>
                        <dt>{verdict.label || fieldLabel(fieldMap, verdict.field)}</dt>
                        <dd>
                          {formatPayloadValue(verdict.value)}
                          <span className="tactic-verdict-meta">
                            <span className="badge badge-ally">已裁决</span>
                            {verdict.custom ? '（管理员手填）' : ''}
                            {verdict.decided_by ? ` · 裁决人：${verdict.decided_by}` : ''}
                            {verdict.decided_at ? ` · ${formatDateTime(verdict.decided_at)}` : ''}
                          </span>
                        </dd>
                      </div>
                    ))}
                  </dl>
                </section>
              ) : null}

              {conflictEntries.length ? (
                <section className="rpt-detail-block rpt-detail-conflict">
                  <h3>多人填写不一致</h3>
                  <dl className="rpt-notes">
                    {conflictEntries.map(([key, value]) => (
                      <div key={key}>
                        <dt>{fieldLabel(fieldMap, key)}</dt>
                        <dd>{formatPayloadValue(value)}</dd>
                      </div>
                    ))}
                  </dl>
                </section>
              ) : null}
            </>
          ) : null}
        </div>
      </aside>
    </div>
  );
}
