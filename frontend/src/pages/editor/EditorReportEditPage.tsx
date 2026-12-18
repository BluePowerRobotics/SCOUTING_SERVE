import { useCallback, useEffect, useMemo, useState } from 'react';
import { Link, useParams } from 'react-router-dom';
import { getEditorFieldKeys } from '../../api/client';
import type {
  OverviewColumn,
  OverviewColumnKind,
  OverviewReportConfig,
  ReportType,
  TacticBlock,
  TacticBlockKind,
  TacticReportConfig,
  TacticSettings,
} from '../../api/types';
import { PageShell } from '../../components/PageShell';
import { ErrorBlock, LoadingBlock } from '../../components/StateBlocks';
import {
  ScalarProcessorEditor,
  SettingsLimitInput,
  SourcesEditor,
  TacticProcessorEditor,
  type FieldKeyMap,
} from '../../components/editor/ReportConfigFields';
import { formatEditorSavedAt } from '../../lib/editorDraft';
import {
  REPORT_COLOR_PALETTE,
  REPORT_FORMAT_OPTIONS,
  REPORT_TYPE_LABEL,
  TACTIC_BLOCK_KIND_OPTIONS,
  OVERVIEW_COLUMN_KIND_OPTIONS,
  blockKindLabel,
  collectReportWarnings,
  columnKindLabel,
  createOverviewColumn,
  createTacticBlock,
  currentFieldKeys,
  diffReportConfig,
  isFixedColumnKind,
  isReportType,
  localReportIssues,
  normalizeSettings,
  processorTypeLabel,
} from '../../lib/reportConfig';
import {
  clearReportDraft,
  cloneReport,
  loadReportDraft,
  saveReportDraft,
} from '../../lib/reportDraft';
import { useForms } from '../../state/forms';
import { loadReports, useReports } from '../../state/reports';

type ReportDraft = OverviewReportConfig | TacticReportConfig;

function publishedFor(
  reportsData: ReturnType<typeof useReports>['data'],
  reportType: ReportType,
): ReportDraft | null {
  if (!reportsData) return null;
  if (reportType === 'overview') {
    return { columns: reportsData.reports.overview?.columns ?? [] };
  }
  return {
    blocks: reportsData.reports.tactic?.blocks ?? [],
    settings: reportsData.reports.tactic?.settings ?? {},
  };
}

function moveItem<T>(list: T[], index: number, direction: -1 | 1): T[] {
  const target = index + direction;
  if (target < 0 || target >= list.length) return list;
  const next = [...list];
  [next[index], next[target]] = [next[target], next[index]];
  return next;
}

/** /editor/report/edit/:reportType —— 总览列/战术块配置编辑器（docs/03 §14 / docs/30 §6.2）。 */
export function EditorReportEditPage() {
  const { reportType } = useParams();
  if (!isReportType(reportType)) {
    return (
      <PageShell title="报告编辑" subtitle="未知的报告类型">
        <div className="card">
          <p>未知的报告类型「{reportType ?? ''}」。报告类型只能是 overview（总览）或 tactic（战术简报）。</p>
          <Link className="btn btn-secondary" to="/editor">
            回编辑器首页
          </Link>
        </div>
      </PageShell>
    );
  }
  return <EditorReportEditInner key={reportType} reportType={reportType} />;
}

