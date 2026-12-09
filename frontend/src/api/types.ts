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

export interface HealthResponse {
  status?: string;
  db?: string;
  season?: string;
  game?: string;
  config_ver?: string;
  clock_drift_seconds?: number;
  [key: string]: unknown;
}
