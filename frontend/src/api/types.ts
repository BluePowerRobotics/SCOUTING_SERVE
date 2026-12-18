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
  /** §10.1：true = 平铺成一级按钮（不再收进「其他」展开区）。 */
  primary?: boolean;
  /** §10.1：`"other"` = 由「其他」按钮展开；缺省 = 普通选项。 */
  group?: string;
}

/**
 * 联动条件（docs/03 §10.1）。**只由前端执行**：满足即隐藏该题，
 * 服务端不校验、也不会因为隐藏而拒收。
 */
export interface HiddenWhen {
  field: string;
  /** 被引用字段的当前值 ∈ 该数组时隐藏。 */
  in?: unknown[];
  /** 被引用字段的当前值 ∉ 该数组时隐藏。 */
  not_in?: unknown[];
}

/**
 * path_list 的预设（docs/03 §10.1）：选一个就把路线 + 关联题一起填好。
 * **只是填表加速器**：`points` 与手画路径同形（0–1 归一化，y 向下），
 * `fills` 里的键会写进对应题；预设本身不进提交 payload，也不新增数据库键。
 */
export interface FieldPreset {
  key: string;
  label: string;
  /** 卡片上的一句话说明，可缺省。 */
  note?: string;
  /** 与 PathValue.points 同形，按顺序的途经点。 */
  points: NormPoint[];
  /** 选中后自动填的题：只能指向 boolean / number 题。 */
  fills?: Record<string, boolean | number>;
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
  /** §10.1：所属分区 key（对应 FormDef.sections[].key）；缺省 = 第一区。 */
  section?: string;
  /** §10.1：是否显示「+」补充入口，缺省 true。 */
  notes?: boolean;
  /**
   * §10.1：**只**控制数字转盘的步长；右侧精确输入框允许任意值，
   * 前端不得把输入值 clamp 到 step（报表按原值显示）。
   */
  step?: number;
  /** §10.1：联动隐藏条件。 */
  hidden_when?: HiddenWhen;
  /** §10.1：path_list 的预设按钮（选一个自动填路线 + 关联题）。 */
  presets?: FieldPreset[];
}

/** §10.1：表单分区（缺省单区）。数组顺序即渲染顺序。 */
export interface FormSection {
  key: string;
  title: string;
  hint?: string;
}

export interface FormDef {
  form_type?: string;
  label: string;
  title?: string;
  description?: string;
  fields: FieldDef[];
  /** §10.1：分区定义；缺省时按单区渲染。 */
  sections?: FormSection[];
  /** §10.1：`core:false` 的题收进这个折叠组，缺省「更多（可选）」。 */
  more_group_label?: string;
  /** §10.1：单选里 `group:"other"` 的选项收进这个按钮，缺省「其他」。 */
  other_group_label?: string;
}

export interface FormsResponse {
  config_ver?: string;
  forms: Record<string, FormDef>;
}

/**
 * 每题「+」补充文字（D-139 / §10.2）：形状 `{"字段key": "补充文字"}`。
 * 单独一列，**不进 payload**，避免污染评分聚合。
 */
export type FieldNotes = Record<string, string>;