function EditorReportEditInner({ reportType }: { reportType: ReportType }) {
  const reportLabel = REPORT_TYPE_LABEL[reportType];
  const { data: reportsData, loading, error, reload } = useReports();
  const { data: formsData } = useForms();
  const [report, setReport] = useState<ReportDraft | null>(null);
  const [baseReportVer, setBaseReportVer] = useState('');
  const [savedAt, setSavedAt] = useState<string | null>(null);
  const [draftPresent, setDraftPresent] = useState(false);
  const [storageError, setStorageError] = useState<string | null>(null);
  const [editingId, setEditingId] = useState<string | null>(null);
  const [newColumnKind, setNewColumnKind] = useState<OverviewColumnKind>('metric');
  const [newBlockKind, setNewBlockKind] = useState<TacticBlockKind>('metric');
  const [historical, setHistorical] = useState<FieldKeyMap>({ on_field: [], off_field: [] });

  const published = useMemo(() => publishedFor(reportsData, reportType), [reportsData, reportType]);
  const publishedVer = reportsData?.report_ver ?? '';

  // 进页面强制拉一次最新发布配置；草稿存在时不会被自动覆盖（由初始化 effect 选草稿优先）。
  useEffect(() => {
    void loadReports(true).catch(() => undefined);
  }, []);

  // 首次初始化：有本地草稿立刻用草稿（即使发布配置暂时拉不到也能继续编辑），
  // 无草稿则等发布配置到了复制一份。之后发布配置再变也不覆盖当前编辑状态。
  useEffect(() => {
    if (report !== null) return;
    const draft = loadReportDraft(reportType);
    if (draft) {
      setReport(cloneReport(draft.report) as ReportDraft);
      setBaseReportVer(draft.baseReportVer || publishedVer);
      setSavedAt(draft.savedAt);
      setDraftPresent(true);
      return;
    }
    if (!published) return;
    setReport(cloneReport(published));
    setBaseReportVer(publishedVer);
    setSavedAt(null);
    setDraftPresent(false);
  }, [report, published, reportType, publishedVer]);

  // 历史 key 只用于 key 下拉（当前 key 以 forms.json 为准；未知 key 只警告）。
  useEffect(() => {
    let alive = true;
    Promise.allSettled([getEditorFieldKeys('on_field'), getEditorFieldKeys('off_field')]).then(
      ([onResult, offResult]) => {
        if (!alive) return;
        setHistorical({
          on_field:
            onResult.status === 'fulfilled' && Array.isArray(onResult.value.historical_keys)
              ? onResult.value.historical_keys
              : [],
          off_field:
            offResult.status === 'fulfilled' && Array.isArray(offResult.value.historical_keys)
              ? offResult.value.historical_keys
              : [],
        });
      },
    );
    return () => {
      alive = false;
    };
  }, []);

  const fieldKeys = useMemo(() => currentFieldKeys(formsData), [formsData]);
  const currentVer = reportsData?.report_ver ?? '';

  const persist = useCallback(
    (next: ReportDraft) => {
      setReport(next);
      const record = saveReportDraft(reportType, baseReportVer, next);
      if (!record) {
        setStorageError(
          '已修改，但写入本地草稿失败（浏览器存储不可用或已存满）。请勿关闭页面，先尽快同步/复制配置。',
        );
        return;
      }
      setStorageError(null);
      setSavedAt(record.savedAt);
      setDraftPresent(true);
    },
    [reportType, baseReportVer],
  );

  const columns: OverviewColumn[] =
    reportType === 'overview' && report ? (report as OverviewReportConfig).columns ?? [] : [];
  const blocks: TacticBlock[] =
    reportType === 'tactic' && report ? (report as TacticReportConfig).blocks ?? [] : [];
  const settings = normalizeSettings(
    reportType === 'tactic' && report ? (report as TacticReportConfig).settings : undefined,
  );

  const warnings = useMemo(
    () =>
      report && formsData
        ? collectReportWarnings(reportType, report as unknown as Record<string, unknown>, formsData)
        : [],
    [report, reportType, formsData],
  );
  const issues = useMemo(
    () => (report ? localReportIssues(reportType, report as unknown as Record<string, unknown>) : []),
    [report, reportType],
  );
  const diff = useMemo(
    () =>
      published && report
        ? diffReportConfig(
            reportType,
            published as unknown as Record<string, unknown>,
            report as unknown as Record<string, unknown>,
          )
        : null,
    [published, report, reportType],
  );

  const handleDiscard = useCallback(() => {
    if (!draftPresent) return;
    if (!window.confirm('放弃本地修改？尚未同步到服务器的改动将丢失。')) return;
    clearReportDraft(reportType);
    setDraftPresent(false);
    setSavedAt(null);
    setStorageError(null);
    setEditingId(null);
    setReport(published ? cloneReport(published) : null);
    setBaseReportVer(currentVer);
  }, [draftPresent, reportType, published, currentVer]);

  function setColumns(next: OverviewColumn[]) {
    if (reportType !== 'overview' || !report) return;
    persist({ ...(report as OverviewReportConfig), columns: next });
  }

  function setBlocks(next: TacticBlock[]) {
    if (reportType !== 'tactic' || !report) return;
    persist({ ...(report as TacticReportConfig), blocks: next, settings: settings });
  }

  function patchSettings(patch: Partial<TacticSettings>) {
    if (reportType !== 'tactic' || !report) return;
    persist({ ...(report as TacticReportConfig), settings: { ...settings, ...patch } });
  }

  function addColumn() {
    const column = createOverviewColumn(
      newColumnKind,
      columns.map((item) => item.id),
    );
    setColumns([...columns, column]);
    setEditingId(column.id);
  }

  function deleteColumn(column: OverviewColumn) {
    if (column.kind === 'team_key') return;
    if (!window.confirm(`删除列「${column.label}」？同步后总览报告将不再包含该列。`)) return;
    setColumns(columns.filter((item) => item.id !== column.id));
    if (editingId === column.id) setEditingId(null);
  }

  function addBlock() {
    const block = createTacticBlock(
      newBlockKind,
      blocks.map((item) => item.id),
    );
    setBlocks([...blocks, block]);
    setEditingId(block.id);
  }

  function deleteBlock(block: TacticBlock) {
    if (!window.confirm(`删除块「${block.title}」？同步后战术简报将不再包含该块。`)) return;
    setBlocks(blocks.filter((item) => item.id !== block.id));
    if (editingId === block.id) setEditingId(null);
  }

  return (
    <PageShell
      title={`${reportLabel}编辑`}
      subtitle="配置化 · 本地草稿自动保存 · 预览只读 · 同步后全队生效"
      wide
      actions={
        <div className="editor-row-actions">
          <button
            type="button"
            className="btn btn-secondary btn-small"
            data-testid="report-discard-draft"
            onClick={handleDiscard}
            disabled={!draftPresent}
          >
            放弃本地修改
          </button>
          <Link className="btn btn-secondary btn-small" to="/editor" data-testid="report-back-home">
            回编辑器
          </Link>
        </div>
      }
    >
      <div className="banner banner-info report-editor-head" data-testid="report-edit-head">
        <p>
          <strong>{reportLabel}</strong> · 当前发布版本：<code>{currentVer || '—'}</code>
          {' · '}本地草稿：
          <span data-testid="report-draft-status">
            {draftPresent
              ? `已保存${savedAt ? ` ${formatEditorSavedAt(savedAt)}` : ''}（基于发布 ${baseReportVer || '—'}）`
              : '无（当前显示已发布配置）'}
          </span>
          {' · '}相对发布：
          <span data-testid="report-diff-status">
            {diff
              ? diff.changed
                ? `有差异（新增 ${diff.addedIds.length} / 删除 ${diff.removedIds.length} / 修改 ${diff.changedIds.length}）`
                : '无差异'
              : '—'}
          </span>
        </p>
        <div className="editor-row-actions">
          <Link
            className="btn btn-primary btn-small"
            to={`/editor/report/preview/${reportType}`}
            data-testid="report-go-preview"
          >
            去预览（只读）
          </Link>
          <Link className="btn btn-secondary btn-small" to="/editor/sync" data-testid="report-go-sync">
            去同步页
          </Link>
        </div>
      </div>

      {baseReportVer && currentVer && baseReportVer !== currentVer ? (
        <div className="banner banner-warn" data-testid="report-base-ver-warning" role="status">
          本地草稿基于发布版本 <code>{baseReportVer}</code>，当前已发布版本是 <code>{currentVer}</code>
          （别人可能已经同步过）。继续同步会以你的草稿覆盖当前发布配置；想先看最新版可点「放弃本地修改」重新加载。
        </div>
      ) : null}

      {storageError ? (
        <div className="banner banner-danger" data-testid="report-storage-error" role="alert">
          {storageError}
        </div>
      ) : null}

      {issues.length > 0 ? (
        <div className="banner banner-warn" data-testid="report-local-issues" role="status">
          <p>本地检查发现待处理项（最终以服务端校验为准）：</p>
          <ul className="editor-warning-list">
            {issues.map((issue, index) => (
              <li key={index}>{issue}</li>
            ))}
          </ul>
        </div>
      ) : null}

      {warnings.length > 0 ? (
        <div className="banner banner-warn" data-testid="report-warnings" role="status">
          <p>来源 key 提醒（同步/预览时服务端也会返回同样的 warnings）：</p>
          <ul className="editor-warning-list">
            {warnings.map((warning, index) => (
              <li key={index}>{warning}</li>
            ))}
          </ul>
        </div>
      ) : null}

      {!report && loading ? <LoadingBlock text="正在读取报告配置…" /> : null}
      {!report && !loading && error ? <ErrorBlock message={error} onRetry={reload} /> : null}
      {!report && !loading && !error ? (
        <ErrorBlock message="没有读到报告配置。请联系管理员检查 backend/config/reports.json。" onRetry={reload} />
      ) : null}

      {report && reportType === 'overview' ? (
        <section className="card report-editor" data-testid="report-overview-editor">
          <div className="editor-section-head">
            <div>
              <h2>总览列（{columns.length} 列）</h2>
              <p className="field-hint">
                固定列（队号/照片/选盟/RP）只能改 label/顺序/可见性；team_key 不可删除、不可隐藏。
                metric 列可配置来源、processor（含 builtin 计算器与 formula 公式）与 format。
              </p>
            </div>
            <div className="editor-row-actions">
              <select
                className="input report-kind-select"
                aria-label="新增列的 kind"
                data-testid="report-add-column-kind"
                value={newColumnKind}
                onChange={(event) => setNewColumnKind(event.target.value as OverviewColumnKind)}
              >
                {OVERVIEW_COLUMN_KIND_OPTIONS.filter((option) => option.value !== 'team_key').map(
                  (option) => (
                    <option key={option.value} value={option.value}>
                      {option.label}
                    </option>
                  ),
                )}
              </select>
              <button
                type="button"
                className="btn btn-primary btn-small"
                data-testid="report-add-column"
                onClick={addColumn}
              >
                新增列
              </button>
            </div>
          </div>

          <ol className="report-item-list" data-testid="report-column-list">
            {columns.map((column, index) => {
              const fixed = isFixedColumnKind(column.kind);
              const isEditing = editingId === column.id;
              return (
                <li
                  key={column.id}
                  className={`report-item${isEditing ? ' is-editing' : ''}`}
                  data-testid={`report-column-row-${column.id}`}
                >
                  <div className="report-item-head">
                    <span className="report-item-index">{index + 1}</span>
                    <div className="report-item-main">
                      <strong>{column.label || '（无标题）'}</strong>
                      <code className="report-item-id">{column.id}</code>
                      <span className={`report-tag report-tag-${column.kind}`}>
                        {columnKindLabel(column.kind)}
                      </span>
                      {column.visible === false ? <span className="report-tag">隐藏</span> : null}
                      {!fixed ? (
                        <>
                          <span className="report-tag">{column.format ?? 'number'}</span>
                          <span className="report-tag">
                            来源 {Array.isArray(column.sources) ? column.sources.length : 0}
                          </span>
                          <span className="report-tag">{processorTypeLabel(column.processor?.type)}</span>
                        </>
                      ) : null}
                    </div>
                    <div className="editor-row-actions">
                      <button
                        type="button"
                        className="btn btn-secondary btn-small"
                        data-testid={`report-column-up-${column.id}`}
                        disabled={index === 0}
                        onClick={() => setColumns(moveItem(columns, index, -1))}
                      >
                        上移
                      </button>
                      <button
                        type="button"
                        className="btn btn-secondary btn-small"
                        data-testid={`report-column-down-${column.id}`}
                        disabled={index === columns.length - 1}
                        onClick={() => setColumns(moveItem(columns, index, 1))}
                      >
                        下移
                      </button>
                      <button
                        type="button"
                        className="btn btn-secondary btn-small"
                        data-testid={`report-column-edit-${column.id}`}
                        onClick={() => setEditingId(isEditing ? null : column.id)}
                      >
                        {isEditing ? '收起' : '编辑'}
                      </button>
                      <button
                        type="button"
                        className="btn btn-danger btn-small"
                        data-testid={`report-column-delete-${column.id}`}
                        disabled={column.kind === 'team_key'}
                        title={column.kind === 'team_key' ? 'team_key 列不可删除' : undefined}
                        onClick={() => deleteColumn(column)}
                      >
                        删除
                      </button>
                    </div>
                  </div>

                  {isEditing ? (
                    <ColumnEditor
                      column={column}
                      fieldKeys={fieldKeys}
                      historicalKeys={historical}
                      onChange={(next) =>
                        setColumns(columns.map((item) => (item.id === next.id ? next : item)))
                      }
                    />
                  ) : null}
                </li>
              );
            })}
          </ol>
        </section>
      ) : null}

      {report && reportType === 'tactic' ? (
        <>
          <section className="card report-editor" data-testid="report-tactic-editor">
            <div className="editor-section-head">
              <div>
                <h2>战术块（{blocks.length} 块）</h2>
                <p className="field-hint">
                  块按顺序渲染；新增块先选 kind。tap_dots/paths 支持多来源分色；paths 的 allyOnly=true
                  时对手的 items 为空；rate 需要恰好 1 个来源；collision 映射缺省 tip_over=1/drop=2/yaw=2/fine=4。
                </p>
              </div>
              <div className="editor-row-actions">
                <select
                  className="input report-kind-select"
                  aria-label="新增块的 kind"
                  data-testid="report-add-block-kind"
                  value={newBlockKind}
                  onChange={(event) => setNewBlockKind(event.target.value as TacticBlockKind)}
                >
                  {TACTIC_BLOCK_KIND_OPTIONS.map((option) => (
                    <option key={option.value} value={option.value}>
                      {option.label}
                    </option>
                  ))}
                </select>
                <button
                  type="button"
                  className="btn btn-primary btn-small"
                  data-testid="report-add-block"
                  onClick={addBlock}
                >
                  新增块
                </button>
              </div>
            </div>

            <ol className="report-item-list" data-testid="report-block-list">
              {blocks.map((block, index) => {
                const isEditing = editingId === block.id;
                return (
                  <li
                    key={block.id}
                    className={`report-item${isEditing ? ' is-editing' : ''}`}
                    data-testid={`report-block-row-${block.id}`}
                  >
                    <div className="report-item-head">
                      <span className="report-item-index">{index + 1}</span>
                      <div className="report-item-main">
                        <strong>{block.title || '（无标题）'}</strong>
                        <code className="report-item-id">{block.id}</code>
                        <span className={`report-tag report-tag-${block.kind}`}>
                          {blockKindLabel(block.kind)}
                        </span>
                        {block.visible === false ? <span className="report-tag">隐藏</span> : null}
                        {block.allyOnly ? <span className="report-tag">仅同盟</span> : null}
                        <span className="report-tag">
                          来源 {Array.isArray(block.sources) ? block.sources.length : 0}
                        </span>
                        <span className="report-tag">{processorTypeLabel(block.processor?.type)}</span>
                      </div>
                      <div className="editor-row-actions">
                        <button
                          type="button"
                          className="btn btn-secondary btn-small"
                          data-testid={`report-block-up-${block.id}`}
                          disabled={index === 0}
                          onClick={() => setBlocks(moveItem(blocks, index, -1))}
                        >
                          上移
                        </button>
                        <button
                          type="button"
                          className="btn btn-secondary btn-small"
                          data-testid={`report-block-down-${block.id}`}
                          disabled={index === blocks.length - 1}
                          onClick={() => setBlocks(moveItem(blocks, index, 1))}
                        >
                          下移
                        </button>
                        <button
                          type="button"
                          className="btn btn-secondary btn-small"
                          data-testid={`report-block-edit-${block.id}`}
                          onClick={() => setEditingId(isEditing ? null : block.id)}
                        >
                          {isEditing ? '收起' : '编辑'}
                        </button>
                        <button
                          type="button"
                          className="btn btn-danger btn-small"
                          data-testid={`report-block-delete-${block.id}`}
                          onClick={() => deleteBlock(block)}
                        >
                          删除
                        </button>
                      </div>
                    </div>

                    {isEditing ? (
                      <BlockEditor
                        block={block}
                        fieldKeys={fieldKeys}
                        historicalKeys={historical}
                        onChange={(next) =>
                          setBlocks(blocks.map((item) => (item.id === next.id ? next : item)))
                        }
                      />
                    ) : null}
                  </li>
                );
              })}
            </ol>
          </section>

          <section className="card report-editor" data-testid="report-tactic-settings">
            <h2>固定附加项与 settings</h2>
            <p className="field-hint">
              「现场一句话、补充说明、现场总结、场下档案、现场照片、管理员裁决、多人冲突」这些固定附加块由后端按旧字段生成，
              本页只读；下面的上限设置作用于它们（缺省 冲突 10 / 总结 10 / 照片 6；null = 不限）。
            </p>
            <p className="field-hint">
              只读固定项：现场一句话 · 补充说明 · 现场总结（≤ summaries_limit） · 场下档案 · 现场照片（≤ photos_limit）
              · 管理员裁决 · 多人冲突（≤ conflicts_limit）。
            </p>
            <div className="report-settings-grid">
              <SettingsLimitInput
                value={settings.conflicts_limit}
                onChange={(value) => patchSettings({ conflicts_limit: value })}
                label="多人冲突上限 conflicts_limit"
                idPrefix="conflicts"
                fallback={10}
              />
              <SettingsLimitInput
                value={settings.summaries_limit}
                onChange={(value) => patchSettings({ summaries_limit: value })}
                label="现场总结上限 summaries_limit"
                idPrefix="summaries"
                fallback={10}
              />
              <SettingsLimitInput
                value={settings.photos_limit}
                onChange={(value) => patchSettings({ photos_limit: value })}
                label="现场照片上限 photos_limit"
                idPrefix="photos"
                fallback={6}
              />
            </div>
          </section>
        </>
      ) : null}

      <p className="field-hint report-editor-foot">
        草稿只保存在本机浏览器（键 {`scouting.editor.report.draft.v1:${reportType}`}），换设备/清缓存会丢；
        发布后全队立即生效。调色板：{REPORT_COLOR_PALETTE.join(' ')}
      </p>
    </PageShell>
  );
}

