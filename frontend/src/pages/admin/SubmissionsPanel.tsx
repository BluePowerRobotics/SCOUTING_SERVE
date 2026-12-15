import { Fragment, useEffect, useMemo, useState } from 'react';
import { getAdminSubmissions } from '../../api/client';
import type { AdminSubmissionItem, AdminSubmissionsResponse, FieldDef, FormsResponse } from '../../api/types';
import { FieldValueView } from '../../components/admin/FieldValueView';
import { EmptyBlock, ErrorBlock, LoadingBlock } from '../../components/StateBlocks';
import { buildFieldMap, formatAdminTime, formTypeLabel } from '../../lib/admin';
import { toUserMessage } from '../../lib/fields';
import { useForms } from '../../state/forms';

interface Filters {
  submitter: string;
  match_label: string;
  team_key: string;
  form_type: string;
}

const EMPTY_FILTERS: Filters = { submitter: '', match_label: '', team_key: '', form_type: '' };
const PAGE_SIZE = 20;

interface PayloadEntry {
  key: string;
  label: string;
  field: FieldDef | undefined;
  value: unknown;
}

/** payload 按表单字段顺序 + 中文 label 展开；不在字段表里的 key 原样附在后面。 */
function payloadEntries(
  payload: Record<string, unknown> | null | undefined,
  formType: string,
  forms: FormsResponse | null,
  fieldMap: Map<string, FieldDef>,
): PayloadEntry[] {
  const source = payload && typeof payload === 'object' ? payload : {};
  const formFields = forms?.forms?.[formType]?.fields ?? [];
  const entries: PayloadEntry[] = [];
  const seen = new Set<string>();
  for (const field of formFields) {
    if (Object.prototype.hasOwnProperty.call(source, field.key)) {
      seen.add(field.key);
      entries.push({ key: field.key, label: field.label || field.key, field, value: source[field.key] });
    }
  }
  for (const [key, value] of Object.entries(source)) {
    if (seen.has(key)) continue;
    const field = fieldMap.get(key);
    entries.push({ key, label: field?.label || key, field, value });
  }
  return entries;
}

