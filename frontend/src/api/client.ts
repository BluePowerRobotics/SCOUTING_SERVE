import type {
  AdminMemberList,
  AdminMemberResponse,
  AdminSubmissionsQuery,
  AdminSubmissionsResponse,
  AppSettings,
  BackupResult,
  ConflictListResponse,
  EditorDryRunRequest,
  EditorDryRunResponse,
  EditorFieldKeysResponse,
  EditorFormType,
  EditorHistoryResponse,
  EditorSyncResponse,
  FieldDef,
  VerdictBody,
  VerdictResult,
  FieldNotes,
  FormsResponse,
  HealthResponse,
  ImageUploadResult,
  MatchImportResult,
  MemoItem,
  MemoList,
  PatchResponse,
  ReloadConfigResult,
  ReportHistoryResponse,
  ReportOverview,
  ReportPickBody,
  ReportPickResult,
  ReportSyncResponse,
  ReportTeam,
  ReportType,
  ReportsConfigResponse,
  OverviewReportConfig,
  TacticReportConfig,
  RpImportResult,
  ScheduleResponse,
  ResponsesList,
  ResponsesQuery,
  SubmitPayload,
  SubmitResponse,
  TacticReport,
  Team,
  TeamImportResult,
  TeamListResponse,
  TeamPatchResult,
  TimeOffsetInfo,
} from './types';
import { authHeaders, clearAuth } from '../lib/auth';

/**
 * 所有请求都走相对路径 /api：
 * - 开发时由 vite.config.ts 的 proxy 转到 http://127.0.0.1:8000；
 * - 生产时由 FastAPI StaticFiles 同源托管，不写死 host（手机通过隧道/局域网 IP 访问也一样）。
 */
const API_BASE = '/api';
const DEFAULT_TIMEOUT_MS = 20000;
const UPLOAD_TIMEOUT_MS = 90000;

export class ApiError extends Error {
  readonly code: string;
  readonly status: number;
  readonly field?: string;
  /** 错误响应里除 error 之外的附加字段（例如配置重载失败的 errors 明细） */
  readonly details?: Record<string, unknown>;

  constructor(
    message: string,
    options: {
      code?: string;
      status?: number;
      field?: string;
      details?: Record<string, unknown>;
    } = {},
  ) {
    super(message);
    this.name = 'ApiError';
    this.code = options.code ?? 'UNKNOWN';
    this.status = options.status ?? 0;
    this.field = options.field;
    this.details = options.details;
  }
}

/** 机器码 → 人话（合同 §0 的错误码 + 前端可能遇到的 HTTP 状态） */
const CODE_MESSAGES: Record<string, string> = {
  TEAM_NOT_FOUND:
    '这个队号不在已导入的队伍名单里。请从列表里选；名单缺队伍时让管理员先导入队伍 CSV。',
  TEAM_KEY_INVALID: '队号格式不对，必须是 4–5 位数字。',
  OUT_OF_RANGE: '有数值超出允许范围，服务器拒绝了这条记录。请检查后重试。',
  TOO_MANY_IMAGES: '图片数量超过上限（最多 5 张）。',
  PAYLOAD_UNKNOWN_FIELD:
    '表单题目和服务器配置不一致（可能页面是旧版本）。请刷新页面；仍不行就通知管理员重载配置。',
  MEDIA_TOO_LARGE: '有图片超过 10MB，请压缩或重拍后再传。',
  UNSUPPORTED_MIME: '只支持 JPG / PNG / WebP 图片。',
  UNAUTHORIZED: '登录已过期或还没登录，请重新输入队伍口令。',
  AUTH_INVALID_PASSWORD: '口令不对，请重新输入。',
  AUTH_NOT_CONFIGURED:
    '服务器还没设置队伍口令。请让技术负责人双击 deploy\\set-password.bat 设一个，再回来登录。',
  AUTH_RATE_LIMITED: '口令输错次数太多，请等 1 分钟再试。',
  RATE_LIMITED: '操作太频繁了，请等半分钟再试。',
  PAYLOAD_TOO_LARGE: '一次提交的数据太大，请分批重试。',
  NETWORK: '网络连接失败，请确认手机还连着热点，然后重试。',
  TIMEOUT: '请求超时。现场网络可能很慢，请稍等几秒再试。',
  NOT_FOUND: '服务器找不到这个功能（可能后端版本较旧），请通知管理员。',
  SERVER: '服务器出错了。数据可能没保存，请重试；连续失败请找管理员。',
};

