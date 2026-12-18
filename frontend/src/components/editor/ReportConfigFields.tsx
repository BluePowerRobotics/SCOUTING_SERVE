import type {
  BuiltinProcessorName,
  ReportProcessor,
  ReportSource,
  ScalarProcessorType,
  TacticBlockKind,
} from '../../api/types';
import {
  BUILTIN_ALIASES,
  BUILTIN_HINT,
  BUILTIN_OPTIONS,
  PROCESSOR_HINT,
  SCALAR_PROCESSOR_OPTIONS,
  TACTIC_PROCESSOR_TYPE_OPTIONS,
  createDefaultProcessor,
  pickColor,
} from '../../lib/reportConfig';

/**
 * 报告配置字段编辑控件（docs/03 §14.2～§14.3 / docs/30 §6.2）：
 * - SourcesEditor：来源（表单 on/off_field、key 下拉+可手填、别名、label/color 可留空）；
 * - ScalarProcessorEditor：通用标量 processor 全部白名单（含 builtin 名称/固定别名、formula 文本框与可用别名）；
 * - TacticProcessorEditor：按块 kind 的 processor（tap_dots/paths/rate/collision/metric）；
 * - LimitInput：「不限」开关 + 1–10000 数字。
 *
 * 这些控件只负责「改草稿」，完整校验以服务端 sync/preview 返回的 errors 为准。
 */

export interface FieldKeyMap {
  on_field: string[];
  off_field: string[];
}

const COLOR_PATTERN = /^#[0-9a-fA-F]{6}$/;

function patchProcessor(
  processor: ReportProcessor | undefined,
  patch: Record<string, unknown>,
): ReportProcessor {
  const next: ReportProcessor = { ...(processor ?? { type: 'mean' }), ...patch };
  for (const key of Object.keys(next)) {
    if (next[key] === undefined) delete next[key];
  }
  return next;
}

/* ------------------------------------------------------------------ */
/* 来源列表                                                            */
/* ------------------------------------------------------------------ */

