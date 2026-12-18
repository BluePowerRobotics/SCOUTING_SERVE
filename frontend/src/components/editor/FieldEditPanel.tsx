import { useEffect, useState } from 'react';
import type {
  ChoiceOption,
  FieldDef,
  FieldPreset,
  FieldType,
  FormSection,
  HiddenWhen,
  NormPoint,
} from '../../api/types';
import {
  FIELD_KEY_PATTERN,
  FIELD_TYPES,
  FIELD_TYPE_OPTIONS,
  cloneField,
  fieldTypeLabel,
  historicalKeySet,
} from '../../lib/editor';

type AnyField = Record<string, unknown>;

interface FieldEditPanelProps {
  mode: 'add' | 'edit';
  /** 打开面板时的字段副本（编辑模式 = 原字段对象，含 help/visible/未知旧属性；新增模式 = 空白新题）。 */
  initialField: FieldDef;
  /** 草稿中除正在编辑的题以外的全部字段（联动目标 / extras / 预设 fills 的候选）。 */
  otherFields: FieldDef[];
  /** 草稿中其它题已占用的 key（新增题唯一性校验）。 */
  existingKeys: string[];
  /** field-keys 的历史 key 集合；失败降级时由调用方传入已发布 key。 */
  historicalKeys: string[];
  /** 已发布该表的 key（标注复用/新 key）。 */
  publishedKeys: string[];
  sections: FormSection[];
  /** 正在编辑的题被哪一题作为 extras 子题引用（被选为子题的题不能再有 extras）。 */
  extraParentKey: string | null;
  onCancel: () => void;
  onSave: (field: FieldDef) => void;
}

const NUMBER_PROPS: Array<{
  name: 'min' | 'max' | 'step' | 'max_length' | 'max_count' | 'max_points' | 'max_points_per_path' | 'max_paths';
  label: string;
  hint: string;
}> = [
  { name: 'min', label: '最小值 min', hint: '数字/打点/路径等按题型生效' },
  { name: 'max', label: '最大值 max', hint: '数字/打点/路径等按题型生效' },
  { name: 'step', label: '步长 step', hint: '数字题步长' },
  { name: 'max_length', label: '最大长度 max_length', hint: '文本题字数上限' },
  { name: 'max_count', label: '最大数量 max_count', hint: '多选等数量上限' },
  { name: 'max_points', label: '最大点数 max_points', hint: '打点题上限' },
  { name: 'max_points_per_path', label: '每条路径最大点数 max_points_per_path', hint: '路径题上限' },
  { name: 'max_paths', label: '最大路径数 max_paths', hint: '路径题上限' },
];

function valuesToText(values: unknown[] | undefined): string {
  if (!Array.isArray(values)) return '';
  return values
    .map((value) => (typeof value === 'string' ? value : JSON.stringify(value)))
    .join('\n');
}

/** 每行一个值：数字 / true / false / 带引号字符串按 JSON 解析，其余按原文当字符串。 */
function parseValueLines(text: string): unknown[] {
  return text
    .split(/\r?\n/)
    .map((line) => line.trim())
    .filter((line) => line !== '')
    .map((line) => {
      try {
        return JSON.parse(line) as unknown;
      } catch {
        return line;
      }
    });
}

/**
 * 题目编辑面板（docs/29 §4.2）：覆盖字段的全部定义属性；`help` 与未知旧属性不显示、
 * 不提供编辑，但保存时基于原字段对象展开（不是重建），因此原样保留；`visible` 同样保留。
 * 本地不做完整服务端校验（允许存下未完成草稿），只校验保存所必需的 key / label / 联动。
 */