/* ------------------------------------------------------------------ */
/* 列编辑面板                                                          */
/* ------------------------------------------------------------------ */

function ColumnEditor({
  column,
  fieldKeys,
  historicalKeys,
  onChange,
}: {
  column: OverviewColumn;
  fieldKeys: FieldKeyMap;
  historicalKeys: FieldKeyMap;
  onChange: (column: OverviewColumn) => void;
}) {
  const fixed = isFixedColumnKind(column.kind);
  const patch = (value: Partial<OverviewColumn>) => onChange({ ...column, ...value });
  const sources = Array.isArray(column.sources) ? column.sources : [];
  const idPrefix = `report-column-${column.id}`;
  return (
    <div className="report-editor-panel" data-testid={`report-column-editor-${column.id}`}>
      <label className="report-field">
        <span>label（显示标题，≤60 字）</span>
        <input
          type="text"
          className="input"
          maxLength={60}
          value={column.label}
          data-testid={`report-column-label-${column.id}`}
          onChange={(event) => patch({ label: event.target.value })}
        />
      </label>
      <label className="report-check">
        <input
          type="checkbox"
          checked={column.visible !== false}
          disabled={column.kind === 'team_key'}
          data-testid={`report-column-visible-${column.id}`}
          onChange={(event) => patch({ visible: event.target.checked })}
        />
        显示（visible；team_key 不可隐藏）
      </label>

      {fixed ? (
        <p className="field-hint">
          固定列（{columnKindLabel(column.kind)}）：来源与 processor 由后端固定计算，只可改 label、顺序与
          可见性{column.kind === 'team_key' ? '；team_key 不可删除、不可隐藏' : ''}。
        </p>
      ) : (
        <>
          <label className="report-field">
            <span>format（显示格式）</span>
            <select
              className="input"
              value={column.format ?? 'number'}
              data-testid={`report-column-format-${column.id}`}
              onChange={(event) =>
                patch({ format: event.target.value as OverviewColumn['format'] })
              }
            >
              {REPORT_FORMAT_OPTIONS.map((option) => (
                <option key={option.value} value={option.value}>
                  {option.label}
                </option>
              ))}
            </select>
          </label>
          <label className="report-check">
            <input
              type="checkbox"
              checked={column.show_n !== false}
              data-testid={`report-column-shown-${column.id}`}
              onChange={(event) => patch({ show_n: event.target.checked })}
            />
            显示样本数 n（show_n，缺省 true）
          </label>
          <label className="report-field">
            <span>备注 note（≤500 字，表头/卡片提示）</span>
            <input
              type="text"
              className="input"
              maxLength={500}
              value={column.note ?? ''}
              data-testid={`report-column-note-${column.id}`}
              onChange={(event) => patch({ note: event.target.value })}
            />
          </label>

          <SourcesEditor
            sources={sources}
            onChange={(nextSources) => patch({ sources: nextSources })}
            fieldKeys={fieldKeys}
            extraKeys={historicalKeys}
            idPrefix={idPrefix}
            allowEmpty
          />
          {Array.isArray(column.sources) && column.sources.length === 0 ? (
            <p className="field-hint" data-testid={`report-column-empty-sources-${column.id}`}>
              提示：sources 为空时该列结果为 null（页面显示「—」）。
            </p>
          ) : null}

          <ScalarProcessorEditor
            processor={column.processor}
            onChange={(processor) => patch({ processor })}
            sources={sources}
            idPrefix={idPrefix}
          />
        </>
      )}
    </div>
  );
}