function hasChinese(text: string): boolean {
  return /[\u4e00-\u9fff]/.test(text);
}

/** 服务端返回的 detail 可能是英文/数组，绝不原样丢给现场队员 */
function messageFromBody(body: unknown, status: number): ApiError {
  if (body && typeof body === 'object') {
    const maybe = body as Record<string, unknown>;
    const err = maybe.error;
    if (err && typeof err === 'object') {
      const e = err as Record<string, unknown>;
      const code = typeof e.code === 'string' ? e.code : 'UNKNOWN';
      const field = typeof e.field === 'string' ? e.field : undefined;
      const serverMessage =
        typeof e.message === 'string' && hasChinese(e.message) ? e.message : '';
      // 契约错误体允许在顶层附带额外明细（如 CONFIG_INVALID 的 errors 数组）；
      // 编辑器增量（docs/03 §13）把 errors 放在 error 对象里，也一并收进 details.errors。
      const details: Record<string, unknown> = {};
      for (const [key, value] of Object.entries(maybe)) {
        if (key !== 'error') details[key] = value;
      }
      if (e.errors !== undefined) details.errors = e.errors;
      return new ApiError(
        serverMessage || CODE_MESSAGES[code] || `提交失败（${status}），请稍后重试。`,
        {
          code,
          status,
          field,
          details: Object.keys(details).length > 0 ? details : undefined,
        },
      );
    }
    // FastAPI 默认的 422 形状：{ detail: [...] } —— 不展示英文细节
    if ('detail' in maybe) {
      return new ApiError(
        status === 422 ? '填写内容格式不对，请检查数字和选项后重试。' : `请求失败（${status}），请稍后重试。`,
        { code: status === 422 ? 'VALIDATION' : 'UNKNOWN', status },
      );
    }
  }
  if (status === 404) return new ApiError(CODE_MESSAGES.NOT_FOUND, { code: 'NOT_FOUND', status });
  if (status >= 500) return new ApiError(CODE_MESSAGES.SERVER, { code: 'SERVER', status });
  return new ApiError(`请求失败（${status}），请稍后重试。`, { code: 'UNKNOWN', status });
}

interface RequestOptions {
  method?: string;
  body?: unknown;
  formData?: FormData;
  timeoutMs?: number;
  signal?: AbortSignal;
  /** 默认带 Bearer 令牌；登录接口本身要 `auth: false`。 */
  auth?: boolean;
}

async function request<T>(path: string, options: RequestOptions = {}): Promise<T> {
  const controller = new AbortController();
  const timeout = window.setTimeout(
    () => controller.abort(),
    options.timeoutMs ?? DEFAULT_TIMEOUT_MS,
  );
  const onOuterAbort = () => controller.abort();
  options.signal?.addEventListener('abort', onOuterAbort);

  let response: Response;
  try {
    response = await fetch(`${API_BASE}${path}`, {
      method: options.method ?? 'GET',
      headers: options.formData
        ? { ...(options.auth === false ? {} : authHeaders()) }
        : {
            Accept: 'application/json',
            ...(options.auth === false ? {} : authHeaders()),
            ...(options.body === undefined ? {} : { 'Content-Type': 'application/json' }),
          },
      body: options.formData ?? (options.body === undefined ? undefined : JSON.stringify(options.body)),
      signal: controller.signal,
      // 同源；不带 credentials，不需要 cookie
      credentials: 'same-origin',
    });
  } catch (error) {
    if (controller.signal.aborted && !(options.signal?.aborted ?? false)) {
      throw new ApiError(CODE_MESSAGES.TIMEOUT, { code: 'TIMEOUT' });
    }
    if (options.signal?.aborted) {
      throw new ApiError('请求已取消。', { code: 'ABORTED' });
    }
    throw new ApiError(CODE_MESSAGES.NETWORK, { code: 'NETWORK' });
  } finally {
    window.clearTimeout(timeout);
    options.signal?.removeEventListener('abort', onOuterAbort);
  }

  if (response.status === 204) return undefined as T;

  const contentType = response.headers.get('content-type') ?? '';
  let body: unknown = null;
  if (contentType.includes('application/json')) {
    try {
      body = await response.json();
    } catch {
      body = null;
    }
  } else {
    try {
      body = await response.text();
    } catch {
      body = null;
    }
  }

  if (!response.ok) {
    const error = messageFromBody(body, response.status);
    // 令牌过期/被撤销：清掉本地令牌，App 门禁收到事件会自动回到登录页
    if (error.code === 'UNAUTHORIZED') clearAuth();
    throw error;
  }
  return body as T;
}

