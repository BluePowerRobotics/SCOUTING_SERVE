import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import { CSV_EXPORT_URL, getReportOverview } from '../api/client';
import type { ReportOverview, ReportRow } from '../api/types';
import { PageShell } from '../components/PageShell';
import { EmptyBlock, ErrorBlock, LoadingBlock } from '../components/StateBlocks';
import { toUserMessage } from '../lib/fields';

/** 契约 §6 的 columns 是中文表头、rows 是英文 key；两种都给映射，后端改一种也不会白屏。 */
const LABEL_TO_KEY: Record<string, string> = {
  队号: 'team_key',
  队名: 'team_name',
  得分均值: 'avg_score',
  自动球数均值: 'avg_auto_balls',
  能否投大球: 'can_shoot_large',
  防守评分: 'avg_defense',
  记录数: 'record_count',
  速度评分: 'avg_speed',
};

const KEY_TO_LABEL: Record<string, string> = {
  team_key: '队号',
  team_name: '队名',
  avg_score: '得分均值',
  avg_auto_balls: '自动球数均值',
  can_shoot_large: '能否投大球',
  avg_defense: '防守评分',
  record_count: '记录数',
};

const MOBILE_KEYS = ['team_key', 'team_name', 'avg_score', 'can_shoot_large', 'record_count'];

/** 桌面断点：与 global.css 的 @media (min-width: 1024px) 必须保持一致（D-099：桌面默认全列）。 */
const DESKTOP_QUERY = '(min-width: 1024px)';

/** 这些字段在库里是 0–1 的比例，不是个数，必须按百分比显示（P7）。 */
const RATE_KEYS = new Set(['can_shoot_large', 'can_shoot_large_rate']);

function readDesktop(): boolean {
  if (typeof window === 'undefined' || typeof window.matchMedia !== 'function') return false;
  return window.matchMedia(DESKTOP_QUERY).matches;
}

/** 跟随窗口宽度变化；纯 CSS 做不到「初值不同」，所以用 matchMedia 读一次再订阅。 */
function useIsDesktop(): boolean {
  const [isDesktop, setIsDesktop] = useState(readDesktop);
  useEffect(() => {
    if (typeof window === 'undefined' || typeof window.matchMedia !== 'function') return;
    const media = window.matchMedia(DESKTOP_QUERY);
    const sync = () => setIsDesktop(media.matches);
    sync();
    if (typeof media.addEventListener === 'function') {
      media.addEventListener('change', sync);
      return () => media.removeEventListener('change', sync);
    }
    media.addListener(sync);
    return () => media.removeListener(sync);
  }, []);
  return isDesktop;
}

interface Column {
  id: string;
  key: string;
  label: string;
}

function buildColumns(data: ReportOverview | null): Column[] {
  const rows = Array.isArray(data?.rows) ? data.rows : [];
  const sample = rows[0] ?? {};
  const rawColumns = Array.isArray(data?.columns) && data.columns.length > 0
    ? data.columns
    : Object.keys(sample);

  return rawColumns.map((column) => {
    if (Object.prototype.hasOwnProperty.call(sample, column)) {
      return { id: column, key: column, label: KEY_TO_LABEL[column] ?? column };
    }
    const key = LABEL_TO_KEY[column] ?? column;
    return { id: key, key, label: key === column ? column : column };
  });
}

function formatCell(value: unknown, key: string): string {
  if (value === null || value === undefined) return '—';
  if (typeof value === 'boolean') return value ? '是' : '否';
  if (typeof value === 'number') {
    if (!Number.isFinite(value)) return '—';
    if (key.endsWith('_rate') || RATE_KEYS.has(key)) return `${Math.round(value * 100)}%`;
    return Number.isInteger(value) ? String(value) : String(Math.round(value * 10) / 10);
  }
  if (typeof value === 'string') return value || '—';
  if (Array.isArray(value)) {
    if (value.length === 0) return '—';
    if (value.every((item) => Array.isArray(item))) return `${value.length} 段`;
    if (value.every((item) => item && typeof item === 'object' && 'points' in item)) {
      return `${value.length} 条路径`;
    }
    return `${value.length} 项`;
  }
  if (typeof value === 'object') {
    if ('points' in (value as Record<string, unknown>)) return '点集';
    return '—';
  }
  return String(value);
}