export function SourcesEditor({
  sources,
  onChange,
  fieldKeys,
  extraKeys,
  idPrefix,
  allowEmpty = true,
  max = 20,
}: {
  sources: ReportSource[];
  onChange: (sources: ReportSource[]) => void;
  /** 当前 forms.json 字段 key（用于「不存在只警告」判断与下拉） */
  fieldKeys: FieldKeyMap;
  /** 历史 key（只进下拉，不算当前存在；失败/为空时降级为无） */
  extraKeys?: FieldKeyMap;
  /** datalist id 前缀，避免多块同时编辑时 id 冲突 */
  idPrefix: string;
  /** 是否允许 0 个来源（metric 列/块允许；tap_dots/paths/rate/collision 不允许） */
  allowEmpty?: boolean;
  max?: number;
}) {
  const list = Array.isArray(sources) ? sources : [];
  const existingIds = list.map((source) => source.id);

  function update(index: number, patch: Partial<ReportSource>) {
    onChange(list.map((source, i) => (i === index ? { ...source, ...patch } : source)));
  }

  function remove(index: number) {
    onChange(list.filter((_, i) => i !== index));
  }

  function add() {
    let n = list.length + 1;
    let id = `s${n}`;
    while (existingIds.includes(id)) {
      n += 1;
      id = `s${n}`;
    }
    onChange([
      ...list,
      {
        id,
        form: 'on_field',
        key: fieldKeys.on_field[0] ?? '',
        label: '',
        color: pickColor(list.length),
      },
    ]);
  }

  return (
    <div className="report-sources" data-testid={`${idPrefix}-sources`}>
      <p className="field-hint">
        来源 = 表单（on_field / off_field）+ 字段 key。别名（id）在本列/块内唯一，processor 通过别名引用；
        可留空 label / color（颜色留空按调色板分配）。来源 key 不在当前表单配置中只警告、不拒绝，报告里该来源为空。
      </p>
      {list.length === 0 ? (
        <p className="field-hint" data-testid={`${idPrefix}-sources-empty`}>
          还没有来源。{allowEmpty ? 'sources 为空时该列/块结果为 null。' : '这个类型至少需要 1 个来源。'}
        </p>
      ) : null}
      {list.map((source, index) => {
        const keys = fieldKeys[source.form] ?? [];
        const options = Array.from(new Set([...keys, ...(extraKeys?.[source.form] ?? [])]));
        const unknown = Boolean(source.key) && !keys.includes(source.key);
        const datalistId = `${idPrefix}-keys-${index}`;
        return (
          <div className="report-source-row" key={`${index}-${source.id}`} data-testid={`${idPrefix}-source-${index}`}>
            <label className="report-field">
              <span>别名 id</span>
              <input
                type="text"
                className="input"
                value={source.id}
                placeholder="pollen"
                onChange={(event) => update(index, { id: event.target.value })}
              />
            </label>
            <label className="report-field">
              <span>表单</span>
              <select
                className="input"
                value={source.form}
                onChange={(event) =>
                  update(index, {
                    form: event.target.value === 'off_field' ? 'off_field' : 'on_field',
                  })
                }
              >
                <option value="on_field">on_field（赛中）</option>
                <option value="off_field">off_field（赛前）</option>
              </select>
            </label>
            <label className="report-field">
              <span>字段 key（可手填历史 key）</span>
              <input
                type="text"
                className="input"
                list={datalistId}
                value={source.key}
                placeholder="pollen_accuracy"
                onChange={(event) => update(index, { key: event.target.value })}
              />
              <datalist id={datalistId}>
                {options.map((key) => (
                  <option key={key} value={key} />
                ))}
              </datalist>
            </label>
            <label className="report-field">
              <span>label（可空）</span>
              <input
                type="text"
                className="input"
                value={source.label ?? ''}
                placeholder="小球"
                onChange={(event) => update(index, { label: event.target.value })}
              />
            </label>
            <label className="report-field report-field-color">
              <span>color（可空）</span>
              <span className="report-color-input">
                <input
                  type="color"
                  value={COLOR_PATTERN.test(source.color ?? '') ? (source.color as string) : '#0b57d0'}
                  aria-label={`来源 ${source.id} 颜色`}
                  onChange={(event) => update(index, { color: event.target.value })}
                />
                <input
                  type="text"
                  className="input"
                  value={source.color ?? ''}
                  placeholder="#f5c518（留空自动）"
                  onChange={(event) => update(index, { color: event.target.value })}
                />
              </span>
            </label>
            <button
              type="button"
              className="btn btn-danger btn-small"
              data-testid={`${idPrefix}-source-remove-${index}`}
              onClick={() => remove(index)}
            >
              删除来源
            </button>
            {unknown ? (
              <p className="field-warning" data-testid={`${idPrefix}-source-warning-${index}`}>
                该 key 不在当前表单配置中（同步/预览会给出 warning，报告里该来源为空）。
              </p>
            ) : null}
          </div>
        );
      })}
      <button
        type="button"
        className="btn btn-secondary btn-small"
        data-testid={`${idPrefix}-source-add`}
        disabled={list.length >= max}
        onClick={add}
      >
        添加来源（{list.length}/{max}）
      </button>
    </div>
  );
}

/* ------------------------------------------------------------------ */
/* 数字上限：「不限」开关                                              */
/* ------------------------------------------------------------------ */

export function LimitInput({
  value,
  onChange,
  label,
  defaultUnlimited = true,
  idPrefix,
}: {
  value: number | null | undefined;
  onChange: (value: number | null) => void;
  label: string;
  /** true：undefined/null 都按「不限」显示；false（settings）：undefined 表示用默认值 */
  defaultUnlimited?: boolean;
  idPrefix: string;
}) {
  const unlimited = value === null || value === undefined;
  return (
    <div className="report-limit" data-testid={`${idPrefix}-limit`}>
      <span className="report-field-label">{label}</span>
      <label className="report-check">
        <input
          type="checkbox"
          data-testid={`${idPrefix}-limit-unlimited`}
          checked={unlimited}
          onChange={(event) => onChange(event.target.checked ? null : 10)}
        />
        不限（null）
      </label>
      {!unlimited ? (
        <input
          type="number"
          className="input report-input-number"
          min={1}
          max={10000}
          step={1}
          data-testid={`${idPrefix}-limit-value`}
          value={typeof value === 'number' ? value : ''}
          onChange={(event) => {
            const raw = event.target.value;
            if (raw === '') {
              onChange(null);
              return;
            }
            const parsed = Number(raw);
            onChange(Number.isFinite(parsed) ? Math.trunc(parsed) : null);
          }}
        />
      ) : null}
    </div>
  );
}