function buildQuery(params: Record<string, string | number | undefined>): string {
  const search = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    if (value !== undefined && value !== '') search.set(key, String(value));
  }
  const text = search.toString();
  return text ? `?${text}` : '';
}

/* ------------------------------------------------------------------ */
/* 登录（D-122）                                                        */
/* ------------------------------------------------------------------ */

export interface LoginResult {
  token: string;
  expires_at: string;
  expires_in: number;
  /** 队员码登录时下发（D-154）；公共口令登录为 null。 */
  member?: { key: string; name: string } | null;
}

/** 口令或队员码换 1 小时令牌；`auth: false` 因为这一刻还没有令牌。 */
export function login(password: string): Promise<LoginResult> {
  return request<LoginResult>('/auth/login', { method: 'POST', body: { password }, auth: false });
}

export function logout(): Promise<{ ok: boolean }> {
  return request<{ ok: boolean }>('/auth/logout', { method: 'POST' });
}

/* ------------------------------------------------------------------ */
/* 健康检查 / 配置                                                      */
/* ------------------------------------------------------------------ */

export function getHealth(): Promise<HealthResponse> {
  return request<HealthResponse>('/health', { timeoutMs: 5000 });
}

export function getForms(): Promise<FormsResponse> {
  return request<FormsResponse>('/config/forms');
}

/**
 * /api/members 的形状契约里没有逐字冻结（只有 config/members.json 是纯数组），
 * 这里兼容 数组 / {items} / {members} / [{name}] 几种合理形状，避免后端一改前端就白屏。
 */
export async function getMembers(): Promise<string[]> {
  const raw = await request<unknown>('/members');
  return normalizeMembers(raw);
}

export function normalizeMembers(raw: unknown): string[] {
  if (Array.isArray(raw)) {
    return uniqueStrings(raw.map(memberName));
  }
  if (raw && typeof raw === 'object') {
    const obj = raw as Record<string, unknown>;
    for (const key of ['items', 'members', 'names', 'data']) {
      if (Array.isArray(obj[key])) {
        return uniqueStrings((obj[key] as unknown[]).map(memberName));
      }
    }
  }
  return [];
}

function memberName(item: unknown): string {
  if (typeof item === 'string') return item.trim();
  if (item && typeof item === 'object') {
    const obj = item as Record<string, unknown>;
    for (const key of ['name', 'member_name', 'member', 'label', 'submitter']) {
      const value = obj[key];
      if (typeof value === 'string' && value.trim()) return value.trim();
    }
  }
  return '';
}

function uniqueStrings(values: string[]): string[] {
  const seen = new Set<string>();
  const out: string[] = [];
  for (const value of values) {
    if (!value || seen.has(value)) continue;
    seen.add(value);
    out.push(value);
  }
  return out;
}

/* ------------------------------------------------------------------ */
/* 队伍 / 赛程                                                          */
/* ------------------------------------------------------------------ */

export function getTeams(q?: string, limit = 500): Promise<TeamListResponse> {
  return request<TeamListResponse>(`/teams${buildQuery({ q, limit })}`);
}

