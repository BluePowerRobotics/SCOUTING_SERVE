import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import { getForms, getTacticReport } from '../api/client';
import type {
  FieldDef,
  FormsResponse,
  NormPoint,
  TacticConflict,
  TacticImageItem,
  TacticNextMatch,
  TacticOpponent,
  TacticPath,
  TacticRelation,
  TacticReport,
} from '../api/types';
import { PageShell } from '../components/PageShell';
import { ErrorBlock, LoadingBlock } from '../components/StateBlocks';
import { toUserMessage } from '../lib/fields';

const FIELD_IMAGE_URL = `${import.meta.env.BASE_URL}field.png`;
const PATH_COLORS = ['#0b57d0', '#c026d3', '#059669', '#d97706', '#7c3aed'];

/* ------------------------------------------------------------------ */
/* 展示辅助                                                            */
/* ------------------------------------------------------------------ */

function formatNumber(value: number | null | undefined): string {
  if (value === null || value === undefined || !Number.isFinite(value)) return '暂无数据';
  return Number.isInteger(value) ? String(value) : String(Math.round(value * 10) / 10);
}

function formatPercent(value: number | null | undefined): string {
  if (value === null || value === undefined || !Number.isFinite(value)) return '暂无数据';
  return `${Math.round(value * 100)}%`;
}

function formatCount(value: number | null | undefined): string {
  if (value === null || value === undefined || !Number.isFinite(value)) return '0';
  return String(value);
}

/** 样本数低于这个值时数字不可信，卡片上要显式提醒（D-097：均值分母就是样本数）。 */
const THIN_SAMPLE = 2;

function formatSample(value: number | null | undefined): string {
  return `n=${formatCount(value)}`;
}

/** 样本太少时返回 true，用于给数字加「仅供参考」样式。 */
function isThinSample(value: number | null | undefined): boolean {
  return value === null || value === undefined || !Number.isFinite(value) || value < THIN_SAMPLE;
}

function formatScheduled(value: string | null | undefined): string {
  if (!value) return '';
  const isoTime = value.match(/T(\d{2}:\d{2})/);
  if (isoTime) return isoTime[1];
  const looseTime = value.match(/(\d{2}:\d{2})/);
  return looseTime ? looseTime[1] : value;
}

function formatUpdatedAt(date: Date | null): string {
  if (!date) return '';
  return date.toLocaleTimeString('zh-CN', { hour: '2-digit', minute: '2-digit' });
}

/**
 * 把 uploads 里的原图路径换成缩略图路径。
 *
 * 后端落盘时固定写一对文件：`<uuid>.jpg` + `<uuid>_thumb.jpg`
 * （见 backend/app/core/images.py:187）。场下档案的 pit_photos 存的是原图路径，
 * 如果直接拿去当列表缩略图，一张 1600px 的图会顶掉整页加载预算——
 * 看台上用手机流量刷简报时这是实打实的代价。
 */