/* ------------------------------------------------------------------ */
/* window（rate）                                                      */
/* ------------------------------------------------------------------ */

function WindowEditor({
  processor,
  onChange,
  idPrefix,
}: {
  processor: ReportProcessor;
  onChange: (patch: Partial<ReportProcessor>) => void;
  idPrefix: string;
}) {
  const window = processor.window ?? { mode: 'all' as const, count: null };
  const mode = window.mode === 'latest' ? 'latest' : 'all';
  return (
    <div className="report-processor-row" data-testid={`${idPrefix}-window`}>
      <label className="report-field">
        <span>窗口 window.mode</span>
        <select
          className="input"
          value={mode}
          data-testid={`${idPrefix}-window-mode`}
          onChange={(event) =>
            onChange({
              window: {
                mode: event.target.value === 'latest' ? 'latest' : 'all',
                count: mode === 'latest' ? (window.count ?? null) : null,
              },
            })
          }
        >
          <option value="all">all · 全部已有行</option>
          <option value="latest">latest · 最近 count 行</option>
        </select>
      </label>
      {mode === 'latest' ? (
        <label className="report-field">
          <span>count（空 = 全部已有行）</span>
          <input
            type="number"
            className="input report-input-number"
            min={1}
            max={10000}
            value={typeof window.count === 'number' ? window.count : ''}
            data-testid={`${idPrefix}-window-count`}
            onChange={(event) => {
              const raw = event.target.value;
              onChange({
                window: {
                  mode: 'latest',
                  count: raw === '' ? null : Math.trunc(Number(raw)) || null,
                },
              });
            }}
          />
        </label>
      ) : null}
    </div>
  );
}

function parseEqualsText(text: string): unknown {
  const trimmed = text.trim();
  if (trimmed === '') return undefined;
  if (trimmed === 'true') return true;
  if (trimmed === 'false') return false;
  if (trimmed === 'null') return null;
  if (/^-?\d+(\.\d+)?$/.test(trimmed)) return Number(trimmed);
  return text;
}

function equalsText(value: unknown): string {
  if (value === undefined) return '';
  if (typeof value === 'string') return value;
  if (typeof value === 'number' || typeof value === 'boolean') return String(value);
  return JSON.stringify(value);
}

function EqualsInput({
  processor,
  onChange,
  idPrefix,
  placeholder,
}: {
  processor: ReportProcessor;
  onChange: (patch: Partial<ReportProcessor>) => void;
  idPrefix: string;
  placeholder?: string;
}) {
  return (
    <label className="report-field">
      <span>equals（留空=未设置；true/false/数字按字面解析）</span>
      <input
        type="text"
        className="input"
        value={equalsText(processor.equals)}
        placeholder={placeholder ?? '例如 flower'}
        data-testid={`${idPrefix}-equals`}
        onChange={(event) => onChange({ equals: parseEqualsText(event.target.value) })}
      />
    </label>
  );
}

function MappingEditor({
  mapping,
  onChange,
  idPrefix,
}: {
  mapping: Record<string, number> | undefined;
  onChange: (mapping: Record<string, number> | undefined) => void;
  idPrefix: string;
}) {
  const current: Record<string, number> = {
    tip_over: 1,
    drop: 2,
    yaw: 2,
    fine: 4,
    ...(mapping ?? {}),
  };
  const keys = ['tip_over', 'drop', 'yaw', 'fine'];
  const extraKeys = Object.keys(current).filter((key) => !keys.includes(key));
  return (
    <div className="report-processor-row" data-testid={`${idPrefix}-mapping`}>
      <span className="report-field-label">mapping（症状最低分；留空=用默认 1/2/2/4）</span>
      {[...keys, ...extraKeys].map((key) => (
        <label className="report-field" key={key}>
          <span>{key}</span>
          <input
            type="number"
            className="input report-input-number"
            step={1}
            value={current[key] ?? 0}
            data-testid={`${idPrefix}-mapping-${key}`}
            onChange={(event) => {
              const parsed = Number(event.target.value);
              const next = { ...current, [key]: Number.isFinite(parsed) ? parsed : 0 };
              onChange(next);
            }}
          />
        </label>
      ))}
    </div>
  );
}