/* ------------------------------------------------------------------ */
/* 块编辑面板                                                          */
/* ------------------------------------------------------------------ */

function BlockEditor({
  block,
  fieldKeys,
  historicalKeys,
  onChange,
}: {
  block: TacticBlock;
  fieldKeys: FieldKeyMap;
  historicalKeys: FieldKeyMap;
  onChange: (block: TacticBlock) => void;
}) {
  const patch = (value: Partial<TacticBlock>) => onChange({ ...block, ...value });
  const sources = Array.isArray(block.sources) ? block.sources : [];
  const idPrefix = `report-block-${block.id}`;
  const needsSource = block.kind !== 'metric';
  return (
    <div className="report-editor-panel" data-testid={`report-block-editor-${block.id}`}>
      <label className="report-field">
        <span>title（块标题，≤60 字）</span>
        <input
          type="text"
          className="input"
          maxLength={60}
          value={block.title}
          data-testid={`report-block-title-${block.id}`}
          onChange={(event) => patch({ title: event.target.value })}
        />
      </label>
      <label className="report-check">
        <input
          type="checkbox"
          checked={block.visible !== false}
          data-testid={`report-block-visible-${block.id}`}
          onChange={(event) => patch({ visible: event.target.checked })}
        />
        显示（visible）
      </label>
      <label className="report-field">
        <span>备注 note（≤500 字）</span>
        <input
          type="text"
          className="input"
          maxLength={500}
          value={block.note ?? ''}
          data-testid={`report-block-note-${block.id}`}
          onChange={(event) => patch({ note: event.target.value })}
        />
      </label>

      {block.kind === 'paths' ? (
        <label className="report-check">
          <input
            type="checkbox"
            checked={block.allyOnly === true}
            data-testid={`report-block-allyonly-${block.id}`}
            onChange={(event) => patch({ allyOnly: event.target.checked })}
          />
          allyOnly（仅同盟：true 时对手的 items 为空；缺省 false）
        </label>
      ) : null}

      {block.kind === 'metric' ? (
        <>
          <label className="report-field">
            <span>format（显示格式）</span>
            <select
              className="input"
              value={block.format ?? 'number'}
              data-testid={`report-block-format-${block.id}`}
              onChange={(event) => patch({ format: event.target.value as TacticBlock['format'] })}
            >
              {REPORT_FORMAT_OPTIONS.map((option) => (
                <option key={option.value} value={option.value}>
                  {option.label}
                </option>
              ))}
            </select>
          </label>
          <label className="report-check">
            <input
              type="checkbox"
              checked={block.show_n !== false}
              data-testid={`report-block-shown-${block.id}`}
              onChange={(event) => patch({ show_n: event.target.checked })}
            />
            显示样本数 n（show_n，缺省 true）
          </label>
        </>
      ) : null}

      <SourcesEditor
        sources={sources}
        onChange={(nextSources) => patch({ sources: nextSources })}
        fieldKeys={fieldKeys}
        extraKeys={historicalKeys}
        idPrefix={idPrefix}
        allowEmpty={block.kind === 'metric'}
      />

      <TacticProcessorEditor
        kind={block.kind}
        processor={block.processor}
        onChange={(processor) => patch({ processor })}
        sources={sources}
        idPrefix={idPrefix}
      />

      {needsSource && sources.length === 0 ? (
        <p className="field-hint" data-testid={`report-block-empty-sources-${block.id}`}>
          {block.kind === 'rate' || block.kind === 'collision'
            ? '这个 kind 必须恰好 1 个来源，同步前请补上。'
            : '这个 kind 需要至少 1 个来源，同步前请补上。'}
        </p>
      ) : null}
    </div>
  );
}