export function ReportPage() {
  const [data, setData] = useState<ReportOverview | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [stale, setStale] = useState(false);
  const [nonce, setNonce] = useState(0);
  // auto = 跟随宽度（手机 5 列 / 桌面全列）；all / mobile = 用户手动点过，尊重用户选择
  const [columnMode, setColumnMode] = useState<'auto' | 'all' | 'mobile'>('auto');
  const isDesktop = useIsDesktop();
  const showAll = columnMode === 'auto' ? isDesktop : columnMode === 'all';
  const [updatedAt, setUpdatedAt] = useState<Date | null>(null);
  const hasData = useRef(false);

  useEffect(() => {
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
        else setError(toUserMessage(err));
      })
      .finally(() => {
        if (alive) setLoading(false);
      });

    return () => {
      alive = false;
    };
  }, [nonce]);

  // D-018：10–15 秒轮询；D-100：只在页面可见时轮询
  useEffect(() => {
    const refresh = () => {
      if (document.visibilityState === 'visible') setNonce((n) => n + 1);
    };
    const timer = window.setInterval(refresh, 12000);
    document.addEventListener('visibilitychange', refresh);
    return () => {
      window.clearInterval(timer);
      document.removeEventListener('visibilitychange', refresh);
    };
  }, []);

  const reload = useCallback(() => setNonce((n) => n + 1), []);

  const rows = useMemo<ReportRow[]>(() => (Array.isArray(data?.rows) ? data.rows : []), [data]);
  const columns = useMemo(() => buildColumns(data), [data]);

  const shownColumns = useMemo(() => {
    if (showAll) return columns;
    const preferred = MOBILE_KEYS.map((key) => columns.find((column) => column.key === key)).filter(
      (column): column is Column => Boolean(column),
    );
    return preferred.length >= 5 ? preferred : columns.slice(0, 5);
  }, [columns, showAll]);

  const summary = useMemo(() => {
    if (typeof data?.summary === 'string' && data.summary.trim()) return data.summary.trim();
    const totalTeams = rows.length;
    let observed = 0;
    let canShootLarge = 0;
    let records = 0;
    for (const row of rows) {
      const count = Number(row.record_count ?? 0);
      if (Number.isFinite(count) && count > 0) observed += 1;
      records += Number.isFinite(count) ? count : 0;
      // can_shoot_large 是「能投大球的比例」（0–1 的小数），不是布尔值。
      // 早先只判断 === true，导致摘要永远写「0 队能投大球」而表格里明明有 0.7。
      const largeRate = Number(row.can_shoot_large ?? row.can_shoot_large_rate ?? 0);
      if (Number.isFinite(largeRate) && largeRate > 0) canShootLarge += 1;
    }
    if (totalTeams === 0) return '数据库里还没有任何队伍观察记录。';
    return `共 ${totalTeams} 队，${observed} 队已观察，${canShootLarge} 队能投大球，累计 ${records} 条记录。`;
  }, [data, rows]);

  return (
    <PageShell
      title="报告"
      subtitle="只读 · 数据来自数据库实时聚合"
      wide
      actions={
        <Link className="icon-btn" to="/" aria-label="回首页">
          ⌂
        </Link>
      }
    >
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
            onClick={() => setColumnMode(showAll ? 'mobile' : 'all')}
            data-testid="toggle-columns"
          >
            {showAll ? '只看常用 5 列' : `显示全部列（${columns.length}）`}
          </button>
          <a className="btn btn-primary btn-small" href={CSV_EXPORT_URL} download data-testid="csv-export">
            导出 CSV
          </a>
        </div>
      </section>

      {stale ? (
        <div className="banner banner-warn" role="status">
          自动刷新失败，可能网络不稳。下面是上次成功读取的数据。
        </div>
      ) : null}

      {loading && !data ? <LoadingBlock text="正在加载报告…" /> : null}

      {error && !data ? <ErrorBlock message={error} onRetry={reload} /> : null}

      {data && rows.length === 0 ? (
        <EmptyBlock message="还没有任何观察记录。等队友提交后，这里会自动出现表格（每 12 秒刷新）。" />
      ) : null}

      {rows.length > 0 ? (
        <>
          <div className="table-scroll" data-testid="report-table">
            <table className="report-table">
              <thead>
                <tr>
                  {shownColumns.map((column) => (
                    <th key={column.id} scope="col">
                      {column.label}
                    </th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {rows.map((row, index) => (
                  <tr key={String(row.team_key ?? index)}>
                    {shownColumns.map((column) => (
                      <td key={column.id}>{formatCell(row[column.key], column.key)}</td>
                    ))}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <p className="report-note">
            表格可以左右滑动（{shownColumns.length}/{columns.length} 列）。「—」表示还没有人观察到这一项，
            不是 0（D-009）。手机默认只显示常用 5 列{isDesktop ? '；电脑默认显示全部列' : ''}。
          </p>
        </>
      ) : null}

      <div className="report-foot">
        <Link className="btn btn-secondary" to="/teams">
          去队伍列表
        </Link>
        <p className="field-hint">
          CSV 列 = 队号 + 场次 + 提交者 + 时间 + 全部 payload 字段（契约 §7）。报告页无鉴权，请勿外传链接。
        </p>
      </div>
    </PageShell>
  );
}
