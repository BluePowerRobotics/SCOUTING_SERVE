import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Link, useParams } from 'react-router-dom';
import { getEditorFieldKeys } from '../../api/client';
import type { FieldDef } from '../../api/types';
import { FieldEditPanel } from '../../components/editor/FieldEditPanel';
import { PageShell } from '../../components/PageShell';
import { ErrorBlock, LoadingBlock } from '../../components/StateBlocks';
import {
  EDITOR_FORM_FALLBACK_LABEL,
  cloneField,
  diffFields,
  fieldTypeLabel,
  findKeyReferences,
  isEditorFormType,
} from '../../lib/editor';
import {
  clearEditorDraft,
  formatEditorSavedAt,
  loadEditorDraft,
  saveEditorDraft,
} from '../../lib/editorDraft';
import { toUserMessage } from '../../lib/fields';
import { loadForms, useForms } from '../../state/forms';
import { InvalidEditorFormTypePage } from './EditorCommon';

interface PanelState {
  token: string;
  mode: 'add' | 'edit';
  index: number | null;
  field: FieldDef;
}

interface FieldKeysState {
  historicalKeys: string[];
  degraded: boolean;
  error: string;
  loaded: boolean;
}

export function EditorEditPage() {
  const { formType } = useParams();
  if (!isEditorFormType(formType)) {
    return <InvalidEditorFormTypePage action="编辑" />;
  }
  // 用 formType 作 key：换表时整页状态重置（不同表的草稿互不影响）
  return <EditorEditPageInner key={formType} formType={formType} />;
}