/* ------------------------------------------------------------------ */
/* 通用标量 processor（overview metric 列 / tactic metric 块）           */
/* ------------------------------------------------------------------ */

const SOURCE_SELECT_TYPES: ScalarProcessorType[] = [
  'mean',
  'sum',
  'min',
  'max',
  'median',
  'count',
  'count_distinct',
  'rate',
  'latest',
  'first',
  'all',
  'unique_all',
];

/** 类型切换时按契约重置参数（保留已选 source 与来源别名无关的字段）。 */
export function nextScalarProcessor(
  type: ScalarProcessorType,
  previous: ReportProcessor | undefined,
): ReportProcessor {
  const source = previous?.source;
  switch (type) {
    case 'mean':
    case 'sum':
    case 'min':
    case 'max':
    case 'median':
      return { type, ...(source ? { source } : {}), dropOutOfRange: true, legacyRating: false };
    case 'rate':
      return {
        type,
        ...(source ? { source } : {}),
        window: { mode: 'all', count: null },
        dropOutOfRange: true,
      };
    case 'formula':
      return { type, formula: previous?.formula ?? '' };
    case 'builtin':
      return { type, name: previous?.name ?? 'auto_stability' };
    case 'first_non_empty':
      // 契约：first_non_empty 无可选 source，后端遇到非空 source 会直接拒绝保存。
      return { type };
    default:
      return { type, ...(source ? { source } : {}) };
  }
}

