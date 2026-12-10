/** 契约来源：docs/03-接口契约.md §1（表单配置）§2（队伍）§4（提交）§6（报告） */

export type FieldType =
  | 'single_choice'
  | 'multi_choice'
  | 'number'
  | 'boolean'
  | 'text'
  | 'image'
  | 'path_list'
  | 'tap_dots';

export interface ChoiceOption {
  key: string;
  label: string;
}

/**
 * 字段定义完全来自 GET /api/config/forms。
 * 前端不得内置任何题目：这里只描述「服务器可能给出的形状」。
 */
export interface FieldDef {
  key: string;
  type: FieldType;
  label: string;
  /** F-08：true = 必看题常显；false/缺省 = 收进「更多」折叠区 */
  core?: boolean;
  required?: boolean;
  visible?: boolean;
  options?: ChoiceOption[];
  min?: number;
  max?: number;
  max_length?: number;
  max_count?: number;
  max_points?: number;
  max_points_per_path?: number;
  max_paths?: number;
  allow_multiple_paths?: boolean;
  note?: string;
  /** D-118：附加子题 key。被引用的字段在该题下方折叠成「更多（可选）」，不进顶层必看/更多区。 */
  extras?: string[];
}

export interface FormDef {
  form_type?: string;
  label: string;
  title?: string;
  description?: string;
  fields: FieldDef[];
}

export interface FormsResponse {
  config_ver?: string;
  forms: Record<string, FormDef>;
}

export interface Team {
  team_key: string;
  team_name?: string | null;
  city?: string | null;
  organization?: string | null;
  is_ally?: boolean | null;
  is_rival?: boolean | null;
  note?: string | null;
}

export interface TeamListResponse {
  total?: number;
  items?: Team[];
}

export interface TeamPatchResult {
  team: Team;
  updated: string[];
}

export interface ImportSkipItem {
  line?: number;
  reason?: string;
  [key: string]: unknown;
}

export interface TeamImportResult {
  imported?: number;
  updated?: number;
  skipped?: ImportSkipItem[];
  total_rows?: number;
  [key: string]: unknown;
}

export interface MatchImportResult {
  imported?: number;
  updated?: number;
  skipped?: ImportSkipItem[];
  warnings?: string[];
  total_rows?: number;
  [key: string]: unknown;
}

export interface BackupResult {
  ok?: boolean;
  backup_dir?: string;
  db_path?: string;
  uploads_tar?: string;
  db_bytes?: number;
  uploads_bytes?: number;
  verified?: boolean;
  response_count?: number;
  pruned_dirs?: string[];
  [key: string]: unknown;
}

export interface ReloadConfigResult {
  ok?: boolean;
  config_ver?: string;
  /** 后端当前返回 forms_count/members_count；forms/members 是任务书里的旧形状，兼容两者。 */
  forms_count?: number;
  members_count?: number;
  forms?: number;
  members?: number;
  form_types?: string[];
  schema_ver?: number;
  reloaded_at?: string;
  errors?: string[];
  [key: string]: unknown;
}

export interface SubmitResponse {
  id: number;
  created_at?: string;
  saved?: boolean;
  pending_media?: boolean;
  superseded_ids?: number[];
}

export interface PatchResponse {
  id: number;
  updated?: string[];
  edited_at?: string;
}

export interface ImageUploadResult {
  uploaded?: Array<{
    id: number;
    rel_path?: string;
    thumb_rel_path?: string;
    width?: number;
    height?: number;
    bytes?: number;
  }>;
  remaining_slots?: number;
}

/* ------------------------------------------------------------------ */
/* 战术简报（GET /api/report/tactic）                                   */
/* ------------------------------------------------------------------ */

export interface TacticImageItem {
  rel_path: string;
  thumb_rel_path?: string | null;
  width?: number | null;
  height?: number | null;
}

export interface TacticCapabilities {
  avg_score?: number | null;
  avg_score_n?: number | null;
  /** 因超出字段允许范围而被剔除的得分样本数：不说明的话，「n=9 但 14 份记录」看着像丢数据。 */
  excluded_score_n?: number | null;
  can_shoot_large_rate?: number | null;
  can_shoot_large_sample_n?: number | null;
  avg_defense?: number | null;
  record_count?: number | null;
}

export interface TacticConflict {
  field: string;
  values: unknown[];
  submitters?: string[];
  /** 与 values 等长的票数，说明每个取值被几个人填过（后端按 submitter 去重计数）。 */
  counts?: number[];
  /**
   * 多选字段的「包含关系」不算矛盾：A 勾了 {推花园}、B 勾了 {推花园,投花}，
   * 后端已合并成一份并集，此时 merged=true，前端措辞要写成「合并观察」而非「不一致」。
   */
  merged?: boolean;
}

export interface TacticPath {
  match_label?: string | null;
  points: NormPoint[];
  submitter?: string | null;
}

export interface TacticSummaryItem {
  text: string;
  /** 有几个人写过这句话（同一人重复填只算一票）。 */
  count: number;
}