export function patchTeam(
  teamKey: string,
  patch: Partial<
    Pick<Team, 'team_name' | 'note' | 'is_ally' | 'is_rival'>
  >,
): Promise<TeamPatchResult> {
  return request<TeamPatchResult>(`/teams/${encodeURIComponent(teamKey)}`, {
    method: 'PATCH',
    body: patch,
  });
}

export function importTeamsCsv(file: File): Promise<TeamImportResult> {
  const form = new FormData();
  form.append('file', file, file.name);
  return request<TeamImportResult>('/teams/import', {
    method: 'POST',
    formData: form,
    timeoutMs: 60000,
  });
}

export function importMatchesCsv(file: File): Promise<MatchImportResult> {
  const form = new FormData();
  form.append('file', file, file.name);
  return request<MatchImportResult>('/matches/import', {
    method: 'POST',
    formData: form,
    timeoutMs: 60000,
  });
}

/** 官方场均 RP 导入（D-164）：覆盖写入 team_rp；eventCode 只用于留痕，可空。 */
export function importRpCsv(file: File, eventCode?: string): Promise<RpImportResult> {
  const form = new FormData();
  form.append('file', file, file.name);
  const code = (eventCode ?? '').trim();
  if (code) form.append('event_code', code);
  return request<RpImportResult>('/admin/import-rp', {
    method: 'POST',
    formData: form,
    timeoutMs: 60000,
  });
}

/** 赛程没导入时这里会失败，调用方必须静默降级为手输（D-017 / D-091）。 */
export async function getMatchLabels(): Promise<string[]> {
  const raw = await request<unknown>('/matches', { timeoutMs: 8000 });
  const items = Array.isArray(raw)
    ? raw
    : raw && typeof raw === 'object' && Array.isArray((raw as Record<string, unknown>).items)
      ? ((raw as Record<string, unknown>).items as unknown[])
      : [];
  const labels = items
    .map((item) => {
      if (typeof item === 'string') return item;
      if (item && typeof item === 'object') {
        const label = (item as Record<string, unknown>).match_label;
        return typeof label === 'string' ? label : '';
      }
      return '';
    })
    .filter(Boolean);
  return uniqueStrings(labels);
}

/** 场次选择器用：带 scheduled_at / status 的完整赛程（GET /api/matches）。 */
export interface ScheduleMatchItem {
  match_label: string;
  match_no?: number | null;
  scheduled_at?: string | null;
  status?: string | null;
  /** D-145：这场赛的四支队（红1/红2/蓝1/蓝2），用于「队号 ↔ 场次」联动筛选。 */
  red_1?: string | null;
  red_2?: string | null;
  blue_1?: string | null;
  blue_2?: string | null;
}

export async function getScheduleMatches(limit = 500): Promise<ScheduleMatchItem[]> {
  const raw = await request<unknown>(`/matches?limit=${limit}`, { timeoutMs: 8000 });
  const items =
    raw && typeof raw === 'object' && Array.isArray((raw as Record<string, unknown>).items)
      ? ((raw as Record<string, unknown>).items as unknown[])
      : [];
  return items
    .map((item): ScheduleMatchItem | null => {
      if (!item || typeof item !== 'object') return null;
      const record = item as Record<string, unknown>;
      if (typeof record.match_label !== 'string' || !record.match_label) return null;
      return {
        match_label: record.match_label,
        match_no: typeof record.match_no === 'number' ? record.match_no : null,
        scheduled_at: typeof record.scheduled_at === 'string' ? record.scheduled_at : null,
        status: typeof record.status === 'string' ? record.status : null,
        // D-145：赛程里这场的四支队，前端据此把「队号 ↔ 场次」两个下拉互相过滤。
        red_1: typeof record.red_1 === 'string' ? record.red_1 : null,
        red_2: typeof record.red_2 === 'string' ? record.red_2 : null,
        blue_1: typeof record.blue_1 === 'string' ? record.blue_1 : null,
        blue_2: typeof record.blue_2 === 'string' ? record.blue_2 : null,
      };
    })
    .filter((item): item is ScheduleMatchItem => item !== null);
}

