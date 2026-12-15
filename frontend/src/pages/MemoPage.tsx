import { useCallback, useEffect, useMemo, useState } from 'react';
import { createMemo, deleteMemo, getMemos, updateMemo } from '../api/client';
import type { MemoItem } from '../api/types';
import { PageShell } from '../components/PageShell';
import { EmptyBlock, ErrorBlock, LoadingBlock } from '../components/StateBlocks';
import { isAdmin } from '../lib/auth';
import { toUserMessage } from '../lib/fields';
import { useMember } from '../state/member';

/**
 * /memo 队伍备忘录（docs/03 §7）。
 *
 * 语义：普通队员**只增**（可新建、不能改删）；管理员可修改/删除（后端同样限定管理员，
 * 普通队员直接调接口会 403）。`team_key` 留空 = 全局备忘，填了就挂在该队下；列表永远
 * 同时显示「全局 + 该队」，因为现场笔记常常是「这场比赛谁上场」这类跨队信息。
 *
 * 现场取向：输入框永远在顶部、按钮 >= 44px、提交失败保留已输入文字，
 * 不用弹窗（看台上单手操作，弹窗容易点丢）。
 */
const BODY_MAX = 2000;

export function MemoPage() {
  const { member } = useMember();
  const admin = isAdmin();
  const [items, setItems] = useState<MemoItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [body, setBody] = useState('');
  const [teamKey, setTeamKey] = useState('');
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState('');
  const [deletingId, setDeletingId] = useState<number | null>(null);
  const [editingId, setEditingId] = useState<number | null>(null);
  const [editBody, setEditBody] = useState('');
  const [savingId, setSavingId] = useState<number | null>(null);

  const load = useCallback(async (signal?: AbortSignal) => {
    setLoading(true);
    setError('');
    try {
      // 不带 team_key：一次拿全部，前端再按「全局 / 该队 / 其他队」分组展示。
      // 现场笔记总量很小（几十条），不分页也不会拖慢。
      const data = await getMemos(undefined, signal);
      setItems(Array.isArray(data.items) ? data.items : []);
    } catch (err) {
      if ((err as { name?: string })?.name === 'AbortError') return;
      setError(toUserMessage(err));
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    void load(controller.signal);
    return () => controller.abort();
  }, [load]);

  const trimmedBody = body.trim();
  const canSubmit = trimmedBody.length > 0 && trimmedBody.length <= BODY_MAX && !busy;

  const submit = async () => {
    if (!canSubmit) return;
    setBusy(true);
    setError('');
    setNotice('');
    try {
      const created = await createMemo({
        team_key: teamKey.trim() ? teamKey.trim() : null,
        body: trimmedBody,
        created_by: member || '未署名',
      });
      // 成功才清输入；失败保留原文，避免现场重打一遍
      setBody('');
      setItems((previous) => [created, ...previous]);
      setNotice('已保存');
    } catch (err) {
      setError(toUserMessage(err));
    } finally {
      setBusy(false);
    }
  };

  const remove = async (item: MemoItem) => {
    if (!admin) return;
    const label = item.team_key ? `队伍 ${item.team_key}` : '全局';
    if (!window.confirm(`删除这条${label}备忘？删掉无法恢复。`)) return;
    setDeletingId(item.id);
    setError('');
    setNotice('');
    try {
      await deleteMemo(item.id);
      setItems((previous) => previous.filter((row) => row.id !== item.id));
      if (editingId === item.id) {
        setEditingId(null);
        setEditBody('');
      }
      setNotice('已删除');
    } catch (err) {
      setError(toUserMessage(err));
    } finally {
      setDeletingId(null);
    }
  };

  const startEdit = (item: MemoItem) => {
    if (!admin) return;
    setEditingId(item.id);
    setEditBody(item.body);
    setNotice('');
    setError('');
  };

  const cancelEdit = () => {
    setEditingId(null);
    setEditBody('');
  };

  const saveEdit = async (item: MemoItem) => {
    if (!admin || savingId !== null) return;
    const next = editBody.trim();
    if (!next) {
      setError('备忘内容不能为空。');
      return;
    }
    if (next.length > BODY_MAX) {
      setError(`备忘内容最多 ${BODY_MAX} 字。`);
      return;
    }
    setSavingId(item.id);
    setError('');
    setNotice('');
    try {
      const updated = await updateMemo(item.id, { body: next });
      setItems((previous) =>
        previous.map((row) =>
          row.id === item.id ? { ...row, ...updated, body: updated?.body ?? next } : row,
        ),
      );
      setEditingId(null);
      setEditBody('');
      setNotice('已修改');
    } catch (err) {
      setError(toUserMessage(err));
    } finally {
      setSavingId(null);
    }
  };

  const groups = useMemo(() => {
    const key = teamKey.trim();
    const global = items.filter((item) => !item.team_key);
    const mine = key ? items.filter((item) => item.team_key === key) : [];
    const others = items.filter((item) => item.team_key && item.team_key !== key);
    return { global, mine, others };
  }, [items, teamKey]);

  const groupProps = {
    admin,
    editingId,
    editBody,
    savingId,
    deletingId,
    onEditBody: setEditBody,
    onStartEdit: startEdit,
    onCancelEdit: cancelEdit,
    onSaveEdit: (item: MemoItem) => void saveEdit(item),
    onDelete: remove,
  };

  return (
    <PageShell
      title="队伍备忘录"
      subtitle={
        admin
          ? '现场笔记 · 管理员可修改/删除 · 全局与各队分开记'
          : '现场笔记 · 可新增；修改/删除仅管理员 · 全局与各队分开记'
      }
      backTo="/"
    >
      <section className="card">
        <div className="field">
          <span className="field-label">记给哪支队伍（留空 = 全局）</span>
          <input
            className="text-input"
            inputMode="numeric"
            placeholder="例如 19725；留空就是全局备忘"
            value={teamKey}
            onChange={(event) => setTeamKey(event.target.value.trim())}
            data-testid="memo-team"
            aria-label="记给哪支队伍"
          />
          <p className="field-hint">全局备忘谁都能看到；填队号后这条只会出现在该队和全局视图里。</p>
        </div>

        <div className="field">
          <span className="field-label">备忘内容</span>
          <textarea
            className="text-input text-area"
            rows={4}
            maxLength={BODY_MAX}
            placeholder="例如：决赛前提醒操作手，对面 21001 的自动阶段会先撞蜂巢。"
            value={body}
            onChange={(event) => setBody(event.target.value)}
            data-testid="memo-body"
            aria-label="备忘内容"
          />
          <p className={`char-count${trimmedBody.length > BODY_MAX * 0.9 ? ' is-near' : ''}`}>
            {trimmedBody.length} / {BODY_MAX}
          </p>
        </div>

        <button
          type="button"
          className="btn btn-primary btn-block"
          onClick={() => void submit()}
          disabled={!canSubmit}
          data-testid="memo-submit"
        >
          {busy ? '保存中…' : '保存备忘'}
        </button>

        {!admin ? (
          <p className="field-hint" data-testid="memo-admin-hint">
            备忘提交后不能自行修改或删除；需要更正请找管理员。
          </p>
        ) : null}

        {notice ? (
          <p className="banner banner-info" role="status" data-testid="memo-notice">
            {notice}
          </p>
        ) : null}
      </section>

      <section className="card">
        <h2 className="section-title">
          已记 {items.length} 条
          {member ? <span className="field-hint">（当前填写人：{member}）</span> : null}
        </h2>

        {loading ? <LoadingBlock text="备忘录加载中…" /> : null}
        {error ? <ErrorBlock message={error} onRetry={() => void load()} /> : null}

        {!loading && !error && items.length === 0 ? (
          <EmptyBlock message="还没有任何备忘。上面写一条就能存下来。" />
        ) : null}

        {groups.global.length > 0 ? <MemoGroup title="全局备忘" items={groups.global} {...groupProps} /> : null}
        {groups.mine.length > 0 ? (
          <MemoGroup title={`队伍 ${teamKey.trim()} 的备忘`} items={groups.mine} {...groupProps} />
        ) : null}
        {groups.others.length > 0 ? (
          <MemoGroup title="其他队伍的备忘" items={groups.others} {...groupProps} />
        ) : null}
      </section>
    </PageShell>
  );
}

interface MemoGroupProps {
  title: string;
  items: MemoItem[];
  admin: boolean;
  editingId: number | null;
  editBody: string;
  savingId: number | null;
  deletingId: number | null;
  onEditBody: (value: string) => void;
  onStartEdit: (item: MemoItem) => void;
  onCancelEdit: () => void;
  onSaveEdit: (item: MemoItem) => void;
  onDelete: (item: MemoItem) => void;
}

function MemoGroup({
  title,
  items,
  admin,
  editingId,
  editBody,
  savingId,
  deletingId,
  onEditBody,
  onStartEdit,
  onCancelEdit,
  onSaveEdit,
  onDelete,
}: MemoGroupProps) {
  return (
    <div className="memo-group">
      <h3 className="memo-group-title">{title}</h3>
      <ul className="memo-list">
        {items.map((item) => {
          const editing = editingId === item.id;
          const trimmedEdit = editBody.trim();
          const canSaveEdit =
            trimmedEdit.length > 0 && trimmedEdit.length <= BODY_MAX && savingId === null;
          return (
            <li className="memo-item" key={item.id} data-testid={`memo-item-${item.id}`}>
              {editing ? (
                <div className="memo-edit">
                  <textarea
                    className="text-input text-area"
                    rows={4}
                    maxLength={BODY_MAX}
                    value={editBody}
                    onChange={(event) => onEditBody(event.target.value)}
                    data-testid={`memo-edit-body-${item.id}`}
                    aria-label="修改备忘内容"
                  />
                  <p className={`char-count${trimmedEdit.length > BODY_MAX * 0.9 ? ' is-near' : ''}`}>
                    {trimmedEdit.length} / {BODY_MAX}
                  </p>
                  <div className="memo-edit-actions">
                    <button
                      type="button"
                      className="btn btn-primary btn-small"
                      onClick={() => onSaveEdit(item)}
                      disabled={!canSaveEdit}
                      data-testid={`memo-edit-save-${item.id}`}
                    >
                      {savingId === item.id ? '保存中…' : '保存修改'}
                    </button>
                    <button
                      type="button"
                      className="btn btn-secondary btn-small"
                      onClick={onCancelEdit}
                      disabled={savingId === item.id}
                      data-testid={`memo-edit-cancel-${item.id}`}
                    >
                      取消
                    </button>
                  </div>
                </div>
              ) : (
                <p className="memo-body">{item.body}</p>
              )}
              <div className="memo-meta">
                <span>
                  {item.created_by} · {formatMemoTime(item.created_at)}
                  {item.team_key ? ` · 队伍 ${item.team_key}` : ''}
                </span>
                {admin && !editing ? (
                  <span className="memo-actions">
                    <button
                      type="button"
                      className="btn btn-secondary btn-small"
                      onClick={() => onStartEdit(item)}
                      disabled={deletingId === item.id}
                      data-testid={`memo-edit-${item.id}`}
                    >
                      编辑
                    </button>
                    <button
                      type="button"
                      className="btn btn-secondary btn-small"
                      onClick={() => onDelete(item)}
                      disabled={deletingId === item.id}
                      data-testid={`memo-delete-${item.id}`}
                    >
                      {deletingId === item.id ? '删除中…' : '删除'}
                    </button>
                  </span>
                ) : null}
              </div>
            </li>
          );
        })}
      </ul>
    </div>
  );
}

/** 后端给的是 `YYYY-MM-DDTHH:MM:SSZ`（UTC）；换成手机上看得懂的本地时间。 */
function formatMemoTime(raw: string): string {
  if (!raw) return '';
  const normalized = raw.includes('T') ? raw : raw.replace(' ', 'T');
  const withZone = /[zZ]|[+-]\d{2}:?\d{2}$/.test(normalized) ? normalized : `${normalized}Z`;
  const date = new Date(withZone);
  if (Number.isNaN(date.getTime())) return raw;
  const pad = (value: number) => String(value).padStart(2, '0');
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())} ${pad(
    date.getHours(),
  )}:${pad(date.getMinutes())}`;
}