export interface TacticOpponent {
  team_key: string;
  team_name?: string | null;
  images?: string[];
  image_items?: TacticImageItem[];
  capabilities?: TacticCapabilities;
  paths?: { on_field?: TacticPath[] };
  conflicts?: TacticConflict[];
  profile?: Record<string, unknown>;
  /** 去重后的「看过几场」，与 record_count（记录条数）不是一回事。 */
  matches_seen?: number | null;
  /** 现场一句话总结，按被多少人写过排序（最多 10 条）。 */
  summaries?: TacticSummaryItem[];
  /** 关键位置打点（合并后的去重点集，最多 30 个）。 */
  tap_points?: NormPoint[];
  /**
   * 矛盾块里被丢掉的越界取值个数（如 auto_tips 填了 7，字段声明是 0–3）。
   * 不注明的话，队员会以为记录被吞了。
   */
  out_of_range_conflicts?: number;
  /** 展示上限之外还剩多少条（前端写「另有 N 条未显示」，不再静默截断）。 */
  paths_total?: number;
  tap_points_total?: number;
  conflicts_total?: number;
  summaries_total?: number;
}

/** 我方队号与同场队伍的关系：self=我方，ally=同盟（同色），opponent=对手（异色）。 */
export type TacticRelation = 'self' | 'ally' | 'opponent';

export interface TacticNextMatch {
  match_label?: string | null;
  match_no?: number | null;
  scheduled_at?: string | null;
  red_1?: string | null;
  red_2?: string | null;
  blue_1?: string | null;
  blue_2?: string | null;
  opponents?: string[];
  allies?: string[];
  relation?: Record<string, TacticRelation>;
  [key: string]: unknown;
}

export interface TacticReport {
  next_match: TacticNextMatch | null;
  opponents?: TacticOpponent[];
  allies?: TacticOpponent[];
  note?: string;
  [key: string]: unknown;
}

/* ------------------------------------------------------------------ */
/* 赛程（docs/03 §3）                                                  */
/* ------------------------------------------------------------------ */

export interface ScheduleMatch {
  match_label: string;
  match_no?: number | null;
  /** 服务端已转成 +08:00 的本地时间串。 */
  scheduled_at?: string | null;
  red_1?: string | null;
  red_2?: string | null;
  blue_1?: string | null;
  blue_2?: string | null;
  status?: 'scheduled' | 'done' | 'cancelled' | string | null;
}

export interface ScheduleTeamRef {
  team_key: string;
  team_name?: string | null;
}

/** GET /api/matches?upcoming=1 的 upcoming 块：服务端按「下一场开始前 10 秒」算出的我方下一场。 */
export interface ScheduleUpcoming extends ScheduleMatch {
  opponents?: ScheduleTeamRef[];
  allies?: ScheduleTeamRef[];
  relation?: Record<string, TacticRelation>;
}

export interface ScheduleResponse {
  total?: number;
  items?: ScheduleMatch[];
  upcoming?: ScheduleUpcoming | null;
  upcoming_note?: string;
}

/** GET /api/config/settings：my_team_keys 决定「哪场是我方比赛」。 */
export interface AppSettings {
  season?: string;
  game_name?: string;
  config_ver?: string;
  my_team_keys?: string[];
}

export interface ReportRow {
  [key: string]: unknown;
}

export interface ReportOverview {
  columns?: string[];
  rows?: ReportRow[];
  [key: string]: unknown;
}

/** 归一化坐标，0–1 浮点（D-004/B-41） */
export type NormPoint = [number, number];

export interface PathValue {
  points: NormPoint[];
}

export interface DotsValue {
  points: NormPoint[];
}

export type FieldValue =
  | string
  | number
  | boolean
  | string[]
  | PathValue[]
  | DotsValue
  | undefined;

export type FormValues = Record<string, FieldValue>;
export type FormImages = Record<string, File[]>;

export interface SubmitPayload {
  form_type: string;
  team_key: string;
  match_label?: string;
  submitter: string;
  payload: Record<string, unknown>;
}

export interface ResponsesQuery {
  mode: 'current_profile' | 'latest_per_submitter' | 'all_records';
  team_key?: string;
  form_type?: string;
  match_label?: string;
  limit?: number;
  offset?: number;
}

export interface RawResponseItem {
  id?: number;
  form_type?: string;
  team_key?: string;
  match_label?: string | null;
  submitter?: string | null;
  submitter_name?: string | null;
  payload?: Record<string, unknown> | null;
  created_at?: string;
  updated_at?: string;
  is_superseded?: boolean | number;
  pending_media?: boolean | number;
  flagged?: boolean | number;
  [key: string]: unknown;
}

export interface ResponsesList {
  total?: number;
  items?: RawResponseItem[];
  [key: string]: unknown;
}

/* ------------------------------------------------------------------ */
/* 备忘录（docs/03 §7）                                                 */
/* ------------------------------------------------------------------ */

export interface MemoItem {
  id: number;
  team_key: string | null;
  body: string;
  created_by: string;
  created_at: string;
}

export interface MemoList {
  items: MemoItem[];
  count: number;
}

export interface HealthResponse {
  status?: string;
  db?: string;
  season?: string;
  game?: string;
  config_ver?: string;
  clock_drift_seconds?: number;
  [key: string]: unknown;
}