/** 赛程表：全部场次 + 服务端按「本场结束 = 下一场开始前 10 秒」算出的我方下一场。 */
export function getSchedule(limit = 500): Promise<ScheduleResponse> {
  return request<ScheduleResponse>(`/matches?limit=${limit}&upcoming=1`, { timeoutMs: 10000 });
}

/** 我方队号等设置（GET /api/config/settings），决定赛程表里哪场高亮「我方」。 */
export function getSettings(): Promise<AppSettings> {
  return request<AppSettings>('/config/settings', { timeoutMs: 8000 });
}

/* ------------------------------------------------------------------ */
/* 提交 / 图片                                                          */
/* ------------------------------------------------------------------ */

export function createResponse(body: SubmitPayload): Promise<SubmitResponse> {
  return request<SubmitResponse>('/responses', { method: 'POST', body });
}

export function patchResponse(
  id: number,
  body: {
    payload?: Record<string, unknown>;
    edited_by: string;
    /** §10.3：整对象浅合并；`null` 删该 key，未出现的 key 不动。 */
    field_notes?: FieldNotes | Record<string, string | null>;
  },
): Promise<PatchResponse> {
  return request<PatchResponse>(`/responses/${id}`, { method: 'PATCH', body });
}

/**
 * 补量（契约 §4，docs/03 §10.3）：`off_field` 走编辑态、`on_field` 新建一条。
 * `field_notes` 与 PATCH 同口径浅合并。
 */
export function refillResponse(
  id: number,
  body: {
    payload?: Record<string, unknown>;
    edited_by: string;
    field_notes?: FieldNotes | Record<string, string | null>;
  },
): Promise<{ id: number; mode: 'edit' | 'new' }> {
  return request<{ id: number; mode: 'edit' | 'new' }>(`/responses/${id}/refill`, {
    method: 'POST',
    body,
  });
}

export function uploadImages(id: number, files: File[]): Promise<ImageUploadResult> {
  const form = new FormData();
  // 契约 §5：multipart，字段名固定为 files，可多文件
  for (const file of files) form.append('files', file, file.name);
  return request<ImageUploadResult>(`/responses/${id}/images`, {
    method: 'POST',
    formData: form,
    timeoutMs: UPLOAD_TIMEOUT_MS,
  });
}

export function getResponses(query: ResponsesQuery, signal?: AbortSignal): Promise<ResponsesList> {
  return request<ResponsesList>(
    `/responses${buildQuery({
      mode: query.mode,
      team_key: query.team_key,
      form_type: query.form_type,
      match_label: query.match_label,
      limit: query.limit,
      offset: query.offset,
    })}`,
    { signal, timeoutMs: 12000 },
  );
}

/* ------------------------------------------------------------------ */
/* 报告                                                                */
/* ------------------------------------------------------------------ */

/**
 * 报告总表（docs/03 §10.4，16 列）。
 * `category` 可选：`ally`/`rival`/`all`；后端不支持时传了也无害（缺省 all）。
 */
export function getReportOverview(
  options: { category?: string; matchLabel?: string } | AbortSignal = {},
  signal?: AbortSignal,
): Promise<ReportOverview> {
  // 兼容旧调用 getReportOverview(signal)
  const opts = options instanceof AbortSignal ? {} : options;
  const sig = options instanceof AbortSignal ? options : signal;
  return request<ReportOverview>(
    `/report/overview${buildQuery({ category: opts.category, match_label: opts.matchLabel })}`,
    { signal: sig, timeoutMs: 15000 },
  );
}

/**
 * 单队详情（docs/03 §10.5）：`matches[]` 每场带 `field_notes`，`aggregate` 与总表同口径。
 * 队伍不存在时后端 404 `TEAM_NOT_FOUND`，`request` 会抛 ApiError。
 */
export function getReportTeam(teamKey: string, signal?: AbortSignal): Promise<ReportTeam> {
  return request<ReportTeam>(`/report/team/${encodeURIComponent(teamKey)}`, {
    signal,
    timeoutMs: 15000,
  });
}

/**
 * 人工选盟标记（docs/03 §10.7，D-132）：`PUT /api/report/pick/{team_key}`。
 * 三键全空 = 清除该队标记，响应里 `pick` 为 `null`。
 */