/** 表单填写日志：筛选（谁 / 场次 / 队伍 / 表单类型）、分页、点行展开查看内容。 */
export function SubmissionsPanel() {
  const forms = useForms();
  const fieldMap = useMemo(() => buildFieldMap(forms.data), [forms.data]);

  const [draft, setDraft] = useState<Filters>(EMPTY_FILTERS);
  const [applied, setApplied] = useState<Filters>(EMPTY_FILTERS);
  const [offset, setOffset] = useState(0);
  const [nonce, setNonce] = useState(0);

  const [data, setData] = useState<AdminSubmissionsResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [expanded, setExpanded] = useState<Set<number>>(new Set());

  useEffect(() => {
    const controller = new AbortController();
    let alive = true;
    setLoading(true);
    setError(null);
    getAdminSubmissions(
      {
        submitter: applied.submitter || undefined,
        match_label: applied.match_label || undefined,
        team_key: applied.team_key || undefined,
        form_type: applied.form_type || undefined,
        limit: PAGE_SIZE,
        offset,
      },
      controller.signal,
    )
      .then((response) => {
        if (!alive) return;
        setData({
          items: Array.isArray(response?.items) ? response.items : [],
          total: response?.total ?? 0,
          limit: response?.limit ?? PAGE_SIZE,
          offset: response?.offset ?? offset,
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
  }, [applied, offset, nonce]);

  const updateDraft = (key: keyof Filters, value: string) => {
    setDraft((prev) => ({ ...prev, [key]: value }));
  };

  const handleQuery = () => {
    setApplied({
      submitter: draft.submitter.trim(),
      match_label: draft.match_label.trim(),
      team_key: draft.team_key.trim(),
      form_type: draft.form_type,
    });
    setOffset(0);
    setNonce((n) => n + 1);
  };

  const handleReset = () => {
    setDraft(EMPTY_FILTERS);
    setApplied(EMPTY_FILTERS);
    setOffset(0);
    setNonce((n) => n + 1);
  };

  const toggleRow = (id: number) => {
    setExpanded((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  };

  const items = data?.items ?? [];
  const total = data?.total ?? 0;
  const limit = data?.limit || PAGE_SIZE;
  const currentOffset = data?.offset ?? offset;
  const page = Math.floor(currentOffset / limit) + 1;
  const totalPages = Math.max(1, Math.ceil(total / limit));
  const from = total === 0 ? 0 : currentOffset + 1;
  const to = Math.min(total, currentOffset + items.length);
  const hasFilters = Boolean(applied.submitter || applied.match_label || applied.team_key || applied.form_type);

  return (
    <section className="admin-panel" data-testid="admin-submissions-panel">
      <div className="admin-panel-head">
        <div>
          <h2 className="admin-panel-title">表单填写日志</h2>
          <p className="field-hint">
            查看所有人提交的表单记录；按填写人、场次、队伍（队号）或表单类型筛选，点某一行展开查看填写内容。
          </p>
        </div>
        <div className="admin-panel-actions">
          <button
            type="button"
            className="btn btn-secondary btn-small"
            onClick={() => setNonce((n) => n + 1)}
            disabled={loading}
            data-testid="submissions-refresh"
          >
            刷新
          </button>
        </div>
      </div>

      <form
        className="admin-filters"
        data-testid="submissions-filters"
        onSubmit={(event) => {
          event.preventDefault();
          handleQuery();
        }}
      >
        <label className="admin-form-field">
          <span>填写人</span>
          <input
            className="text-input"
            value={draft.submitter}
            onChange={(event) => updateDraft('submitter', event.target.value)}
            placeholder="姓名或账号 key"
            autoComplete="off"
            data-testid="submissions-filter-submitter"
          />
        </label>
        <label className="admin-form-field">
          <span>场次</span>
          <input
            className="text-input"
            value={draft.match_label}
            onChange={(event) => updateDraft('match_label', event.target.value)}
            placeholder="例如：Q1 / 第3场"
            autoComplete="off"
            data-testid="submissions-filter-match"
          />
        </label>
        <label className="admin-form-field">
          <span>队伍</span>
          <input
            className="text-input"
            value={draft.team_key}
            onChange={(event) => updateDraft('team_key', event.target.value)}
            placeholder="队号，例如：12345"
            autoComplete="off"
            data-testid="submissions-filter-team"
          />
        </label>
        <label className="admin-form-field">
          <span>表单类型</span>
          <select
            className="text-input"
            value={draft.form_type}
            onChange={(event) => updateDraft('form_type', event.target.value)}
            data-testid="submissions-filter-form"
          >
            <option value="">全部</option>
            <option value="on_field">赛中观察</option>
            <option value="off_field">场前观察</option>
          </select>
        </label>
        <div className="admin-filter-actions">
          <button type="submit" className="btn btn-primary" disabled={loading} data-testid="submissions-query-btn">
            {loading ? '查询中…' : '查询'}
          </button>
          <button
            type="button"
            className="btn btn-secondary"
            onClick={handleReset}
            disabled={loading}
            data-testid="submissions-reset-btn"
          >
            重置
          </button>
        </div>
      </form>

      {error ? (
        <ErrorBlock message={error} onRetry={() => setNonce((n) => n + 1)} />
      ) : loading && !data ? (
        <LoadingBlock text="正在加载填写日志…" />
      ) : items.length === 0 ? (
        <EmptyBlock
          message={
            hasFilters
              ? '没有符合筛选条件的填写记录，试着放宽条件或点「重置」。'
              : '还没有人提交过表单，填写日志为空。'
          }
        />
      ) : (
        <>
          <div className="admin-pagination" data-testid="submissions-pagination">
            <span className="field-hint" data-testid="submissions-count">
              第 {from}–{to} 条 / 共 {total} 条（第 {page} / {totalPages} 页）{loading ? ' · 加载中…' : ''}
            </span>
            <span className="admin-pagination-actions">
              <button
                type="button"
                className="btn btn-secondary btn-small"
                onClick={() => setOffset(Math.max(0, currentOffset - limit))}
                disabled={loading || currentOffset <= 0}
                data-testid="submissions-prev"
              >
                上一页
              </button>
              <button
                type="button"
                className="btn btn-secondary btn-small"
                onClick={() => setOffset(currentOffset + limit)}
                disabled={loading || currentOffset + limit >= total}
                data-testid="submissions-next"
              >
                下一页
              </button>
            </span>
          </div>

          <div className="admin-table-wrap">
            <table className="admin-table admin-submissions-table" data-testid="admin-submissions-table">
              <thead>
                <tr>
                  <th>时间</th>
                  <th>填写人</th>
                  <th>表单类型</th>
                  <th>队伍</th>
                  <th>场次</th>
                  <th>状态</th>
                  <th>内容</th>
                </tr>
              </thead>
              <tbody>
                {items.map((item) => {
                  const isOpen = expanded.has(item.id);
                  const superseded = item.is_superseded === true || item.is_superseded === 1;
                  const entries = payloadEntries(item.payload, item.form_type, forms.data, fieldMap);
                  const noteEntries = Object.entries(item.field_notes ?? {});
                  return (
                    <Fragment key={item.id}>
                      <tr
                        className="admin-submission-row admin-clickable"
                        data-testid={`submission-row-${item.id}`}
                        onClick={() => toggleRow(item.id)}
                      >
                        <td className="admin-nowrap">{formatAdminTime(item.created_at)}</td>
                        <td>{item.submitter || '—'}</td>
                        <td className="admin-nowrap">{formTypeLabel(item.form_type)}</td>
                        <td>
                          {item.team_key ? (
                            <>
                              <code>{item.team_key}</code>
                              {item.team_name ? ` ${item.team_name}` : ''}
                            </>
                          ) : (
                            '—'
                          )}
                        </td>
                        <td>{item.match_label || '—'}</td>
                        <td>
                          {superseded ? (
                            <span className="badge badge-superseded" data-testid={`submission-superseded-${item.id}`}>
                              已作废
                            </span>
                          ) : (
                            <span className="field-hint">有效</span>
                          )}
                        </td>
                        <td>
                          <button
                            type="button"
                            className="link-btn"
                            aria-expanded={isOpen}
                            onClick={(event) => {
                              event.stopPropagation();
                              toggleRow(item.id);
                            }}
                            data-testid={`submission-toggle-${item.id}`}
                          >
                            {isOpen ? '收起' : '展开'}
                          </button>
                        </td>
                      </tr>
                      {isOpen ? (
                        <tr className="admin-submission-detail" data-testid={`submission-detail-${item.id}`}>
                          <td colSpan={7}>
                            <div className="admin-payload">
                              <h4 className="admin-payload-title">
                                填写内容（{item.submitter || '未知填写人'} · {formTypeLabel(item.form_type)}）
                              </h4>
                              {entries.length === 0 ? (
                                <p className="field-hint">这条记录没有 payload 内容。</p>
                              ) : (
                                entries.map((entry) => (
                                  <div className="admin-payload-row" key={entry.key}>
                                    <span className="admin-payload-label">{entry.label}</span>
                                    <FieldValueView
                                      fieldKey={entry.key}
                                      field={entry.field}
                                      label={entry.label}
                                      value={entry.value}
                                    />
                                  </div>
                                ))
                              )}
                              {noteEntries.length > 0 ? (
                                <div className="admin-field-notes">
                                  <h5 className="admin-payload-title">补充说明</h5>
                                  {noteEntries.map(([key, note]) => (
                                    <div className="admin-payload-row" key={key}>
                                      <span className="admin-payload-label">
                                        {fieldMap.get(key)?.label || key}（补充）
                                      </span>
                                      <span className="admin-note-text">{note}</span>
                                    </div>
                                  ))}
                                </div>
                              ) : null}
                              <details className="admin-raw-details">
                                <summary>原始 JSON</summary>
                                <pre className="admin-json">{JSON.stringify(item.payload ?? {}, null, 2)}</pre>
                              </details>
                            </div>
                          </td>
                        </tr>
                      ) : null}
                    </Fragment>
                  );
                })}
              </tbody>
            </table>
          </div>
        </>
      )}
    </section>
  );
}
