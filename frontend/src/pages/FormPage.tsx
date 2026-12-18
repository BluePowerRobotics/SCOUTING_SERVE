import { useCallback, useEffect, useMemo, useRef, useState, type FormEvent } from 'react';
import { Link } from 'react-router-dom';
import {
  ApiError,
  createResponse,
  dryRunEditorForm,
  getScheduleMatches,
  getResponses,
  getTeams,
  patchResponse,
  patchTeam,
  uploadImages,
} from '../api/client';
import type {
  EditorDryRunResponse,
  FieldDef,
  FieldNotes,
  FormDef,
  FormImages,
  FormValues,
  PathValue,
  RawResponseItem,
  SubmitPayload,
  SubmitResponse,
  Team,
} from '../api/types';
import { FieldExtras } from '../components/FieldExtras';
import { FieldRenderer, countImages } from '../components/FieldRenderer';
import { MemberPicker } from '../components/MemberPicker';
import { PageShell } from '../components/PageShell';
import { ErrorBlock, LoadingBlock } from '../components/StateBlocks';
import { TeamPicker } from '../components/TeamPicker';
import { useForms } from '../state/forms';
import { useMember } from '../state/member';
import { useMembers } from '../state/members';
import {
  buildFieldNotes,
  buildPayload,
  checkNumber,
  DEFAULT_MORE_GROUP_LABEL,
  DEFAULT_OTHER_GROUP_LABEL,
  isFieldVisible,
  isHiddenByLinkage,
  normalizeDotsValue,
  normalizePathValue,
  payloadToValues,
  resolveSections,
  sectionKeyOf,
  toUserMessage,
  visibleFields,
  type FormSectionLike,
} from '../lib/fields';
import {
  applyDraft,
  clearDraft,
  formatDraftTime,
  loadDraftResult,
  makeDraftKey,
  saveDraft,
  type LoadedDraft,
} from '../lib/draft';

/** 契约 §10.8 / D-124：只有两张表单，`direct` 已删除（提交它会 400 unknown_form_type）。 */
export type FormType = 'on_field' | 'off_field';

const FORM_FALLBACK_LABEL: Record<FormType, string> = {
  on_field: '赛中观察',
  off_field: '赛前观察',
};

const MATCH_LABEL_STORAGE = 'scouting.match_label.v1';

/**
 * D-140：现场一句话（`summary`）固定排在表单最末尾 —— 「更多」之后、提交按钮之前，
 * 不跟着分区的折叠组藏起来。这是**唯一**一个按 key 收尾的例外（决策点名要置尾），
 * 不是字段清单：配置里没有这一题时什么也不渲染，其余题目顺序一律以服务器配置为准。
 */
const TRAILING_FIELD_KEYS = new Set(['summary']);

function readLastMatchLabel(): string {
  try {
    return window.localStorage.getItem(MATCH_LABEL_STORAGE) ?? '';
  } catch {
    return '';
  }
}

function saveLastMatchLabel(label: string) {
  try {
    window.localStorage.setItem(MATCH_LABEL_STORAGE, label);
  } catch {
    // 忽略：localStorage 不可用时不影响提交
  }
}

/** 档案「最后更新」时间：ISO 串 → 本地「MM-DD HH:MM」。 */
function formatUpdatedAt(value: string): string {
  if (!value) return '';
  const parsed = new Date(value);
  if (Number.isNaN(parsed.getTime())) return value;
  return parsed.toLocaleString('zh-CN', {
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
  });
}

/** 赛中观察的「当前场次」：本场结束 = 下一场开始前 10 秒（与后端 repo.next_own_match 同一规则）。 */
const MATCH_END_BUFFER_MS = 10_000;
const DEFAULT_MATCH_MINUTES_MS = 6 * 60 * 1000;
const CUSTOM_MATCH_OPTION = '__custom__';

interface ScheduleMatch {
  match_label: string;
  match_no?: number | null;
  scheduled_at?: string | null;
  status?: string | null;
  /** D-145：一场固定四支队，赛程里带回来做「队号 ↔ 场次」联动。 */
  red_1?: string | null;
  red_2?: string | null;
  blue_1?: string | null;
  blue_2?: string | null;
}

/** D-145：这场赛填了队号的四个位置（空位是预选赛常态，不算错）。 */
function matchSlotKeys(item: ScheduleMatch | undefined): string[] {
  if (!item) return [];
  return [item.red_1, item.red_2, item.blue_1, item.blue_2].filter(
    (key): key is string => typeof key === 'string' && key.trim() !== '',
  );
}

/** 把「红1 19725 · 蓝1 20001」拼给提示语用；空位显示「空」，方便队员核对整场阵容。 */
function describeMatchLineup(item: ScheduleMatch): string {
  const slots: Array<[string, string | null | undefined]> = [
    ['红1', item.red_1],
    ['红2', item.red_2],
    ['蓝1', item.blue_1],
    ['蓝2', item.blue_2],
  ];
  return slots
    .map(([slot, key]) => `${slot} ${typeof key === 'string' && key.trim() ? key : '空'}`)
    .join(' · ');
}

function pickCurrentMatch(matches: ScheduleMatch[]): ScheduleMatch | null {
  const now = Date.now();
  const timed = matches
    .map((match) => ({
      match,
      start: match.scheduled_at ? Date.parse(match.scheduled_at) : Number.NaN,
    }))
    .filter((entry) => Number.isFinite(entry.start))
    .sort((left, right) => left.start - right.start);
  for (let index = 0; index < timed.length; index += 1) {
    const { match, start } = timed[index];
    const nextStart = index + 1 < timed.length ? timed[index + 1].start : Number.NaN;
    const end = Number.isFinite(nextStart)
      ? nextStart - MATCH_END_BUFFER_MS
      : start + DEFAULT_MATCH_MINUTES_MS;
    if (now >= start && now < end) return match;
  }
  return timed.find((entry) => entry.start > now)?.match ?? null;
}

function formatMatchOption(item: ScheduleMatch, currentLabel?: string): string {
  let time = '';
  if (item.scheduled_at) {
    const parsed = new Date(item.scheduled_at);
    if (!Number.isNaN(parsed.getTime())) {
      time = parsed.toLocaleTimeString('zh-CN', { hour: '2-digit', minute: '2-digit' });
    }
  }
  const state =
    item.status === 'done' ? '已结束' : item.status === 'cancelled' ? '已取消' : '';
  const now = item.match_label === currentLabel ? '进行中' : '';
  const tags = [state, now].filter(Boolean).join('·');
  return [item.match_label, time, tags ? `（${tags}）` : ''].filter(Boolean).join(' ');
}

const LAST_TEAM_PREFIX = 'scouting.last_team.v1';

function lastTeamStorageKey(formType: FormType, member: string): string {
  return `${LAST_TEAM_PREFIX}:${formType}:${member.trim()}`;
}

/**
 * 刷新后草稿 key 里的队号必须还在，否则恢复时根本找不到对应草稿。
 * 因此记住当前这张表最后一次选的队（按 表单+填表人 隔离）。
 */
function readLastTeam(formType: FormType, member: string): string {
  if (!member.trim()) return '';
  try {
    const stored = window.localStorage.getItem(lastTeamStorageKey(formType, member)) ?? '';
    return /^\d{4,5}$/.test(stored) ? stored : '';
  } catch {
    return '';
  }
}

function saveLastTeam(formType: FormType, member: string, teamKey: string) {
  if (!member.trim()) return;
  try {
    const storageKey = lastTeamStorageKey(formType, member);
    const trimmed = teamKey.trim();
    if (/^\d{4,5}$/.test(trimmed)) window.localStorage.setItem(storageKey, trimmed);
    else if (!trimmed) window.localStorage.removeItem(storageKey);
  } catch {
    // 忽略：localStorage 不可用不影响填表
  }
}

function scrollToTop() {
  window.scrollTo({ top: 0, behavior: 'smooth' });
}

function pickLatest(items: RawResponseItem[]): RawResponseItem | undefined {
  if (items.length === 0) return undefined;
  return [...items].sort((a, b) => {
    const left = String(a.updated_at ?? a.created_at ?? '');
    const right = String(b.updated_at ?? b.created_at ?? '');
    return right.localeCompare(left);
  })[0];
}

/** §10.9：`field_notes` 是独立一列（`{"字段key":"补充文字"}`），可能缺、也可能是 null。 */
function pickServerFieldNotes(item: RawResponseItem | undefined): FieldNotes {
  const raw = item?.field_notes;
  const out: FieldNotes = {};
  if (!raw || typeof raw !== 'object') return out;
  for (const [key, value] of Object.entries(raw)) {
    if (typeof value === 'string' && value.trim() !== '') out[key] = value;
  }
  return out;
}