export function putReportPick(teamKey: string, body: ReportPickBody): Promise<ReportPickResult> {
  return request<ReportPickResult>(`/report/pick/${encodeURIComponent(teamKey)}`, {
    method: 'PUT',
    body,
  });
}

/** 下一场对手情报（契约 §6 战术板）；没有我方下一场时 next_match 为 null。
 * 传 match_label 时按指定场次出简报（赛程表点某场用），不再只认「时间上下一场」。 */
export function getTacticReport(matchLabel?: string | null, signal?: AbortSignal): Promise<TacticReport> {
  const suffix = matchLabel ? `?match_label=${encodeURIComponent(matchLabel)}` : '';
  return request<TacticReport>(`/report/tactic${suffix}`, { signal, timeoutMs: 15000 });
}

/**
 * CSV 导出：`<a download>` 带不了 Authorization 头，所以用 fetch 取文本再落盘。
 * 返回的文本去掉 BOM（落盘时统一补），文件名取 Content-Disposition。
 */
export async function fetchResponsesCsv(): Promise<{ filename: string; csv: string }> {
  const response = await fetch(`${API_BASE}/export/responses.csv`, {
    headers: { Accept: 'text/csv', ...authHeaders() },
    credentials: 'same-origin',
  });
  if (!response.ok) {
    let body: unknown = null;
    try {
      body = await response.json();
    } catch {
      body = null;
    }
    const error = messageFromBody(body, response.status);
    if (error.code === 'UNAUTHORIZED') clearAuth();
    throw error;
  }
  const text = (await response.text()).replace(/^\ufeff/, '');
  return {
    filename: filenameFromDisposition(response.headers.get('content-disposition') ?? ''),
    csv: text,
  };
}

function filenameFromDisposition(disposition: string): string {
  const utf8 = /filename\*=UTF-8''([^;]+)/i.exec(disposition);
  if (utf8) {
    try {
      return decodeURIComponent(utf8[1]);
    } catch {
      // 落到下面的普通 filename
    }
  }
  const plain = /filename="?([^";]+)"?/i.exec(disposition);
  return plain ? plain[1] : 'responses.csv';
}

/* ------------------------------------------------------------------ */
/* 备忘录（docs/03 §7；只增删不改，无权限）                              */
/* ------------------------------------------------------------------ */

/** 不传 teamKey = 全部（全局 + 各队）；传 = 该队 + 全局。 */
export function getMemos(teamKey?: string, signal?: AbortSignal): Promise<MemoList> {
  return request<MemoList>(`/memos${buildQuery({ team_key: teamKey })}`, {
    signal,
    timeoutMs: 12000,
  });
}

export function createMemo(body: {
  team_key?: string | null;
  body: string;
  created_by: string;
}): Promise<MemoItem> {
  return request<MemoItem>('/memos', { method: 'POST', body });
}

export function deleteMemo(id: number): Promise<{ ok: boolean; id: number }> {
  return request<{ ok: boolean; id: number }>(`/memos/${id}`, { method: 'DELETE' });
}

/** 管理员修改备忘录正文（普通队员调用会被后端 403）。 */
export function updateMemo(id: number, body: { body: string }): Promise<MemoItem> {
  return request<MemoItem>(`/memos/${id}`, { method: 'PATCH', body });
}

/* ------------------------------------------------------------------ */
/* 管理员后台：队员管理 / 填写日志 / 冲突裁决                            */
/* ------------------------------------------------------------------ */

export function getAdminMembers(): Promise<AdminMemberList> {
  return request<AdminMemberList>('/admin/members');
}

export function createAdminMember(body: { name: string; code: string }): Promise<AdminMemberResponse> {
  return request<AdminMemberResponse>('/admin/members', { method: 'POST', body });
}

export function patchAdminMember(key: string, body: { code: string }): Promise<AdminMemberResponse> {
  return request<AdminMemberResponse>(`/admin/members/${encodeURIComponent(key)}`, {
    method: 'PATCH',
    body,
  });
}