export interface Team {
  team_key: string;
  team_name?: string | null;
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

/** 官方场均 RP 导入结果（docs/04 §14，D-164）：覆盖式快照。 */
export interface RpImportResult {
  imported?: number;
  updated?: number;
  skipped?: ImportSkipItem[];
  warnings?: string[];
  total_rows?: number;
  event_code?: string;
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
  /** §10.2（D-129）：软标记，不改变成功语义。 */
  flagged?: boolean;
  flag_reason?: string | null;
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

/** 一条打点/路径集合（`{points:[[x,y],…]}`），与 `PathValue`/`DotsValue` 同形。 */
export interface TacticZoneDots {
  points: NormPoint[];
}

/** §10.6：`picks[]` 的原始逐场数据（不做聚合，最多最近 5 场）。 */
export interface TacticPick {
  response_id?: number;
  match_label?: string | null;
  created_at?: string | null;
  /** 文字路线标签（旧 `auto_path_id`，保留作标签）。 */
  auto_path_id?: string | null;
  auto_paths?: PathValue[];
  teleop_paths?: PathValue[];
  pollen_zone_dots?: DotsValue[];
  nectar_zone_dots?: DotsValue[];
  defense_points?: DotsValue[];
  collision_effect?: string[];
  teleop_cycles?: number | null;
  [key: string]: unknown;
}

/** §10.6：耐撞症状计数（选了几个人的 `collision_effect`）。 */
export interface TacticCollisionSymptoms {
  yaw?: number;
  drop?: number;
  tip_over?: number;
  [key: string]: unknown;
}

/** §10.6：热区（本轮允许为空，前端可直接用 `picks[].*_zone_dots` 合并画图）。 */
export interface TacticHotZones {
  pollen?: TacticZoneDots[];
  nectar?: TacticZoneDots[];
}

export interface TacticNotes {
  /** 最近一场 `summary` 原文。 */
  summary?: string | null;
  /** 这些场次 `field_notes` 的并集（同 key 取最新）。 */
  field_notes?: FieldNotes;
}

export interface TacticOpponent {
  team_key: string;
  /** §14.4：仅可见块的动态结果 `{[block.id]: BlockResult}`（后端未上线时缺失，页面退回旧固定渲染）。 */
  blocks?: Record<string, ReportBlockResult>;
  team_name?: string | null;
  is_ally?: boolean | null;
  images?: string[];
  image_items?: TacticImageItem[];
  /** @deprecated §10.6：前端本轮切到 `picks`/`hot_zones` 等扁平字段。 */
  capabilities?: TacticCapabilities;
  /** @deprecated §10.6 */
  paths?: { on_field?: TacticPath[] };
  /** @deprecated §10.6 */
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