/**
 * 编辑器预览（/editor/preview/:formType）传给 FormPage 的信息：
 * - formDef：已发布表单（表单级元数据只读沿用已发布版本，fields 换成草稿或已发布 fields）；
 * - fields：当前预览用的原始 fields（本地编辑草稿优先，无草稿用已发布版本）；
 * - source：给顶部横幅区分「本地编辑草稿（尚未同步）」与「已发布版本」。
 */
export interface FormPreviewInfo {
  formDef: FormDef;
  fields: FieldDef[];
  source: 'draft' | 'published';
}

interface FormPageProps {
  formType: FormType;
  preview?: FormPreviewInfo;
}

type UploadPhase = 'idle' | 'uploading' | 'done' | 'failed';

/** 预览模式的测试提交（dry-run）结果；valid=false 时不清空所填内容。 */
interface DryRunState {
  status: 'loading' | 'ok' | 'error';
  result?: EditorDryRunResponse;
  error?: string;
  errors?: string[];
}

interface SuccessInfo {
  id: number;
  mode: 'created' | 'updated';
  pendingMedia: boolean;
  filesCount: number;
}

interface PrefillInfo {
  submitter: string;
  at: string;
}

export function FormPage({ formType, preview }: FormPageProps) {
  const isPreview = Boolean(preview);
  const { member, setMember } = useMember();
  const { data: formsData, loading: formsLoading, error: formsError, reload: reloadForms } = useForms();
  const {
    members,
    loading: membersLoading,
    error: membersError,
    reload: reloadMembers,
  } = useMembers();

  const [formError, setFormError] = useState('');
  const [values, setValues] = useState<FormValues>({});
  const [images, setImages] = useState<FormImages>({});
  const [teamKey, setTeamKey] = useState(() => readLastTeam(formType, member));
  const [matchLabel, setMatchLabel] = useState(readLastMatchLabel);

  // 草稿：只有用户真的改过题才自动存，服务器回填的旧档案不算「未提交草稿」
  const [dirty, setDirty] = useState(false);
  const [draftNotice, setDraftNotice] = useState<LoadedDraft | null>(null);
  // 表单已更新：草稿 formSig 与当前 fields 不一致（或旧草稿没有 formSig）→ 草稿已删除，提示重填
  const [draftStaleNotice, setDraftStaleNotice] = useState(false);
  const draftRestoredRef = useRef('');
  // 用户真实碰过的题（含清空动作）：只用于判断「清空」意图，不能拿服务器回填值来猜
  const touchedRef = useRef<Set<string>>(new Set());
  const [matchItems, setMatchItems] = useState<ScheduleMatch[]>([]);
  const [matchMode, setMatchMode] = useState<'select' | 'custom'>('select');
  /* 桌面端队号/场次卡默认吸顶；收起来后连同吸顶一起取消，把半屏还给答题区（D-154）。 */
  const [metaCollapsed, setMetaCollapsed] = useState(false);

  const [teams, setTeams] = useState<Team[]>([]);
  const [teamsLoading, setTeamsLoading] = useState(true);
  const [teamsError, setTeamsError] = useState<string | null>(null);
  const [teamsNonce, setTeamsNonce] = useState(0);

  const [editingId, setEditingId] = useState<number | null>(null);
  const [prefillInfo, setPrefillInfo] = useState<PrefillInfo | null>(null);
  const [prefillState, setPrefillState] = useState<'idle' | 'loading' | 'loaded' | 'none' | 'error'>('idle');
  const prefillSeq = useRef(0);

  const [submitting, setSubmitting] = useState(false);
  const [cooldown, setCooldown] = useState(0);
  const cooldownTimer = useRef<number | undefined>(undefined);

  const [success, setSuccess] = useState<SuccessInfo | null>(null);
  const [uploadPhase, setUploadPhase] = useState<UploadPhase>('idle');
  const [uploadError, setUploadError] = useState('');
  const [uploadedCount, setUploadedCount] = useState(0);
  const filesForUpload = useRef<File[]>([]);
  // 预览模式的测试提交结果（dry-run；绝不写库、不上传图片）
  const [dryRun, setDryRun] = useState<DryRunState | null>(null);

  // F-08：折叠状态只活在当前填写页，不写 localStorage；换表单/再填一队都回到收起。
  // 键 = 分区 key（没有分区时是 'default'）；D-161 后 on_field 不再分区，键恒为 'default'。
  const [moreOpen, setMoreOpen] = useState<Record<string, boolean>>({});
  // D-125 → D-161：分区折叠状态；缺省「第一区展开、其余收起」（on_field 只有一区，恒展开）。
  const [openSections, setOpenSections] = useState<Record<string, boolean>>({});
  // D-139：每题「+」补充文字，单独一列，**不进 payload**
  const [fieldNotes, setFieldNotes] = useState<FieldNotes>({});
  // 载入时已有补充的 key：编辑态清空后要给服务端发 null 才算删掉（PATCH 是浅合并）
  const noteBaselineRef = useRef<Set<string>>(new Set());

  // 预览模式用传入的已发布表单 + 草稿/已发布 fields；普通页面用服务器缓存
  const formDef = preview ? preview.formDef : (formsData?.forms?.[formType] ?? null);
  // 原始 fields（含 visible:false）：本地草稿签名与热更新签名都按它计算，保证两处口径一致
  const sourceFields = useMemo(
    () => (preview ? preview.fields : (formDef?.fields ?? [])),
    [preview, formDef],
  );
  const fields = useMemo(() => visibleFields(sourceFields), [sourceFields]);
  const fieldsByKey = useMemo(
    () => new Map(fields.map((field) => [field.key, field] as const)),
    [fields],
  );
  // D-118：被父题 extras 引用的字段挂在该题下方，不再进顶层必看/更多区
  const extraKeys = useMemo(() => {
    const keys = new Set<string>();
    for (const field of fields) {
      for (const key of field.extras ?? []) keys.add(key);
    }
    return keys;
  }, [fields]);
  const topFields = useMemo(
    () => fields.filter((field) => !extraKeys.has(field.key)),
    [fields, extraKeys],
  );
  // 分区（docs/03 §10.1）：配置没写 `sections` 时 resolveSections 退化成单区，页面照旧能填。
  const sections = useMemo(() => resolveSections(formDef?.sections), [formDef]);
  // 「一句话」固定放表单最末尾（D-140：在「更多」之后、提交按钮之前）。
  // 这是显示顺序上的收尾位，不是字段清单：配置里没有这一题就什么也不渲染。
  const bodyFields = useMemo(
    () => topFields.filter((field) => !TRAILING_FIELD_KEYS.has(field.key)),
    [topFields],
  );
  const trailingFields = useMemo(
    () => topFields.filter((field) => TRAILING_FIELD_KEYS.has(field.key)),
    [topFields],
  );
  const sectionGroups = useMemo(
    () =>
      sections.map((section, index) => {
        const own = bodyFields.filter((field) => sectionKeyOf(field, sections) === section.key);
        return {
          section,
          index,
          all: own,
          // 口径（docs/03 §10.1 / D-122）：**显式 `core:false` 才收进「更多」组**；
          // `core:true` 与没写 `core` 的题都算核心题常显。
          // 赛前观察（off_field）整份档案没有 `core` 键，若按「缺省即更多」会把整页折叠起来，
          // 所以这里用「显式 false」判定，单区无 core 的表单也就自然平铺。
          core: own.filter((field) => field.core !== false),
          more: own.filter((field) => field.core === false),
        };
      }),
    [bodyFields, sections],
  );
  const coreFields = useMemo(
    () => sectionGroups.flatMap((group) => group.core),
    [sectionGroups],
  );
  const hasCore = coreFields.length > 0;
  const moreGroupLabel =
    typeof formDef?.more_group_label === 'string' && formDef.more_group_label.trim()
      ? formDef.more_group_label.trim()
      : DEFAULT_MORE_GROUP_LABEL;
  const otherGroupLabel =
    typeof formDef?.other_group_label === 'string' && formDef.other_group_label.trim()
      ? formDef.other_group_label.trim()
      : DEFAULT_OTHER_GROUP_LABEL;
  // 顶部进度条只算 core 题（docs/14 §5.1）：联动隐藏的题不计入
  const coreAnswered = useMemo(() => {
    if (coreFields.length === 0) return 0;
    const answered = buildPayload(coreFields, values);
    return coreFields.filter((field) => field.key in answered).length;
  }, [coreFields, values]);
  const draftKey = useMemo(
    () =>
      member.trim() && /^\d{4,5}$/.test(teamKey.trim())
        ? makeDraftKey(formType, teamKey, member)
        : '',
    [formType, teamKey, member],
  );

  /* 当前场次：所有 Hook 必须放在任何提前 return 之前（React #310）。 */
  const currentMatch = useMemo(() => pickCurrentMatch(matchItems), [matchItems]);

  /* ---------------- 队号 ↔ 场次联动（D-145） ----------------
   * 每场固定四支队、每队固定几场：填了队号就只列它打的场，选到场次就只列这场四支队；
   * 提交前再拦一次（服务端同样校验），从两头堵住「幽灵比赛」。
   * 赛程没导入 / 这场位置全空时不做任何过滤，保住降级路径。
   */
  const matchLinkage = useMemo(() => {
    const teamMatches = new Map<string, string[]>();
    let matchesWithLineup = 0;
    for (const item of matchItems) {
      const slots = matchSlotKeys(item);
      if (slots.length > 0) matchesWithLineup += 1;
      for (const key of slots) {
        const list = teamMatches.get(key) ?? [];
        if (!list.includes(item.match_label)) list.push(item.match_label);
        teamMatches.set(key, list);
      }
    }
    const trimmedTeam = teamKey.trim();
    const team = /^\d{4,5}$/.test(trimmedTeam) ? trimmedTeam : '';
    const teamLabels = team ? (teamMatches.get(team) ?? []) : [];
    const picked = matchItems.find((item) => item.match_label === matchLabel);
    const pickedSlots = matchSlotKeys(picked);
    return {
      scheduleHasLineup: matchesWithLineup > 0,
      team,
      teamLabels,
      picked,
      pickedSlots,
      // 队号已定 → 场次下拉只留它打的场（战术组/手输场次单独处理）
      visibleMatches:
        team && teamLabels.length > 0
          ? matchItems.filter((item) => teamLabels.includes(item.match_label))
          : matchItems,
      teamOutsideMatch: Boolean(team) && pickedSlots.length > 0 && !pickedSlots.includes(team),
      matchOutsideTeam:
        Boolean(team) && teamLabels.length > 0 && Boolean(picked) && !teamLabels.includes(matchLabel),
    };
  }, [matchItems, matchLabel, teamKey]);

  /* 场次定了就只给这场四支队；位置空的（数据没同步）仍回退到全量名单。 */
  const teamsForPicker = useMemo(() => {
    if (formType !== 'on_field' || matchLinkage.pickedSlots.length === 0) return teams;
    const byKey = new Map(teams.map((team) => [team.team_key, team]));
    return matchLinkage.pickedSlots.map(
      (key): Team =>
        byKey.get(key) ?? {
          team_key: key,
          team_name: null,
          is_ally: null,
          is_rival: null,
          note: null,
        },
    );
  }, [formType, matchLinkage.pickedSlots, teams]);

  /* ---------------- 队伍名单（加载失败退化为手输） ---------------- */
  useEffect(() => {
    let alive = true;
    setTeamsLoading(true);
    setTeamsError(null);
    getTeams(undefined, 500)
      .then((response) => {
        if (!alive) return;
        const items = Array.isArray(response?.items) ? response.items : [];
        setTeams(items.filter((team): team is Team => Boolean(team && typeof team.team_key === 'string')));
      })
      .catch((error) => {
        if (!alive) return;
        setTeams([]);
        setTeamsError(`队伍名单加载失败：${toUserMessage(error)}`);
      })
      .finally(() => {
        if (alive) setTeamsLoading(false);
      });
    return () => {
      alive = false;
    };
  }, [teamsNonce]);

  /* ---------------- 场次选择：读赛程，默认勾当前场次；15 秒刷新让「进行中」跟上推进 ---------------- */
  useEffect(() => {
    if (formType !== 'on_field') return;
    let alive = true;
    const load = () => {
      getScheduleMatches()
        .then((items) => {
          if (!alive) return;
          setMatchItems(items);
          setMatchLabel((previous) => {
            const valid =
              previous === '战术组' || items.some((item) => item.match_label === previous);
            if (previous && valid) return previous;
            return pickCurrentMatch(items)?.match_label ?? '';
          });
        })
        .catch(() => {
          // 拉不到就保留上一次结果；首次失败则为空，退回手输
        });
    };
    load();
    const timer = window.setInterval(load, 15_000);
    return () => {
      alive = false;
      window.clearInterval(timer);
    };
  }, [formType]);

  /* 草稿可能恢复一个已不存在的旧场次名：赛程到位后纠正回当前场次 */
  useEffect(() => {
    if (formType !== 'on_field' || matchMode !== 'select') return;
    if (!matchLabel || matchLabel === '战术组') return;
    if (matchItems.length === 0) return;
    if (matchItems.some((item) => item.match_label === matchLabel)) return;
    setMatchLabel(pickCurrentMatch(matchItems)?.match_label ?? '');
  }, [formType, matchItems, matchLabel, matchMode]);

  /* D-145：先填了队号、当前场次又不是这支队打的 → 自动落到它打过的场（优先当前/最近一场） */
  useEffect(() => {
    if (formType !== 'on_field' || matchMode !== 'select') return;
    if (!matchLinkage.team || matchLinkage.teamLabels.length === 0) return;
    if (!matchLabel || matchLabel === '战术组') return;
    if (matchLinkage.teamLabels.includes(matchLabel)) return;
    const candidates = matchItems.filter((item) =>
      matchLinkage.teamLabels.includes(item.match_label),
    );
    if (candidates.length === 0) return;
    setMatchLabel(pickCurrentMatch(candidates)?.match_label ?? candidates[0].match_label);
  }, [formType, matchMode, matchItems, matchLabel, matchLinkage]);

  /* ---------------- 赛前观察：打开即载入前人档案（D-044 / D-074） ---------------- */
  useEffect(() => {
    // 预览模式不读服务器旧档案、不叠加队员草稿：只做填写测试（体验与队员端一致）
    if (isPreview) return;
    if (formType !== 'off_field') return;
    if (!/^\d{4,5}$/.test(teamKey)) {
      setEditingId(null);
      setPrefillInfo(null);
      setPrefillState('idle');
      setFieldNotes({});
      noteBaselineRef.current = new Set();
      return;
    }
    // 等表单配置加载完再读旧档案；否则 fields=[] 会把本地草稿误判为空并删掉
    if (fields.length === 0) return;
    const seq = ++prefillSeq.current;
    setPrefillState('loading');
    setEditingId(null);
    setPrefillInfo(null);
    setValues({});
    setImages({});
    setFieldNotes({});
    noteBaselineRef.current = new Set();

    getResponses({ mode: 'current_profile', form_type: 'off_field', team_key: teamKey, limit: 1 })
      .then((response) => {
        if (seq !== prefillSeq.current) return;
        const items = Array.isArray(response?.items) ? (response.items as RawResponseItem[]) : [];
        const item = pickLatest(items);
        const payload = item?.payload;
        if (item && payload && typeof payload === 'object') {
          // 本地未提交草稿是「叠加」在服务器旧档案上的：服务器字段全保留，
          // 草稿只覆盖自己真实存在的 key；这样编辑态提交不会把队友填的字段 null 掉。
          const fromServer = payloadToValues(fields, payload);
          const draftResult = loadDraftResult(formType, teamKey, member, sourceFields);
          if (draftResult.stale) setDraftStaleNotice(true);
          const localDraft = draftResult.draft;
          setValues(localDraft ? applyDraft(fromServer, localDraft) : fromServer);
          // D-139：补充文字同样是「服务器档案 + 本地草稿叠加」，基线记下服务器已有的 key，
          // 用户清空后要发 null 才算删掉（PATCH 是浅合并）。
          const serverNotes = pickServerFieldNotes(item);
          noteBaselineRef.current = new Set(Object.keys(serverNotes));
          setFieldNotes(localDraft ? { ...serverNotes, ...localDraft.fieldNotes } : serverNotes);
          setEditingId(typeof item.id === 'number' ? item.id : null);
          if (localDraft) {
            // 草稿里的 cleared 是用户上一轮真实清空过的题，恢复后继续保留这个意图。
            touchedRef.current = new Set(localDraft.cleared);
            setPrefillInfo(null);
          } else {
            // 服务器回填值不是用户碰过的题，不能据此记 cleared。
            touchedRef.current.clear();
            setPrefillInfo({
              submitter: String(item.submitter ?? item.submitter_name ?? '队友'),
              at: String(item.updated_at ?? item.created_at ?? ''),
            });
          }
          setPrefillState('loaded');
        } else {
          setEditingId(null);
          setPrefillInfo(null);
          setPrefillState('none');
        }
      })
      .catch(() => {
        if (seq !== prefillSeq.current) return;
        // 读旧档案失败不能挡住填表：退化为新建一条
        setEditingId(null);
        setPrefillInfo(null);
        setPrefillState('error');
      });
  }, [formType, teamKey, fields, sourceFields, member, isPreview]);

  useEffect(() => {
    return () => window.clearInterval(cooldownTimer.current);
  }, []);

  // 换一张表单（含从首页再次进场）时：折叠区回到收起、队号取回该表最后一次选择、草稿状态清空
  useEffect(() => {
    setMoreOpen({});
    setOpenSections({});
    setTeamKey(readLastTeam(formType, member));
    setValues({});
    setImages({});
    setFieldNotes({});
    noteBaselineRef.current = new Set();
    setEditingId(null);
    setPrefillInfo(null);
    setPrefillState('idle');
    setDraftNotice(null);
    setDirty(false);
    draftRestoredRef.current = '';
    touchedRef.current = new Set();
    setDraftStaleNotice(false);
    setDryRun(null);
  }, [formType]);

  /* ---------------- 本地草稿：恢复 ---------------- */
  useEffect(() => {
    // 预览模式不读/不写队员本地草稿（预览只验证草稿 fields 的填写体验）
    if (isPreview) return;
    if (!formDef || fields.length === 0 || !draftKey || success) {
      if (!draftKey || success) setDraftNotice(null);
      return;
    }
    // 同一个 key 只在本次进入时恢复一次；用户点「继续填写」后不再弹
    if (draftRestoredRef.current === draftKey) return;
    draftRestoredRef.current = draftKey;

    // 草稿 formSig 与当前该表 fields 不一致（或旧草稿没有 formSig）→ 草稿已删除并提示重填
    const draftResult = loadDraftResult(formType, teamKey, member, sourceFields);
    if (draftResult.stale) setDraftStaleNotice(true);
    const draft = draftResult.draft;
    if (!draft) {
      setDraftNotice(null);
      return;
    }
    // 同样只叠加，不整体覆盖：面板可能已经载入了服务器档案。
    setValues((current) => applyDraft(current, draft));
    // D-139：补充文字也跟着草稿恢复，否则「写了补充但没提交」会静默丢字。
    if (Object.keys(draft.fieldNotes).length > 0) {
      setFieldNotes((current) => ({ ...current, ...draft.fieldNotes }));
    }
    // 草稿里 cleared 的题是用户真实清空过的，后续保存要继续带上。
    touchedRef.current = new Set(draft.cleared);
    setDirty(false);
    setFormError('');
    if (draft.matchLabel) setMatchLabel(draft.matchLabel);
    setDraftNotice(draft);
  }, [formDef, fields, sourceFields, draftKey, formType, teamKey, member, success, isPreview]);

  /* ---------------- 本地草稿：防抖 800ms 自动保存 ---------------- */
  useEffect(() => {
    if (isPreview) return;
    if (!formDef || fields.length === 0 || !draftKey || success || !dirty) return;
    const timer = window.setTimeout(() => {
      const saved = saveDraft(
        formType,
        teamKey,
        member,
        sourceFields,
        values,
        matchLabel,
        touchedRef.current,
        fieldNotes,
      );
      if (saved) setDirty(false);
    }, 800);
    return () => window.clearTimeout(timer);
  }, [
    draftKey,
    dirty,
    fieldNotes,
    sourceFields,
    formDef,
    formType,
    matchLabel,
    member,
    success,
    teamKey,
    values,
    isPreview,
  ]);

  const startCooldown = useCallback(() => {
    setCooldown(8);
    window.clearInterval(cooldownTimer.current);
    cooldownTimer.current = window.setInterval(() => {
      setCooldown((previous) => {
        if (previous <= 1) {
          window.clearInterval(cooldownTimer.current);
          return 0;
        }
        return previous - 1;
      });
    }, 1000);
  }, []);

  const setValue = useCallback(
    (key: string, value: FormValues[string]) => {
      // 忽略「空 → 空」的重复回调：数字滚轮挂载时浏览器 scroll-snap 会触发一次 scroll，
      // 110ms 后 commitIndex(0) 调 onChange(undefined)；若照单全收，会把所有数字题记成
      // 「用户清空过」，自动保存写出带 cleared 的幽灵草稿（2026-12-18 无头验证发现：
      // 表单已更新删除旧草稿后，这条幽灵草稿又把记录写了回来）。
      if (value === undefined && values[key] === undefined) return;
      // 只要控件回调发生，无论最终值是否为空，都算「用户碰过」。
      touchedRef.current.add(key);
      setValues((previous) => {
        const next = { ...previous };
        if (value === undefined) delete next[key];
        else next[key] = value;
        return next;
      });
      setDirty(true);
    },
    [values],
  );

  const setFieldImages = useCallback(
    (key: string, files: File[]) => {
      // 预览模式不实际上传照片：不接收图片文件（payload 也不含图片）
      if (isPreview) return;
      setImages((previous) => ({ ...previous, [key]: files }));
    },
    [isPreview],
  );

  /**
   * path_list 预设的 fills：只填空着的题，绝不覆盖已经填过的答案。
   * 预设点一下只是「帮你填」，所以：
   * - 值已存在（数字 0 也算已填、false 也算已填）→ 跳过；
   * - 不写 touchedRef：用户随后还能自由改这两题；
   * - 不改变 payload 形状，预设本身不产生任何新字段。
   */
  const applyPresetFills = useCallback(
    (fills: Record<string, boolean | number> | undefined) => {
      if (!fills) return;
      // 函数式更新：选预设时 PathListField 刚把路线写进同一批状态，
      // 用闭包里的 values 会把它覆盖掉（2026-12-13 无头验证发现）。
      setValues((previous) => {
        const next: FormValues = { ...previous };
        for (const [key, value] of Object.entries(fills)) {
          const current = next[key];
          const empty =
            current === undefined || current === null || current === '' ||
            (Array.isArray(current) && current.length === 0);
          if (!empty) continue;
          next[key] = value;
        }
        return next;
      });
      setDirty(true);
    },
    [],
  );

  // D-139：每题「+」补充文字。写进独立的 `field_notes`，**不进 payload**。
  const setFieldNote = useCallback((key: string, text: string) => {
    setFieldNotes((previous) => {
      const next = { ...previous };
      if (text.trim() === '') delete next[key];
      else next[key] = text;
      return next;
    });
    setDirty(true);
  }, []);

  const numberWarnings = useMemo(
    () =>
      fields.filter(
        (field) => field.type === 'number' && checkNumber(field, values[field.key]).outOfRange,
      ).length,
    [fields, values],
  );

  const validate = useCallback((): string | null => {
    if (!member.trim()) return '先在上面选你的名字，才能提交。';
    const team = teamKey.trim();
    if (!/^\d{4,5}$/.test(team)) return '队号必须是 4–5 位数字：请从列表选，或手动输入。';
    if (formType === 'on_field' && !matchLabel.trim()) {
      return '赛中观察必须填场次名（例如「Q3」「练习赛2」「战术组」）。';
    }
    // D-145：队号必须真在这场里 —— 服务端会再拦一次，这里先给即时反馈，省一次往返
    if (formType === 'on_field' && matchLabel.trim() && matchLabel.trim() !== '战术组') {
      const picked = matchItems.find((item) => item.match_label === matchLabel.trim());
      const slots = matchSlotKeys(picked);
      if (picked && slots.length > 0 && !slots.includes(team)) {
        return `场次「${picked.match_label}」没有队号 ${team}：这场是 ${describeMatchLineup(picked)}。请核对队号或场次。`;
      }
    }

    for (const field of fields) {
      // 联动隐藏的题（docs/03 §10.1 hidden_when）：不校验、不提交，用户看不到就不该被拦
      if (isHiddenByLinkage(field, values)) continue;
      // 照片不强制（docs/03 §10.1 / D-144）：图片走独立上传端点、不在 payload 里，
      // 所以哪怕配置写了 required 也不能按 payload 判空，否则永远提交不上去。
      if (field.required && field.type !== 'image') {
        const built = buildPayload([field], values);
        if (!(field.key in built)) return `「${field.label}」是必填项。`;
      }
      if (field.type === 'number') {
        const check = checkNumber(field, values[field.key]);
        if (check.invalid) return `「${field.label}」只能填数字，或留空表示未观察。`;
        if (check.negative) return `「${field.label}」不能填负数。`;
      }
      if (field.type === 'text' && typeof values[field.key] === 'string' && field.max_length) {
        if ((values[field.key] as string).length > field.max_length) {
          return `「${field.label}」超过 ${field.max_length} 字，请删减。`;
        }
      }
      if (field.type === 'path_list') {
        const paths = normalizePathValue(values[field.key]);
        // 几何上限（D-155 / D-138）：自动路径 1 条 × 20 点、手动路径 5 条 × 5 点，值来自配置
        const maxPoints = field.max_points_per_path ?? 20;
        if (paths.some((path) => path.points.length > maxPoints)) {
          return `「${field.label}」每条路径最多 ${maxPoints} 个点。`;
        }
        const maxPaths = field.allow_multiple_paths === false ? 1 : (field.max_paths ?? 5);
        const drawn = paths.filter((path) => path.points.length > 0).length;
        if (drawn > maxPaths) {
          return maxPaths === 1
            ? `「${field.label}」本表只填 1 条路线，当前有 ${drawn} 条：请点「清空本路径」后重新画。`
            : `「${field.label}」最多 ${maxPaths} 条路径。`;
        }
      }
      if (field.type === 'tap_dots') {
        const dots = normalizeDotsValue(values[field.key]);
        const maxPoints = field.max_points ?? 10;
        if (dots.points.length > maxPoints) return `「${field.label}」最多 ${maxPoints} 个点。`;
      }
    }

    const totalImages = countImages(images);
    if (totalImages > 5) return '图片累计最多 5 张（契约 §5），请先删几张再提交。';
    const oversize = Object.values(images)
      .flat()
      .find((file) => file.size > 10 * 1024 * 1024);
    if (oversize) return `「${oversize.name}」超过 10MB，请压缩或重拍后再传。`;

    return null;
  }, [member, teamKey, formType, matchLabel, matchItems, fields, values, images]);

  const runUpload = useCallback(async (id: number, files: File[]) => {
    if (files.length === 0) return;
    setUploadPhase('uploading');
    setUploadError('');
    try {
      const result = await uploadImages(id, files);
      setUploadedCount(result?.uploaded?.length ?? files.length);
      setUploadPhase('done');
    } catch (error) {
      setUploadPhase('failed');
      setUploadError(toUserMessage(error));
    }
  }, []);

  const handleTeamChange = (next: string) => {    // 切队前先把当前队的未保存改动落盘，避免 800ms 内切走丢数据
    if (!isPreview && dirty && draftKey) {
      saveDraft(
        formType,
        teamKey,
        member,
        sourceFields,
        values,
        matchLabel,
        touchedRef.current,
        fieldNotes,
      );
    }
    // 从一个已选队切到另一队：清掉上一队的内容，避免把 A 队答案存进 B 队草稿。
    // 第一次选队（此前还没队号）则保留用户在选队前已经填的内容。
    const firstSelection = !/^\d{4,5}$/.test(teamKey.trim());
    const keepContent =
      firstSelection && (Object.keys(values).length > 0 || matchLabel.trim() !== '');
    if (!firstSelection) {
      setValues({});
      setImages({});
      setFieldNotes({});
      noteBaselineRef.current = new Set();
      setEditingId(null);
      setPrefillInfo(null);
      setPrefillState('idle');
      touchedRef.current = new Set();
    }
    setTeamKey(next);
    // 选队前已经填的内容现在才拿到 draft key，必须重新标脏让防抖保存落盘。
    setDirty(keepContent);
    setDraftNotice(null);
    setFormError('');
    saveLastTeam(formType, member, next);
  };

  const discardDraft = () => {
    if (!isPreview && draftNotice) clearDraft(formType, teamKey, member);
    setValues({});
    setFieldNotes({});
    touchedRef.current = new Set();
    setDirty(false);
    setDraftNotice(null);
    setFormError('');
  };

  const handleClearForm = () => {
    if (!window.confirm('确定清空这张表已填的内容和本地草稿吗？此操作不能撤销。')) return;
    if (!isPreview) clearDraft(formType, teamKey, member);
    setValues({});
    setImages({});
    setFieldNotes({});
    noteBaselineRef.current = new Set();
    setMatchLabel('');
    touchedRef.current = new Set();
    setDirty(false);
    setDraftNotice(null);
    setFormError('');
    setEditingId(null);
    setPrefillInfo(null);
    setPrefillState('idle');
    setUploadPhase('idle');
    setUploadError('');
    setUploadedCount(0);
    filesForUpload.current = [];
  };

  /**
   * D-122：赛前/赛中页都能就地标「对手 / 队友」，直接写 `team.is_rival` / `team.is_ally`
   * （复用 `PATCH /api/teams/{team_key}`）。标完把新值合进本地 teams，下拉里的后缀立刻跟着变。
   */
  const handleMarkTeam = async (
    key: string,
    patch: { is_rival?: boolean; is_ally?: boolean },
  ) => {
    const result = await patchTeam(key, patch);
    const updated = result?.team;
    setTeams((previous) =>
      previous.map((team) =>
        team.team_key === key
          ? {
              ...team,
              is_rival: updated?.is_rival ?? patch.is_rival ?? team.is_rival,
              is_ally: updated?.is_ally ?? patch.is_ally ?? team.is_ally,
            }
          : team,
      ),
    );
  };

  const handleSubmit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (submitting || cooldown > 0) return;

    const problem = validate();
    if (problem) {
      // 队号/场次没填时报错在吸顶卡里，收起了就当场展开，别让人对着错误找不到输入框（D-154）
      if (!member || !teamKey.trim() || (formType === 'on_field' && !matchLabel.trim())) {
        setMetaCollapsed(false);
      }
      setFormError(problem);
      scrollToTop();
      return;
    }

    // 预览模式（/editor/preview/:formType）：走 dry-run 校验，绝不调用真实答卷/上传接口
    if (preview) {
      setFormError('');
      const previewPayload = buildPayload(fields, values);
      const previewNotes = buildFieldNotes(fields, fieldNotes, values);
      setDryRun({ status: 'loading' });
      setSubmitting(true);
      try {
        const result = await dryRunEditorForm(formType, {
          fields: preview.fields,
          payload: previewPayload,
          field_notes: previewNotes,
        });
        setDryRun({ status: 'ok', result });
      } catch (error) {
        if (error instanceof ApiError) {
          const rawErrors = error.details && typeof error.details === 'object'
            ? (error.details as Record<string, unknown>).errors
            : undefined;
          const errorLines = Array.isArray(rawErrors)
            ? rawErrors.map((item) => String(item))
            : [];
          setDryRun({ status: 'error', error: error.message, errors: errorLines });
        } else {
          setDryRun({ status: 'error', error: toUserMessage(error), errors: [] });
        }
      } finally {
        setSubmitting(false);
        window.setTimeout(() => {
          document.getElementById('dry-run-result')?.scrollIntoView({
            behavior: 'smooth',
            block: 'start',
          });
        }, 0);
      }
      return;
    }

    // 赛前观察是「一队一份」：编辑态提交会合并进同一行。现场多人轮着填时，
    // 先提醒一次「你正在改谁的档案」，避免队友的记录被静默覆盖（D-112）。
    // 同一个人改自己上次填的档案不再弹窗，省一秒。
    if (formType === 'off_field' && editingId !== null && prefillInfo?.submitter !== member) {
      const who = prefillInfo?.submitter || '队友';
      const when = prefillInfo?.at ? formatUpdatedAt(prefillInfo.at) : '';
      const confirmed = window.confirm(
        `本队档案最后由 ${who}${when ? ` 于 ${when}` : ''} 更新。\n继续提交会覆盖同名字段（不会新建记录），确定吗？`,
      );
      if (!confirmed) return;
    }

    setFormError('');
    const payload = buildPayload(fields, values, {
      // 赛前观察编辑态：显式 null 把清空的题改回「未观察」（D-084）
      includeEmptyAsNull: formType === 'off_field' && editingId !== null,
    });
    // D-139：补充文字单独一列，**不进 payload**。空内容不发这个 key。
    const notes = buildFieldNotes(fields, fieldNotes, values);
    // PATCH 是浅合并：服务器上已有、这次被用户清空的补充必须显式发 null 才算删掉。
    // 但联动隐藏的题（hidden_when）既没渲染也没被清空，不能因为「这次没出现」就删服务器上的补充。
    const patchNotes: Record<string, string | null> = {};
    for (const key of noteBaselineRef.current) {
      if (key in notes) continue;
      const owner = fields.find((field) => field.key === key);
      if (owner && isHiddenByLinkage(owner, values)) continue;
      patchNotes[key] = null;
    }
    Object.assign(patchNotes, notes);
    const body: SubmitPayload = {
      form_type: formType,
      team_key: teamKey.trim(),
      submitter: member,
      payload,
    };
    if (formType === 'on_field') body.match_label = matchLabel.trim();
    if (Object.keys(notes).length > 0) body.field_notes = notes;

    const files = Object.values(images).flat();
    filesForUpload.current = files;
    setUploadedCount(0);
    setUploadPhase('idle');
    setUploadError('');
    setSubmitting(true);
    startCooldown();

    try {
      let result: SubmitResponse;
      let mode: 'created' | 'updated' = 'created';

      if (formType === 'off_field' && editingId !== null) {
        try {
          const patched = await patchResponse(editingId, {
            payload,
            edited_by: member,
            ...(Object.keys(patchNotes).length > 0 ? { field_notes: patchNotes } : {}),
          });
          result = { id: patched.id, saved: true };
          mode = 'updated';
        } catch (error) {
          // 后端还没实现 PATCH 时不要把人卡死：退化成新建（契约的 PATCH 能力仍优先）
          if (error instanceof ApiError && [404, 405, 501].includes(error.status)) {
            result = await createResponse(body);
            mode = 'created';
          } else {
            throw error;
          }
        }
      } else {
        result = await createResponse(body);
      }

      if (!result || typeof result.id !== 'number') {
        throw new ApiError('服务器没有返回记录号。请先去报告页确认有没有存上，再决定是否重填。', {
          code: 'BAD_RESPONSE',
          status: 200,
        });
      }

      if (formType === 'on_field' && matchLabel.trim()) saveLastMatchLabel(matchLabel.trim());
      // 提交成功立即清草稿；失败路径不走到这里，草稿原样保留
      if (!isPreview && draftKey) clearDraft(formType, teamKey, member);
      touchedRef.current = new Set();
      setDirty(false);
      setDraftNotice(null);
      setSuccess({
        id: result.id,
        mode,
        pendingMedia: Boolean(result.pending_media),
        filesCount: files.length,
      });
      scrollToTop();
      if (files.length > 0) await runUpload(result.id, files);
    } catch (error) {
      setFormError(toUserMessage(error));
      scrollToTop();
    } finally {
      setSubmitting(false);
    }
  };

  const startNextTeam = () => {
    setSuccess(null);
    setValues({});
    setImages({});
    setTeamKey('');
    saveLastTeam(formType, member, '');
    touchedRef.current = new Set();
    setDirty(false);
    setDraftNotice(null);
    draftRestoredRef.current = '';
    setEditingId(null);
    setPrefillInfo(null);
    setPrefillState('idle');
    setFormError('');
    setUploadPhase('idle');
    setUploadError('');
    setUploadedCount(0);
    setMoreOpen({});
    setOpenSections({});
    setFieldNotes({});
    noteBaselineRef.current = new Set();
    filesForUpload.current = [];
    scrollToTop();
  };

  const title = `${isPreview ? '预览 · ' : ''}${formDef?.label ?? FORM_FALLBACK_LABEL[formType]}`;

  /* ---------------- 先选名字（E-10） ---------------- */
  if (!member) {
    return (
      <PageShell title={title} subtitle="先选名字，再填表">
        <section className="card gate-card">
          <h2>你是谁？</h2>
          <p>提交记录要写清楚是谁观察的。名字只用于报告页留痕，不需要登录。</p>
          <MemberPicker
            members={members}
            loading={membersLoading}
            error={membersError}
            value={member}
            large
            onChange={setMember}
            onRetry={reloadMembers}
          />
          {!membersLoading && members.length === 0 ? (
            <p className="field-hint">名单加载不到时可以直接输入名字；网络恢复后会自动使用名单。</p>
          ) : null}
          <Link className="btn btn-secondary" to="/">
            返回首页
          </Link>
        </section>
      </PageShell>
    );
  }

  if (!preview && formsLoading && !formDef) {
    return (
      <PageShell title={title}>
        <LoadingBlock text="正在加载题目…" />
      </PageShell>
    );
  }

  if (!preview && (formsError || !formDef)) {
    return (
      <PageShell title={title}>
        <ErrorBlock
          message={formsError ?? '服务器没有返回这张表单的配置，请联系管理员检查 backend/config/forms.json。'}
          onRetry={reloadForms}
        />
        <Link className="btn btn-secondary" to="/">
          返回首页
        </Link>
      </PageShell>
    );
  }

  // 预览模式由 EditorPreviewPage 保证 formDef 存在；这里兜底并让 TS 收窄类型
  if (!formDef) {
    return (
      <PageShell title={title}>
        <LoadingBlock text="正在加载题目…" />
      </PageShell>
    );
  }

  /* ---------------- 提交成功 ---------------- */
  if (success) {
    return (
      <PageShell title={title} subtitle={`填写人：${member}`}>
        <section className="card success-card" data-testid="success-card">
          <div className="success-mark" aria-hidden="true">
            ✓
          </div>
          <h2 data-testid="success-title">
            {success.mode === 'updated' ? '已更新' : '已提交'} #{success.id}
          </h2>
          <p className="success-meta">
            {formDef.label} · 队号 {teamKey}
            {formType === 'on_field' ? ` · 场次 ${matchLabel.trim()}` : ''} · {member}
          </p>

          {success.filesCount > 0 ? (
            <div className={`upload-state upload-${uploadPhase}`}>
              {uploadPhase === 'uploading' ? (
                <p>
                  <span className="spinner" aria-hidden="true" /> 照片上传中（{success.filesCount} 张），先别关页面…
                </p>
              ) : null}
              {uploadPhase === 'done' ? <p>照片已上传 {uploadedCount} 张。</p> : null}
              {uploadPhase === 'failed' ? (
                <div className="upload-failed" role="alert">
                  <p>文字已经保存好了，但照片没传上：{uploadError}</p>
                  <button
                    type="button"
                    className="btn btn-secondary btn-small"
                    onClick={() => {
                      if (success) void runUpload(success.id, filesForUpload.current);
                    }}
                  >
                    重试上传照片
                  </button>
                </div>
              ) : null}
            </div>
          ) : success.pendingMedia ? (
            <p className="field-hint">服务器标记「图片待补挂」。如果你本来就没拍照片，可以忽略。</p>
          ) : (
            <p className="field-hint">文字数据已保存。</p>
          )}

          <div className="success-actions">
            <button
              type="button"
              className="btn btn-primary btn-block"
              data-testid="fill-another"
              onClick={startNextTeam}
            >
              再填一队
            </button>
            <Link className="btn btn-secondary btn-block" to="/" data-testid="back-home">
              返回首页
            </Link>
          </div>
          <p className="field-hint">报告页大约 10–15 秒后能看到；是否成功以这条提示为准。</p>
        </section>
      </PageShell>
    );
  }

  const resolveExtras = (field: FieldDef): FieldDef[] => {
    if (!field.extras || field.extras.length === 0) return [];
    const resolved: FieldDef[] = [];
    for (const key of field.extras) {
      const candidate = fieldsByKey.get(key);
      if (candidate && isFieldVisible(candidate)) resolved.push(candidate);
    }
    return resolved;
  };

  const renderFieldCard = (field: FieldDef) => {
    // docs/03 §10.1 hidden_when：联动隐藏的题直接不渲染（也就不会被误填/误校验）
    if (isHiddenByLinkage(field, values)) return null;
    const extras = resolveExtras(field);
    return (
      <div className="field-with-extras" key={field.key}>
        <FieldRenderer
          field={field}
          value={values[field.key]}
          images={images[field.key] ?? []}
          onValueChange={setValue}
          onImagesChange={setFieldImages}
          disabled={submitting}
          noteText={fieldNotes[field.key]}
          onNoteChange={setFieldNote}
          otherGroupLabel={otherGroupLabel}
          onPresetFill={applyPresetFills}
          imageDisabled={isPreview}
        />
        {extras.length > 0 ? (
          <FieldExtras
            parentKey={field.key}
            fields={extras}
            values={values}
            images={images}
            onValueChange={setValue}
            onImagesChange={setFieldImages}
            disabled={submitting}
            fieldNotes={fieldNotes}
            onNoteChange={setFieldNote}
            otherGroupLabel={otherGroupLabel}
            imageDisabled={isPreview}
          />
        ) : null}
      </div>
    );
  };

  /* D-125（D-161 后 on_field 单区）：分区折叠。缺省「第一区展开、其余收起」。 */
  const sectionOpen = (key: string, index: number) => openSections[key] ?? index === 0;

  const toggleSection = (key: string, index: number) => {
    const current = sectionOpen(key, index);
    setOpenSections((previous) => ({ ...previous, [key]: !current }));
  };

  /** 锚点跳转：目标区若处于收起状态，先展开再滚动（否则跳过去只有一个标题）。 */
  const jumpToSection = (key: string) => {
    setOpenSections((previous) => (previous[key] === true ? previous : { ...previous, [key]: true }));
    const target = document.getElementById(`form-section-${key}`);
    if (target) target.scrollIntoView({ behavior: 'smooth', block: 'start' });
  };

  const progressPercent =
    coreFields.length > 0 ? Math.round((coreAnswered / coreFields.length) * 100) : 0;

  /* ---------------- 填表 ---------------- */
  return (
    <PageShell title={title} subtitle={`填写人：${member}`}>
      {preview ? (
        <div
          className="banner banner-info editor-preview-banner"
          role="status"
          data-testid="preview-banner"
        >
          <p>
            <strong>预览模式</strong> · 当前显示的是
            {preview.source === 'draft' ? '本地编辑草稿（尚未同步）' : '已发布版本'}；
            提交只做校验，不写数据库、不上传图片。
          </p>
          <p className="field-hint">
            这是表单编辑器的预览，不会产生答卷记录；图片题不实际上传照片。
            <Link className="link-btn" to="/editor">
              编辑器首页
            </Link>
          </p>
        </div>
      ) : null}

      {draftStaleNotice ? (
        <div className="banner banner-warn" role="alert" data-testid="draft-stale-banner">
          <p>表单已更新，本地草稿已作废，请重新填写</p>
          <div className="draft-banner-actions">
            <button
              type="button"
              className="btn btn-secondary btn-small"
              data-testid="draft-stale-dismiss"
              onClick={() => setDraftStaleNotice(false)}
            >
              知道了
            </button>
          </div>
        </div>
      ) : null}

      {dryRun ? (
        <section
          className="card dry-run-panel"
          id="dry-run-result"
          data-testid="dry-run-result"
          role="status"
        >
          <h2 className="section-title">测试提交结果（dry-run · 不写入数据库）</h2>
          {dryRun.status === 'loading' ? (
            <p className="field-hint">
              <span className="spinner" aria-hidden="true" /> 正在校验（不写数据库、不上传图片）…
            </p>
          ) : null}
          {dryRun.status === 'error' ? (
            <div className="banner banner-error" role="alert">
              <p>请求失败：{dryRun.error}</p>
              {dryRun.errors && dryRun.errors.length > 0 ? (
                <ul className="editor-error-list" data-testid="dry-run-request-errors">
                  {dryRun.errors.map((line, index) => (
                    <li key={index}>{line}</li>
                  ))}
                </ul>
              ) : null}
            </div>
          ) : null}
          {dryRun.status === 'ok' && dryRun.result ? (
            <div className="dry-run-grid">
              <p data-testid="dry-run-valid">
                <strong>valid：</strong>
                {dryRun.result.valid ? '通过（true）' : '未通过（false）'}
              </p>
              <p data-testid="dry-run-db">
                <strong>db.ok：</strong>
                {dryRun.result.db?.ok ? '数据库连通（true）' : '数据库不可用（false）'}
              </p>
              <p data-testid="dry-run-known">
                <strong>known_keys：</strong>
                {dryRun.result.known_keys?.length ? dryRun.result.known_keys.join('、') : '无'}
              </p>
              <p data-testid="dry-run-unknown">
                <strong>unknown_keys：</strong>
                {dryRun.result.unknown_keys?.length ? dryRun.result.unknown_keys.join('、') : '无'}
              </p>
              <p data-testid="dry-run-unknown-notes">
                <strong>unknown_note_keys：</strong>
                {dryRun.result.unknown_note_keys?.length
                  ? dryRun.result.unknown_note_keys.join('、')
                  : '无'}
              </p>
              <p>
                <strong>flags：</strong>
                {dryRun.result.flags?.length ? dryRun.result.flags.join('、') : '无'}
              </p>
              <div className="dry-run-errors">
                <p>
                  <strong>errors：</strong>
                </p>
                {dryRun.result.errors?.length ? (
                  <ul className="editor-error-list" data-testid="dry-run-errors">
                    {dryRun.result.errors.map((item, index) => (
                      <li key={index}>
                        {item.field ? `[${item.field}] ` : ''}
                        {item.code}：{item.message}
                      </li>
                    ))}
                  </ul>
                ) : (
                  <p className="field-hint">无</p>
                )}
              </div>
              <p className="field-hint">
                干跑通过 ≠ 真提交：不产生记录、不占用提交序号、不写 raw_response/图片/上传目录。
                结果未通过时已填内容不会清空，修改后可以再「测试提交」。
              </p>
            </div>
          ) : null}
        </section>
      ) : null}

      <section className="form-intro">
        <h2>{formDef.title ?? formDef.label}</h2>
        {formDef.description ? <p>{formDef.description}</p> : null}
        <p className="form-intro-meta">
          {member} ·{' '}
          <Link className="link-btn" to="/">
            换人
          </Link>
        </p>
      </section>

      {draftNotice ? (
        <div className="banner banner-draft" role="status" data-testid="draft-banner">
          <p>
            上次填写未提交，已恢复 {draftNotice.count} 项（保存于{' '}
            {formatDraftTime(draftNotice.savedAt)}
            {draftNotice.cleared.length > 0
              ? `；另有 ${draftNotice.cleared.length} 项清空未提交`
              : ''}
            ）
          </p>
          <p className="draft-source">这是本机未提交的草稿，不是服务器档案。</p>
          <div className="draft-banner-actions">
            <button
              type="button"
              className="btn btn-secondary btn-small"
              data-testid="draft-keep"
              onClick={() => setDraftNotice(null)}
            >
              继续填写
            </button>
            <button
              type="button"
              className="btn btn-secondary btn-small"
              data-testid="draft-discard"
              onClick={discardDraft}
            >
              丢弃草稿
            </button>
          </div>
        </div>
      ) : null}

      {formError ? (
        <div className="banner banner-error" role="alert" data-testid="submit-error">
          {formError}
        </div>
      ) : null}
      {numberWarnings > 0 ? (
        <div className="banner banner-warn" role="status">
          有 {numberWarnings} 个数字超出建议范围，仍然可以提交；服务端会给这条记录打「待复核」标记。
        </div>
      ) : null}

      <form className="form-body" onSubmit={handleSubmit} noValidate>
        {/* docs/14 §5.1：顶部进度条只算「常显题」，更多里的题不计入分母 */}
        {hasCore ? (
          <div className="form-progress" data-testid="form-progress">
            <div className="form-progress-copy">
              <span className="form-progress-label">已填 {coreAnswered}/{coreFields.length}</span>
              <span className="form-progress-percent">{progressPercent}%</span>
            </div>
            <div
              className="form-progress-track"
              role="progressbar"
              aria-valuemin={0}
              aria-valuemax={coreFields.length}
              aria-valuenow={coreAnswered}
            >
              <span className="form-progress-bar" style={{ width: `${progressPercent}%` }} />
            </div>
          </div>
        ) : null}

        {/* 多于一个区时才需要锚点（单区时锚点只会挡视线） */}
        {sections.length > 1 ? (
          <nav className="form-anchors" aria-label="表单分区" data-testid="form-anchors">
            {sectionGroups.map((group) => (
              <button
                key={group.section.key}
                type="button"
                className="form-anchor"
                data-testid={`form-anchor-${group.section.key}`}
                onClick={() => jumpToSection(group.section.key)}
              >
                {group.section.title || `第 ${group.index + 1} 段`}
              </button>
            ))}
          </nav>
        ) : null}

        <section
          className={`card meta-card${metaCollapsed ? ' is-collapsed' : ''}`}
          data-testid="meta-card"
        >
          <div className="meta-head">
            <h3 className="section-title">这是哪支队</h3>
            <button
              type="button"
              className="btn btn-secondary btn-small meta-toggle"
              aria-expanded={!metaCollapsed}
              aria-controls="meta-body"
              data-testid="meta-collapse"
              onClick={() => setMetaCollapsed((value) => !value)}
            >
              {metaCollapsed ? '展开队号/场次' : '收起'}
            </button>
          </div>
          {metaCollapsed ? (
            <p className="meta-summary" data-testid="meta-summary">
              {teamKey.trim() ? `队号 ${teamKey.trim()}` : '未选队号'}
              {formType === 'on_field' ? ` · 场次 ${matchLabel.trim() || '未选'}` : ''}
              {member ? ` · 填表人 ${member}` : ' · 未选填表人'}
            </p>
          ) : null}
          <div className="meta-body" id="meta-body" hidden={metaCollapsed}>
          <label className="meta-label" htmlFor="team-select">
            队号 <span className="required-tag">必填</span>
          </label>
          <TeamPicker
            teams={teamsForPicker}
            loading={teamsLoading}
            error={teamsError}
            value={teamKey}
            onChange={handleTeamChange}
            disabled={submitting}
            onRetry={() => setTeamsNonce((n) => n + 1)}
            onMark={handleMarkTeam}
          />

          {/* D-145：队号 ↔ 场次互锁。先选场次→队伍下拉只剩这四支；先填队号→场次下拉只剩它打的场。 */}
          {formType === 'on_field' && matchLinkage.pickedSlots.length > 0 ? (
            <p className="field-hint" data-testid="team-match-hint">
              本场四支队：{describeMatchLineup(matchLinkage.picked as ScheduleMatch)}
              {matchLinkage.scheduleHasLineup ? '（队伍下拉只列这四支）' : ''}
            </p>
          ) : formType === 'on_field' && !matchLinkage.scheduleHasLineup ? (
            <p className="field-hint" data-testid="team-match-hint">
              赛程还没带四队阵容：队号下拉暂不按场次过滤，导入赛程后自动联动。
            </p>
          ) : null}
          {matchLinkage.teamOutsideMatch ? (
            <p className="field-error" data-testid="team-match-mismatch">
              场次「{matchLabel}」里没有队号 {matchLinkage.team}：这场的四支队是{' '}
              {describeMatchLineup(matchLinkage.picked as ScheduleMatch)}。请核对队号或场次。
            </p>
          ) : null}

          {formType === 'on_field' ? (
            <div className="match-label-field">
              <label className="meta-label" htmlFor="match-select">
                场次名 <span className="required-tag">必填</span>
              </label>
              <select
                id="match-select"
                className="text-input"
                value={matchMode === 'select' ? matchLabel : CUSTOM_MATCH_OPTION}
                disabled={submitting}
                data-testid="match-select"
                onChange={(event) => {
                  const next = event.target.value;
                  setFormError('');
                  if (next === CUSTOM_MATCH_OPTION) {
                    setMatchMode('custom');
                    setDirty(true);
                    return;
                  }
                  setMatchMode('select');
                  setMatchLabel(next);
                  setDirty(true);
                }}
              >
                <option value="">请选择场次（没导入赛程可选手输）</option>
                {matchLinkage.visibleMatches.map((item) => (
                  <option key={item.match_label} value={item.match_label}>
                    {formatMatchOption(item, currentMatch?.match_label)}
                  </option>
                ))}
                <option value="战术组">战术组</option>
                <option value={CUSTOM_MATCH_OPTION}>其他（手输场次名）</option>
              </select>
              {matchMode === 'custom' ? (
                <input
                  id="match-label"
                  className="text-input"
                  type="text"
                  autoComplete="off"
                  enterKeyHint="next"
                  placeholder="例：练习赛 2、战术组"
                  value={matchLabel}
                  disabled={submitting}
                  data-testid="match-label"
                  onChange={(event) => {
                    setMatchLabel(event.target.value);
                    setDirty(true);
                    setFormError('');
                  }}
                />
              ) : null}
              {currentMatch ? (
                <p className="field-hint" data-testid="current-match">
                  当前场次：{currentMatch.match_label}
                  {matchLabel !== currentMatch.match_label ? '（已改选其它场次）' : ''}
                </p>
              ) : null}
              {matchLinkage.team && matchLinkage.teamLabels.length > 0 ? (
                <p className="field-hint" data-testid="match-filter-hint">
                  已按队号 {matchLinkage.team} 只列它参加的 {matchLinkage.teamLabels.length} 场；
                  清空队号可看全部场次。
                </p>
              ) : null}
              <p className="field-hint">
                按「本场结束 = 下一场开始前 10 秒」自动推进；手输的场次必须是赛程里已有的
                （队内演练填「战术组」；赛程没导入时才会放行任意场次名）。队号与场次会互相过滤，
                提交时也会核对这支队是否真在这场里。
              </p>
            </div>
          ) : null}
          </div>
        </section>

        {formType === 'off_field' ? (
          <>
            {prefillState === 'loading' ? (
              <p className="prefill-note" role="status">
                <span className="spinner" aria-hidden="true" /> 正在读取这支队以前的档案…
              </p>
            ) : null}
            {prefillInfo ? (
              <div className="banner banner-info" data-testid="prefill-banner">
                本队档案最后由 {prefillInfo.submitter}
                {prefillInfo.at ? ` 于 ${formatUpdatedAt(prefillInfo.at)}` : ''} 更新。
                直接改就行，提交前会再确认一次，不会新建记录。
              </div>
            ) : null}
            {prefillState === 'error' ? (
              <p className="field-hint">没读到旧档案（可能后端还没实现读取），这次会作为新记录提交。</p>
            ) : null}
            {prefillState === 'none' && teamKey ? (
              <p className="field-hint">这支队还没有档案，从空白开始填。</p>
            ) : null}
          </>
        ) : null}

        {/* docs/14 §5.1 + D-125（D-161 后 on_field 只有单区）：每区「常显题」平铺、core:false 收进本区折叠组 */}
        {sectionGroups.map((group) => {
          if (group.all.length === 0) return null;
          const open = sectionOpen(group.section.key, group.index);
          const collapsible = sections.length > 1;
          const moreKey = `more:${group.section.key}`;
          // D-157：默认展开——题目直接看得见，不用先点一下「更多（可选）」
          const moreOpenHere = moreOpen[moreKey] ?? true;
          return (
            <section
              className="form-section"
              key={group.section.key}
              id={`form-section-${group.section.key}`}
              data-testid={`form-section-${group.section.key}`}
            >
              {group.section.title ? (
                <div className={`form-section-head${open ? '' : ' is-collapsed'}`}>
                  <div className="form-section-copy">
                    <h2 className="form-section-title">{group.section.title}</h2>
                    {group.section.hint ? (
                      <p className="form-section-hint">{group.section.hint}</p>
                    ) : null}
                  </div>
                  <span className="form-section-count">{group.core.length} 题</span>
                  {collapsible ? (
                    <button
                      type="button"
                      className="link-btn"
                      aria-expanded={open}
                      data-testid={`section-toggle-${group.section.key}`}
                      onClick={() => toggleSection(group.section.key, group.index)}
                    >
                      {open ? '收起' : '展开'}
                    </button>
                  ) : null}
                </div>
              ) : null}

              <div className="form-section-body" hidden={!open}>
                {group.core.map(renderFieldCard)}

                {group.more.length > 0 ? (
                  <div
                    className={`more-box${moreOpenHere ? ' is-open' : ''}`}
                    data-testid="more-box"
                  >
                    <button
                      type="button"
                      className={`more-toggle${moreOpenHere ? ' is-open' : ''}`}
                      aria-expanded={moreOpenHere}
                      aria-controls={`more-fields-${group.section.key}`}
                      data-testid="more-toggle"
                      disabled={submitting}
                      onClick={() =>
                        setMoreOpen((previous) => ({ ...previous, [moreKey]: !moreOpenHere }))
                      }
                    >
                      <span className="more-toggle-label">{moreGroupLabel}</span>
                      <span className="more-count">{group.more.length} 题</span>
                      <span className="more-chevron" aria-hidden="true">
                        ▾
                      </span>
                    </button>
                    {/* D-157：题目渲染在蓝框容器内，不再挂在框外 */}
                    <div
                      id={`more-fields-${group.section.key}`}
                      className="more-fields"
                      data-testid="more-fields"
                      hidden={!moreOpenHere}
                    >
                      {moreOpenHere ? group.more.map(renderFieldCard) : null}
                    </div>
                  </div>
                ) : null}
              </div>
            </section>
          );
        })}

        {/* D-140：现场一句话固定在所有分区之后、「清空本表」与提交按钮之前 */}
        {trailingFields.map(renderFieldCard)}

        {fields.length === 0 ? (
          <div className="empty-block">这张表单没有可显示的题目，请联系管理员检查后端配置。</div>
        ) : null}

        <button
          type="button"
          className="clear-form-btn"
          data-testid="clear-form"
          disabled={submitting}
          onClick={handleClearForm}
        >
          清空本表
        </button>

        <div className="form-actions">
          <button
            type="submit"
            className="btn btn-primary btn-block btn-submit"
            disabled={submitting || (!isPreview && cooldown > 0)}
            data-testid="submit-btn"
            data-preview={isPreview ? 'true' : undefined}
          >
            {submitting
              ? isPreview
                ? '正在测试…'
                : '正在提交…'
              : !isPreview && cooldown > 0
                ? `请稍候 ${cooldown}s`
                : isPreview
                  ? '测试提交（只校验，不写入）'
                  : `提交${formDef.label}`}
          </button>
        </div>
      </form>
    </PageShell>
  );
}
