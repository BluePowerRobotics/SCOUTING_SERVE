import { useCallback, useEffect, useMemo, useState } from 'react';
import { deleteAdminVerdict, getAdminConflicts, putAdminVerdict } from '../../api/client';
import type {
  ConflictField,
  ConflictItem,
  ConflictListResponse,
  FieldDef,
  FieldType,
  FieldValue,
} from '../../api/types';
import { FieldValueView } from '../../components/admin/FieldValueView';
import { VerdictValueEditor } from '../../components/admin/VerdictValueEditor';
import { EmptyBlock, ErrorBlock, LoadingBlock } from '../../components/StateBlocks';
import {
  buildFieldMap,
  conflictFieldKey,
  fieldTypeLabel,
  formatAdminTime,
  formTypeLabel,
} from '../../lib/admin';
import { toUserMessage } from '../../lib/fields';
import { useForms } from '../../state/forms';

interface CustomTarget {
  key: string;
}

function isBlankValue(value: FieldValue): boolean {
  if (value === undefined || value === null) return true;
  if (typeof value === 'string') return value.trim() === '';
  if (Array.isArray(value)) return value.length === 0;
  if (typeof value === 'object' && Array.isArray((value as { points?: unknown }).points)) {
    return ((value as { points: unknown[] }).points ?? []).length === 0;
  }
  return false;
}

/** number 字段的输入控件的值是字符串，提交前转成数字（后端按字段类型校验）。 */
function toWireValue(type: string, value: FieldValue): unknown {
  if (type === 'number' && typeof value === 'string' && value.trim() !== '') {
    const numeric = Number(value);
    if (Number.isFinite(numeric)) return numeric;
  }
  return value;
}

/**
 * 冲突裁决：按队伍 / 按场次分组；每个冲突字段列出各候选值（含只读热区图/路径预览）
 * 与填写人，点选项直接保存裁决；「其他」按同一字段类型重新填写。
 * 已有裁决显示裁决值/裁决人/时间并可撤销。裁决由后端独立 JSON 存储，不改数据库。
 */