export function getAdminSubmissions(
  query: AdminSubmissionsQuery = {},
  signal?: AbortSignal,
): Promise<AdminSubmissionsResponse> {
  const params: Record<string, string | number | undefined> = {
    submitter: query.submitter,
    match_label: query.match_label,
    team_key: query.team_key,
    form_type: query.form_type,
    limit: query.limit,
    offset: query.offset,
  };
  return request<AdminSubmissionsResponse>(`/admin/submissions${buildQuery(params)}`, {
    signal,
    timeoutMs: 20000,
  });
}

export function getAdminConflicts(
  groupBy: 'team' | 'match',
  signal?: AbortSignal,
): Promise<ConflictListResponse> {
  return request<ConflictListResponse>(`/admin/conflicts${buildQuery({ group_by: groupBy })}`, {
    signal,
    timeoutMs: 20000,
  });
}

/** 保存管理员裁决（value 与字段类型一致；custom=true 表示「其他」手填）。 */
export function putAdminVerdict(body: VerdictBody): Promise<VerdictResult> {
  return request<VerdictResult>('/admin/verdicts', { method: 'PUT', body });
}

/** 撤销裁决；match_label 为 null 表示该冲突没有场次。 */
export function deleteAdminVerdict(params: {
  team_key: string;
  form_type: string;
  match_label?: string | null;
  field: string;
}): Promise<{ ok?: boolean } & Record<string, unknown>> {
  const query: Record<string, string | number | undefined> = {
    team_key: params.team_key,
    form_type: params.form_type,
    match_label: params.match_label ?? undefined,
    field: params.field,
  };
  return request<{ ok?: boolean } & Record<string, unknown>>(
    `/admin/verdicts${buildQuery(query)}`,
    { method: 'DELETE' },
  );
}

/* ------------------------------------------------------------------ */
/* 后台维护                                                            */
/* ------------------------------------------------------------------ */

export function backupNow(): Promise<BackupResult> {
  return request<BackupResult>('/admin/backup', {
    method: 'POST',
    timeoutMs: 180000,
  });
}

export function reloadConfig(): Promise<ReloadConfigResult> {
  return request<ReloadConfigResult>('/admin/reload-config', {
    method: 'POST',
    timeoutMs: 30000,
  });
}

/* ------------------------------------------------------------------ */
/* 时间偏移（P5 · docs/17 §6）                                          */
/* ------------------------------------------------------------------ */

/** 当前逻辑时间偏移（重启归零，仅进程内存）。 */
export function getTimeOffset(): Promise<TimeOffsetInfo> {
  return request<TimeOffsetInfo>('/admin/time-offset', { timeoutMs: 8000 });
}

/** 设置偏移；offset_seconds=0 即清零。范围 ±7 天，服务端校验。 */
export function setTimeOffset(offsetSeconds: number): Promise<TimeOffsetInfo & { ok: boolean }> {
  return request<TimeOffsetInfo & { ok: boolean }>('/admin/time-offset', {
    method: 'PUT',
    body: { offset_seconds: offsetSeconds },
    timeoutMs: 8000,
  });
}

/* ------------------------------------------------------------------ */
/* 在线表单编辑器（docs/03 §13 / docs/29）                               */
/* 全部需要 editor/admin 令牌；非 editor/admin 返回 403 FORBIDDEN。      */
/* ------------------------------------------------------------------ */

function editorFormPath(formType: EditorFormType, action: string): string {
  return `/editor/forms/${encodeURIComponent(formType)}/${action}`;
}

/** 当前 key + 历史 key（编辑页标注/复用；读库失败时后端退化为 current ∪ 历史版本）。 */
export function getEditorFieldKeys(
  formType: EditorFormType,
  signal?: AbortSignal,
): Promise<EditorFieldKeysResponse> {
  return request<EditorFieldKeysResponse>(editorFormPath(formType, 'field-keys'), {
    signal,
    timeoutMs: 15000,
  });
}

/** 把该表草稿 fields 写入 forms.json 并重载（只改这张表；最后写入者胜出）。 */
export function syncEditorForm(
  formType: EditorFormType,
  fields: FieldDef[],
): Promise<EditorSyncResponse> {
  return request<EditorSyncResponse>(editorFormPath(formType, 'sync'), {
    method: 'POST',
    body: { fields },
    timeoutMs: 30000,
  });
}