function thumbUrlOf(path: string): string {
  const trimmed = path.trim();
  if (!trimmed) return '';
  if (/^https?:\/\//i.test(trimmed) || trimmed.startsWith('data:')) return trimmed;
  if (trimmed.endsWith('_thumb.jpg')) return trimmed;
  if (!trimmed.toLowerCase().endsWith('.jpg')) return trimmed;
  return `${trimmed.slice(0, -4)}_thumb.jpg`;
}

function assetUrl(path: string | null | undefined): string {
  if (!path) return '';
  const trimmed = path.trim();
  if (!trimmed) return '';
  if (/^https?:\/\//i.test(trimmed) || trimmed.startsWith('data:') || trimmed.startsWith('/')) {
    return trimmed;
  }
  return `/${trimmed.replace(/^\.?\//, '')}`;
}

function displayMatchLabel(match: TacticNextMatch): string {
  if (match.match_label && match.match_label.trim()) return match.match_label.trim();
  if (match.match_no !== null && match.match_no !== undefined) return `第 ${match.match_no} 场`;
  return '待定场次';
}

function sanitizePoints(points: unknown): NormPoint[] {
  if (!Array.isArray(points)) return [];
  const clean: NormPoint[] = [];
  for (const item of points) {
    if (!Array.isArray(item) || item.length < 2) continue;
    const x = Number(item[0]);
    const y = Number(item[1]);
    if (!Number.isFinite(x) || !Number.isFinite(y)) continue;
    clean.push([Math.min(1, Math.max(0, x)), Math.min(1, Math.max(0, y))]);
  }
  return clean;
}

function buildFieldMap(forms: FormsResponse | null): Map<string, FieldDef> {
  const map = new Map<string, FieldDef>();
  const allForms = forms?.forms ?? {};
  for (const form of Object.values(allForms)) {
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

function optionLabel(field: FieldDef | undefined, value: string): string {
  return field?.options?.find((option) => option.key === value)?.label ?? value;
}

function formatProfileValue(
  key: string,
  value: unknown,
  fieldMap: Map<string, FieldDef>,
): string {
  if (value === null) return '—';
  if (typeof value === 'boolean') return value ? '是' : '否';
  if (typeof value === 'number') return Number.isFinite(value) ? formatNumber(value) : '—';
  if (typeof value === 'string') {
    if (!value.trim()) return '—';
    return optionLabel(fieldMap.get(key), value);
  }
  if (Array.isArray(value)) {
    if (value.length === 0) return '—';
    return value.map((item) => formatProfileValue(key, item, fieldMap)).join(' / ');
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

function formatConflictValue(
  value: unknown,
  field: FieldDef | undefined,
): string {
  if (value === null || value === undefined) return '—';
  if (typeof value === 'boolean') return value ? '是' : '否';
  if (typeof value === 'number') return Number.isFinite(value) ? formatNumber(value) : '—';
  if (typeof value === 'string') {
    if (!value.trim()) return '—';
    // 选项类字段存的是英文 key（partial / not_moved），必须翻成中文 label 才看得懂
    return optionLabel(field, value);
  }
  if (Array.isArray(value)) {
    return value.length
      ? value.map((item) => formatConflictValue(item, field)).join(' / ')
      : '—';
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

/* ------------------------------------------------------------------ */
/* 页面                                                                */
/* ------------------------------------------------------------------ */

export function TacticPage() {
  const [searchParams, setSearchParams] = useSearchParams();
  const pinnedMatch = (searchParams.get('match') ?? '').trim();
  const [data, setData] = useState<TacticReport | null>(null);
  const [forms, setForms] = useState<FormsResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [stale, setStale] = useState(false);
  const [updatedAt, setUpdatedAt] = useState<Date | null>(null);
  const [nonce, setNonce] = useState(0);
  const [preview, setPreview] = useState<{ src: string; alt: string } | null>(null);
  const hasData = useRef(false);

  useEffect(() => {
    let alive = true;
    setLoading(true);
    setError(null);

    Promise.allSettled([getTacticReport(pinnedMatch || null), getForms()]).then(([tacticResult, formsResult]) => {
      if (!alive) return;
      if (tacticResult.status === 'fulfilled') {
        setData(tacticResult.value);
        hasData.current = true;
        setStale(false);
        setUpdatedAt(new Date());
      } else if (hasData.current) {
        setStale(true);
      } else {
        setError(toUserMessage(tacticResult.reason));
      }
      if (formsResult.status === 'fulfilled') {
        setForms(formsResult.value);
      }
    }).finally(() => {
      if (alive) setLoading(false);
    });

    return () => {
      alive = false;
    };
  }, [nonce, pinnedMatch]);

  // 比赛日数据随时在变：页面可见时每 30 秒自动拉一次，另有右上角手动刷新。
  useEffect(() => {
    const refresh = () => {
      if (document.visibilityState === 'visible') setNonce((value) => value + 1);
    };
    const timer = window.setInterval(refresh, 30000);
    document.addEventListener('visibilitychange', refresh);
    return () => {
      window.clearInterval(timer);
      document.removeEventListener('visibilitychange', refresh);
    };
  }, []);

  useEffect(() => {
    if (!preview) return;
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') setPreview(null);
    };
    document.addEventListener('keydown', onKeyDown);
    return () => document.removeEventListener('keydown', onKeyDown);
  }, [preview]);

  const reload = useCallback(() => setNonce((value) => value + 1), []);
  const fieldMap = useMemo(() => buildFieldMap(forms), [forms]);
  const match = data?.next_match ?? null;
  const opponents = useMemo(
    () => (Array.isArray(data?.opponents) ? data.opponents : []),
    [data],
  );
  const allies = useMemo(
    () => (Array.isArray(data?.allies) ? data.allies : []),
    [data],
  );
  const relationMap = useMemo(
    () => (data?.next_match?.relation ?? {}) as Record<string, TacticRelation>,
    [data],
  );
  /** 后端没给关系时按分区兜底：opponents 区默认对手，allies 区默认同盟。 */
  const relationOf = useCallback(
    (teamKey: string, fallback: TacticRelation): TacticRelation => relationMap[teamKey] ?? fallback,
    [relationMap],
  );

  const actions = (
    <div className="tactic-topbar-actions">
      <button
        type="button"
        className="btn btn-secondary btn-small"
        onClick={reload}
        disabled={loading}
        data-testid="tactic-refresh"
      >
        {loading ? '刷新中…' : '刷新'}
      </button>
      <Link className="icon-btn" to="/" aria-label="回首页">
        ⌂
      </Link>
    </div>
  );

  return (
    <PageShell
      title="战术简报"
      subtitle={`${pinnedMatch ? `指定场次「${pinnedMatch}」` : '下一场对手情报'} · 比赛日实时${updatedAt ? ` · 更新于 ${formatUpdatedAt(updatedAt)}` : ''}`}
      actions={actions}
    >
      {stale ? (
        <div className="banner banner-warn" role="status">
          刷新失败，下面显示的是上次数据；网络恢复后点右上角「刷新」。
        </div>
      ) : null}

      {pinnedMatch ? (
        <div className="banner banner-info" role="status">
          <span>正在查看指定场次「{pinnedMatch}」的简报。</span>
          <button
            type="button"
            className="btn btn-secondary btn-small"
            onClick={() => {
              const next = new URLSearchParams(searchParams);
              next.delete('match');
              setSearchParams(next, { replace: true });
            }}
          >
            回到自动（按时间最近一场）
          </button>
        </div>
      ) : null}

      {!data && loading ? <LoadingBlock text="正在读取下一场情报…" /> : null}

      {!data && !loading && error ? <ErrorBlock message={error} onRetry={reload} /> : null}

      {!data && !loading && !error ? (
        <div className="empty-block">暂时没有读到战术数据，请点右上角「刷新」。</div>
      ) : null}

      {data ? (
        match ? (
          <>
            <MatchSummary match={match} opponents={opponents} allies={allies} />

            {opponents.length ? (
              <section className="tactic-opponents" aria-labelledby="tactic-opponents-title">
                <div className="tactic-section-head">
                  <h2 id="tactic-opponents-title">对手情报</h2>
                  <span className="tactic-section-count">{opponents.length} 队</span>
                </div>
                <div className="tactic-opponent-grid" data-testid="tactic-opponents">
                  {opponents.map((opponent) => (
                    <OpponentCard
                      key={opponent.team_key}
                      opponent={opponent}
                      relation={relationOf(opponent.team_key, 'opponent')}
                      fieldMap={fieldMap}
                      onPreview={(src, alt) => setPreview({ src, alt })}
                    />
                  ))}
                </div>
              </section>
            ) : (
              <div className="empty-block">
                下一场对手资料还没入库。先填一张场上观察，或去{' '}
                <Link to="/admin">/admin</Link> 检查队伍和赛程。
              </div>
            )}

            {allies.length ? (
              <section className="tactic-opponents" aria-labelledby="tactic-allies-title">
                <div className="tactic-section-head">
                  <h2 id="tactic-allies-title">同盟情报</h2>
                  <span className="tactic-section-count">{allies.length} 队</span>
                </div>
                <p className="field-hint">
                  同色队友。开赛前对一下自动阶段路线，避免抢同一个得分点。
                </p>
                <div className="tactic-opponent-grid" data-testid="tactic-allies">
                  {allies.map((ally) => (
                    <OpponentCard
                      key={ally.team_key}
                      opponent={ally}
                      relation={relationOf(ally.team_key, 'ally')}
                      fieldMap={fieldMap}
                      onPreview={(src, alt) => setPreview({ src, alt })}
                    />
                  ))}
                </div>
              </section>
            ) : null}

            <p className="tactic-footnote">
              数据来自全队观察记录，样本少时数字仅供参考。照片只拍机器人，不要拍到人。
            </p>
          </>
        ) : (
          <section className="card tactic-empty" data-testid="tactic-empty">
            <h2>还没有找到下一场</h2>
            <p className="tactic-empty-note">
              {data.note?.trim() || '没有找到我方的下一场比赛。'}
            </p>
            <p className="tactic-empty-help">
              去 <Link to="/admin">/admin</Link> 导入赛程，或检查我方队号；设置好后回本页点「刷新」。
            </p>
          </section>
        )
      ) : null}

      {preview ? (
        <div
          className="tactic-lightbox"
          role="dialog"
          aria-modal="true"
          aria-label="查看大图"
          onClick={() => setPreview(null)}
        >
          <button
            type="button"
            className="tactic-lightbox-close"
            onClick={(event) => {
              event.stopPropagation();
              setPreview(null);
            }}
            aria-label="关闭大图"
          >
            关闭
          </button>
          <img
            src={preview.src}
            alt={preview.alt}
            onClick={(event) => event.stopPropagation()}
          />
        </div>
      ) : null}
    </PageShell>
  );
}

/* ------------------------------------------------------------------ */
/* 下一场：红蓝方                                                      */
/* ------------------------------------------------------------------ */

function MatchSummary({
  match,
  opponents,
  allies,
}: {
  match: TacticNextMatch;
  opponents: TacticOpponent[];
  allies: TacticOpponent[];
}) {
  const teamNames = useMemo(() => {
    const map = new Map<string, string>();
    for (const team of [...opponents, ...allies]) {
      if (team.team_key && team.team_name) map.set(team.team_key, team.team_name);
    }
    return map;
  }, [opponents, allies]);

  const relationMap = useMemo(
    () => (match.relation ?? {}) as Record<string, TacticRelation>,
    [match.relation],
  );

  /** 我方队号：优先信后端 relation；后端没给时退回「不在对手名单里」。 */
  const opponentKeys = useMemo(() => {
    const declared = Array.isArray(match.opponents) ? match.opponents : [];
    return new Set(declared.length ? declared : opponents.map((opponent) => opponent.team_key));
  }, [match.opponents, opponents]);

  const slots = [
    { side: '红方', label: '红 1', key: match.red_1 },
    { side: '红方', label: '红 2', key: match.red_2 },
    { side: '蓝方', label: '蓝 1', key: match.blue_1 },
    { side: '蓝方', label: '蓝 2', key: match.blue_2 },
  ].filter((slot) => Boolean(slot.key));

  const slotRelation = useCallback(
    (key: string | null | undefined): TacticRelation | null => {
      if (!key) return null;
      const declared = relationMap[key];
      if (declared) return declared;
      return opponentKeys.has(key) ? 'opponent' : 'self';
    },
    [relationMap, opponentKeys],
  );

  const ownKeys = Array.from(
    new Set(
      slots
        .map((slot) => slot.key)
        .filter((key): key is string => typeof key === 'string' && slotRelation(key) === 'self'),
    ),
  );
  const time = formatScheduled(match.scheduled_at);
  const label = displayMatchLabel(match);

  return (
    <section className="card tactic-match" data-testid="tactic-match">
      <p className="tactic-match-eyebrow">NEXT MATCH · 下一场</p>
      <p className="tactic-match-line" data-testid="tactic-match-line">
        下一场：{label}
        {time ? ` · ${time}` : ''}
        {ownKeys.length ? ` · 我方 ${ownKeys.join(' / ')}` : ''}
      </p>

      <div className="tactic-sides">
        {(['红方', '蓝方'] as const).map((side) => {
          const sideSlots = slots.filter((slot) => slot.side === side);
          return (
            <div className={`tactic-side tactic-side-${side === '红方' ? 'red' : 'blue'}`} key={side}>
              <h2>{side}</h2>
              {sideSlots.length ? (
                sideSlots.map((slot) => {
                  const key = slot.key as string;
                  const name = teamNames.get(key);
                  const rel = slotRelation(key) ?? 'opponent';
                  const badge =
                    rel === 'self' ? '我方' : rel === 'ally' ? '同盟' : '对手';
                  return (
                    <div className={`tactic-slot${rel === 'self' ? ' is-own' : ''}`} key={slot.label}>
                      <span className="tactic-slot-label">{slot.label}</span>
                      <span className="tactic-slot-name">{name || key}</span>
                      {name ? <span className="tactic-slot-key">{key}</span> : null}
                      <span className={`tactic-slot-badge tactic-slot-badge-${rel}`}>{badge}</span>
                    </div>
                  );
                })
              ) : (
                <p className="tactic-slot-empty">空位</p>
              )}
            </div>
          );
        })}
      </div>
    </section>
  );
}

/* ------------------------------------------------------------------ */
/* 对手卡片                                                            */
/* ------------------------------------------------------------------ */

function OpponentCard({
  opponent,
  relation,
  fieldMap,
  onPreview,
}: {
  opponent: TacticOpponent;
  relation: TacticRelation;
  fieldMap: Map<string, FieldDef>;
  onPreview: (src: string, alt: string) => void;
}) {
  const capabilities = opponent.capabilities ?? {};
  const profileEntries = Object.entries(opponent.profile ?? {}).filter(
    ([key, value]) => {
      if (value === undefined) return false;
      // image 字段没有值时不要渲染成一个只有标签的空行：实测页面上会出现
      // 「机器人照片（只拍机器人，不要拍到人）」孤零零一行，和底部「现场照片」重复且无信息。
      const field = fieldMap.get(key);
      if (field?.type === 'image') {
        const list = Array.isArray(value) ? value : [value];
        return list.some((item) => typeof item === 'string' && item.trim().length > 0);
      }
      return true;
    },
  );
  const conflicts = Array.isArray(opponent.conflicts) ? opponent.conflicts : [];
  // 被丢掉的越界取值（如 auto_tips 填 7，字段声明 0–3）。后端已从矛盾块剔除，
  // 这里必须写出来，否则队员会以为记录被吞了。
  const outOfRangeConflicts =
    typeof opponent.out_of_range_conflicts === 'number' ? opponent.out_of_range_conflicts : 0;
  const conflictsTotal =
    typeof opponent.conflicts_total === 'number' ? opponent.conflicts_total : conflicts.length;
  const hiddenConflicts = Math.max(0, conflictsTotal - conflicts.length);
  const rawPaths = Array.isArray(opponent.paths?.on_field) ? opponent.paths.on_field : [];
  // 同一人同一场可能画了多条路径（一次记录里存多段）。前端按「场次 + 记录人」归成一组，
  // 组内再编号，避免 6 条路径全被叫成「1」「2」「3」让人以为重复录入了。
  const pathGroups = useMemo(() => {
    const order: string[] = [];
    const buckets = new Map<string, TacticPath[]>();
    for (const path of rawPaths) {
      const key = `${path.match_label ?? ''}\u0000${path.submitter ?? ''}`;
      if (!buckets.has(key)) {
        buckets.set(key, []);
        order.push(key);
      }
      buckets.get(key)!.push(path);
    }
    return order.map((key) => ({ key, items: buckets.get(key)! }));
  }, [rawPaths]);
  // 最多画 6 组路径。赛前只来得及看「谁怎么跑」，后面的组信息价值低于被挤下去的内容；
  // 但截断必须写出来（D-112：不再静默消失）。
  const MAX_PATH_GROUPS = 6;
  const visiblePathGroups = pathGroups.slice(0, MAX_PATH_GROUPS);
  const pathsTotal = typeof opponent.paths_total === 'number' ? opponent.paths_total : rawPaths.length;
  const shownPaths = visiblePathGroups.reduce((sum, group) => sum + group.items.length, 0);
  const hiddenPaths = Math.max(0, pathsTotal - shownPaths);
  const photos: TacticImageItem[] = Array.isArray(opponent.image_items) && opponent.image_items.length
    ? opponent.image_items
    : (Array.isArray(opponent.images) ? opponent.images : []).map((relPath) => ({ rel_path: relPath }));
  // 「现场照片」里去掉已经在「场下档案」出现过的图：后端 team_visible_images 会把
  // off_field 档案图和 on_field 现场图一起返回，不减去就会同一张照片显示两遍（t40 实测）。
  const profilePhotoPaths = new Set(
    Object.entries(opponent.profile ?? {})
      .filter(([key]) => fieldMap.get(key)?.type === 'image')
      .flatMap(([, value]) => (Array.isArray(value) ? value : [value]))
      .filter((item): item is string => typeof item === 'string' && item.trim().length > 0),
  );
  const fieldPhotos = photos.filter(
    (photo) => !photo.rel_path || !profilePhotoPaths.has(photo.rel_path),
  );
  const summaries = Array.isArray(opponent.summaries)
    ? opponent.summaries.filter((item) => item && typeof item.text === 'string' && item.text.trim())
    : [];
  const summariesTotal =
    typeof opponent.summaries_total === 'number' ? opponent.summaries_total : summaries.length;
  const hiddenSummaries = Math.max(0, summariesTotal - summaries.length);
  // tap_points 是扁平点集 [[x,y],...]，不是「路径数组」，所以整块交给 sanitizePoints 一次。
  const tapPoints = Array.isArray(opponent.tap_points) ? sanitizePoints(opponent.tap_points).slice(0, 30) : [];
  const tapPointsTotal =
    typeof opponent.tap_points_total === 'number' ? opponent.tap_points_total : tapPoints.length;
  const hiddenTapPoints = Math.max(0, tapPointsTotal - tapPoints.length);
  // 老接口没有 matches_seen，退回用记录数，至少不会显示「看过 0 场」。
  const matchesSeen = Number.isFinite(opponent.matches_seen)
    ? opponent.matches_seen
    : capabilities.record_count;
  // 越界被剔除的得分样本数。0/缺省都当「没有」，避免给每张卡都加一句噪音。
  const excludedScoreN =
    typeof capabilities.excluded_score_n === 'number' && capabilities.excluded_score_n > 0
      ? capabilities.excluded_score_n
      : 0;
  // 「一条样本都没有」和「样本少」是两件事，措辞必须分开：
  // 前者该直接说「还没有记录」，后者才提示「样本少，仅供参考」。
  const hasScoreSamples = (capabilities.avg_score_n ?? 0) > 0;
  const hasLargeSamples = (capabilities.can_shoot_large_sample_n ?? 0) > 0;

  const teamName = opponent.team_name?.trim() || '';

  // 标签必须跟着关系走：同色队友是「同盟」，异色才是「对手」（FTC 2v2）。
  const tagClass =
    relation === 'opponent'
      ? 'tactic-card-tag'
      : relation === 'ally'
        ? 'tactic-card-tag tactic-card-tag-ally'
        : 'tactic-card-tag tactic-card-tag-self';
  const tagText = relation === 'opponent' ? '对手' : relation === 'ally' ? '同盟' : '我方';

  return (
    <article className="card tactic-card" data-testid={`tactic-opponent-${opponent.team_key}`}>
      <header className="tactic-card-head">
        <div>
          <h3>{teamName || opponent.team_key}</h3>
          {teamName ? <p className="tactic-card-key">队号 {opponent.team_key}</p> : null}
        </div>
        <span className={tagClass}>{tagText}</span>
      </header>

      <dl className="tactic-stats">
        <div className={`tactic-stat${isThinSample(capabilities.avg_score_n) ? ' is-thin' : ''}`}>
          <dt>场均得分</dt>
          <dd>{formatNumber(capabilities.avg_score)}</dd>
          <small>
            {/* 没有样本时只写「暂无数据」就够了：再挂一句「n=0 · 样本少」
                是把「无」当成「少」，看台上反而多一行噪音。 */}
            {hasScoreSamples ? (
              <>
                {formatSample(capabilities.avg_score_n)}
                {isThinSample(capabilities.avg_score_n) ? ' · 样本少' : ''}
                {excludedScoreN > 0 ? ` · 另有 ${excludedScoreN} 条越界未计` : ''}
              </>
            ) : (
              '还没有记录'
            )}
          </small>
        </div>
        <div
          className={`tactic-stat${isThinSample(capabilities.can_shoot_large_sample_n) ? ' is-thin' : ''}`}
        >
          <dt>大球命中率</dt>
          <dd>{formatPercent(capabilities.can_shoot_large_rate)}</dd>
          <small>
            {hasLargeSamples ? (
              <>
                {formatSample(capabilities.can_shoot_large_sample_n)}
                {isThinSample(capabilities.can_shoot_large_sample_n) ? ' · 样本少' : ''}
              </>
            ) : (
              '还没有记录'
            )}
          </small>
        </div>
        <div className="tactic-stat">
          <dt>防守评分</dt>
          <dd>{formatNumber(capabilities.avg_defense)}</dd>
          <small>满分 10</small>
        </div>
        <div className="tactic-stat">
          <dt>看过几场</dt>
          <dd>{formatCount(matchesSeen)}</dd>
          <small>{formatCount(capabilities.record_count)} 份记录</small>
        </div>
      </dl>

      {summaries.length ? (
        <section className="tactic-block" aria-labelledby={`summary-${opponent.team_key}`}>
          <h4 id={`summary-${opponent.team_key}`}>现场一句话</h4>
          <ul className="tactic-summaries">
            {summaries.map((item) => (
              <li key={item.text}>
                <span className="tactic-summary-text">{item.text}</span>
                {item.count > 1 ? <span className="tactic-summary-count">{item.count} 人</span> : null}
              </li>
            ))}
          </ul>
          {hiddenSummaries > 0 ? (
            <p className="tactic-muted">另有 {hiddenSummaries} 条总结未显示。</p>
          ) : null}
        </section>
      ) : null}

      <section className="tactic-block" aria-labelledby={`profile-${opponent.team_key}`}>
        <h4 id={`profile-${opponent.team_key}`}>场下档案</h4>
        {profileEntries.length ? (
          <dl className="tactic-profile">
            {profileEntries.map(([key, value]) => {
              // image 字段（pit_photos）存的是 uploads 相对路径，直接打出来是裸路径，
              // 必须渲染成可点的缩略图；其余字段照常走文本格式化。
              const field = fieldMap.get(key);
              if (field?.type === 'image') {
                const list = (Array.isArray(value) ? value : [value])
                  .filter((item): item is string => typeof item === 'string' && item.trim().length > 0);
                return (
                  <div className="tactic-profile-row" key={key}>
                    <dt>{fieldLabel(fieldMap, key)}</dt>
                    <dd>
                      {list.length ? (
                        <span className="tactic-profile-photos">
                          {list.map((relPath, index) => {
                            // 缩略图用于网格显示，点开才给原图。
                            const thumb = assetUrl(thumbUrlOf(relPath));
                            const full = assetUrl(relPath);
                            if (!thumb || !full) return null;
                            const alt = `${teamName || opponent.team_key} 场下照片 ${index + 1}`;
                            return (
                              <button
                                type="button"
                                className="tactic-photo tactic-photo-small"
                                key={`${thumb}-${index}`}
                                onClick={() => onPreview(full, alt)}
                              >
                                <img src={thumb} alt={alt} loading="lazy" />
                              </button>
                            );
                          })}
                        </span>
                      ) : (
                        '—'
                      )}
                    </dd>
                  </div>
                );
              }
              return (
                <div className="tactic-profile-row" key={key}>
                  <dt>{fieldLabel(fieldMap, key)}</dt>
                  <dd>{formatProfileValue(key, value, fieldMap)}</dd>
                </div>
              );
            })}
          </dl>
        ) : (
          <p className="tactic-muted">还没有场下档案（off_field）记录。</p>
        )}
      </section>

      {conflicts.length ? (
        <div className="tactic-conflict" role="alert">
          {conflicts.map((conflict, index) => (
            <p key={`${conflict.field}-${index}`}>
              {/* merged 的条目不是矛盾，只是有人观察得更全，措辞必须区分开，
                  否则会被当成「队员说法打架」而去浪费赛前时间核对。 */}
              {conflict.merged ? '多人合并观察' : '多人填写不一致'}：
              {fieldLabel(fieldMap, conflict.field)} ={' '}
              {formatConflictValues(conflict, fieldMap)}
            </p>
          ))}
          {/* 越界值被后端剔除后，这里必须留一句说明，否则「记录 13 份但只看得到 12 票」
              会被当成丢数据。 */}
          {outOfRangeConflicts > 0 ? (
            <p className="tactic-conflict-note">
              另有 {outOfRangeConflicts} 个超出该字段允许范围的填法未列出（已不计入统计）。
            </p>
          ) : null}
          {hiddenConflicts > 0 ? (
            <p className="tactic-conflict-note">
              另有 {hiddenConflicts} 个冲突字段未显示（优先列出真矛盾，其次是多人合并观察）。
            </p>
          ) : null}
        </div>
      ) : null}

      {fieldPhotos.length ? (
        <section className="tactic-block" aria-labelledby={`photos-${opponent.team_key}`}>
          <h4 id={`photos-${opponent.team_key}`}>现场照片</h4>
          <div className="tactic-photos">
            {fieldPhotos.slice(0, 6).map((photo, index) => {
              const thumb = assetUrl(photo.thumb_rel_path || photo.rel_path);
              const full = assetUrl(photo.rel_path || photo.thumb_rel_path);
              if (!thumb || !full) return null;
              const alt = `${teamName || opponent.team_key} 照片 ${index + 1}`;
              return (
                <button
                  type="button"
                  className="tactic-photo"
                  key={`${full}-${index}`}
                  onClick={() => onPreview(full, alt)}
                  aria-label={`查看${alt}大图`}
                >
                  <img src={thumb} alt={alt} loading="lazy" />
                </button>
              );
            })}
          </div>
        </section>
      ) : null}

      <section className="tactic-block" aria-labelledby={`paths-${opponent.team_key}`}>
        <h4 id={`paths-${opponent.team_key}`}>典型路径</h4>
        {rawPaths.length ? (
          <div className="tactic-paths">
            {visiblePathGroups.map((group, groupIndex) => (
              <PathSketch
                key={group.key}
                group={group.items}
                groupIndex={groupIndex}
              />
            ))}
            {hiddenPaths > 0 ? (
              <p className="tactic-muted">
                另有 {hiddenPaths} 条路径未显示（空间有限，先看前 {visiblePathGroups.length} 组）。
              </p>
            ) : null}
          </div>
        ) : (
          <p className="tactic-muted">还没有路径记录。</p>
        )}
      </section>
      <section className="tactic-block" aria-labelledby={`taps-${opponent.team_key}`}>
        <h4 id={`taps-${opponent.team_key}`}>关键位置</h4>
        {tapPoints.length ? (
          <>
            <TapSketch points={tapPoints} label={`${teamName || opponent.team_key} 的关键位置打点`} />
            {hiddenTapPoints > 0 ? (
              <p className="tactic-muted">另有 {hiddenTapPoints} 个打点未显示。</p>
            ) : null}
          </>
        ) : (
          <p className="tactic-muted">还没有打点记录。</p>
        )}
      </section>
    </article>
  );
}

/** 关键位置打点：一场只有一张图，把所有人的点合并画在同一张场地图上。 */
function TapSketch({ points, label }: { points: NormPoint[]; label: string }) {
  return (
    <figure className="tactic-path">
      <div className="tactic-path-canvas">
        <svg viewBox="0 0 100 100" preserveAspectRatio="none" role="img" aria-label={label}>
          <image href={FIELD_IMAGE_URL} x="0" y="0" width="100" height="100" preserveAspectRatio="none" />
          {points.map(([x, y], index) => (
            <g key={`${x}-${y}-${index}`}>
              <circle cx={x * 100} cy={y * 100} r="3.2" fill="rgba(255,255,255,0.9)" />
              <circle cx={x * 100} cy={y * 100} r="2" fill={PATH_COLORS[index % PATH_COLORS.length]} />
            </g>
          ))}
        </svg>
      </div>
      <figcaption className="tactic-path-caption">
        <span>{points.length} 个关键位置</span>
      </figcaption>
    </figure>
  );
}

function formatConflictValues(
  conflict: TacticConflict,
  fieldMap: Map<string, FieldDef>,
): string {
  const values = Array.isArray(conflict.values) ? conflict.values : [];
  const field = fieldMap.get(conflict.field);
  if (!values.length) return '—';
  // counts 是后端按值分组后的真实票数（与 values 等长），有了它才看得出哪个说法占多数。
  const counts = Array.isArray(conflict.counts) ? conflict.counts : [];
  const rows = values.map((value, index) => ({
    text: formatConflictValue(value, field),
    votes: typeof counts[index] === 'number' ? (counts[index] as number) : null,
  }));
  // 票多的排前面：赛场上只有几秒钟，第一个值就该是多数人的判断。
  rows.sort((a, b) => (b.votes ?? 0) - (a.votes ?? 0));
  // 最多显示 4 种说法，剩下的折成「另有 N 种」。实测某队一个字段有 15 种不同说法，
  // 全列出来在看台上根本读不完，反而把真正占多数的前两个值埋掉了。
  const MAX_ROWS = 4;
  const shown = rows.slice(0, MAX_ROWS);
  const hidden = rows.length - shown.length;
  // 分隔符用「、」而不是「/」：选项 label 自己可能含斜杠（如「没动 / 停在原地」），
  // 用斜杠分隔会让人分不清哪个斜杠是分隔符。
  const text = shown
    .map((row) => (row.votes === null ? row.text : `${row.text}（${row.votes} 人）`))
    .join('、');
  return hidden > 0 ? `${text}，另有 ${hidden} 种说法` : text;
}

/* ------------------------------------------------------------------ */
/* 只读路径图                                                          */
/* ------------------------------------------------------------------ */

function PathSketch({ group, groupIndex }: { group: TacticPath[]; groupIndex: number }) {
  const first = group[0];
  const matchLabel = first?.match_label?.trim() || '未标场次';
  const submitter = first?.submitter ?? '';
  const color = PATH_COLORS[groupIndex % PATH_COLORS.length];
  const sequence = groupIndex + 1;
  // 组内每段单独一条线；只有一段时不多画图例。
  const segments = group.map((path) => sanitizePoints(path.points)).filter((pts) => pts.length > 0);

  return (
    <figure className="tactic-path">
      <div className="tactic-path-canvas">
        <svg
          viewBox="0 0 100 100"
          preserveAspectRatio="none"
          role="img"
          aria-label={`${matchLabel} 的第 ${sequence} 条典型路径`}
        >
          <image
            href={FIELD_IMAGE_URL}
            x="0"
            y="0"
            width="100"
            height="100"
            preserveAspectRatio="none"
          />
          {segments.map((points, segIndex) => {
            const polyline = points.map(([x, y]) => `${x * 100},${y * 100}`).join(' ');
            // 同组多段用透明度区分先后，不引入第二套色板。
            const opacity = segments.length > 1 ? 0.55 + (0.45 * segIndex) / (segments.length - 1) : 1;
            return (
              <g key={segIndex} opacity={opacity}>
                {points.length > 1 ? (
                  <>
                    <polyline
                      points={polyline}
                      fill="none"
                      stroke="rgba(255,255,255,0.92)"
                      strokeWidth="4"
                      strokeLinecap="round"
                      strokeLinejoin="round"
                      vectorEffect="non-scaling-stroke"
                    />
                    <polyline
                      points={polyline}
                      fill="none"
                      stroke={color}
                      strokeWidth="2.5"
                      strokeLinecap="round"
                      strokeLinejoin="round"
                      vectorEffect="non-scaling-stroke"
                    />
                  </>
                ) : null}
                {points.map(([x, y], pointIndex) => (
                  <circle
                    key={pointIndex}
                    cx={x * 100}
                    cy={y * 100}
                    r="1.1"
                    fill="#fff"
                    stroke={color}
                    strokeWidth="1.6"
                    vectorEffect="non-scaling-stroke"
                  />
                ))}
              </g>
            );
          })}
        </svg>
      </div>
      <figcaption>
        <span className="tactic-path-index" style={{ background: color }} aria-hidden="true">
          {sequence}
        </span>
        <strong>{matchLabel}</strong>
        {submitter ? <span> · 由 {submitter} 记录</span> : null}
        {segments.length > 1 ? <span> · 共 {segments.length} 段</span> : null}
      </figcaption>
    </figure>
  );
}