export function FieldEditPanel({
  mode,
  initialField,
  otherFields,
  existingKeys,
  historicalKeys,
  publishedKeys,
  sections,
  extraParentKey,
  onCancel,
  onSave,
}: FieldEditPanelProps) {
  const [field, setField] = useState<FieldDef>(() => cloneField(initialField));
  const [error, setError] = useState('');
  const [hiddenEnabled, setHiddenEnabled] = useState(() => Boolean(initialField.hidden_when));
  const [hiddenTarget, setHiddenTarget] = useState(() => initialField.hidden_when?.field ?? '');
  const [inText, setInText] = useState(() => valuesToText(initialField.hidden_when?.in));
  const [notInText, setNotInText] = useState(() => valuesToText(initialField.hidden_when?.not_in));

  const originalType = initialField.type;
  const originalKey = initialField.key;
  // 只有「修改已发布题」才存在同 key 改类型的风险；新增题没有历史数据，不弹警告。
  const warnOnTypeChange = mode === 'edit' && publishedKeys.includes(originalKey);

  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        event.preventDefault();
        onCancel();
      }
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [onCancel]);

  const raw = field as unknown as AnyField;
  const options: ChoiceOption[] = Array.isArray(field.options) ? field.options : [];
  const presets: FieldPreset[] = Array.isArray(field.presets) ? field.presets : [];
  const extras = Array.isArray(field.extras) ? field.extras : [];
  const historical = historicalKeySet(historicalKeys, publishedKeys);
  const keyText = (field.key ?? '').trim();
  const keyIsHistorical = keyText !== '' && historical.has(keyText);

  function patch(changes: Partial<FieldDef>) {
    setField((current) => ({ ...current, ...changes }) as FieldDef);
    setError('');
  }

  function unset(name: keyof FieldDef) {
    setField((current) => {
      const next = { ...(current as unknown as AnyField) };
      delete next[name as string];
      return next as unknown as FieldDef;
    });
    setError('');
  }

  function setNumber(name: keyof FieldDef, text: string) {
    const trimmed = text.trim();
    if (trimmed === '') {
      unset(name);
      return;
    }
    const value = Number(trimmed);
    if (!Number.isFinite(value)) return;
    patch({ [name]: value } as Partial<FieldDef>);
  }

  function numberText(name: keyof FieldDef): string {
    const value = raw[name as string];
    return typeof value === 'number' && Number.isFinite(value) ? String(value) : '';
  }

  /* ---------------- 选项（options） ---------------- */
  function setOptions(next: ChoiceOption[]) {
    if (next.length === 0) unset('options');
    else patch({ options: next });
  }

  function updateOption(index: number, updater: (option: ChoiceOption) => ChoiceOption) {
    setOptions(options.map((option, i) => (i === index ? updater(option) : option)));
  }

  function moveOption(index: number, delta: number) {
    const target = index + delta;
    if (target < 0 || target >= options.length) return;
    const next = [...options];
    [next[index], next[target]] = [next[target], next[index]];
    setOptions(next);
  }

  /* ---------------- 预设（presets） ---------------- */
  function setPresets(next: FieldPreset[]) {
    if (next.length === 0) unset('presets');
    else patch({ presets: next });
  }

  function updatePreset(index: number, updater: (preset: FieldPreset) => FieldPreset) {
    setPresets(presets.map((preset, i) => (i === index ? updater(preset) : preset)));
  }

  function updatePresetPoints(index: number, updater: (points: NormPoint[]) => NormPoint[]) {
    updatePreset(index, (preset) => ({
      ...preset,
      points: updater(Array.isArray(preset.points) ? preset.points : []),
    }));
  }

  function setPresetFill(index: number, key: string, value: boolean | number | undefined) {
    updatePreset(index, (preset) => {
      const fills: Record<string, boolean | number> = { ...(preset.fills ?? {}) };
      if (value === undefined) delete fills[key];
      else fills[key] = value;
      const next: FieldPreset = { ...preset };
      if (Object.keys(fills).length === 0) delete next.fills;
      else next.fills = fills;
      return next;
    });
  }

  /* ---------------- extras ---------------- */
  // 被其他题作为子题引用的 key（不能再被别的题选为子题）
  const claimedByOthers = new Set<string>();
  for (const other of otherFields) {
    if (Array.isArray(other.extras)) {
      for (const childKey of other.extras) {
        if (childKey !== originalKey) claimedByOthers.add(childKey);
      }
    }
  }
  const extraCandidates = otherFields.filter(
    (candidate) =>
      !(Array.isArray(candidate.extras) && candidate.extras.length > 0) &&
      !claimedByOthers.has(candidate.key),
  );
  const extrasEnabled = extraParentKey === null;

  function toggleExtra(key: string, checked: boolean) {
    const current = Array.isArray(field.extras) ? field.extras : [];
    const next = checked ? [...current, key] : current.filter((item) => item !== key);
    if (next.length === 0) unset('extras');
    else patch({ extras: next });
  }

  /* ---------------- fills 候选 ---------------- */
  const fillCandidates = otherFields.filter(
    (candidate) => candidate.type === 'boolean' || candidate.type === 'number',
  );
  const hiddenTargetOptions = otherFields;
  const hiddenTargetMissing =
    hiddenTarget !== '' && !otherFields.some((candidate) => candidate.key === hiddenTarget);
  const sectionMissing =
    Boolean(field.section) && !sections.some((section) => section.key === field.section);

  /* ---------------- 保存 ---------------- */
  function handleSave() {
    const key = (field.key ?? '').trim();
    if (!key) {
      setError('请填写题目 key。');
      return;
    }
    if (!FIELD_KEY_PATTERN.test(key)) {
      setError('key 必须以小写字母开头，只含小写字母、数字、下划线（^[a-z][a-z0-9_]*$）。');
      return;
    }
    if (existingKeys.includes(key)) {
      setError(`key「${key}」已在当前草稿中使用，不能重复。`);
      return;
    }
    if (!FIELD_TYPES.includes(field.type)) {
      setError('题型不在支持的 8 种之内。');
      return;
    }
    if ((field.label ?? '').trim() === '') {
      setError('题目 label（标题）必填。');
      return;
    }
    if (hiddenEnabled) {
      if (!hiddenTarget) {
        setError('联动隐藏（hidden_when）需要选择目标字段。');
        return;
      }
      if (hiddenTarget === key) {
        setError('联动隐藏（hidden_when）的目标不能是题目自己。');
        return;
      }
      if (hiddenTargetMissing) {
        setError(`联动目标「${hiddenTarget}」已不在当前草稿中，请重新选择或关闭联动。`);
        return;
      }
      if (parseValueLines(inText).length === 0 && parseValueLines(notInText).length === 0) {
        setError('联动隐藏（hidden_when）的 in / not_in 至少填一个值。');
        return;
      }
    }

    const next: AnyField = { ...(field as unknown as AnyField), key, label: field.label.trim() };
    if (hiddenEnabled) {
      const hiddenWhen: HiddenWhen = { field: hiddenTarget };
      const inValues = parseValueLines(inText);
      const notInValues = parseValueLines(notInText);
      if (inValues.length > 0) hiddenWhen.in = inValues;
      if (notInValues.length > 0) hiddenWhen.not_in = notInValues;
      next.hidden_when = hiddenWhen;
    } else {
      delete next.hidden_when;
    }

    if (warnOnTypeChange && next.type !== originalType) {
      const confirmed = window.confirm(
        `字段 ${key} 类型由「${fieldTypeLabel(originalType)}」改为「${fieldTypeLabel(field.type)}」：历史数据保留，旧值可能无法按新类型解释；写入后新表单按新类型展示。确定保存这处修改吗？`,
      );
      if (!confirmed) return;
    }
    onSave(next as unknown as FieldDef);
  }

  const title = mode === 'add' ? '新增题目' : `编辑题目 · ${originalKey}`;

  return (
    <div className="editor-modal-backdrop">
      <div
        className="editor-modal"
        role="dialog"
        aria-modal="true"
        aria-labelledby="editor-panel-title"
        data-testid="editor-field-panel"
      >
        <div className="editor-modal-head">
          <h2 id="editor-panel-title">{title}</h2>
          <button
            type="button"
            className="icon-btn"
            aria-label="关闭编辑面板"
            onClick={onCancel}
          >
            ✕
          </button>
        </div>

        <div className="editor-modal-body">
          {/* ---------- 基础 ---------- */}
          <section className="editor-panel-section">
            <h3 className="section-title">基础属性</h3>
            <div className="editor-form-row">
              <label className="editor-form-label" htmlFor="editor-field-key">
                题目 key <span className="required-tag">必填</span>
              </label>
              <div className="editor-form-control">
                {mode === 'edit' ? (
                  <input
                    id="editor-field-key"
                    className="text-input"
                    value={field.key}
                    readOnly
                    data-testid="editor-field-key"
                  />
                ) : (
                  <input
                    id="editor-field-key"
                    className="text-input"
                    value={field.key}
                    autoFocus
                    placeholder="例：auto_paths（小写字母开头，仅小写字母/数字/下划线）"
                    data-testid="editor-field-key"
                    onChange={(event) => patch({ key: event.target.value })}
                  />
                )}
                {mode === 'edit' ? (
                  <p className="field-hint">
                    已有题的 key 只读不可改（历史数据按 key 关联）。{keyIsHistorical ? '该 key 在历史 key 中。' : ''}
                  </p>
                ) : (
                  <>
                    <select
                      className="text-input editor-key-select"
                      value=""
                      aria-label="从历史 key 选择"
                      data-testid="editor-field-key-history"
                      onChange={(event) => {
                        if (event.target.value) patch({ key: event.target.value });
                      }}
                    >
                      <option value="">从历史 key 选择（可选）…</option>
                      {historicalKeys
                        .filter((key) => !existingKeys.includes(key))
                        .map((key) => (
                          <option key={key} value={key}>
                            {key}
                          </option>
                        ))}
                    </select>
                    <p className="field-hint">
                      {keyText === ''
                        ? '新 key 需符合 ^[a-z][a-z0-9_]*$，且在草稿内唯一；也可以从历史 key 里选一个复用。'
                        : keyIsHistorical
                          ? `复用历史 key：${keyText}（历史数据可继续读取，简报/总报告数据源暂未调整）`
                          : `新 key 无历史数据：${keyText}（简报/总报告数据源暂未调整）`}
                    </p>
                    {historicalKeys.length === 0 ? (
                      <p className="field-hint">
                        没有取到历史 key 列表（field-keys 不可用或为空），只能手填新 key。
                      </p>
                    ) : null}
                  </>
                )}
              </div>
            </div>

            <div className="editor-form-row">
              <label className="editor-form-label" htmlFor="editor-field-type">
                题型 type <span className="required-tag">必填</span>
              </label>
              <div className="editor-form-control">
                <select
                  id="editor-field-type"
                  className="text-input"
                  value={field.type}
                  data-testid="editor-field-type"
                  onChange={(event) => patch({ type: event.target.value as FieldType })}
                >
                  {FIELD_TYPE_OPTIONS.map((option) => (
                    <option key={option.value} value={option.value}>
                      {option.label}（{option.value}）
                    </option>
                  ))}
                </select>
                {warnOnTypeChange && field.type !== originalType ? (
                  <p className="field-warning" role="alert" data-testid="editor-type-warning">
                    改类型警告：字段 {field.key} 类型由「{fieldTypeLabel(originalType)}」改为「
                    {fieldTypeLabel(field.type)}」——历史数据保留，旧值可能无法按新类型解释；
                    保存前会再确认一次，同步后新表单按新类型展示。
                  </p>
                ) : (
                  <p className="field-hint">
                    已有题改类型会在保存前二次确认并警告：旧数据按新类型解释有风险。
                  </p>
                )}
              </div>
            </div>

            <div className="editor-form-row">
              <label className="editor-form-label" htmlFor="editor-field-label">
                标题 label <span className="required-tag">必填</span>
              </label>
              <div className="editor-form-control">
                <input
                  id="editor-field-label"
                  className="text-input"
                  value={field.label ?? ''}
                  data-testid="editor-field-label"
                  onChange={(event) => patch({ label: event.target.value })}
                />
              </div>
            </div>

            <div className="editor-form-row">
              <label className="editor-form-label" htmlFor="editor-field-note">
                说明 note
              </label>
              <div className="editor-form-control">
                <textarea
                  id="editor-field-note"
                  className="text-input"
                  rows={2}
                  value={field.note ?? ''}
                  placeholder="显示在题目下方的说明文字（可选）"
                  data-testid="editor-field-note"
                  onChange={(event) => {
                    if (event.target.value === '') unset('note');
                    else patch({ note: event.target.value });
                  }}
                />
              </div>
            </div>

            <div className="editor-form-row">
              <span className="editor-form-label">显示与必填</span>
              <div className="editor-form-control editor-check-row">
                <label className="editor-check">
                  <input
                    type="checkbox"
                    checked={field.core !== false}
                    data-testid="editor-field-core"
                    onChange={(event) => {
                      if (event.target.checked) {
                        if (initialField.core === true) patch({ core: true });
                        else unset('core');
                      } else {
                        patch({ core: false });
                      }
                    }}
                  />
                  core（常显题；取消勾选 = 收进「更多」组）
                </label>
                <label className="editor-check">
                  <input
                    type="checkbox"
                    checked={field.required === true}
                    data-testid="editor-field-required"
                    onChange={(event) => patch({ required: event.target.checked })}
                  />
                  required（必填）
                </label>
                <label className="editor-check">
                  <input
                    type="checkbox"
                    checked={field.notes !== false}
                    data-testid="editor-field-notes"
                    onChange={(event) => {
                      if (event.target.checked) {
                        // 默认即开启；原字段没写 notes 时勾选不新增属性，避免制造无意义的差异。
                        if (initialField.notes === true) patch({ notes: true });
                        else unset('notes');
                      } else {
                        patch({ notes: false });
                      }
                    }}
                  />
                  notes（显示每题「+」补充说明入口）
                </label>
              </div>
            </div>

            <div className="editor-form-row">
              <label className="editor-form-label" htmlFor="editor-field-section">
                分区 section
              </label>
              <div className="editor-form-control">
                <select
                  id="editor-field-section"
                  className="text-input"
                  value={field.section ?? ''}
                  data-testid="editor-field-section"
                  onChange={(event) => {
                    if (event.target.value === '') unset('section');
                    else patch({ section: event.target.value });
                  }}
                >
                  <option value="">（不指定，归入第一区）</option>
                  {sections.map((section) => (
                    <option key={section.key} value={section.key}>
                      {section.title || section.key}（{section.key}）
                    </option>
                  ))}
                  {sectionMissing ? (
                    <option value={field.section}>{field.section}（已不在当前 sections 中）</option>
                  ) : null}
                </select>
                <p className="field-hint">只能选已有分区；表单级 sections 的增删改暂不可编辑。</p>
              </div>
            </div>

            <p className="field-hint editor-preserve-hint">
              字段的 help 与未知旧属性会原样保留、界面不展示、不可编辑；visible 如存在也原样保留。
            </p>
          </section>

          {/* ---------- 数值/文本/图片/路径/打点 ---------- */}
          <section className="editor-panel-section">
            <h3 className="section-title">数值 / 文本 / 图片 / 路径 / 打点</h3>
            <div className="editor-number-grid">
              {NUMBER_PROPS.map((prop) => (
                <div className="editor-form-row" key={prop.name}>
                  <label className="editor-form-label" htmlFor={`editor-field-${prop.name}`}>
                    {prop.label}
                  </label>
                  <div className="editor-form-control">
                    <input
                      id={`editor-field-${prop.name}`}
                      className="text-input"
                      type="number"
                      step="any"
                      value={numberText(prop.name)}
                      placeholder="留空 = 不设置"
                      data-testid={`editor-field-${prop.name}`}
                      onChange={(event) => setNumber(prop.name, event.target.value)}
                    />
                    <p className="field-hint">{prop.hint}</p>
                  </div>
                </div>
              ))}
              <div className="editor-form-row">
                <span className="editor-form-label">多条路径 allow_multiple_paths</span>
                <div className="editor-form-control">
                  <label className="editor-check">
                    <input
                      type="checkbox"
                      checked={field.allow_multiple_paths !== false}
                      data-testid="editor-field-allow_multiple_paths"
                      onChange={(event) => {
                        if (event.target.checked) {
                          if (initialField.allow_multiple_paths === true) {
                            patch({ allow_multiple_paths: true });
                          } else {
                            unset('allow_multiple_paths');
                          }
                        } else {
                          patch({ allow_multiple_paths: false });
                        }
                      }}
                    />
                    允许画多条路径（取消勾选 = 只允许 1 条）
                  </label>
                </div>
              </div>
            </div>
            <p className="field-hint">min / max / step 等具体语义按题型生效；不适用的属性可留空，留空不会写入字段对象。</p>
          </section>

          {/* ---------- 选项 ---------- */}
          <section className="editor-panel-section">
            <h3 className="section-title">选项 options（single_choice / multi_choice）</h3>
            {options.length === 0 ? (
              <p className="field-hint">当前没有选项。单选题 / 多选题需要在这里添加选项。</p>
            ) : (
              <div className="editor-option-list">
                {options.map((option, index) => (
                  <div className="editor-option-row" key={index} data-testid={`editor-option-${index}`}>
                    <span className="editor-option-index">{index + 1}</span>
                    <input
                      className="text-input"
                      value={option.label ?? ''}
                      placeholder="选项文案 label"
                      aria-label="选项文案"
                      data-testid={`editor-option-label-${index}`}
                      onChange={(event) =>
                        updateOption(index, (current) => ({ ...current, label: event.target.value }))
                      }
                    />
                    <input
                      className="text-input"
                      value={option.key ?? ''}
                      placeholder="选项 key"
                      aria-label="选项 key"
                      data-testid={`editor-option-key-${index}`}
                      onChange={(event) =>
                        updateOption(index, (current) => ({ ...current, key: event.target.value }))
                      }
                    />
                    <label className="editor-check editor-option-primary">
                      <input
                        type="checkbox"
                        checked={option.primary === true}
                        data-testid={`editor-option-primary-${index}`}
                        onChange={(event) =>
                          updateOption(index, (current) => {
                            const next = { ...current };
                            if (event.target.checked) next.primary = true;
                            else delete next.primary;
                            return next;
                          })
                        }
                      />
                      primary
                    </label>
                    <select
                      className="text-input editor-option-group"
                      value={option.group ?? ''}
                      aria-label="选项分组 group"
                      data-testid={`editor-option-group-${index}`}
                      onChange={(event) =>
                        updateOption(index, (current) => {
                          const next = { ...current };
                          if (event.target.value === '') delete next.group;
                          else next.group = event.target.value;
                          return next;
                        })
                      }
                    >
                      <option value="">普通</option>
                      <option value="other">other（其他）</option>
                    </select>
                    <div className="editor-row-actions">
                      <button
                        type="button"
                        className="btn btn-secondary btn-small"
                        disabled={index === 0}
                        aria-label="选项上移"
                        onClick={() => moveOption(index, -1)}
                      >
                        ↑
                      </button>
                      <button
                        type="button"
                        className="btn btn-secondary btn-small"
                        disabled={index === options.length - 1}
                        aria-label="选项下移"
                        onClick={() => moveOption(index, 1)}
                      >
                        ↓
                      </button>
                      <button
                        type="button"
                        className="btn btn-danger btn-small"
                        data-testid={`editor-option-remove-${index}`}
                        onClick={() => setOptions(options.filter((_, i) => i !== index))}
                      >
                        删除
                      </button>
                    </div>
                  </div>
                ))}
              </div>
            )}
            <button
              type="button"
              className="btn btn-secondary btn-small"
              data-testid="editor-option-add"
              onClick={() => setOptions([...options, { key: '', label: '' }])}
            >
              添加选项
            </button>
          </section>

          {/* ---------- 预设 ---------- */}
          <section className="editor-panel-section">
            <h3 className="section-title">预设 presets（path_list）</h3>
            {presets.length === 0 ? (
              <p className="field-hint">当前没有预设。路径题可在这里添加「一键预设」。</p>
            ) : (
              presets.map((preset, index) => {
                const points = Array.isArray(preset.points) ? preset.points : [];
                const fills = preset.fills ?? {};
                return (
                  <div className="editor-preset-card" key={index} data-testid={`editor-preset-${index}`}>
                    <div className="editor-preset-head">
                      <strong>预设 {index + 1}</strong>
                      <button
                        type="button"
                        className="btn btn-danger btn-small"
                        data-testid={`editor-preset-remove-${index}`}
                        onClick={() => setPresets(presets.filter((_, i) => i !== index))}
                      >
                        删除预设
                      </button>
                    </div>
                    <div className="editor-preset-fields">
                      <label className="editor-form-label" htmlFor={`editor-preset-key-${index}`}>
                        预设 key
                      </label>
                      <input
                        id={`editor-preset-key-${index}`}
                        className="text-input"
                        value={preset.key ?? ''}
                        data-testid={`editor-preset-key-${index}`}
                        onChange={(event) =>
                          updatePreset(index, (current) => ({ ...current, key: event.target.value }))
                        }
                      />
                      <label className="editor-form-label" htmlFor={`editor-preset-label-${index}`}>
                        预设标题 label
                      </label>
                      <input
                        id={`editor-preset-label-${index}`}
                        className="text-input"
                        value={preset.label ?? ''}
                        data-testid={`editor-preset-label-${index}`}
                        onChange={(event) =>
                          updatePreset(index, (current) => ({ ...current, label: event.target.value }))
                        }
                      />
                      <label className="editor-form-label" htmlFor={`editor-preset-note-${index}`}>
                        预设说明 note
                      </label>
                      <input
                        id={`editor-preset-note-${index}`}
                        className="text-input"
                        value={preset.note ?? ''}
                        data-testid={`editor-preset-note-${index}`}
                        onChange={(event) => {
                          const value = event.target.value;
                          updatePreset(index, (current) => {
                            const next = { ...current };
                            if (value === '') delete next.note;
                            else next.note = value;
                            return next;
                          });
                        }}
                      />
                    </div>

                    <div className="editor-preset-block">
                      <p className="editor-preset-block-title">
                        路径点 points（归一化 0–1 的 [x, y] 列表）
                      </p>
                      {points.map((point, pointIndex) => (
                        <div className="editor-point-row" key={pointIndex}>
                          <span className="editor-point-index">点 {pointIndex + 1}</span>
                          <label className="editor-inline-field">
                            x
                            <input
                              className="text-input"
                              type="number"
                              step="0.01"
                              min="0"
                              max="1"
                              value={String(point[0] ?? 0)}
                              data-testid={`editor-preset-${index}-point-${pointIndex}-x`}
                              onChange={(event) => {
                                const value = event.target.value === '' ? 0 : Number(event.target.value);
                                if (!Number.isFinite(value)) return;
                                updatePresetPoints(index, (current) =>
                                  current.map((item, i) =>
                                    i === pointIndex
                                      ? ([Math.min(1, Math.max(0, value)), item[1]] as NormPoint)
                                      : item,
                                  ),
                                );
                              }}
                            />
                          </label>
                          <label className="editor-inline-field">
                            y
                            <input
                              className="text-input"
                              type="number"
                              step="0.01"
                              min="0"
                              max="1"
                              value={String(point[1] ?? 0)}
                              data-testid={`editor-preset-${index}-point-${pointIndex}-y`}
                              onChange={(event) => {
                                const value = event.target.value === '' ? 0 : Number(event.target.value);
                                if (!Number.isFinite(value)) return;
                                updatePresetPoints(index, (current) =>
                                  current.map((item, i) =>
                                    i === pointIndex
                                      ? ([item[0], Math.min(1, Math.max(0, value))] as NormPoint)
                                      : item,
                                  ),
                                );
                              }}
                            />
                          </label>
                          <button
                            type="button"
                            className="btn btn-secondary btn-small"
                            onClick={() =>
                              updatePresetPoints(index, (current) =>
                                current.filter((_, i) => i !== pointIndex),
                              )
                            }
                          >
                            删除点
                          </button>
                        </div>
                      ))}
                      <button
                        type="button"
                        className="btn btn-secondary btn-small"
                        data-testid={`editor-preset-${index}-point-add`}
                        onClick={() =>
                          updatePresetPoints(index, (current) => [...current, [0, 0] as NormPoint])
                        }
                      >
                        添加点
                      </button>
                    </div>

                    <div className="editor-preset-block">
                      <p className="editor-preset-block-title">
                        自动填充 fills（从本表已有 boolean / number 题里多选）
                      </p>
                      {fillCandidates.length === 0 ? (
                        <p className="field-hint">当前草稿里没有可填的 boolean / number 题。</p>
                      ) : (
                        <div className="editor-fill-list">
                          {fillCandidates.map((candidate) => {
                            const included = Object.prototype.hasOwnProperty.call(fills, candidate.key);
                            return (
                              <div className="editor-fill-row" key={candidate.key}>
                                <label className="editor-check">
                                  <input
                                    type="checkbox"
                                    checked={included}
                                    data-testid={`editor-preset-${index}-fill-${candidate.key}`}
                                    onChange={(event) =>
                                      setPresetFill(
                                        index,
                                        candidate.key,
                                        event.target.checked
                                          ? candidate.type === 'boolean'
                                            ? true
                                            : 0
                                          : undefined,
                                      )
                                    }
                                  />
                                  {candidate.key}（{candidate.label}）
                                </label>
                                {included && candidate.type === 'number' ? (
                                  <input
                                    className="text-input editor-fill-number"
                                    type="number"
                                    step="any"
                                    value={typeof fills[candidate.key] === 'number' ? String(fills[candidate.key]) : '0'}
                                    aria-label={`${candidate.key} 填充值`}
                                    onChange={(event) => {
                                      const value = event.target.value === '' ? 0 : Number(event.target.value);
                                      if (!Number.isFinite(value)) return;
                                      setPresetFill(index, candidate.key, value);
                                    }}
                                  />
                                ) : null}
                              </div>
                            );
                          })}
                        </div>
                      )}
                    </div>
                  </div>
                );
              })
            )}
            <button
              type="button"
              className="btn btn-secondary btn-small"
              data-testid="editor-preset-add"
              onClick={() =>
                setPresets([
                  ...presets,
                  {
                    key: '',
                    label: '',
                    points: [],
                  },
                ])
              }
            >
              添加预设
            </button>
          </section>

          {/* ---------- 联动与附加 ---------- */}
          <section className="editor-panel-section">
            <h3 className="section-title">联动与附加（hidden_when / extras）</h3>

            <div className="editor-form-row">
              <span className="editor-form-label">联动隐藏 hidden_when</span>
              <div className="editor-form-control">
                <label className="editor-check">
                  <input
                    type="checkbox"
                    checked={hiddenEnabled}
                    data-testid="editor-hidden-enabled"
                    onChange={(event) => setHiddenEnabled(event.target.checked)}
                  />
                  启用联动隐藏（满足条件时该题不显示、不校验、不提交）
                </label>
                {hiddenEnabled ? (
                  <>
                    <label className="editor-form-label" htmlFor="editor-hidden-target">
                      目标字段 / 条件触发
                    </label>
                    <select
                      id="editor-hidden-target"
                      className="text-input"
                      value={hiddenTarget}
                      data-testid="editor-hidden-target"
                      onChange={(event) => {
                        setHiddenTarget(event.target.value);
                        setError('');
                      }}
                    >
                      <option value="">请选择目标字段…</option>
                      {hiddenTargetOptions.map((candidate) => (
                        <option key={candidate.key} value={candidate.key}>
                          {candidate.key}（{candidate.label}）
                        </option>
                      ))}
                      {hiddenTargetMissing ? (
                        <option value={hiddenTarget}>{hiddenTarget}（已不在当前草稿中）</option>
                      ) : null}
                    </select>
                    <label className="editor-form-label" htmlFor="editor-hidden-in">
                      in 值列表（命中即隐藏）
                    </label>
                    <textarea
                      id="editor-hidden-in"
                      className="text-input"
                      rows={3}
                      value={inText}
                      placeholder={'每行一个值，例：yes\n或 true / 0'}
                      data-testid="editor-hidden-in"
                      onChange={(event) => {
                        setInText(event.target.value);
                        setError('');
                      }}
                    />
                    <label className="editor-form-label" htmlFor="editor-hidden-not-in">
                      not_in 值列表（不在其中才隐藏）
                    </label>
                    <textarea
                      id="editor-hidden-not-in"
                      className="text-input"
                      rows={3}
                      value={notInText}
                      placeholder={'每行一个值；in 与 not_in 至少填一个'}
                      data-testid="editor-hidden-not-in"
                      onChange={(event) => {
                        setNotInText(event.target.value);
                        setError('');
                      }}
                    />
                    <p className="field-hint">
                      每行一个值：数字 / true / false / 带引号字符串按 JSON 解析，其余按原文当文字。
                      in 与 not_in 至少填一个；保存时会合并成 hidden_when:{'{'}"field","in / not_in"{'}'}。
                    </p>
                  </>
                ) : null}
              </div>
            </div>

            <div className="editor-form-row">
              <span className="editor-form-label">附加子题 extras</span>
              <div className="editor-form-control">
                {!extrasEnabled ? (
                  <p className="field-warning" role="status">
                    该题被「{extraParentKey}」作为子题引用（extras），被选为子题的题不能再有自己的 extras；
                    如需调整请先编辑「{extraParentKey}」。
                  </p>
                ) : extraCandidates.length === 0 ? (
                  <p className="field-hint">当前没有可选的子题（不能选自己；有自己子题的题不能作为子题）。</p>
                ) : (
                  <div className="editor-extra-list">
                    {extraCandidates.map((candidate) => (
                      <label className="editor-check" key={candidate.key}>
                        <input
                          type="checkbox"
                          checked={extras.includes(candidate.key)}
                          disabled={!extrasEnabled}
                          data-testid={`editor-extra-${candidate.key}`}
                          onChange={(event) => toggleExtra(candidate.key, event.target.checked)}
                        />
                        {candidate.key}（{candidate.label}）
                      </label>
                    ))}
                  </div>
                )}
                <p className="field-hint">
                  被选为子题的题不能再有 extras；有子题的题不能作为子题；不能选自己。
                </p>
              </div>
            </div>
          </section>
        </div>

        <div className="editor-modal-foot">
          {error ? (
            <p className="field-error" role="alert" data-testid="editor-panel-error">
              {error}
            </p>
          ) : null}
          <div className="editor-modal-actions">
            <button
              type="button"
              className="btn btn-secondary"
              data-testid="editor-panel-cancel"
              onClick={onCancel}
            >
              取消
            </button>
            <button
              type="button"
              className="btn btn-primary"
              data-testid="editor-panel-save"
              onClick={handleSave}
            >
              保存题目
            </button>
          </div>
        </div>
      </div>
    </div>
  );
}
