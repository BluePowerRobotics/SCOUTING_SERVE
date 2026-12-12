import { useCallback, useEffect, useMemo, useState } from 'react';
import { Link } from 'react-router-dom';
import { getHealth, getSchedule, getSettings } from '../api/client';
import type { AppSettings, ScheduleMatch, ScheduleResponse } from '../api/types';
import { PageShell } from '../components/PageShell';
import { EmptyBlock, ErrorBlock, LoadingBlock } from '../components/StateBlocks';

/** 与后端 repo.match_end_times 同一口径：一场结束 = 下一场开始前 10 秒；末场按相邻场间隔顺延。 */
const END_BUFFER_MS = 10_000;
const DEFAULT_MATCH_MS = 6 * 60 * 1000;
const REFRESH_MS = 15_000;

type MatchPhase = 'upcoming' | 'live' | 'done' | 'cancelled';

interface PhaseInfo {
  phase: MatchPhase;
  start: number | null;
  end: number | null;
}

const PHASE_LABEL: Record<MatchPhase, string> = {
  upcoming: '未开始',
  live: '进行中',
  done: '已结束',
  cancelled: '已取消',
};

type TeamRole = 'self' | 'ally' | 'opponent';

function parseStart(item: ScheduleMatch): number | null {
  if (!item.scheduled_at) return null;
  const parsed = Date.parse(item.scheduled_at);
  return Number.isFinite(parsed) ? parsed : null;
}

function formatClock(ms: number | null): string {
  if (ms === null) return '时间待定';
  return new Date(ms).toLocaleTimeString('zh-CN', { hour: '2-digit', minute: '2-digit' });
}

function formatClockFromIso(iso: string | null | undefined): string {
  if (!iso) return '时间待定';
  const parsed = Date.parse(iso);
  return Number.isFinite(parsed) ? formatClock(parsed) : iso;
}

function computePhases(items: ScheduleMatch[], now: number): Map<string, PhaseInfo> {
  const phases = new Map<string, PhaseInfo>();
  const starts = items.map(parseStart);
  for (let index = 0; index < items.length; index += 1) {
    const item = items[index];
    const start = starts[index];
    const nextStart = index + 1 < items.length ? starts[index + 1] : null;
    let end: number | null = null;
    if (start !== null) {
      if (nextStart !== null) {
        end = nextStart - END_BUFFER_MS;
      } else {
        const previous = index > 0 ? starts[index - 1] : null;
        end = start + (previous !== null ? start - previous : DEFAULT_MATCH_MS);
      }
    }
    let phase: MatchPhase;
    if (item.status === 'cancelled') phase = 'cancelled';
    else if (item.status === 'done') phase = 'done';
    else if (start === null) phase = 'upcoming';
    else if (end !== null && now >= end) phase = 'done';
    else if (now >= start) phase = 'live';
    else phase = 'upcoming';
    phases.set(item.match_label, { phase, start, end });
  }
  return phases;
}

function isOwnMatch(item: ScheduleMatch, mine: Set<string>): boolean {
  return [item.red_1, item.red_2, item.blue_1, item.blue_2].some(
    (key) => key !== null && key !== undefined && mine.has(key),
  );
}

function teamRole(key: string | null | undefined, item: ScheduleMatch, mine: Set<string>): TeamRole | null {
  if (!key) return null;
  if (mine.has(key)) return 'self';
  const mineOnRed = [item.red_1, item.red_2].some((slot) => slot !== null && slot !== undefined && mine.has(slot));
  const mineOnBlue = [item.blue_1, item.blue_2].some((slot) => slot !== null && slot !== undefined && mine.has(slot));
  if (mineOnRed) return item.red_1 === key || item.red_2 === key ? 'ally' : 'opponent';
  if (mineOnBlue) return item.blue_1 === key || item.blue_2 === key ? 'ally' : 'opponent';
  return null;
}

function teamLabel(item: ScheduleMatch, key: string | null | undefined, mine: Set<string>) {
  if (!key) return <span className="schedule-team is-empty">待定</span>;
  const role = teamRole(key, item, mine);
  return (
    <span className={`schedule-team${role ? ` is-${role}` : ''}`}>
      {key}
      {role === 'self' ? <span className="badge badge-self">我方</span> : null}
      {role === 'ally' ? <span className="badge badge-ally">同盟</span> : null}
    </span>
  );
}

function formatRange(info: PhaseInfo | undefined): string {
  if (!info || info.start === null) return '时间待定';
  return `${formatClock(info.start)}–${info.end === null ? '？' : formatClock(info.end)}`;
}