export function ScalarProcessorEditor({
  processor,
  onChange,
  sources,
  idPrefix,
}: {
  processor: ReportProcessor | undefined;
  onChange: (processor: ReportProcessor) => void;
  sources: ReportSource[];
  idPrefix: string;
}) {
  const current: ReportProcessor = processor ?? { type: 'mean' };
  const type = (SCALAR_PROCESSOR_OPTIONS.some((item) => item.value === current.type)
    ? current.type
    : 'mean') as ScalarProcessorType;
  const aliasOptions = (Array.isArray(sources) ? sources : []).map((source) => source.id).filter(Boolean);
  const patch = (value: Partial<ReportProcessor>) => onChange(patchProcessor(current, value));
  const hint = PROCESSOR_HINT[type] ?? '';

  return (
    <div className="report-processor" data-testid={`${idPrefix}-processor`}>
      <label className="report-field">
        <span>processor.type</span>
        <select
          className="input"
          value={type}
          data-testid={`${idPrefix}-processor-type`}
          onChange={(event) =>
            onChange(nextScalarProcessor(event.target.value as ScalarProcessorType, current))
          }
        >
          {SCALAR_PROCESSOR_OPTIONS.map((option) => (
            <option key={option.value} value={option.value}>
              {option.label}
            </option>
          ))}
        </select>
      </label>
      {hint ? <p className="field-hint">{hint}</p> : null}

      {SOURCE_SELECT_TYPES.includes(type) ? (
        <label className="report-field">
          <span>source（别名；多来源时必填，只能选一个）</span>
          <select
            className="input"
            value={current.source ?? ''}
            data-testid={`${idPrefix}-processor-source`}
            onChange={(event) => patch({ source: event.target.value || undefined })}
          >
            <option value="">自动（来源为空时用唯一来源）</option>
            {aliasOptions.map((alias) => (
              <option key={alias} value={alias}>
                {alias}
              </option>
            ))}
          </select>
        </label>
      ) : null}

      {(type === 'mean' || type === 'sum' || type === 'min' || type === 'max' || type === 'median') && (
        <div className="report-processor-row">
          <label className="report-check">
            <input
              type="checkbox"
              checked={current.dropOutOfRange !== false}
              data-testid={`${idPrefix}-processor-drop`}
              onChange={(event) => patch({ dropOutOfRange: event.target.checked })}
            />
            dropOutOfRange（按 forms.json 当前字段 min/max 剔除越界，缺省 true）
          </label>
          <label className="report-check">
            <input
              type="checkbox"
              checked={current.legacyRating === true}
              data-testid={`${idPrefix}-processor-legacy`}
              onChange={(event) => patch({ legacyRating: event.target.checked })}
            />
            legacyRating（true 时把 &gt;5 的旧 0–10 评分换算，缺省 false）
          </label>
        </div>
      )}

      {type === 'rate' ? (
        <>
          <WindowEditor processor={current} onChange={patch} idPrefix={idPrefix} />
          <EqualsInput processor={current} onChange={patch} idPrefix={idPrefix} />
          <div className="report-processor-row">
            <label className="report-check">
              <input
                type="checkbox"
                checked={current.dropOutOfRange !== false}
                data-testid={`${idPrefix}-processor-drop`}
                onChange={(event) => patch({ dropOutOfRange: event.target.checked })}
              />
              dropOutOfRange（对数值越界剔除，缺省 true）
            </label>
          </div>
        </>
      ) : null}

      {type === 'formula' ? (
        <>
          <label className="report-field">
            <span>formula 文本（1–2000 字符；别名只能在聚合函数参数位置使用）</span>
            <textarea
              className="input report-formula"
              rows={4}
              value={typeof current.formula === 'string' ? current.formula : ''}
              data-testid={`${idPrefix}-processor-formula`}
              placeholder="例如：if(mean(pollen) > 0.5, round(mean(pollen) * 100, 1), 0)"
              onChange={(event) => patch({ formula: event.target.value })}
            />
          </label>
          <p className="field-hint" data-testid={`${idPrefix}-processor-aliases`}>
            可用别名（来自 sources[].id）：{aliasOptions.length ? aliasOptions.join('、') : '（还没有来源别名）'}
          </p>
          <p className="field-hint">
            支持：数字、括号、+ - * /、一元 -、比较 &lt; &lt;= &gt; &gt;= == !=、and/or/not、if(cond,a,b)、
            round(x,n)、abs(x)、coalesce(a,...)，以及聚合函数 mean/sum/min/max/median/rate/latest/first/count/count_distinct(alias)。
            运行期除零、空样本参与算术返回 null；不允许属性访问、下标、lambda、赋值、导入或任意代码执行。
          </p>
        </>
      ) : null}

      {type === 'builtin' ? (
        <>
          <label className="report-field">
            <span>builtin.name</span>
            <select
              className="input"
              value={typeof current.name === 'string' ? current.name : 'auto_stability'}
              data-testid={`${idPrefix}-processor-builtin-name`}
              onChange={(event) => patch({ name: event.target.value as BuiltinProcessorName })}
            >
              {BUILTIN_OPTIONS.map((option) => (
                <option key={option.value} value={option.value}>
                  {option.label}
                </option>
              ))}
            </select>
          </label>
          <p className="field-hint">
            {BUILTIN_HINT[typeof current.name === 'string' ? current.name : 'auto_stability'] ?? ''}
          </p>
          <p className="field-hint" data-testid={`${idPrefix}-processor-builtin-aliases`}>
            必须提供的来源别名：
            {BUILTIN_ALIASES[typeof current.name === 'string' ? current.name : 'auto_stability'] ?? '—'}
            （在 sources 里把 id 设成这些别名）
          </p>
          {current.name === 'collision_score' ? (
            <MappingEditor
              mapping={current.mapping}
              idPrefix={idPrefix}
              onChange={(mapping) => patch({ mapping })}
            />
          ) : null}
          {current.name === 'last60_flower' ? (
            <EqualsInput processor={current} onChange={patch} idPrefix={idPrefix} placeholder="flower（缺省）" />
          ) : null}
        </>
      ) : null}
    </div>
  );
}

/* ------------------------------------------------------------------ */
/* 战术块 processor（按 kind）                                         */
/* ------------------------------------------------------------------ */