function EditorEditPageInner({ formType }: { formType: 'on_field' | 'off_field' }) {
  const { data: formsData, loading, error: formsError, reload } = useForms();
  const published = formsData?.forms?.[formType] ?? null;
  const publishedFields = published?.fields ?? [];

  const [fields, setFields] = useState<FieldDef[] | null>(null);
  const [baseConfigVer, setBaseConfigVer] = useState('');
  const [savedAt, setSavedAt] = useState<string | null>(null);
  const [draftPresent, setDraftPresent] = useState(false);
  const [formError, setFormError] = useState('');
  const [fieldKeys, setFieldKeys] = useState<FieldKeysState | null>(null);
  const [panel, setPanel] = useState<PanelState | null>(null);
  const panelSeq = useRef(0);

  const currentConfigVer = formsData?.config_ver ?? '';
  const fallbackLabel = EDITOR_FORM_FALLBACK_LABEL[formType];
  const title = `编辑 · ${published?.label ?? fallbackLabel}`;

  /* ---------------- 进入：已发布 fields + 本地编辑器草稿（草稿优先） ---------------- */
  useEffect(() => {
    if (!published || fields !== null) return;
    const draft = loadEditorDraft(formType);
    if (draft) {
      setFields(draft.fields);
      setBaseConfigVer(draft.baseConfigVer || currentConfigVer);
      setSavedAt(draft.savedAt);
      setDraftPresent(true);
    } else {
      setFields(cloneField(published.fields ?? []));
      setBaseConfigVer(currentConfigVer);
      setSavedAt(null);
      setDraftPresent(false);
    }
  }, [published, fields, formType, currentConfigVer]);

  // 进入编辑页时拉一次最新已发布版本：用于「本地草稿基准版本 vs 服务器当前版本」提示（失败保持缓存）。
  useEffect(() => {
    void loadForms(true).catch(() => undefined);
  }, []);

  /* ---------------- 历史 key（field-keys；失败降级为已发布 key） ---------------- */
  useEffect(() => {
    let alive = true;
    getEditorFieldKeys(formType)
      .then((response) => {
        if (!alive) return;
        setFieldKeys({
          historicalKeys: Array.isArray(response.historical_keys) ? response.historical_keys : [],
          degraded: false,
          error: '',
          loaded: true,
        });
      })
      .catch((err) => {
        if (!alive) return;
        setFieldKeys({
          historicalKeys: [],
          degraded: true,
          error: toUserMessage(err),
          loaded: true,
        });
      });
    return () => {
      alive = false;
    };
  }, [formType]);

  const publishedKeys = useMemo(
    () => publishedFields.map((field) => field.key),
    [publishedFields],
  );
  // field-keys 不可用/无权限/为空时降级：只用当前已发布 key 做“历史 key”判断
  const historicalKeys = useMemo(() => {
    if (fieldKeys && !fieldKeys.degraded && fieldKeys.historicalKeys.length > 0) {
      return Array.from(new Set([...fieldKeys.historicalKeys, ...publishedKeys]));
    }
    return publishedKeys;
  }, [fieldKeys, publishedKeys]);
  const historicalSet = useMemo(() => new Set(historicalKeys), [historicalKeys]);

  /* ---------------- 本地草稿：任何改动立即写入 localStorage ---------------- */
  const persist = useCallback(
    (next: FieldDef[]) => {
      setFields(next);
      const record = saveEditorDraft(formType, baseConfigVer, next);
      if (!record) {
        setFormError('已修改，但写入本地草稿失败（浏览器存储不可用或已存满）。请先不要关闭页面。');
        return;
      }
      setSavedAt(record.savedAt);
      setDraftPresent(true);
      setFormError('');
    },
    [formType, baseConfigVer],
  );

  const diff = useMemo(
    () => diffFields(publishedFields, fields ?? [], historicalSet),
    [publishedFields, fields, historicalSet],
  );

  const serverChanged =
    fields !== null &&
    baseConfigVer !== '' &&
    currentConfigVer !== '' &&
    baseConfigVer !== currentConfigVer;

  function handleDiscard() {
    if (!draftPresent) return;
    const confirmed = window.confirm(
      '放弃本地修改：将删除本地草稿，并按服务器已发布版本重置这张表。确定吗？',
    );
    if (!confirmed) return;
    clearEditorDraft(formType);
    setFields(cloneField(publishedFields));
    setBaseConfigVer(currentConfigVer);
    setSavedAt(null);
    setDraftPresent(false);
    setFormError('');
  }

  function moveField(index: number, delta: number) {
    if (!fields) return;
    const target = index + delta;
    if (target < 0 || target >= fields.length) return;
    const next = [...fields];
    [next[index], next[target]] = [next[target], next[index]];
    persist(next);
  }

  function handleDelete(index: number) {
    if (!fields) return;
    const field = fields[index];
    const refs = findKeyReferences(fields, field.key);
    if (refs.length > 0) {
      window.alert(
        `还不能删除「${field.key}」：还有题目引用它（${refs.join('、')}）。请先在这些题里去掉对它的引用（extras / hidden_when / presets.fills），再删除。`,
      );
      return;
    }
    const inPublished = publishedFields.some((item) => item.key === field.key);
    const confirmed = window.confirm(
      `删除 = 停用该 key：新表单不再显示；历史数据仍在数据库，可读取但不再显示；战术简报/总报告数据源暂未调整。\n\n` +
        (inPublished
          ? `将从草稿中移除「${field.key}」（${field.label}）；同步后新表单不再显示该题。`
          : `「${field.key}」是本地新增题，删除后不会进入已发布表单。`) +
        `\n\n确定删除吗？`,
    );
    if (!confirmed) return;
    persist(fields.filter((_, i) => i !== index));
  }

  function openAdd() {
    panelSeq.current += 1;
    setPanel({
      token: `add-${panelSeq.current}`,
      mode: 'add',
      index: null,
      field: { key: '', type: 'boolean', label: '', core: true },
    });
  }

  function openEdit(index: number) {
    if (!fields) return;
    panelSeq.current += 1;
    setPanel({
      token: `edit-${index}-${panelSeq.current}`,
      mode: 'edit',
      index,
      field: cloneField(fields[index]),
    });
  }

  function handlePanelSave(updated: FieldDef) {
    if (!fields || !panel) return;
    const next =
      panel.mode === 'add'
        ? [...fields, updated]
        : fields.map((field, i) => (i === panel.index ? updated : field));
    persist(next);
    setPanel(null);
  }

  /* ---------------- 加载/错误门禁 ---------------- */
  if (!published) {
    return (
      <PageShell title={title} backTo="/editor">
        {loading ? <LoadingBlock text="正在加载已发布表单…" /> : null}
        {formsError ? <ErrorBlock message={formsError} onRetry={reload} /> : null}
        {!loading && !formsError ? (
          <ErrorBlock
            message="服务器没有返回这张表单的配置，请联系管理员检查 backend/config/forms.json。"
            onRetry={reload}
          />
        ) : null}
        <Link className="btn btn-secondary" to="/editor">
          返回编辑器首页
        </Link>
      </PageShell>
    );
  }

  if (fields === null) {
    return (
      <PageShell title={title} backTo="/editor">
        <LoadingBlock text="正在读取本地草稿…" />
      </PageShell>
    );
  }

  const panelOtherFields = panel
    ? panel.mode === 'edit' && panel.index !== null
      ? fields.filter((_, i) => i !== panel.index)
      : fields
    : [];
  const panelExistingKeys = panelOtherFields.map((field) => field.key);
  const panelExtraParent =
    panel && panel.mode === 'edit'
      ? (fields.find(
          (field) =>
            field.key !== panel.field.key &&
            Array.isArray(field.extras) &&
            field.extras.includes(panel.field.key),
        )?.key ?? null)
      : null;

  return (
    <PageShell
      title={title}
      subtitle="表单编辑器 · 本地草稿只在这台电脑的这个浏览器里"
      backTo="/editor"
      actions={
        <Link className="btn btn-secondary btn-small" to="/editor" data-testid="editor-back-home">
          编辑器首页
        </Link>
      }
    >
      <div className="editor-top-links">
        <Link className="btn btn-secondary btn-small" to={`/editor/preview/${formType}`} data-testid="editor-go-preview">
          预览这张表
        </Link>
        <Link className="btn btn-secondary btn-small" to="/editor/sync" data-testid="editor-go-sync">
          去同步
        </Link>
        <span className="editor-top-ver">
          已发布 config_ver：{currentConfigVer || '—'}
          {serverChanged ? '（与本地草稿基准版本不同）' : ''}
        </span>
      </div>

      {/* ---------------- 表单级设置：只读展示 ---------------- */}
      <section className="card editor-form-meta" data-testid="editor-form-meta">
        <h2 className="section-title">表单级设置（只读展示，表单级设置暂不可编辑）</h2>
        <dl className="editor-meta-grid">
          <div>
            <dt>label</dt>
            <dd>{published.label}</dd>
          </div>
          <div>
            <dt>title</dt>
            <dd>{published.title ?? '—'}</dd>
          </div>
          <div>
            <dt>description</dt>
            <dd>{published.description ?? '—'}</dd>
          </div>
          <div>
            <dt>more_group_label</dt>
            <dd>{published.more_group_label ?? '—'}</dd>
          </div>
          <div>
            <dt>other_group_label</dt>
            <dd>{published.other_group_label ?? '—'}</dd>
          </div>
          <div>
            <dt>sections</dt>
            <dd>
              {published.sections && published.sections.length > 0
                ? published.sections
                    .map((section) => `${section.key}：${section.title || '（无标题）'}`)
                    .join('；')
                : '—'}
            </dd>
          </div>
          <div>
            <dt>字段数（已发布）</dt>
            <dd>{publishedFields.length} 题</dd>
          </div>
        </dl>
        <p className="field-hint">
          表单级设置（label / title / description / sections / more_group_label / other_group_label）暂不可编辑；
          题目里的 section 仍可在已有 sections 中选择。
        </p>
      </section>

      {serverChanged ? (
        <div className="banner banner-warn" role="alert" data-testid="editor-base-ver-warning">
          服务器上的表单已被更新；继续同步将用你的本地版本覆盖该表的 fields（只影响该表）。
          （本地草稿基于 config_ver {baseConfigVer || '—'}，服务器当前为 {currentConfigVer}）
        </div>
      ) : null}

      <div className="editor-status-line">
        {draftPresent && savedAt ? (
          <span className="editor-saved-tag" role="status" data-testid="editor-draft-status">
            已保存到本地浏览器（未同步） · {formatEditorSavedAt(savedAt)}
          </span>
        ) : (
          <span className="field-hint" data-testid="editor-draft-status">
            尚无本地草稿：当前按服务器已发布版本显示，改动后会自动保存到本地浏览器。
          </span>
        )}
      </div>

      {formError ? (
        <div className="banner banner-error" role="alert" data-testid="editor-form-error">
          {formError}
        </div>
      ) : null}

      {fieldKeys?.degraded ? (
        <div className="banner banner-warn" role="status" data-testid="editor-field-keys-degraded">
          历史 key 列表读取失败（{fieldKeys.error}），已降级为仅使用当前已发布 key；仍可手填新 key。
        </div>
      ) : null}

      {/* ---------------- 变化摘要（实时） ---------------- */}
      <section className="card editor-summary" data-testid="editor-diff-summary">
        <h2 className="section-title">变化摘要（本地草稿 vs 已发布 fields）</h2>
        <p className="editor-summary-line">
          <span className="editor-tag editor-tag-strong">新增 key</span>
          {diff.added.length === 0
            ? '无'
            : diff.added
                .map((item) => `${item.key}（${item.historical ? '历史 key 可复用' : '新 key 无历史数据'}）`)
                .join('、')}
        </p>
        <p className="editor-summary-line">
          <span className="editor-tag editor-tag-strong">停用 key</span>
          {diff.removed.length === 0 ? '无' : diff.removed.join('、')}
        </p>
        <p className="editor-summary-line">
          <span className="editor-tag editor-tag-strong">改类型 key</span>
          {diff.typeChanged.length === 0
            ? '无'
            : diff.typeChanged
                .map((item) => `${item.key}：${fieldTypeLabel(item.from)} → ${fieldTypeLabel(item.to)}`)
                .join('、')}
        </p>
        <p className="editor-summary-line">
          <span className="editor-tag editor-tag-strong">本地状态</span>
          {diff.changed ? '有本地修改（未同步）' : '与已发布一致'}
        </p>
        {diff.removed.length > 0 || diff.typeChanged.length > 0 ? (
          <div className="banner banner-warn" role="alert" data-testid="editor-diff-warning">
            {diff.removed.length > 0
              ? `停用 key：${diff.removed.join('、')}——同步后新表单不再显示；历史数据保留在库中，可读取但不再显示；战术简报/总报告数据源暂未调整。`
              : ''}
            {diff.typeChanged.length > 0
              ? ` 同 key 改类型：${diff.typeChanged
                  .map((item) => `${item.key}（${fieldTypeLabel(item.from)} → ${fieldTypeLabel(item.to)}）`)
                  .join('、')}——历史数据保留，旧值可能无法按新类型解释。`
              : ''}
          </div>
        ) : null}
      </section>

      {/* ---------------- 题目列表 ---------------- */}
      <section className="editor-fields-section">
        <div className="editor-fields-toolbar">
          <h2 className="section-title">题目列表（{fields.length} 题）</h2>
          <div className="editor-row-actions">
            <button
              type="button"
              className="btn btn-primary btn-small"
              data-testid="editor-add-field"
              onClick={openAdd}
            >
              新增题目
            </button>
            <button
              type="button"
              className="btn btn-secondary btn-small"
              data-testid="editor-discard-draft"
              disabled={!draftPresent}
              onClick={handleDiscard}
            >
              放弃本地修改
            </button>
          </div>
        </div>

        {fields.length === 0 ? (
          <div className="empty-block">这张表还没有题目，点「新增题目」开始；或「放弃本地修改」恢复已发布版本。</div>
        ) : (
          <ol className="editor-field-list" data-testid="editor-field-list">
            {fields.map((field, index) => {
              const publishedField = publishedFields.find((item) => item.key === field.key);
              const isNew = !publishedField;
              const typeChanged = Boolean(publishedField && publishedField.type !== field.type);
              return (
                <li
                  className="editor-field-row"
                  key={field.key}
                  data-testid={`editor-field-row-${field.key}`}
                >
                  <span className="editor-field-index">{index + 1}</span>
                  <div className="editor-field-main">
                    <div className="editor-field-title">
                      <code className="editor-key">{field.key}</code>
                      <strong>{field.label || '（未命名）'}</strong>
                      <span className="editor-tag">{fieldTypeLabel(field.type)}</span>
                      {isNew ? (
                        <span className="editor-tag editor-tag-new">
                          {historicalSet.has(field.key) ? '复用历史 key' : '新 key 无历史数据'}
                        </span>
                      ) : null}
                      {typeChanged ? <span className="editor-tag editor-tag-warn">改类型</span> : null}
                      {field.core === false ? <span className="editor-tag">更多组</span> : null}
                      {field.required === true ? <span className="editor-tag">必填</span> : null}
                      {Array.isArray(field.extras) && field.extras.length > 0 ? (
                        <span className="editor-tag">子题 {field.extras.length}</span>
                      ) : null}
                      {field.hidden_when ? <span className="editor-tag">联动隐藏</span> : null}
                      {Array.isArray(field.options) && field.options.length > 0 ? (
                        <span className="editor-tag">选项 {field.options.length}</span>
                      ) : null}
                      {Array.isArray(field.presets) && field.presets.length > 0 ? (
                        <span className="editor-tag">预设 {field.presets.length}</span>
                      ) : null}
                    </div>
                    <div className="editor-field-sub">
                      {field.note ? <span>{field.note}</span> : null}
                      {field.section ? <span>section：{field.section}</span> : null}
                    </div>
                  </div>
                  <div className="editor-row-actions">
                    <button
                      type="button"
                      className="btn btn-secondary btn-small"
                      disabled={index === 0}
                      data-testid={`editor-field-up-${field.key}`}
                      aria-label={`上移 ${field.key}`}
                      onClick={() => moveField(index, -1)}
                    >
                      上移
                    </button>
                    <button
                      type="button"
                      className="btn btn-secondary btn-small"
                      disabled={index === fields.length - 1}
                      data-testid={`editor-field-down-${field.key}`}
                      aria-label={`下移 ${field.key}`}
                      onClick={() => moveField(index, 1)}
                    >
                      下移
                    </button>
                    <button
                      type="button"
                      className="btn btn-secondary btn-small"
                      data-testid={`editor-field-edit-${field.key}`}
                      onClick={() => openEdit(index)}
                    >
                      编辑
                    </button>
                    <button
                      type="button"
                      className="btn btn-danger btn-small"
                      data-testid={`editor-field-delete-${field.key}`}
                      onClick={() => handleDelete(index)}
                    >
                      删除
                    </button>
                  </div>
                </li>
              );
            })}
          </ol>
        )}
      </section>

      <p className="field-hint editor-page-foot">
        本地不做完整服务端校验，允许存下未完成草稿；同步时以服务端校验为准（错误逐条显示）。
        多人编辑互不同步，后同步者按表覆盖先同步者。
      </p>

      {panel ? (
        <FieldEditPanel
          key={panel.token}
          mode={panel.mode}
          initialField={panel.field}
          otherFields={panelOtherFields}
          existingKeys={panelExistingKeys}
          historicalKeys={historicalKeys}
          publishedKeys={publishedKeys}
          sections={published.sections ?? []}
          extraParentKey={panelExtraParent}
          onCancel={() => setPanel(null)}
          onSave={handlePanelSave}
        />
      ) : null}
    </PageShell>
  );
}