export function SchedulePage() {
  const [data, setData] = useState<ScheduleResponse | null>(null);
  const [settings, setSettings] = useState<AppSettings | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [onlyMine, setOnlyMine] = useState(false);
  const [updatedAt, setUpdatedAt] = useState<Date | null>(null);
  const [serverNow, setServerNow] = useState<number | null>(null);

  const load = useCallback(() => {
    getSchedule(500)
      .then((response) => {
        setData(response);
        setError('');
        setUpdatedAt(new Date());
      })
      .catch((cause: unknown) => {
        setError(cause instanceof Error ? cause.message : '赛程加载失败');
      })
      .finally(() => setLoading(false));
    // 阶段判定用「服务器认为的现在」：P5 偏移生效时赛程表要和下一场判断同口径，
    // 不能拿浏览器本地时钟硬算。
    getHealth()
      .then((health) => {
        const parsed = Date.parse(String(health.time ?? ''));
        setServerNow(Number.isFinite(parsed) ? parsed : null);
      })
      .catch(() => setServerNow(null));
    getSettings()
      .then(setSettings)
      .catch(() => setSettings(null));
  }, []);

  useEffect(() => {
    load();
    const timer = window.setInterval(load, REFRESH_MS);
    return () => window.clearInterval(timer);
  }, [load]);

  const items = useMemo(
    () => (data?.items ?? []).filter((item) => item && item.match_label),
    [data],
  );
  const mine = useMemo(() => new Set(settings?.my_team_keys ?? []), [settings]);
  const phases = useMemo(
    () => computePhases(items, serverNow ?? updatedAt?.getTime() ?? Date.now()),
    [items, serverNow, updatedAt],
  );
  const visibleItems = onlyMine ? items.filter((item) => isOwnMatch(item, mine)) : items;
  const liveMatch = items.find((item) => phases.get(item.match_label)?.phase === 'live') ?? null;
  const upcoming = data?.upcoming ?? null;
  const updatedText = updatedAt
    ? updatedAt.toLocaleTimeString('zh-CN', { hour: '2-digit', minute: '2-digit', second: '2-digit' })
    : '';
  // 逻辑时间与真实时间的差（分钟）：>0 表示 P5 偏移生效，赛程页照服务器口径显示
  const offsetMinutes =
    serverNow !== null && updatedAt
      ? Math.round((serverNow - updatedAt.getTime()) / 60_000)
      : 0;
  const offsetText = offsetMinutes ? ` · 服务器时间偏移 ${offsetMinutes > 0 ? '+' : ''}${offsetMinutes} 分` : '';
  const mineText = mine.size > 0 ? Array.from(mine).join('、') : '';

  return (
    <PageShell title="赛程表" subtitle={mineText ? `我方 ${mineText} · 每 15 秒自动刷新` : '每 15 秒自动刷新'}>
      {loading && !data ? <LoadingBlock text="正在读取赛程…" /> : null}
      {error ? <ErrorBlock message={error} onRetry={load} /> : null}

      {!loading && !error && items.length === 0 ? (
        <EmptyBlock message="还没有导入赛程。让管理员在「后台维护」里导入赛程 CSV 后，这里会列出全部场次。" />
      ) : null}

      {data && items.length > 0 ? (
        <>
          <section className="card schedule-now" data-testid="schedule-now">
            <div className="schedule-now-line">
              <span className="schedule-now-kicker">正在进行</span>
              {liveMatch ? (
                <span className="schedule-now-body">
                  {liveMatch.match_label} · {formatClockFromIso(liveMatch.scheduled_at)}–
                  {phases.get(liveMatch.match_label)?.end != null
                    ? formatClock(phases.get(liveMatch.match_label)?.end ?? null)
                    : '？'}
                </span>
              ) : (
                <span className="schedule-now-body muted">当前没有正在进行的场次</span>
              )}
            </div>
            <div className="schedule-now-line">
              <span className="schedule-now-kicker">我方下一场</span>
              {upcoming ? (
                <span className="schedule-now-body">
                  {upcoming.match_label} · {formatClockFromIso(upcoming.scheduled_at)}
                  {upcoming.opponents && upcoming.opponents.length > 0 ? (
                    <span className="schedule-now-opponents">
                      对手 {upcoming.opponents.map((opponent) => opponent.team_key).join(' / ')}
                    </span>
                  ) : null}
                </span>
              ) : (
                <span className="schedule-now-body muted">{data.upcoming_note || '没有待打的比赛'}</span>
              )}
              {upcoming ? (
                <Link className="schedule-now-link" to={`/tactic?match=${encodeURIComponent(upcoming.match_label)}`}>
                  看简报 →
                </Link>
              ) : null}
            </div>
          </section>

          <div className="schedule-toolbar">
            <button
              type="button"
              className={`chip schedule-chip${onlyMine ? ' chip-active' : ''}`}
              onClick={() => setOnlyMine((value) => !value)}
              aria-pressed={onlyMine}
            >
              只看我方
            </button>
            <span className="teams-count">
              {visibleItems.length} / {items.length} 场{updatedText ? ` · ${updatedText} 刷新` : ''}
              {offsetText}
            </span>
          </div>

          <ol className="schedule-list" data-testid="schedule-list">
            {visibleItems.map((item) => {
              const info = phases.get(item.match_label);
              const phase = info?.phase ?? 'upcoming';
              const own = isOwnMatch(item, mine);
              return (
                <li
                  key={item.match_label}
                  className={`schedule-item${own ? ' is-own' : ''} is-${phase}`}
                  data-testid="schedule-row"
                >
                  <div className="schedule-row-head">
                    <span className="schedule-label">{item.match_label}</span>
                    <span className="schedule-clock">{formatRange(info)}</span>
                    <span className={`schedule-badge is-${phase}`}>{PHASE_LABEL[phase]}</span>
                  </div>
                  <div className="schedule-teams">
                    <span className="schedule-side">
                      <span className="schedule-side-tag is-red">红</span>
                      {teamLabel(item, item.red_1, mine)}
                      {teamLabel(item, item.red_2, mine)}
                    </span>
                    <span className="schedule-vs">vs</span>
                    <span className="schedule-side">
                      <span className="schedule-side-tag is-blue">蓝</span>
                      {teamLabel(item, item.blue_1, mine)}
                      {teamLabel(item, item.blue_2, mine)}
                    </span>
                    <Link
                      className="schedule-brief-link"
                      to={`/tactic?match=${encodeURIComponent(item.match_label)}`}
                    >
                      简报
                    </Link>
                  </div>
                </li>
              );
            })}
          </ol>

          <p className="report-note">
            状态按「一场结束 = 下一场开始前 10 秒」自动推进；没导入赛程或时间没填时按「未开始」显示。
            {mineText ? ` 我方：${mineText}。` : ' 我方队号还没设置，到「后台维护 → 设置」里填写。'}
          </p>
        </>
      ) : null}
    </PageShell>
  );
}