/** 该表发布历史（新的在前）。 */
export function getEditorHistory(
  formType: EditorFormType,
  limit = 20,
  signal?: AbortSignal,
): Promise<EditorHistoryResponse> {
  return request<EditorHistoryResponse>(
    `${editorFormPath(formType, 'history')}${buildQuery({ limit })}`,
    { signal, timeoutMs: 15000 },
  );
}

/** 把该表恢复到上一版（历史中最近的、与当前已发布 fields 不同的版本）。 */
export function restoreEditorForm(formType: EditorFormType): Promise<EditorSyncResponse> {
  return request<EditorSyncResponse>(editorFormPath(formType, 'restore'), {
    method: 'POST',
    body: {},
    timeoutMs: 30000,
  });
}

/** 预览测试提交：只做校验 + DB 连通性检查，不写库、不上传。 */
export function dryRunEditorForm(
  formType: EditorFormType,
  body: EditorDryRunRequest,
): Promise<EditorDryRunResponse> {
  return request<EditorDryRunResponse>(editorFormPath(formType, 'dry-run'), {
    method: 'POST',
    body,
    timeoutMs: 20000,
  });
}

/* ------------------------------------------------------------------ */
/* 报告配置编辑器（docs/03 §14 / docs/30 / D-180 ～ D-187）                */
/* ------------------------------------------------------------------ */

/** 当前生效的报告配置（登录可读；不带顶层 _comment）。 */
export function getReportsConfig(signal?: AbortSignal): Promise<ReportsConfigResponse> {
  return request<ReportsConfigResponse>('/config/reports', { signal, timeoutMs: 10000 });
}

function reportEditorPath(reportType: ReportType, action: string): string {
  return `/editor/reports/${encodeURIComponent(reportType)}/${action}`;
}

/**
 * 用本地草稿只读计算一份报告（不写文件/数据库/历史/备份）。
 * tactic 可传 match_label 指定场次；overview 忽略 match_label。
 * 返回正式响应形状 + preview:true + report_ver:null + warnings[]。
 */
export function previewEditorReport(
  reportType: 'overview',
  report: OverviewReportConfig,
  matchLabel?: string,
): Promise<ReportOverview>;
export function previewEditorReport(
  reportType: 'tactic',
  report: TacticReportConfig,
  matchLabel?: string,
): Promise<TacticReport>;
export function previewEditorReport(
  reportType: ReportType,
  report: OverviewReportConfig | TacticReportConfig,
  matchLabel?: string,
): Promise<ReportOverview | TacticReport> {
  const body: Record<string, unknown> = { report };
  if (matchLabel) body.match_label = matchLabel;
  return request<ReportOverview | TacticReport>(reportEditorPath(reportType, 'preview'), {
    method: 'POST',
    body,
    timeoutMs: 30000,
  });
}

/** 把该报告草稿写入 reports.json 并热重载（只改这一份报告；最后写入者胜出）。 */
export function syncEditorReport(
  reportType: ReportType,
  report: OverviewReportConfig | TacticReportConfig,
): Promise<ReportSyncResponse> {
  return request<ReportSyncResponse>(reportEditorPath(reportType, 'sync'), {
    method: 'POST',
    body: { report },
    timeoutMs: 30000,
  });
}

/** 该报告的发布历史（新的在前）。 */
export function getEditorReportHistory(
  reportType: ReportType,
  limit = 20,
  signal?: AbortSignal,
): Promise<ReportHistoryResponse> {
  return request<ReportHistoryResponse>(
    `${reportEditorPath(reportType, 'history')}${buildQuery({ limit })}`,
    { signal, timeoutMs: 15000 },
  );
}

/** 把该报告恢复到上一版（历史中最近的、与当前发布不同的版本）。 */
export function restoreEditorReport(reportType: ReportType): Promise<ReportSyncResponse> {
  return request<ReportSyncResponse>(reportEditorPath(reportType, 'restore'), {
    method: 'POST',
    body: {},
    timeoutMs: 30000,
  });
}
