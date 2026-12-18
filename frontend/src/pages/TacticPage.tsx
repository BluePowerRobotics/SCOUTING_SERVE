import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import { getForms, getTacticReport } from '../api/client';
import type {
  FieldDef,
  FormsResponse,
  NormPoint,
  ReportBlockResult,
  TacticBlock,
  TacticConflict,
  TacticImageItem,
  TacticNextMatch,
  TacticOpponent,
  TacticPick,
  TacticRelation,
  TacticReport,
} from '../api/types';
import { PageShell } from '../components/PageShell';
import { ErrorBlock, LoadingBlock } from '../components/StateBlocks';
import { isAdmin } from '../lib/auth';
import { toUserMessage } from '../lib/fields';
import { assetUrl, thumbUrlOf } from '../lib/media';
import { formatReportNumber, formatReportRate } from '../lib/report';
import { pickColor } from '../lib/reportConfig';
import {
  dotSets,
  isYes,
  numberOrNull,
  pathSets,
  pickLabel,
  recentPicks,
  sanitizePoints,
  uniqueLabels,
} from '../lib/tactic';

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

function displayMatchLabel(match: TacticNextMatch): string {
  if (match.match_label && match.match_label.trim()) return match.match_label.trim();
  if (match.match_no !== null && match.match_no !== undefined) return `第 ${match.match_no} 场`;
  return '待定场次';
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

export interface TacticPreviewInput {
  data: TacticReport;
  /** 横幅里显示的配置来源说明，例如「本地草稿（尚未同步）」/「使用已发布配置」。 */
  origin?: string;
  warnings?: string[];
  /** 预览场次（空字符串 = 默认下一场）。 */
  matchLabel: string;
  /** 可选场次列表（来自赛程，含默认项之外的全部场次）。 */
  matches: Array<{ match_label: string }>;
  onMatchLabelChange: (matchLabel: string) => void;
}

/**
 * 战术简报页（只读）。
 * - 正式模式：GET /api/report/tactic，30 秒 + 回到前台 + 聚焦自动刷新（report_ver 变化随响应一起更新）。
 * - 预览模式（§14.6 / docs/30 §6.3）：不请求正式简报、不轮询，渲染编辑器预览接口返回的数据；
 *   可切换场次（父组件重新调用预览接口）；固定附加块/抽屉等仍走旧字段与真实只读接口。
 * - 动态渲染（§14.4）：顶层 block_specs 非空时按 block_specs + opponent.blocks 渲染；
 *   缺失（旧后端/无配置）时退回旧固定 6 块渲染。
 */
export function TacticPage({ preview: previewInput }: { preview?: TacticPreviewInput } = {}) {
  const previewMode = Boolean(previewInput);
  const [searchParams, setSearchParams] = useSearchParams();
  const pinnedMatch = (searchParams.get('match') ?? '').trim();
  const [data, setData] = useState<TacticReport | null>(previewInput?.data ?? null);
  const [forms, setForms] = useState<FormsResponse | null>(null);
  const [loading, setLoading] = useState<boolean>(() => !previewInput);
  const [error, setError] = useState<string | null>(null);
  const [stale, setStale] = useState(false);
  const [updatedAt, setUpdatedAt] = useState<Date | null>(null);
  const [nonce, setNonce] = useState(0);
  const [preview, setPreview] = useState<{ src: string; alt: string } | null>(null);
  const hasData = useRef(Boolean(previewInput));

  useEffect(() => {
    if (previewInput) return;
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
        const status = (tacticResult.reason as { status?: number } | null)?.status;
        setError(
          status === 404 || status === 501
            ? '后端未就绪：简报接口还没上线（404/501），等后端更新后再刷新本页。'
            : toUserMessage(tacticResult.reason),
        );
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
  }, [nonce, pinnedMatch, previewInput]);

  // 预览数据更新（切换场次/重新计算）直接替换，不触发正式接口请求。
  useEffect(() => {
    if (!previewInput?.data) return;
    setData(previewInput.data);
    hasData.current = true;
    setLoading(false);
    setError(null);
    setStale(false);
  }, [previewInput]);

  // 预览模式仍需字段中文名（补充说明/冲突/动态块症状标签），只读拉一次 forms 配置。
  useEffect(() => {
    if (!previewInput) return;
    let alive = true;
    getForms()
      .then((response) => {
        if (alive) setForms(response);
      })
      .catch(() => {
        // 字段表拿不到不影响简报：标签退回英文 key
      });
    return () => {
      alive = false;
    };
  }, [previewInput]);

  // 比赛日数据随时在变：页面可见时每 30 秒自动拉一次（+ 聚焦时），另有右上角手动刷新。
  // 预览模式不轮询、不覆盖预览结果。
  useEffect(() => {
    if (previewInput) return;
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
  }, [previewInput]);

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
  /** §14.4 动态块规格（可见、按配置序）；字段缺失 = 旧后端 → 退回旧固定渲染。 */
  const blockSpecs = useMemo<TacticBlock[]>(
    () =>
      Array.isArray(data?.block_specs)
        ? data.block_specs.filter(
            (block) => block && typeof block.id === 'string' && block.visible !== false,
          )
        : [],
    [data],
  );
  /**
   * 是否走动态渲染：看「响应当里有没有 block_specs 字段」，而不是看可见块数量。
   * 配置里把所有块都隐藏 → `block_specs: []`（字段仍在）时应渲染为空，而不是退回旧固定块。
   */
  const hasBlockSpecs = Array.isArray(data?.block_specs);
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

  /* ------------------------------------------------------------------ */
  /* D-162：顶栏队伍导航（点一下滚到那张卡片，或回到顶部）                */
  /* ------------------------------------------------------------------ */

  /** 导航里的每支队伍：顺序 = 页面里卡片的出现顺序（对手在前、同盟在后），同队号只出现一次。 */
  const navTeams = useMemo(() => {
    const seen = new Set<string>();
    const list: Array<{ teamKey: string; label: string; isAlly: boolean }> = [];
    const push = (item: TacticOpponent, isAlly: boolean) => {
      if (!item.team_key || seen.has(item.team_key)) return;
      seen.add(item.team_key);
      list.push({
        teamKey: item.team_key,
        label: item.team_name?.trim() || item.team_key,
        isAlly,
      });
    };
    opponents.forEach((item) => push(item, false));
    allies.forEach((item) => push(item, true));
    return list;
  }, [opponents, allies]);

  const [activeTeam, setActiveTeam] = useState('');

  const scrollToTeam = useCallback((teamKey: string) => {
    if (teamKey === 'top') {
      window.scrollTo({ top: 0, behavior: 'smooth' });
      return;
    }
    const target = document.getElementById(`tactic-team-${teamKey}`);
    if (!target) return;
    const header = document.querySelector<HTMLElement>('.page-shell .topbar');
    const offset = (header?.offsetHeight ?? 0) + 8;
    window.scrollTo({
      top: Math.max(target.getBoundingClientRect().top + window.scrollY - offset, 0),
      behavior: 'smooth',
    });
  }, []);

  /** 吸顶导航当前高亮：卡片上沿滚过顶栏就把它标成当前队伍。 */
  useEffect(() => {
    if (!navTeams.length) return;
    const spy = () => {
      const header = document.querySelector<HTMLElement>('.page-shell .topbar');
      const line = (header?.offsetHeight ?? 0) + 64;
      let current = '';
      for (const team of navTeams) {
        const card = document.getElementById(`tactic-team-${team.teamKey}`);
        if (card && card.getBoundingClientRect().top - line <= 0) current = team.teamKey;
      }
      setActiveTeam(current);
    };
    spy();
    window.addEventListener('scroll', spy, { passive: true });
    window.addEventListener('resize', spy);
    return () => {
      window.removeEventListener('scroll', spy);
      window.removeEventListener('resize', spy);
    };
  }, [navTeams]);

  const teamNav = navTeams.length ? (
    <nav className="topbar-subnav" aria-label="队伍导航">
      <button
        type="button"
        className={`teamnav-chip is-top${activeTeam ? '' : ' is-active'}`}
        onClick={() => scrollToTeam('top')}
        data-testid="tactic-nav-top"
      >
        ↑ 回到顶部
      </button>
      {navTeams.map((team) => (
        <button
          key={team.teamKey}
          type="button"
          className={`teamnav-chip${team.isAlly ? ' is-ally' : ''}${activeTeam === team.teamKey ? ' is-active' : ''}`}
          onClick={() => scrollToTeam(team.teamKey)}
          aria-current={activeTeam === team.teamKey ? 'true' : undefined}
          data-testid={`tactic-nav-${team.teamKey}`}
        >
          {team.label}
        </button>
      ))}
    </nav>
  ) : undefined;

  const actions = previewMode ? (
    <div className="tactic-topbar-actions">
      <Link className="icon-btn" to="/editor" aria-label="回编辑器">
        编辑
      </Link>
    </div>
  ) : (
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
      title={previewMode ? '战术简报预览' : '战术简报'}
      subtitle={
        previewMode
          ? `预览模式 · 只读计算${previewInput?.matchLabel ? ` · 指定场次「${previewInput.matchLabel}」` : ' · 默认下一场'}`
          : `${pinnedMatch ? `指定场次「${pinnedMatch}」` : '下一场对手情报'} · 比赛日实时${updatedAt ? ` · 更新于 ${formatUpdatedAt(updatedAt)}` : ''}`
      }
      actions={actions}
      subnav={teamNav}
    >
      {previewMode ? (
        <div className="banner banner-info" data-testid="tactic-preview-banner" role="status">
          <p>
            <strong>预览模式</strong> · {previewInput?.origin ?? '使用已发布配置'} ·
            只读计算：不写数据库、不写文件、不生成历史。
          </p>
          <div className="editor-row-actions">
            <label htmlFor="tactic-preview-match">预览场次：</label>
            <select
              id="tactic-preview-match"
              className="rpt-pick-select"
              data-testid="tactic-preview-match"
              value={previewInput?.matchLabel ?? ''}
              onChange={(event) => previewInput?.onMatchLabelChange(event.target.value)}
            >
              <option value="">默认（下一场）</option>
              {(() => {
                const list = previewInput?.matches ?? [];
                const current = previewInput?.matchLabel ?? '';
                const hasCurrent = !current || list.some((item) => item.match_label === current);
                return (
                  <>
                    {!hasCurrent ? <option value={current}>{current}</option> : null}
                    {list.map((item) => (
                      <option key={item.match_label} value={item.match_label}>
                        {item.match_label}
                      </option>
                    ))}
                  </>
                );
              })()}
            </select>
          </div>
          {previewInput?.warnings && previewInput.warnings.length > 0 ? (
            <ul className="editor-warning-list" data-testid="tactic-preview-warnings">
              {previewInput.warnings.map((warning, index) => (
                <li key={index}>{warning}</li>
              ))}
            </ul>
          ) : null}
        </div>
      ) : null}

      {stale ? (
        <div className="banner banner-warn" role="status">
          刷新失败，下面显示的是上次数据；网络恢复后点右上角「刷新」。
        </div>
      ) : null}

      {pinnedMatch && !previewMode ? (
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
                      blockSpecs={blockSpecs}
                      hasBlockSpecs={hasBlockSpecs}
                      onPreview={(src, alt) => setPreview({ src, alt })}
                    />
                  ))}
                </div>
              </section>
            ) : (
              <div className="empty-block">
                下一场对手资料还没入库。先填一张赛中观察（或赛前观察）
                {isAdmin() ? (
                  <>
                    ，或去 <Link to="/admin">/admin</Link> 检查队伍和赛程。
                  </>
                ) : (
                  '；队伍和赛程由管理员在后台维护。'
                )}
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
                      blockSpecs={blockSpecs}
                      hasBlockSpecs={hasBlockSpecs}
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
              {isAdmin() ? (
                <>
                  去 <Link to="/admin">/admin</Link> 导入赛程，或检查我方队号；设置好后回本页点「刷新」。
                </>
              ) : (
                <>请让管理员到后台导入赛程或检查我方队号；设置好后回本页点「刷新」。</>
              )}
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
  blockSpecs,
  hasBlockSpecs,
  onPreview,
}: {
  opponent: TacticOpponent;
  relation: TacticRelation;
  fieldMap: Map<string, FieldDef>;
  /** §14.4 可见块规格（按配置序）；可能为空（配置里全部隐藏或都删了）。 */
  blockSpecs: TacticBlock[];
  /** 响应顶层是否带 block_specs 字段；false = 旧后端 → 退回旧固定渲染。 */
  hasBlockSpecs: boolean;
  onPreview: (src: string, alt: string) => void;
}) {
  const capabilities = opponent.capabilities ?? {};
  /** 动态渲染就绪：顶层带 block_specs，且响应里带 blocks 对象（可为空对象）。 */
  const dynamicReady = hasBlockSpecs && Boolean(opponent.blocks);
  const teamName = opponent.team_name?.trim() || '';
  // 简报只讲「最近 5 场」：再多也来不及在赛前读完（docs/14 §6.2）。
  const picks = useMemo(() => recentPicks(opponent.picks), [opponent.picks]);
  const isAlly = relation === 'ally' || opponent.is_ally === true;

  /* ---- ① 热区 ---- */
  // 热区优先用 picks 里逐场点集合并，画出来能一眼看出「哪几场都去了同一片」；
  // 后端若已汇总 hot_zones 而 picks 为空，也照样能画（契约允许 hot_zones 先为空）。
  const heatLayers = useMemo(() => {
    const layers: SketchLayer[] = [];
    picks.forEach((pick, index) => {
      const label = pickLabel(pick, index);
      for (const points of dotSets(pick.pollen_zone_dots)) {
        layers.push({ points, color: POLLEN_COLOR, title: `${label} 小球热区` });
      }
      for (const points of dotSets(pick.nectar_zone_dots)) {
        layers.push({ points, color: NECTAR_COLOR, title: `${label} 大球热区` });
      }
      for (const points of dotSets(pick.defense_points)) {
        layers.push({ points, color: DEFENSE_COLOR, title: `${label} 防守位置` });
      }
    });
    if (!layers.length) {
      for (const points of dotSets(opponent.hot_zones?.pollen)) {
        layers.push({ points, color: POLLEN_COLOR, title: '小球热区' });
      }
      for (const points of dotSets(opponent.hot_zones?.nectar)) {
        layers.push({ points, color: NECTAR_COLOR, title: '大球热区' });
      }
    }
    return layers;
  }, [picks, opponent.hot_zones]);
  const heatSources = useMemo(() => {
    const labels: string[] = [];
    picks.forEach((pick, index) => {
      const hasDots =
        dotSets(pick.pollen_zone_dots).length > 0 ||
        dotSets(pick.nectar_zone_dots).length > 0 ||
        dotSets(pick.defense_points).length > 0;
      if (hasDots) labels.push(pickLabel(pick, index));
    });
    return labels;
  }, [picks]);
  const heatLegend = useMemo(() => {
    const seen = new Set<string>();
    return heatLayers.filter((layer) => {
      if (seen.has(layer.color)) return false;
      seen.add(layer.color);
      return true;
    });
  }, [heatLayers]);
  const autoLaunchCount = Array.isArray(opponent.auto_launch_zones)
    ? opponent.auto_launch_zones.length
    : 0;

  /* ---- ② 是否做花朵 ---- */
  const flowerRate = numberOrNull(opponent.flower_rate);
  const flowerN = numberOrNull(opponent.flower_n);
  const flowerPicks = picks
    .map((pick, index) => ({ label: pickLabel(pick, index), owned: pick.flower_owned }))
    .filter((row) => row.owned !== undefined && row.owned !== null)
    .map((row) => ({ label: row.label, owned: isYes(row.owned) }));

  /* ---- ③ 耐撞性 ---- */
  const collisionScore = numberOrNull(opponent.collision_score);
  const symptomRows = Object.entries(opponent.collision_symptoms ?? {})
    .map(([key, value]) => ({ key, count: typeof value === 'number' ? value : 0 }))
    .filter((row) => row.count > 0)
    .sort((a, b) => b.count - a.count);
  const collisionPicks = picks
    .map((pick, index) => ({
      label: pickLabel(pick, index),
      effects: Array.isArray(pick.collision_effect)
        ? pick.collision_effect.filter((value): value is string => typeof value === 'string' && value.trim().length > 0)
        : [],
    }))
    .filter((row) => row.effects.length > 0);

  /* ---- ④ 防守位置 ---- */
  const defenseLayers = useMemo(() => {
    const layers: SketchLayer[] = [];
    picks.forEach((pick, index) => {
      for (const points of dotSets(pick.defense_points)) {
        layers.push({ points, color: DEFENSE_COLOR, title: `${pickLabel(pick, index)} 防守位置` });
      }
    });
    if (!layers.length) {
      for (const points of dotSets(opponent.defense_points)) {
        layers.push({ points, color: DEFENSE_COLOR, title: '防守位置' });
      }
    }
    return layers;
  }, [picks, opponent.defense_points]);

  /* ---- ⑤⑥ 路径 ---- */
  const teleopFigures = useMemo(() => collectPathFigures(picks, opponent.teleop_paths), [picks, opponent.teleop_paths]);
  const autoFigures = useMemo(
    () => (isAlly ? collectPathFigures(picks, opponent.auto_paths, 'auto_paths') : []),
    [isAlly, picks, opponent.auto_paths],
  );

  /* ---- 附加信息（场下档案 / 现场照片 / 冲突 / 现场一句话） ---- */
  const notes = opponent.notes ?? {};
  const noteEntries = Object.entries(notes.field_notes ?? {}).filter(
    ([, value]) => typeof value === 'string' && value.trim().length > 0,
  );
  const profileEntries = Object.entries(opponent.profile ?? {}).filter(([key, value]) => {
    if (value === undefined) return false;
    // image 字段没有值时不要渲染成一个只有标签的空行：会和底部「现场照片」重复且无信息。
    const field = fieldMap.get(key);
    if (field?.type === 'image') {
      const list = Array.isArray(value) ? value : [value];
      return list.some((item) => typeof item === 'string' && item.trim().length > 0);
    }
    return true;
  });
  const verdicts = Array.isArray(opponent.verdicts) ? opponent.verdicts : [];
  const verdictFieldSet = new Set(verdicts.map((verdict) => verdict.field));
  const allConflicts = Array.isArray(opponent.conflicts) ? opponent.conflicts : [];
  // 已裁决字段以管理员裁决为准：后端通常已从 conflicts 移除，这里再兜底过滤一次。
  const conflicts = allConflicts.filter((conflict) => !verdictFieldSet.has(conflict.field));
  const outOfRangeConflicts = numberOrNull(opponent.out_of_range_conflicts) ?? 0;
  const conflictsTotal =
    numberOrNull(opponent.conflicts_total) ?? (Array.isArray(opponent.conflicts) ? opponent.conflicts.length : conflicts.length);
  const hiddenConflicts = Math.max(0, conflictsTotal - conflicts.length);
  const photos: TacticImageItem[] =
    Array.isArray(opponent.image_items) && opponent.image_items.length
      ? opponent.image_items
      : (Array.isArray(opponent.images) ? opponent.images : []).map((relPath) => ({ rel_path: relPath }));
  const fieldPhotos = Array.isArray(opponent.photos) && opponent.photos.length
    ? opponent.photos
    : photos.filter((photo) => {
        // 去掉已经在「场下档案」出现过的图，否则同一张照片显示两遍。
        const profilePhotoPaths = new Set(
          Object.entries(opponent.profile ?? {})
            .filter(([key]) => fieldMap.get(key)?.type === 'image')
            .flatMap(([, value]) => (Array.isArray(value) ? value : [value]))
            .filter((item): item is string => typeof item === 'string'),
        );
        return !photo.rel_path || !profilePhotoPaths.has(photo.rel_path);
      });
  const summaries = Array.isArray(opponent.summaries)
    ? opponent.summaries.filter((item) => item && typeof item.text === 'string' && item.text.trim())
    : [];
  const summariesTotal = numberOrNull(opponent.summaries_total) ?? summaries.length;
  const hiddenSummaries = Math.max(0, summariesTotal - summaries.length);

  const hasAnyData =
    heatLayers.length > 0 ||
    flowerRate !== null ||
    flowerPicks.length > 0 ||
    collisionScore !== null ||
    symptomRows.length > 0 ||
    collisionPicks.length > 0 ||
    defenseLayers.length > 0 ||
    teleopFigures.length > 0 ||
    autoFigures.length > 0;
  const hasExtras =
    profileEntries.length > 0 ||
    fieldPhotos.length > 0 ||
    conflicts.length > 0 ||
    verdicts.length > 0 ||
    summaries.length > 0 ||
    Boolean(notes.summary?.trim()) ||
    noteEntries.length > 0;

  // 标签必须跟着关系走：同色队友是「同盟」，异色才是「对手」（FTC 2v2）。
  const tagClass =
    relation === 'opponent'
      ? 'tactic-card-tag'
      : relation === 'ally'
        ? 'tactic-card-tag tactic-card-tag-ally'
        : 'tactic-card-tag tactic-card-tag-self';
  const tagText = relation === 'opponent' ? '对手' : relation === 'ally' ? '同盟' : '我方';

  const hasScoreSamples = (capabilities.avg_score_n ?? 0) > 0;
  const hasLargeSamples = (capabilities.can_shoot_large_sample_n ?? 0) > 0;
  const matchesSeen = Number.isFinite(opponent.matches_seen) ? opponent.matches_seen : capabilities.record_count;

  return (
    <article
      className="card tactic-card"
      id={`tactic-team-${opponent.team_key}`}
      data-testid={`tactic-opponent-${opponent.team_key}`}
    >
      <header className="tactic-card-head">
        <div>
          <h3>{teamName || opponent.team_key}</h3>
          {teamName ? <p className="tactic-card-key">队号 {opponent.team_key}</p> : null}
        </div>
        <span className={tagClass}>{tagText}</span>
      </header>

      {dynamicReady ? (
        <div className="tactic-six" data-testid={`tactic-blocks-${opponent.team_key}`}>
          {blockSpecs.length ? (
            blockSpecs.map((block) => (
              <DynamicBlock
                key={block.id}
                block={block}
                result={opponent.blocks?.[block.id]}
                fieldMap={fieldMap}
                teamLabel={teamName || opponent.team_key}
              />
            ))
          ) : (
            <p className="tactic-muted">当前报告配置没有显示任何情报块（可在报告编辑器里重新勾选）。</p>
          )}
        </div>
      ) : hasAnyData ? (
        <div className="tactic-six">
          <section className="tactic-block" aria-labelledby={`heat-${opponent.team_key}`}>
            <h4 id={`heat-${opponent.team_key}`}>① 热区</h4>
            {heatLayers.length ? (
              <>
                <ZoneSketch
                  layers={heatLayers}
                  label={`${teamName || opponent.team_key} 的热区`}
                />
                <p className="tactic-legend">
                  {heatLegend.map((layer) => (
                    <span className="tactic-legend-item" key={`${layer.color}-${layer.title}`}>
                      <i style={{ background: layer.color }} />
                      {layerLegendLabel(layer.color)}
                    </span>
                  ))}
                </p>
                {heatSources.length ? (
                  <p className="tactic-muted">来自：{heatSources.join('、')}</p>
                ) : null}
              </>
            ) : (
              <p className="tactic-muted">还没有热区打点。</p>
            )}
            {autoLaunchCount > 0 ? (
              <p className="tactic-muted">自动发射点：{autoLaunchCount} 处。</p>
            ) : (
              <p className="tactic-muted">自动发射点还没标注（队员在地图上打标记后这里会自动统计）。</p>
            )}
          </section>

          <section className="tactic-block" aria-labelledby={`flower-${opponent.team_key}`}>
            <h4 id={`flower-${opponent.team_key}`}>② 是否做花朵</h4>
            {flowerRate !== null ? (
              <p className="tactic-value">
                {flowerRate >= 0.5 ? '会主动做花朵' : '不主动做花朵'}
                <span className={`tactic-sample${isThinSample(flowerN) ? ' is-thin' : ''}`}>
                  {formatPercent(flowerRate)} · {formatSample(flowerN)}
                </span>
              </p>
            ) : flowerPicks.length ? null : (
              <p className="tactic-muted">还没有记录。</p>
            )}
            {flowerPicks.length ? (
              <ul className="tactic-pick-notes">
                {flowerPicks.map((row) => (
                  <li key={row.label}>
                    <span>{row.label}</span>
                    <span className={row.owned ? 'tactic-yes' : 'tactic-no'}>
                      {row.owned ? '✓ 做花' : '✗ 没做'}
                    </span>
                  </li>
                ))}
              </ul>
            ) : null}
          </section>

          <section className="tactic-block" aria-labelledby={`collision-${opponent.team_key}`}>
            <h4 id={`collision-${opponent.team_key}`}>③ 耐撞性</h4>
            {collisionScore !== null ? (
              <p className="tactic-value">
                {formatNumber(collisionScore)} / 5
                <span className="tactic-sample">撞了之后：</span>
              </p>
            ) : null}
            {symptomRows.length ? (
              <p className="tactic-muted">
                {symptomRows
                  .map((row) => `${symptomLabel(fieldMap, row.key)} ${row.count}`)
                  .join(' · ')}
              </p>
            ) : collisionScore === null ? (
              <p className="tactic-muted">还没有记录。</p>
            ) : (
              <p className="tactic-muted">没有记录症状。</p>
            )}
            {collisionPicks.length ? (
              <ul className="tactic-pick-notes">
                {collisionPicks.map((row) => (
                  <li key={row.label}>
                    <span>{row.label}</span>
                    <span>{row.effects.map((value) => symptomLabel(fieldMap, value)).join('、')}</span>
                  </li>
                ))}
              </ul>
            ) : null}
          </section>

          <section className="tactic-block" aria-labelledby={`defense-${opponent.team_key}`}>
            <h4 id={`defense-${opponent.team_key}`}>④ 防守位置</h4>
            {defenseLayers.length ? (
              <ZoneSketch
                layers={defenseLayers}
                label={`${teamName || opponent.team_key} 的防守位置`}
              />
            ) : (
              <p className="tactic-muted">还没有防守位置打点。</p>
            )}
          </section>

          <section className="tactic-block" aria-labelledby={`teleop-${opponent.team_key}`}>
            <h4 id={`teleop-${opponent.team_key}`}>⑤ 手动路径</h4>
            {teleopFigures.length ? (
              <>
                <div className="tactic-paths">
                  {teleopFigures.slice(0, MAX_PATH_FIGURES).map((figure, index) => (
                    <PathFigure
                      key={`${figure.matchLabel}-${index}`}
                      points={figure.points}
                      matchLabel={figure.matchLabel}
                      color={PATH_COLORS[index % PATH_COLORS.length]}
                      label="手动路径"
                    />
                  ))}
                </div>
                {teleopFigures.length > MAX_PATH_FIGURES ? (
                  <p className="tactic-muted">
                    另有 {teleopFigures.length - MAX_PATH_FIGURES} 条未画（空间有限，先看最近几场）。
                  </p>
                ) : null}
              </>
            ) : (
              <p className="tactic-muted">还没有手动路径。</p>
            )}
            {teleopFigures.length ? (
              <p className="tactic-muted">来自：{uniqueLabels(teleopFigures.map((item) => item.matchLabel)).join('、')}</p>
            ) : null}
          </section>

          {isAlly ? (
            <section className="tactic-block" aria-labelledby={`auto-${opponent.team_key}`}>
              <h4 id={`auto-${opponent.team_key}`}>⑥ 自动路径</h4>
              {autoFigures.length ? (
                <>
                  <div className="tactic-paths">
                    {autoFigures.slice(0, MAX_PATH_FIGURES).map((figure, index) => (
                      <PathFigure
                        key={`${figure.matchLabel}-${index}`}
                        points={figure.points}
                        matchLabel={figure.matchLabel}
                        color={PATH_COLORS[index % PATH_COLORS.length]}
                        label="自动路径"
                      />
                    ))}
                  </div>
                  {autoFigures.length > MAX_PATH_FIGURES ? (
                    <p className="tactic-muted">
                      另有 {autoFigures.length - MAX_PATH_FIGURES} 条未画（空间有限，先看最近几场）。
                    </p>
                  ) : null}
                </>
              ) : (
                <p className="tactic-muted">还没有自动路径。</p>
              )}
            </section>
          ) : null}
        </div>
      ) : (
        <p className="tactic-muted">还没有观察数据。</p>
      )}

      {hasExtras ? (
        <details className="tactic-extras">
          <summary>附加信息（场下档案 · 现场照片 · 冲突 · 裁决 · 现场一句话）</summary>
          <div className="tactic-extras-body">
            {notes.summary?.trim() ? (
              <section className="tactic-block" aria-labelledby={`note-${opponent.team_key}`}>
                <h4 id={`note-${opponent.team_key}`}>现场一句话</h4>
                <p className="tactic-note-text">{notes.summary.trim()}</p>
              </section>
            ) : null}
            {noteEntries.length ? (
              <section className="tactic-block">
                <h4>补充说明</h4>
                <dl className="tactic-profile">
                  {noteEntries.map(([key, value]) => (
                    <div className="tactic-profile-row" key={key}>
                      <dt>{fieldLabel(fieldMap, key)}</dt>
                      <dd>{String(value).trim()}</dd>
                    </div>
                  ))}
                </dl>
              </section>
            ) : null}
            {summaries.length ? (
              <section className="tactic-block">
                <h4>现场总结</h4>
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
            <section className="tactic-block">
              <h4>场下档案</h4>
              {profileEntries.length ? (
                <dl className="tactic-profile">
                  {profileEntries.map(([key, value]) => {
                    const field = fieldMap.get(key);
                    if (field?.type === 'image') {
                      const list = (Array.isArray(value) ? value : [value]).filter(
                        (item): item is string => typeof item === 'string' && item.trim().length > 0,
                      );
                      return (
                        <div className="tactic-profile-row" key={key}>
                          <dt>{fieldLabel(fieldMap, key)}</dt>
                          <dd>
                            {list.length ? (
                              <span className="tactic-profile-photos">
                                {list.map((relPath, index) => {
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
            {fieldPhotos.length ? (
              <section className="tactic-block">
                <h4>现场照片</h4>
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
            {verdicts.length ? (
              <section
                className="tactic-block tactic-verdicts"
                data-testid={`tactic-verdicts-${opponent.team_key}`}
              >
                <h4>管理员裁决（已裁决字段）</h4>
                <dl className="tactic-profile">
                  {verdicts.map((verdict, index) => (
                    <div className="tactic-profile-row" key={`${verdict.field}-${index}`}>
                      <dt>{verdict.label || fieldLabel(fieldMap, verdict.field)}</dt>
                      <dd>
                        <span className="tactic-verdict-value">
                          {formatVerdictValue(verdict.field, verdict.value, fieldMap)}
                        </span>
                        <span className="tactic-verdict-meta">
                          <span className="badge badge-ally">已裁决</span>
                          {verdict.custom ? '（管理员手填）' : ''}
                          {verdict.decided_by ? ` · 裁决人：${verdict.decided_by}` : ''}
                          {verdict.decided_at ? ` · ${formatVerdictTime(verdict.decided_at)}` : ''}
                        </span>
                      </dd>
                    </div>
                  ))}
                </dl>
              </section>
            ) : null}
            {conflicts.length ? (
              <div className="tactic-conflict" role="alert">
                {conflicts.map((conflict, index) => (
                  <p key={`${conflict.field}-${index}`}>
                    {/* merged 的条目不是矛盾，只是有人观察得更全，措辞必须区分开。 */}
                    {conflict.merged ? '多人合并观察' : '多人填写不一致'}：
                    {fieldLabel(fieldMap, conflict.field)} = {formatConflictValues(conflict, fieldMap)}
                  </p>
                ))}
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
          </div>
        </details>
      ) : null}

      <p className="tactic-card-foot">
        场均得分 {hasScoreSamples ? `${formatNumber(capabilities.avg_score)}（${formatSample(capabilities.avg_score_n)}）` : '暂无数据'}
        {' · '}大球命中率{' '}
        {hasLargeSamples ? `${formatPercent(capabilities.can_shoot_large_rate)}（${formatSample(capabilities.can_shoot_large_sample_n)}）` : '暂无数据'}
        {' · '}防守评分 {formatNumber(capabilities.avg_defense)}/10
        {' · '}看过 {formatCount(matchesSeen)} 场 · {formatCount(capabilities.record_count)} 份记录
      </p>
    </article>
  );
}

/* ------------------------------------------------------------------ */
/* 简报 6 块用的小工具                                                  */
/* ------------------------------------------------------------------ */

type SketchLayer = {
  points: NormPoint[];
  color: string;
  title: string;
};

const POLLEN_COLOR = '#0f9d58';
const NECTAR_COLOR = '#f29900';
const DEFENSE_COLOR = '#1a73e8';
const MAX_PATH_FIGURES = 3;

const SYMPTOM_LABELS: Record<string, string> = {
  yaw: '偏航',
  drop: '掉球',
  tip_over: '翻车',
  stuck: '卡住',
  none: '没事',
};

function collectPathFigures(
  picks: TacticPick[],
  fallback: unknown,
  field: 'teleop_paths' | 'auto_paths' = 'teleop_paths',
): Array<{ points: NormPoint[]; matchLabel: string }> {
  const figures: Array<{ points: NormPoint[]; matchLabel: string }> = [];
  picks.forEach((pick, index) => {
    for (const points of pathSets(pick[field])) {
      figures.push({ points, matchLabel: pickLabel(pick, index) });
    }
  });
  if (!figures.length) {
    for (const points of pathSets(fallback)) {
      figures.push({ points, matchLabel: '最近一场' });
    }
  }
  return figures;
}

function layerLegendLabel(color: string): string {
  if (color === POLLEN_COLOR) return '小球热区';
  if (color === NECTAR_COLOR) return '大球热区';
  return '防守位置';
}

function symptomLabel(fieldMap: Map<string, FieldDef>, key: string): string {
  const label = optionLabel(fieldMap.get('collision_effect'), key);
  if (label !== key) return label;
  return SYMPTOM_LABELS[key] ?? key;
}

/** 热区/防守位置：一张场地图上叠多场点集。 */
function ZoneSketch({ layers, label }: { layers: SketchLayer[]; label: string }) {
  return (
    <figure className="tactic-path">
      <div className="tactic-path-canvas">
        <svg viewBox="0 0 100 100" preserveAspectRatio="none" role="img" aria-label={label}>
          <image href={FIELD_IMAGE_URL} x="0" y="0" width="100" height="100" preserveAspectRatio="none" />
          {layers.map((layer, layerIndex) =>
            layer.points.map(([x, y], pointIndex) => (
              <g key={`${layer.color}-${layerIndex}-${pointIndex}`}>
                <title>{layer.title}</title>
                <circle cx={x * 100} cy={y * 100} r="3" fill="rgba(255,255,255,0.9)" />
                <circle cx={x * 100} cy={y * 100} r="1.9" fill={layer.color} />
              </g>
            )),
          )}
        </svg>
      </div>
      <figcaption>
        <span>{layers.reduce((sum, layer) => sum + layer.points.length, 0)} 个点</span>
        <span>{layers.length} 组</span>
      </figcaption>
    </figure>
  );
}

/** 一条只读路径：白描边打底保证在任何场地图上都看得清。 */
function PathFigure({
  points,
  matchLabel,
  color,
  label,
}: {
  points: NormPoint[];
  matchLabel: string;
  color: string;
  label: string;
}) {
  const polyline = points.map(([x, y]) => `${x * 100},${y * 100}`).join(' ');
  const first = points[0];
  const last = points[points.length - 1];
  return (
    <figure className="tactic-path">
      <div className="tactic-path-canvas">
        <svg viewBox="0 0 100 100" preserveAspectRatio="none" role="img" aria-label={`${matchLabel} ${label}`}>
          <image href={FIELD_IMAGE_URL} x="0" y="0" width="100" height="100" preserveAspectRatio="none" />
          {points.length > 1 ? (
            <>
              <polyline
                points={polyline}
                fill="none"
                stroke="rgba(255,255,255,0.9)"
                strokeWidth="3.2"
                strokeLinecap="round"
                strokeLinejoin="round"
              />
              <polyline
                points={polyline}
                fill="none"
                stroke={color}
                strokeWidth="1.8"
                strokeLinecap="round"
                strokeLinejoin="round"
              />
            </>
          ) : null}
          {first ? (
            <>
              <circle cx={first[0] * 100} cy={first[1] * 100} r="3.2" fill="rgba(255,255,255,0.95)" />
              <circle cx={first[0] * 100} cy={first[1] * 100} r="2" fill={color} />
            </>
          ) : null}
          {points.length > 1 && last ? (
            <>
              <circle cx={last[0] * 100} cy={last[1] * 100} r="3.4" fill={color} />
              <circle cx={last[0] * 100} cy={last[1] * 100} r="1.5" fill="#fff" />
            </>
          ) : null}
        </svg>
      </div>
      <figcaption>
        <span className="tactic-path-match">{matchLabel}</span>
        <span>{points.length} 点</span>
      </figcaption>
    </figure>
  );
}

/** 裁决值展示：tap_dots 这类对象值给一个人话摘要，其余复用档案值格式化。 */
function formatVerdictValue(
  key: string,
  value: unknown,
  fieldMap: Map<string, FieldDef>,
): string {
  const field = fieldMap.get(key);
  if (
    value &&
    typeof value === 'object' &&
    !Array.isArray(value) &&
    (field?.type === 'tap_dots' || 'points' in (value as Record<string, unknown>))
  ) {
    const points = (value as { points?: unknown }).points;
    if (Array.isArray(points)) return `热区/点集 ${points.length} 个点（按裁决覆盖）`;
  }
  return formatProfileValue(key, value, fieldMap);
}

function formatVerdictTime(raw: string): string {
  if (!raw) return '';
  const normalized = raw.includes('T') ? raw : raw.replace(' ', 'T');
  const withZone = /[zZ]|[+-]\d{2}:?\d{2}$/.test(normalized) ? normalized : `${normalized}Z`;
  const date = new Date(withZone);
  if (Number.isNaN(date.getTime())) return raw;
  const pad = (value: number) => String(value).padStart(2, '0');
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())} ${pad(
    date.getHours(),
  )}:${pad(date.getMinutes())}`;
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
  // 最多显示 4 种说法，剩下的折成「另有 N 种」，别把占多数的前两个值埋掉。
  const MAX_ROWS = 4;
  const shown = rows.slice(0, MAX_ROWS);
  const hidden = rows.length - shown.length;
  // 分隔符用「、」而不是「/」：选项 label 自己可能含斜杠。
  const text = shown
    .map((row) => (row.votes === null ? row.text : `${row.text}（${row.votes} 人）`))
    .join('、');
  return hidden > 0 ? `${text}，另有 ${hidden} 种说法` : text;
}

/* ------------------------------------------------------------------ */
/* §14.4 动态块渲染（block_specs + blocks）                             */
/* ------------------------------------------------------------------ */

function formatMetricBlockValue(value: unknown, format: string | undefined): string {
  if (value === null || value === undefined) return '—';
  switch (format) {
    case 'percent':
      return formatReportRate(value);
    case 'boolean':
      return typeof value === 'boolean' ? (value ? '是' : '否') : '—';
    case 'text':
      if (typeof value === 'string') return value.trim() || '—';
      if (typeof value === 'number') return formatReportNumber(value);
      return '—';
    case 'number':
    case 'score':
    default: {
      if (typeof value === 'number') return formatReportNumber(value);
      if (typeof value === 'boolean') return value ? '是' : '否';
      if (typeof value === 'string') return value.trim() || '—';
      if (Array.isArray(value)) {
        return value.length ? value.map((item) => String(item)).join('、') : '—';
      }
      try {
        return JSON.stringify(value);
      } catch {
        return '—';
      }
    }
  }
}

function DynamicBlock({
  block,
  result,
  fieldMap,
  teamLabel,
}: {
  block: TacticBlock;
  result: ReportBlockResult | undefined;
  fieldMap: Map<string, FieldDef>;
  teamLabel: string;
}) {
  return (
    <section className="tactic-block" data-testid={`tactic-block-${block.id}`}>
      <h4>{block.title || block.id}</h4>
      {block.note?.trim() ? <p className="tactic-muted">{block.note.trim()}</p> : null}
      {result ? (
        <DynamicBlockBody result={result} block={block} fieldMap={fieldMap} teamLabel={teamLabel} />
      ) : (
        <p className="tactic-muted">暂无数据。</p>
      )}
    </section>
  );
}

function DynamicBlockBody({
  result,
  block,
  fieldMap,
  teamLabel,
}: {
  result: ReportBlockResult;
  block: TacticBlock;
  fieldMap: Map<string, FieldDef>;
  teamLabel: string;
}) {
  switch (result.kind) {
    case 'tap_dots': {
      const layers = Array.isArray(result.layers) ? result.layers : [];
      const sketchLayers: SketchLayer[] = [];
      const legend: Array<{ color: string; label: string }> = [];
      const seenLegend = new Set<string>();
      layers.forEach((layer, index) => {
        const points = sanitizePoints(layer.points);
        if (!points.length) return;
        const color = layer.color || pickColor(index);
        const label = (layer.label || `来源 ${index + 1}`).trim();
        const meta = [layer.match_label, layer.item_label]
          .filter((item): item is string => typeof item === 'string' && item.trim().length > 0)
          .join(' · ');
        sketchLayers.push({ points, color, title: meta ? `${label} · ${meta}` : label });
        if (!seenLegend.has(color)) {
          seenLegend.add(color);
          legend.push({ color, label });
        }
      });
      const total =
        typeof result.total === 'number'
          ? result.total
          : sketchLayers.reduce((sum, layer) => sum + layer.points.length, 0);
      if (!sketchLayers.length) return <p className="tactic-muted">还没有热区打点。</p>;
      return (
        <>
          <ZoneSketch layers={sketchLayers} label={`${teamLabel} ${block.title || '打点'}`} />
          <p className="tactic-legend">
            {legend.map((item) => (
              <span className="tactic-legend-item" key={`${item.color}-${item.label}`}>
                <i style={{ background: item.color }} />
                {item.label}
              </span>
            ))}
          </p>
          <p className="tactic-muted">
            共 {total} 个点 · {layers.length} 层
          </p>
        </>
      );
    }
    case 'paths': {
      const items = Array.isArray(result.items) ? result.items : [];
      const figures = items
        .map((item, index) => ({
          points: sanitizePoints(item.points),
          color: item.color || PATH_COLORS[index % PATH_COLORS.length],
          matchLabel:
            item.match_label || item.item_label || item.label || `路径 ${index + 1}`,
          sourceLabel: item.label || item.source_id || '',
        }))
        .filter((figure) => figure.points.length > 0);
      const total = typeof result.total === 'number' ? result.total : figures.length;
      const cap = 6;
      if (!figures.length) return <p className="tactic-muted">还没有路径。</p>;
      return (
        <>
          <div className="tactic-paths">
            {figures.slice(0, cap).map((figure, index) => (
              <PathFigure
                key={`${figure.matchLabel}-${index}`}
                points={figure.points}
                matchLabel={figure.matchLabel}
                color={figure.color}
                label="路径"
              />
            ))}
          </div>
          {figures.length > cap ? (
            <p className="tactic-muted">
              另有 {figures.length - cap} 条未画（配置上限内共 {total} 条）。
            </p>
          ) : null}
          <p className="tactic-muted">
            来自：
            {uniqueLabels(figures.map((figure) => figure.sourceLabel || figure.matchLabel)).join('、')}
            {' · '}共 {total} 条
          </p>
        </>
      );
    }
    case 'rate': {
      const value =
        typeof result.value === 'number' && Number.isFinite(result.value) ? result.value : null;
      const n = typeof result.n === 'number' ? result.n : null;
      const items = Array.isArray(result.items) ? result.items : [];
      return (
        <>
          {value !== null ? (
            <p className="tactic-value">
              {formatPercent(value)}
              <span className={`tactic-sample${isThinSample(n) ? ' is-thin' : ''}`}>
                {formatSample(n)}
              </span>
            </p>
          ) : (
            <p className="tactic-muted">暂无数据。</p>
          )}
          {items.length ? (
            <ul className="tactic-pick-notes">
              {items.map((item, index) => {
                const raw = item.value;
                const text =
                  raw === true
                    ? '✓ 成功'
                    : raw === false
                      ? '✗ 未成功'
                      : raw === null || raw === undefined || raw === ''
                        ? '—'
                        : typeof raw === 'number'
                          ? formatNumber(raw)
                          : String(raw);
                return (
                  <li key={`${item.label ?? item.match_label ?? index}-${index}`}>
                    <span>{item.label || item.match_label || `第 ${index + 1} 行`}</span>
                    <span>{text}</span>
                  </li>
                );
              })}
            </ul>
          ) : null}
        </>
      );
    }
    case 'collision': {
      const score =
        typeof result.score === 'number' && Number.isFinite(result.score) ? result.score : null;
      const symptoms = Object.entries(result.symptoms ?? {})
        .map(([key, value]) => ({ key, count: typeof value === 'number' ? value : 0 }))
        .filter((row) => row.count > 0)
        .sort((a, b) => b.count - a.count);
      const items = Array.isArray(result.items) ? result.items : [];
      return (
        <>
          {score !== null ? (
            <p className="tactic-value">
              {formatNumber(score)} / 5<span className="tactic-sample">撞了之后：</span>
            </p>
          ) : (
            <p className="tactic-muted">还没有记录。</p>
          )}
          {symptoms.length ? (
            <p className="tactic-muted">
              {symptoms
                .map((row) => `${symptomLabel(fieldMap, row.key)} ${row.count}`)
                .join(' · ')}
            </p>
          ) : score !== null ? (
            <p className="tactic-muted">没有记录症状。</p>
          ) : null}
          {items.length ? (
            <ul className="tactic-pick-notes">
              {items.map((item, index) => (
                <li key={`${item.label ?? index}-${index}`}>
                  <span>{item.label || `第 ${index + 1} 条`}</span>
                  <span>
                    {(Array.isArray(item.effects) ? item.effects : [])
                      .map((value) => symptomLabel(fieldMap, value))
                      .join('、') || '—'}
                  </span>
                </li>
              ))}
            </ul>
          ) : null}
        </>
      );
    }
    case 'metric':
    default: {
      const metricResult = result as {
        value?: unknown;
        n?: number | null;
      };
      const n = typeof metricResult.n === 'number' ? metricResult.n : null;
      return (
        <p className="tactic-value">
          {formatMetricBlockValue(metricResult.value, block.format)}
          {block.show_n !== false && n !== null ? (
            <span className="tactic-sample">n={n}</span>
          ) : null}
        </p>
      );
    }
  }
}