export function ConflictsPanel() {
  const forms = useForms();
  const fieldMap = useMemo(() => buildFieldMap(forms.data), [forms.data]);

  const [groupBy, setGroupBy] = useState<'team' | 'match'>('team');
  const [data, setData] = useState<ConflictListResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const [notice, setNotice] = useState('');
  const [nonce, setNonce] = useState(0);

  const [busyKey, setBusyKey] = useState<string | null>(null);
  const [customTarget, setCustomTarget] = useState<CustomTarget | null>(null);
  const [customValue, setCustomValue] = useState<FieldValue>(undefined);
  const [customError, setCustomError] = useState('');

  const refresh = useCallback(() => setNonce((n) => n + 1), []);

  useEffect(() => {
    const controller = new AbortController();
    let alive = true;
    setLoading(true);
    setError(null);
    getAdminConflicts(groupBy, controller.signal)
      .then((response) => {
        if (!alive) return;
        setData({
          group_by: response?.group_by ?? groupBy,
          total_conflicts: response?.total_conflicts ?? 0,
          groups: Array.isArray(response?.groups) ? response.groups : [],
        });
      })
      .catch((err) => {
        if (!alive || controller.signal.aborted) return;
        setError(toUserMessage(err));
      })
      .finally(() => {
        if (alive) setLoading(false);
      });
    return () => {
      alive = false;
      controller.abort();
    };
  }, [groupBy, nonce]);

  const switchGroup = (next: 'team' | 'match') => {
    if (next === groupBy) return;
    setGroupBy(next);
    setData(null);
    setError(null);
    setActionError(null);
    setNotice('');
    setCustomTarget(null);
    setCustomValue(undefined);
    setCustomError('');
  };

  /** 字段定义以 GET /api/config/forms 的对应表单为准，label/type 缺省时回退到冲突返回里的值。 */
  const resolveField = (
    conflict: ConflictItem,
    cf: ConflictField,
  ): { fieldDef: FieldDef; type: FieldType; label: string } => {
    const formField =
      forms.data?.forms?.[conflict.form_type]?.fields?.find((field) => field.key === cf.field) ??
      fieldMap.get(cf.field);
    const type = (cf.type || formField?.type || 'text') as FieldType;
    const label = cf.label || formField?.label || cf.field;
    if (formField) {
      return { fieldDef: { ...formField, type, label }, type, label };
    }
    const optionKeys = new Set<string>();
    if (type === 'single_choice' || type === 'multi_choice') {
      for (const option of cf.options ?? []) {
        if (typeof option.value === 'string') optionKeys.add(option.value);
        else if (Array.isArray(option.value)) {
          for (const item of option.value) {
            if (typeof item === 'string') optionKeys.add(item);
          }
        }
      }
    }
    return {
      fieldDef: {
        key: cf.field,
        type,
        label,
        options:
          optionKeys.size > 0
            ? Array.from(optionKeys).map((key) => ({ key, label: key }))
            : undefined,
      },
      type,
      label,
    };
  };

  const closeCustom = () => {
    setCustomTarget(null);
    setCustomValue(undefined);
    setCustomError('');
  };

  const openCustom = (conflict: ConflictItem, cf: ConflictField) => {
    const key = conflictFieldKey(conflict, cf.field);
    setCustomTarget({ key });
    setCustomValue(undefined);
    setCustomError('');
    setNotice('');
    setActionError(null);
  };

  const submitVerdict = async (
    conflict: ConflictItem,
    cf: ConflictField,
    value: FieldValue,
    custom: boolean,
  ) => {
    const { type, label } = resolveField(conflict, cf);
    const key = conflictFieldKey(conflict, cf.field);
    if (custom) {
      if (type === 'image') {
        setCustomError('图片字段不支持手填裁决值，请直接选择一个已有选项。');
        return;
      }
      if (isBlankValue(value)) {
        setCustomError('请先按该字段类型填一个值，再保存裁决。');
        return;
      }
    }
    setBusyKey(key);
    setNotice('');
    setActionError(null);
    setCustomError('');
    try {
      await putAdminVerdict({
        team_key: conflict.team_key,
        form_type: conflict.form_type,
        match_label: conflict.match_label ?? null,
        field: cf.field,
        value: custom ? toWireValue(type, value) : value,
        custom,
      });
      setNotice(`已保存裁决：${conflict.team_key} · ${label}${custom ? '（其他/手填）' : ''}`);
      closeCustom();
      refresh();
    } catch (err) {
      const message = toUserMessage(err);
      if (custom) setCustomError(message);
      else setActionError(message);
    } finally {
      setBusyKey(null);
    }
  };

  const revokeVerdict = async (conflict: ConflictItem, cf: ConflictField) => {
    const { label } = resolveField(conflict, cf);
    if (
      typeof window !== 'undefined' &&
      typeof window.confirm === 'function' &&
      !window.confirm(`撤销「${label}」的裁决？撤销后这条冲突会重新出现。`)
    ) {
      return;
    }
    const key = conflictFieldKey(conflict, cf.field);
    setBusyKey(key);
    setNotice('');
    setActionError(null);
    try {
      await deleteAdminVerdict({
        team_key: conflict.team_key,
        form_type: conflict.form_type,
        match_label: conflict.match_label ?? null,
        field: cf.field,
      });
      setNotice(`已撤销裁决：${conflict.team_key} · ${label}`);
      if (customTarget?.key === key) closeCustom();
      refresh();
    } catch (err) {
      setActionError(toUserMessage(err));
    } finally {
      setBusyKey(null);
    }
  };

  const groups = (data?.groups ?? []).filter((group) => (group.conflicts ?? []).length > 0);
  const totalConflicts = data?.total_conflicts ?? 0;

  return (
    <section className="admin-panel" data-testid="admin-conflicts-panel">
      <div className="admin-panel-head">
        <div>
          <h2 className="admin-panel-title">冲突裁决</h2>
          <p className="field-hint">
            同一队伍、同一表单、同一场次的多人填写不一致时会出现在这里。点选项直接保存裁决，或点「其他」按同一字段类型自己填一份；裁决独立存 JSON，不改数据库。热区冲突会展示各个热区图。
          </p>
        </div>
        <div className="admin-panel-actions">
          <button
            type="button"
            className="btn btn-secondary btn-small"
            onClick={refresh}
            disabled={loading}
            data-testid="conflicts-refresh"
          >
            {loading ? '刷新中…' : '刷新'}
          </button>
        </div>
      </div>

      <div className="admin-tabs admin-group-switch" role="tablist" aria-label="冲突分组方式">
        <button
          type="button"
          role="tab"
          aria-selected={groupBy === 'team'}
          className={`admin-tab${groupBy === 'team' ? ' is-active' : ''}`}
          onClick={() => switchGroup('team')}
          data-testid="conflict-group-team"
        >
          按队伍修正冲突
        </button>
        <button
          type="button"
          role="tab"
          aria-selected={groupBy === 'match'}
          className={`admin-tab${groupBy === 'match' ? ' is-active' : ''}`}
          onClick={() => switchGroup('match')}
          data-testid="conflict-group-match"
        >
          按场次修正冲突
        </button>
      </div>

      {forms.error ? (
        <p className="field-hint" data-testid="conflicts-forms-warn">
          表单配置加载失败（{forms.error}），字段名与选项可能以原始 key 显示。
        </p>
      ) : null}
      {notice ? (
        <p className="admin-notice" role="status" data-testid="conflicts-notice">
          {notice}
        </p>
      ) : null}
      {actionError ? (
        <p className="field-error" role="alert" data-testid="conflicts-action-error">
          {actionError}
        </p>
      ) : null}

      {error ? (
        <ErrorBlock message={error} onRetry={refresh} />
      ) : loading && !data ? (
        <LoadingBlock text="正在计算冲突…" />
      ) : !data || groups.length === 0 ? (
        <EmptyBlock
          message={
            groupBy === 'team'
              ? '当前没有需要裁决的冲突。同一队伍、同一表单、同一场次的填写一致时不会出现在这里。'
              : '当前按场次没有需要裁决的冲突。可以切到「按队伍修正冲突」看看，或有新填写后再刷新。'
          }
        />
      ) : (
        <>
          <p className="field-hint admin-conflicts-summary" data-testid="conflicts-summary">
            共 {totalConflicts} 个冲突字段 · {groups.length} 个分组
            {loading ? ' · 正在刷新…' : ''}
          </p>
          {groups.map((group) => (
            <section
              className="card admin-conflict-group"
              key={group.key}
              data-testid={`conflict-group-${group.key}`}
            >
              <h3 className="admin-conflict-group-title">
                {group.title}
                <span className="field-hint"> · {group.conflicts.length} 项</span>
              </h3>
              {group.conflicts.map((conflict, conflictIndex) => {
                const conflictTestKey = `${conflict.team_key}-${conflict.form_type}-${(
                  conflict.match_label ?? 'none'
                ).replace(/\s+/g, '_')}`;
                return (
                  <article
                    className="admin-conflict"
                    key={`${conflictTestKey}-${conflictIndex}`}
                    data-testid={`conflict-${conflictTestKey}`}
                  >
                    <header className="admin-conflict-head">
                      <strong className="admin-conflict-team">
                        <code>{conflict.team_key}</code>
                        {conflict.team_name ? ` ${conflict.team_name}` : ''}
                      </strong>
                      <span className="badge badge-ally">{formTypeLabel(conflict.form_type)}</span>
                      <span className="field-hint">
                        {conflict.match_label ? `场次：${conflict.match_label}` : '未指定场次'}
                      </span>
                    </header>
                    {(conflict.fields ?? []).map((cf) => {
                      const { fieldDef, type, label } = resolveField(conflict, cf);
                      const key = conflictFieldKey(conflict, cf.field);
                      const busy = busyKey === key;
                      const editing = customTarget?.key === key;
                      const verdict = cf.verdict ?? null;
                      const options = Array.isArray(cf.options) ? cf.options : [];
                      return (
                        <div
                          className="admin-conflict-field"
                          key={cf.field}
                          data-testid={`conflict-field-${cf.field}`}
                        >
                          <div className="admin-conflict-field-head">
                            <h4 className="admin-conflict-field-title">
                              {label}
                              <span className="field-hint">（{fieldTypeLabel(type)}）</span>
                            </h4>
                            {cf.merged ? (
                              <span className="badge">多人填写一致</span>
                            ) : (
                              <span className="badge badge-rival">多人填写不一致</span>
                            )}
                          </div>

                          {verdict ? (
                            <div
                              className="admin-verdict-box"
                              data-testid={`conflict-verdict-${cf.field}`}
                            >
                              <div className="admin-verdict-head">
                                <span className="badge badge-ally">已裁决</span>
                                {verdict.custom ? (
                                  <span className="badge">管理员手填（其他）</span>
                                ) : null}
                                <span className="field-hint admin-verdict-meta">
                                  裁决人：{verdict.decided_by || '—'} ·{' '}
                                  {formatAdminTime(verdict.decided_at)}
                                </span>
                              </div>
                              <div className="admin-verdict-value">
                                <FieldValueView
                                  fieldKey={cf.field}
                                  field={fieldDef}
                                  type={type}
                                  label={label}
                                  value={verdict.value}
                                />
                              </div>
                              <div className="admin-verdict-actions">
                                <button
                                  type="button"
                                  className="btn btn-secondary btn-small"
                                  onClick={() => void revokeVerdict(conflict, cf)}
                                  disabled={busy}
                                  data-testid={`conflict-revoke-${cf.field}`}
                                >
                                  {busy ? '处理中…' : '撤销裁决'}
                                </button>
                              </div>
                            </div>
                          ) : options.length === 0 ? (
                            <p className="field-hint">没有可选的候选值，请点「其他」按该字段类型自己填一份裁决。</p>
                          ) : (
                            <div
                              className="admin-conflict-options"
                              role="group"
                              aria-label={`${label} 的候选裁决值`}
                            >
                              {options.map((option, optionIndex) => {
                                const submitters = Array.isArray(option.submitters)
                                  ? option.submitters.filter(
                                      (name): name is string => typeof name === 'string' && name.length > 0,
                                    )
                                  : [];
                                return (
                                  <div
                                    className={`admin-conflict-option${busy ? ' is-busy' : ''}`}
                                    key={optionIndex}
                                    role="button"
                                    tabIndex={busy ? -1 : 0}
                                    aria-disabled={busy}
                                    aria-label={`裁决为这个值：${option.count} 人填写`}
                                    onClick={() => {
                                      if (busyKey) return;
                                      void submitVerdict(conflict, cf, option.value as FieldValue, false);
                                    }}
                                    onKeyDown={(event) => {
                                      if (event.key === 'Enter' || event.key === ' ') {
                                        event.preventDefault();
                                        if (busyKey) return;
                                        void submitVerdict(
                                          conflict,
                                          cf,
                                          option.value as FieldValue,
                                          false,
                                        );
                                      }
                                    }}
                                    data-testid={`conflict-option-${cf.field}-${optionIndex}`}
                                  >
                                    <div className="admin-conflict-option-value">
                                      <FieldValueView
                                        fieldKey={cf.field}
                                        field={fieldDef}
                                        type={type}
                                        label={label}
                                        value={option.value}
                                      />
                                    </div>
                                    <div className="admin-conflict-option-meta">
                                      <span className="admin-option-count">{option.count} 人</span>
                                      {submitters.length > 0 ? (
                                        <span className="admin-option-submitters">
                                          填写人：{submitters.join('、')}
                                        </span>
                                      ) : null}
                                      <span className="admin-option-pick">
                                        {busy ? '保存中…' : '点此选为裁决'}
                                      </span>
                                    </div>
                                  </div>
                                );
                              })}
                            </div>
                          )}

                          {!verdict ? (
                            editing ? (
                              <div
                                className="admin-custom-editor"
                                data-testid={`conflict-custom-editor-${cf.field}`}
                              >
                                <h5 className="admin-custom-title">
                                  其他 —— 按「{label}」的字段类型（{fieldTypeLabel(type)}）重新填写
                                </h5>
                                {type === 'tap_dots' ? (
                                  <p className="field-hint">
                                    在场地示意图上点选出你的裁决热区（管理员自己打点画一份），再保存。
                                  </p>
                                ) : null}
                                <VerdictValueEditor
                                  field={fieldDef}
                                  value={customValue}
                                  onChange={setCustomValue}
                                />
                                {customError ? (
                                  <p
                                    className="field-error"
                                    role="alert"
                                    data-testid="conflict-custom-error"
                                  >
                                    {customError}
                                  </p>
                                ) : null}
                                <div className="admin-custom-actions">
                                  <button
                                    type="button"
                                    className="btn btn-primary btn-small"
                                    onClick={() =>
                                      void submitVerdict(conflict, cf, customValue, true)
                                    }
                                    disabled={busy || type === 'image'}
                                    data-testid={`conflict-custom-save-${cf.field}`}
                                  >
                                    {busy ? '保存中…' : '保存裁决'}
                                  </button>
                                  <button
                                    type="button"
                                    className="btn btn-secondary btn-small"
                                    onClick={closeCustom}
                                    disabled={busy}
                                    data-testid={`conflict-custom-cancel-${cf.field}`}
                                  >
                                    取消
                                  </button>
                                </div>
                              </div>
                            ) : (
                              <div className="admin-conflict-others">
                                <button
                                  type="button"
                                  className="btn btn-secondary btn-small"
                                  onClick={() => openCustom(conflict, cf)}
                                  data-testid={`conflict-other-${cf.field}`}
                                >
                                  其他（按{fieldTypeLabel(type)}重填）
                                </button>
                              </div>
                            )
                          ) : null}
                        </div>
                      );
                    })}
                  </article>
                );
              })}
            </section>
          ))}
        </>
      )}
    </section>
  );
}