  /* ---- §10.6 v0.2 新增（扁平数据，供简报 6 块直接画） ---- */
  picks?: TacticPick[];
  /** `flower_owned`（是否主动占花）在最近 5 场里的比例，`n` 同口径。 */
  flower_rate?: number | null;
  flower_n?: number | null;
  collision_score?: number | null;
  collision_symptoms?: TacticCollisionSymptoms;
  defense_points?: TacticZoneDots[];
  hot_zones?: TacticHotZones;
  /** TODO(自动路线标注发射点)：本期恒 `[]`。 */
  auto_launch_zones?: TacticZoneDots[];
  teleop_paths?: PathValue[];
  /** **仅 `is_ally=true` 返回**；对手恒 `[]`（D-142）。 */
  auto_paths?: PathValue[];
  photos?: TacticImageItem[];
  notes?: TacticNotes;
  /** 管理员已裁决的字段（已裁决的字段不再出现在 conflicts 里，或已被裁决值覆盖）。 */
  verdicts?: TacticVerdict[];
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
  /** §14.4 报告编辑器增量：配置版本与可见块规格（缺失=旧后端，前端退回旧固定渲染）。 */
  report_ver?: string | null;
  block_specs?: TacticBlock[];
  /** 预览接口：预览模式标识、警告（正式接口不含或为 false）。 */
  preview?: boolean;
  warnings?: string[];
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

/** GET/PUT /api/admin/time-offset：演练用逻辑时间偏移（P5）。 */
export interface TimeOffsetInfo {
  offset_seconds: number;
  /** 逻辑时间（含偏移），ISO 带时区 */
  time: string;
  /** 真实时间，ISO 带时区 */
  real_time: string;
  max_offset_seconds: number;
}

/* ------------------------------------------------------------------ */
/* 报告（docs/03 §10.4 / §10.5 / §10.7）                                */
/* ------------------------------------------------------------------ */

/** 报告行的队伍分类：我方同盟 / 对手 / 未标记（由 team.is_ally / is_rival 推出）。 */
export type ReportCategory = 'ally' | 'rival' | 'unknown';

/** 人工选盟标记（D-132，`team_pick` 表）。 */
export type PickStatus = 'candidate' | 'picked' | 'excluded';

export interface ReportPick {
  status?: PickStatus | null;
  /** 1–5 星；null = 没打星。 */
  stars?: number | null;
  note?: string | null;
  updated_by?: string | null;
  updated_at?: string | null;
}

export interface ReportPhoto {
  rel_path?: string | null;
  thumb_rel_path?: string | null;
}

/**
 * `GET /api/report/overview` 的一行（docs/03 §10.4 的 16 列）。
 * 硬规则：**无数据一律 null，绝不返回 0**；`*_n` 是参与该格统计的场次数。
 */
export interface ReportRow {
  team_key?: string;
  team_name?: string | null;
  category?: ReportCategory;
  match_order?: number | null;
  photo?: ReportPhoto | null;
  drivetrain?: string | null;
  auto_stability?: number | null;
  auto_stability_n?: number | null;
  avg_teleop_cycles?: number | null;
  avg_teleop_cycles_n?: number | null;
  last60_flower?: boolean | null;
  last60_flower_rate?: number | null;
  last60_flower_n?: number | null;
  avg_pollen_accuracy?: number | null;
  avg_pollen_accuracy_n?: number | null;
  avg_nectar_accuracy?: number | null;
  avg_nectar_accuracy_n?: number | null;
  avg_total_accuracy?: number | null;
  avg_total_accuracy_n?: number | null;
  collision_score?: number | null;
  collision_score_n?: number | null;
  defense_score?: number | null;
  defense_score_n?: number | null;
  speed_score?: number | null;
  speed_score_n?: number | null;
  /** TODO(未接官网)：本期恒 null。 */
  rp_estimate?: number | null;
  pick?: ReportPick | null;
  /** TODO(近远端口径未定)：本期恒 null / 0。 */
  avg_near_accuracy?: number | null;
  avg_near_accuracy_n?: number | null;
  avg_far_accuracy?: number | null;
  avg_far_accuracy_n?: number | null;
  /** 非列，详情/排序用。 */
  record_count?: number | null;
  avg_score?: number | null;
  can_shoot_large?: boolean | null;
  /** §14.4 报告编辑器增量：可见列按 column.id 的结果与样本数（缺失=旧后端）。 */
  metrics?: Record<string, unknown>;
  metric_n?: Record<string, number | null>;
  /** 后端将来加字段时不让前端崩。 */
  [key: string]: unknown;
}

export interface ReportOverview {
  generated_at?: string;
  columns?: string[];
  rows?: ReportRow[];
  /** §14.4 报告编辑器增量（缺失=旧后端）。 */
  report_ver?: string | null;
  column_specs?: OverviewColumn[];
  preview?: boolean;
  warnings?: string[];
  [key: string]: unknown;
}

/** `PUT /api/report/pick/{team_key}` 的请求体；三键全空 = 清除标记。 */
export interface ReportPickBody {
  status?: PickStatus | null;
  stars?: number | null;
  note?: string | null;
  updated_by?: string;
}

export interface ReportPickResult {
  team_key: string;
  pick?: ReportPick | null;
}

/** `GET /api/report/team/{team_key}`：matches[] 与 aggregate 的 v0.2 增量。 */
export interface ReportTeamMatch {
  response_id?: number;
  form_type?: string;
  match_label?: string | null;
  submitter?: string | null;
  created_at?: string | null;
  payload?: Record<string, unknown> | null;
  /** §10.5：无补充时为空对象 `{}`。 */
  field_notes?: FieldNotes;
  [key: string]: unknown;
}

export interface ReportTeamAggregate {
  auto_stability?: number | null;
  auto_stability_n?: number | null;
  avg_teleop_cycles?: number | null;
  avg_teleop_cycles_n?: number | null;
  last60_flower?: boolean | null;
  last60_flower_rate?: number | null;
  last60_flower_n?: number | null;
  collision_score?: number | null;
  collision_score_n?: number | null;
  defense_score?: number | null;
  defense_score_n?: number | null;
  speed_score?: number | null;
  speed_score_n?: number | null;
  avg_near_accuracy?: number | null;
  avg_near_accuracy_n?: number | null;
  avg_far_accuracy?: number | null;
  avg_far_accuracy_n?: number | null;
  rp_estimate?: number | null;
  pick?: ReportPick | null;
  [key: string]: unknown;
}

/** `GET /api/report/team/{team_key}` 的 profile（§10.5：增补充说明）。 */
export interface ReportTeamProfile {
  /** 取自最新一场 `off_field` 记录的补充说明；无则不存在/空对象。 */
  field_notes?: FieldNotes;
  [key: string]: unknown;
}

/**
 * `GET /api/report/team/{team_key}` 的整包（docs/03 §10.5）。
 * 旧键 `images` / `profile_edited_by` / `field_conflicts` 等保留，不跟着改。
 */
export interface ReportTeam {
  team?: Team;
  images?: string[];
  image_items?: ReportPhoto[];
  profile?: ReportTeamProfile | null;
  /** 冗余一份 profile 的补充说明（后端同时给两处）。 */
  profile_field_notes?: FieldNotes;
  profile_id?: number | null;
  profile_updated_at?: string | null;
  profile_edited_by?: string | null;
  matches?: ReportTeamMatch[];
  aggregate?: ReportTeamAggregate | null;
  field_conflicts?: Record<string, unknown> | null;
  /** 管理员已裁决的字段（后端独立 JSON 存储，不动数据库）。 */
  verdicts?: TacticVerdict[];
  /** 已裁决字段 key 列表（可选，后端可能只给这个）。 */
  verdict_fields?: string[];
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
  /** §10.2（D-139）：每题「+」补充文字，**不进 payload**。空对象可不传。 */
  field_notes?: FieldNotes;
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
  /** §10.9：每题「+」补充文字单独一列，形状 `{"字段key":"补充文字"}`，不进 payload。 */
  field_notes?: FieldNotes | null;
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

/* ------------------------------------------------------------------ */
/* 管理员后台（队员管理 / 填写日志 / 冲突裁决）                          */
/* ------------------------------------------------------------------ */

/** 队员身份（含管理员 key="admin"）。 */
export interface AdminMember {
  key: string;
  name: string;
  code: string;
  is_admin?: boolean;
}

export interface AdminMemberList {
  items: AdminMember[];
}

export interface AdminMemberResponse {
  member: AdminMember;
}

/** 表单填写日志的一条记录。 */
export interface AdminSubmissionItem {
  id: number;
  created_at: string;
  form_type: string;
  team_key: string | null;
  team_name?: string | null;
  match_label?: string | null;
  submitter?: string | null;
  is_superseded?: boolean | number;
  payload?: Record<string, unknown> | null;
  field_notes?: FieldNotes | null;
}

export interface AdminSubmissionsResponse {
  items: AdminSubmissionItem[];
  total: number;
  limit: number;
  offset: number;
}

export interface AdminSubmissionsQuery {
  submitter?: string;
  match_label?: string;
  team_key?: string;
  form_type?: string;
  limit?: number;
  offset?: number;
}

/** 冲突字段的一个候选值。 */
export interface ConflictOption {
  value: unknown;
  count: number;
  submitters?: string[];
}

/** 管理员裁决。value 与字段类型一致（tap_dots 为 {points} 等）。 */
export interface ConflictVerdict {
  value: unknown;
  custom?: boolean;
  decided_by?: string | null;
  decided_at?: string | null;
}

export interface ConflictField {
  field: string;
  label?: string | null;
  type: string;
  options?: ConflictOption[];
  merged?: boolean;
  verdict?: ConflictVerdict | null;
}

export interface ConflictItem {
  team_key: string;
  team_name?: string | null;
  form_type: string;
  match_label?: string | null;
  fields: ConflictField[];
}

export interface ConflictGroup {
  key: string;
  title: string;
  conflicts: ConflictItem[];
}

export interface ConflictListResponse {
  group_by: 'team' | 'match' | string;
  total_conflicts: number;
  groups: ConflictGroup[];
}

export interface VerdictBody {
  team_key: string;
  form_type: string;
  match_label?: string | null;
  field: string;
  value: unknown;
  custom?: boolean;
}

/** PUT /admin/verdicts 的返回（后端可能附带裁决记录）。 */
export interface VerdictResult {
  ok?: boolean;
  verdict?: ConflictVerdict;
  [key: string]: unknown;
}

/** 报告/战术简报里的已裁决字段。 */
export interface TacticVerdict {
  field: string;
  label?: string | null;
  value: unknown;
  custom?: boolean;
  decided_by?: string | null;
  decided_at?: string | null;
  [key: string]: unknown;
}

/* ------------------------------------------------------------------ */
/* 在线表单编辑器（docs/03 §13 / docs/29 / D-173 ～ D-179）             */
/* ------------------------------------------------------------------ */

/** 编辑器只支持这两张表（`direct` 已删除）。 */
export type EditorFormType = 'on_field' | 'off_field';

/** GET /api/editor/forms/{form_type}/field-keys */
export interface EditorFieldKeysResponse {
  form_type: EditorFormType;
  current_keys: string[];
  historical_keys: string[];
}

/** POST /api/editor/forms/{form_type}/sync 请求体 */
export interface EditorSyncRequest {
  fields: FieldDef[];
}

/** POST /api/editor/forms/{form_type}/sync 与 restore 的响应 */
export interface EditorSyncResponse {
  ok: boolean;
  changed: boolean;
  form_type: EditorFormType;
  config_ver?: string;
  fields_count?: number;
  added_keys: string[];
  removed_keys: string[];
  warnings: string[];
  synced_at?: string;
  history_id?: string | null;
  /** 仅 restore 返回：恢复了哪一条历史版本 */
  restored_from?: EditorRestoredFrom;
}

export interface EditorRestoredFrom {
  id: string;
  saved_at?: string;
  config_ver_after?: string;
  [key: string]: unknown;
}

/** GET /api/editor/forms/{form_type}/history?limit=20 */
export interface EditorHistoryItem {
  id: string;
  saved_at: string;
  saved_by?: string | null;
  action: 'sync' | 'restore' | 'snapshot' | string;
  config_ver_before?: string | null;
  config_ver_after?: string | null;
  field_count?: number;
}

export interface EditorHistoryResponse {
  form_type: EditorFormType;
  current_config_ver?: string;
  previous_available: boolean;
  items: EditorHistoryItem[];
}

/** POST /api/editor/forms/{form_type}/dry-run 请求体 */
export interface EditorDryRunRequest {
  fields: FieldDef[];
  payload: Record<string, unknown>;
  field_notes?: FieldNotes;
}

export interface EditorDryRunError {
  field?: string;
  code: string;
  message: string;
}

/** POST /api/editor/forms/{form_type}/dry-run 响应（校验失败也返回 200） */
export interface EditorDryRunResponse {
  ok?: boolean;
  valid: boolean;
  db: { ok: boolean };
  known_keys: string[];
  unknown_keys: string[];
  unknown_note_keys: string[];
  errors: EditorDryRunError[];
  flags: string[];
}

/* ------------------------------------------------------------------ */
/* 报告配置编辑器（docs/03 §14 / docs/30 / D-180 ～ D-187）              */
/* ------------------------------------------------------------------ */

export type ReportType = 'overview' | 'tactic';
export type ReportSourceForm = 'on_field' | 'off_field';

/** 报告数据来源：表单 + 字段 key（别名 id 在列/块内唯一，可留空 label/color）。 */
export interface ReportSource {
  id: string;
  form: ReportSourceForm;
  key: string;
  label?: string;
  color?: string;
}

export type ReportFormat = 'number' | 'percent' | 'score' | 'boolean' | 'text';

export interface ReportWindow {
  mode: 'all' | 'latest';
  /** mode=latest 时取最近 count 行；null/缺省 = 全部已有行。 */
  count?: number | null;
}

/** 通用标量 processor 类型（§14.3）；tactic 专用类型见 processor.type 的联合。 */
export type ScalarProcessorType =
  | 'mean'
  | 'sum'
  | 'min'
  | 'max'
  | 'median'
  | 'count'
  | 'count_distinct'
  | 'rate'
  | 'latest'
  | 'first'
  | 'all'
  | 'unique_all'
  | 'first_non_empty'
  | 'formula'
  | 'builtin';

export type BuiltinProcessorName =
  | 'auto_stability'
  | 'collision_score'
  | 'interference_score'
  | 'last60_flower';

/**
 * processor 统一形状（字段按类型可选）：
 * - 通用标量：type ∈ ScalarProcessorType，source/dropOutOfRange/legacyRating/window/equals/formula/name/mapping。
 * - tactic tap_dots：type ∈ merge_dedup|all_records|latest，limit/verdictOverride。
 * - tactic paths：type ∈ dedup_all|all|latest，limit。
 * - tactic rate：type=rate，window/equals/dropOutOfRange。
 * - tactic collision：type=collision_score，mapping/limit。
 */
export interface ReportProcessor {
  type: string;
  source?: string;
  dropOutOfRange?: boolean;
  legacyRating?: boolean;
  window?: ReportWindow | null;
  equals?: unknown;
  formula?: string;
  name?: BuiltinProcessorName | string;
  mapping?: Record<string, number>;
  limit?: number | null;
  verdictOverride?: boolean;
  [key: string]: unknown;
}

export type OverviewColumnKind = 'team_key' | 'photo' | 'pick' | 'rp' | 'metric';

export interface OverviewColumn {
  id: string;
  label: string;
  kind: OverviewColumnKind;
  visible?: boolean;
  format?: ReportFormat;
  show_n?: boolean;
  note?: string;
  sources?: ReportSource[];
  processor?: ReportProcessor;
  [key: string]: unknown;
}

export type TacticBlockKind = 'tap_dots' | 'paths' | 'rate' | 'collision' | 'metric';

export interface TacticBlock {
  id: string;
  kind: TacticBlockKind;
  title: string;
  visible?: boolean;
  note?: string;
  sources?: ReportSource[];
  processor?: ReportProcessor;
  /** 仅 paths：true 时对手的 items 为空。 */
  allyOnly?: boolean;
  /** 仅 metric：同列。 */
  format?: ReportFormat;
  show_n?: boolean;
  [key: string]: unknown;
}

export interface TacticSettings {
  conflicts_limit?: number | null;
  summaries_limit?: number | null;
  photos_limit?: number | null;
  [key: string]: unknown;
}

export interface OverviewReportConfig {
  columns: OverviewColumn[];
}

export interface TacticReportConfig {
  blocks: TacticBlock[];
  settings?: TacticSettings;
}

export interface ReportsConfig {
  overview: OverviewReportConfig;
  tactic: TacticReportConfig;
  [key: string]: unknown;
}

/** GET /api/config/reports */
export interface ReportsConfigResponse {
  report_ver: string;
  reports: ReportsConfig;
}

/** POST /api/editor/reports/{report_type}/sync 与 restore 的响应 */
export interface ReportSyncResponse {
  ok?: boolean;
  changed: boolean;
  report_type: ReportType;
  report_ver?: string;
  item_count?: number;
  added_ids?: string[];
  removed_ids?: string[];
  changed_ids?: string[];
  warnings?: string[];
  synced_at?: string;
  history_id?: string | null;
  /** 仅 restore 返回。 */
  restored_from?: {
    id: string;
    saved_at?: string;
    report_ver_after?: string;
    [key: string]: unknown;
  };
  [key: string]: unknown;
}

/** GET /api/editor/reports/{report_type}/history?limit=20 */
export interface ReportHistoryItem {
  id: string;
  saved_at: string;
  saved_by?: string | null;
  action: 'sync' | 'restore' | 'snapshot' | string;
  report_ver_before?: string | null;
  report_ver_after?: string | null;
  item_count?: number | null;
  [key: string]: unknown;
}

export interface ReportHistoryResponse {
  report_type: ReportType;
  current_report_ver?: string | null;
  previous_available: boolean;
  items: ReportHistoryItem[];
  [key: string]: unknown;
}

/* ---- §14.4 动态块结果（BlockResult，kind 判别联合） ---- */

export interface TacticBlockBaseResult {
  kind: TacticBlockKind;
}

export interface TapDotsLayer {
  source_id?: string;
  label?: string;
  color?: string;
  item_label?: string;
  match_label?: string;
  points: NormPoint[];
}

export interface TapDotsResult extends TacticBlockBaseResult {
  kind: 'tap_dots';
  layers: TapDotsLayer[];
  total: number;
}

export interface PathItem {
  source_id?: string;
  label?: string;
  color?: string;
  item_label?: string;
  match_label?: string;
  points: NormPoint[];
}

export interface PathsResult extends TacticBlockBaseResult {
  kind: 'paths';
  items: PathItem[];
  total: number;
}

export interface RateResultItem {
  label?: string;
  match_label?: string;
  value?: unknown;
}

export interface RateBlockResult extends TacticBlockBaseResult {
  kind: 'rate';
  value: number | null;
  n: number;
  items?: RateResultItem[];
}

export interface CollisionResultItem {
  label?: string;
  effects?: string[];
}

export interface CollisionBlockResult extends TacticBlockBaseResult {
  kind: 'collision';
  score: number | null;
  n: number;
  symptoms?: Record<string, number>;
  items?: CollisionResultItem[];
}

export interface MetricBlockResult extends TacticBlockBaseResult {
  kind: 'metric';
  value: unknown;
  n: number | null;
}

export type ReportBlockResult =
  | TapDotsResult
  | PathsResult
  | RateBlockResult
  | CollisionBlockResult
  | MetricBlockResult;