export function TacticProcessorEditor({
  kind,
  processor,
  onChange,
  sources,
  idPrefix,
}: {
  kind: TacticBlockKind;
  processor: ReportProcessor | undefined;
  onChange: (processor: ReportProcessor) => void;
  sources: ReportSource[];
  idPrefix: string;
}) {
  if (kind === 'metric') {
    return (
      <ScalarProcessorEditor
        processor={processor}
        onChange={onChange}
        sources={sources}
        idPrefix={idPrefix}
      />
    );
  }
  const current: ReportProcessor = processor ?? createDefaultProcessor(kind);
  const patch = (value: Partial<ReportProcessor>) => onChange(patchProcessor(current, value));
  const options = TACTIC_PROCESSOR_TYPE_OPTIONS[kind] ?? [];
  const currentType = options.some((option) => option.value === current.type)
    ? current.type
    : (options[0]?.value ?? '');

  return (
    <div className="report-processor" data-testid={`${idPrefix}-processor`}>
      <label className="report-field">
        <span>processor.type</span>
        <select
          className="input"
          value={currentType}
          data-testid={`${idPrefix}-processor-type`}
          onChange={(event) => {
            const next = event.target.value;
            // 保持 limit/verdictOverride 等公共字段，只换 type
            onChange(patchProcessor(current, { type: next }));
          }}
        >
          {options.map((option) => (
            <option key={option.value} value={option.value}>
              {option.label}
            </option>
          ))}
        </select>
      </label>

      {(kind === 'tap_dots' || kind === 'paths') && (
        <>
          <LimitInput
            value={current.limit}
            onChange={(limit) => patch({ limit })}
            label={kind === 'tap_dots' ? 'limit（每个来源最多点数；null=不限）' : 'limit（所有来源合计最多条数；null=不限）'}
            idPrefix={idPrefix}
          />
          {kind === 'tap_dots' ? (
            <label className="report-check">
              <input
                type="checkbox"
                checked={current.verdictOverride !== false}
                data-testid={`${idPrefix}-processor-verdict`}
                onChange={(event) => patch({ verdictOverride: event.target.checked })}
              />
              verdictOverride（true 时有有效裁决则只用裁决点集；缺省 true）
            </label>
          ) : null}
        </>
      )}

      {kind === 'rate' ? (
        <>
          <WindowEditor processor={current} onChange={patch} idPrefix={idPrefix} />
          <EqualsInput processor={current} onChange={patch} idPrefix={idPrefix} />
          <label className="report-check">
            <input
              type="checkbox"
              checked={current.dropOutOfRange !== false}
              data-testid={`${idPrefix}-processor-drop`}
              onChange={(event) => patch({ dropOutOfRange: event.target.checked })}
            />
            dropOutOfRange（对数值越界剔除，缺省 true）
          </label>
        </>
      ) : null}

      {kind === 'collision' ? (
        <>
          <MappingEditor
            mapping={current.mapping}
            idPrefix={idPrefix}
            onChange={(mapping) => patch({ mapping })}
          />
          <LimitInput
            value={current.limit}
            onChange={(limit) => patch({ limit })}
            label="limit（只限制返回 items 条数；null=不限）"
            idPrefix={idPrefix}
          />
        </>
      ) : null}
    </div>
  );
}

/* ------------------------------------------------------------------ */
/* settings（冲突/总结/照片上限）                                       */
/* ------------------------------------------------------------------ */

export function SettingsLimitInput({
  value,
  onChange,
  label,
  idPrefix,
  fallback,
}: {
  value: number | null | undefined;
  onChange: (value: number | null) => void;
  label: string;
  idPrefix: string;
  /** 缺省值（undefined = 用默认值） */
  fallback: number;
}) {
  const unlimited = value === null;
  const effective = typeof value === 'number' ? value : fallback;
  return (
    <div className="report-limit" data-testid={`${idPrefix}-settings-limit`}>
      <label className="report-field">
        <span>
          {label}（缺省 {fallback}）
        </span>
        <span className="report-color-input">
          <label className="report-check">
            <input
              type="checkbox"
              data-testid={`${idPrefix}-settings-unlimited`}
              checked={unlimited}
              onChange={(event) => onChange(event.target.checked ? null : fallback)}
            />
            不限
          </label>
          {!unlimited ? (
            <input
              type="number"
              className="input report-input-number"
              min={1}
              max={10000}
              step={1}
              data-testid={`${idPrefix}-settings-value`}
              value={effective}
              onChange={(event) => {
                const raw = event.target.value;
                if (raw === '') {
                  onChange(null);
                  return;
                }
                const parsed = Number(raw);
                onChange(Number.isFinite(parsed) ? Math.trunc(parsed) : fallback);
              }}
            />
          ) : null}
        </span>
      </label>
    </div>
  );
}
