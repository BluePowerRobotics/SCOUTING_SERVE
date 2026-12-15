import { useCallback, useEffect, useState } from 'react';
import { createAdminMember, getAdminMembers, patchAdminMember } from '../../api/client';
import type { AdminMember } from '../../api/types';
import { toUserMessage } from '../../lib/fields';
import { EmptyBlock, ErrorBlock, LoadingBlock } from '../../components/StateBlocks';

function isAdminMember(member: AdminMember): boolean {
  return member.is_admin === true || member.key === 'admin';
}

/**
 * 队员管理：只加队员 / 手输改登录码；没有删除入口（接口也没有删除）。
 * 登录码默认隐藏，支持每行与全局「显示」切换；admin 行不可改码。
 */
export function MembersPanel() {
  const [members, setMembers] = useState<AdminMember[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState('');
  const [nonce, setNonce] = useState(0);

  const [showAll, setShowAll] = useState(false);
  const [revealed, setRevealed] = useState<Set<string>>(new Set());

  const [name, setName] = useState('');
  const [code, setCode] = useState('');
  const [creating, setCreating] = useState(false);
  const [formError, setFormError] = useState('');

  const [editingKey, setEditingKey] = useState<string | null>(null);
  const [editCode, setEditCode] = useState('');
  const [savingKey, setSavingKey] = useState<string | null>(null);
  const [editError, setEditError] = useState('');

  const refresh = useCallback(() => setNonce((n) => n + 1), []);

  useEffect(() => {
    let alive = true;
    setLoading(true);
    setError(null);
    getAdminMembers()
      .then((response) => {
        if (!alive) return;
        setMembers(Array.isArray(response?.items) ? response.items : []);
      })
      .catch((err) => {
        if (alive) setError(toUserMessage(err));
      })
      .finally(() => {
        if (alive) setLoading(false);
      });
    return () => {
      alive = false;
    };
  }, [nonce]);

  const toggleReveal = (key: string) => {
    setRevealed((prev) => {
      const next = new Set(prev);
      if (next.has(key)) next.delete(key);
      else next.add(key);
      return next;
    });
  };

  const handleCreate = async () => {
    const trimmedName = name.trim();
    const trimmedCode = code.trim();
    setNotice('');
    if (!trimmedName) {
      setFormError('请填写队员姓名。');
      return;
    }
    if (!trimmedCode) {
      setFormError('请手输一个登录码。');
      return;
    }
    setCreating(true);
    setFormError('');
    try {
      const response = await createAdminMember({ name: trimmedName, code: trimmedCode });
      setNotice(`已添加队员：${response?.member?.name ?? trimmedName}`);
      setName('');
      setCode('');
      refresh();
    } catch (err) {
      setFormError(toUserMessage(err));
    } finally {
      setCreating(false);
    }
  };

  const startEdit = (member: AdminMember) => {
    setEditingKey(member.key);
    setEditCode('');
    setEditError('');
    setNotice('');
  };

  const cancelEdit = () => {
    setEditingKey(null);
    setEditCode('');
    setEditError('');
  };

  const saveEdit = async (member: AdminMember) => {
    const nextCode = editCode.trim();
    if (!nextCode) {
      setEditError('请手输新的登录码。');
      return;
    }
    setSavingKey(member.key);
    setEditError('');
    setNotice('');
    try {
      const response = await patchAdminMember(member.key, { code: nextCode });
      setNotice(`已修改 ${response?.member?.name ?? member.name} 的登录码。`);
      setEditingKey(null);
      setEditCode('');
      refresh();
    } catch (err) {
      setEditError(toUserMessage(err));
    } finally {
      setSavingKey(null);
    }
  };

  return (
    <section className="admin-panel" data-testid="admin-members-panel">
      <div className="admin-panel-head">
        <div>
          <h2 className="admin-panel-title">队员管理</h2>
          <p className="field-hint">
            只支持新增队员与手动修改登录码，不提供删除；管理员（admin）行不能改码。新增后队员即可用该登录码登录。
          </p>
        </div>
        <div className="admin-panel-actions">
          <button
            type="button"
            className="btn btn-secondary btn-small"
            onClick={() => setShowAll((value) => !value)}
            data-testid="members-toggle-codes"
          >
            {showAll ? '隐藏全部登录码' : '显示全部登录码'}
          </button>
          <button
            type="button"
            className="btn btn-secondary btn-small"
            onClick={refresh}
            disabled={loading}
            data-testid="members-refresh"
          >
            刷新
          </button>
        </div>
      </div>

      {notice ? (
        <p className="admin-notice" role="status" data-testid="members-notice">
          {notice}
        </p>
      ) : null}

      <form
        className="admin-add-form"
        data-testid="member-add-form"
        onSubmit={(event) => {
          event.preventDefault();
          void handleCreate();
        }}
      >
        <h3 className="admin-subtitle">新增队员</h3>
        <div className="admin-form-row">
          <label className="admin-form-field">
            <span>姓名</span>
            <input
              className="text-input"
              value={name}
              onChange={(event) => setName(event.target.value)}
              placeholder="例如：张三"
              autoComplete="off"
              data-testid="member-name-input"
              disabled={creating}
            />
          </label>
          <label className="admin-form-field">
            <span>登录码（手输）</span>
            <input
              className="text-input"
              value={code}
              onChange={(event) => setCode(event.target.value)}
              placeholder="新队员的登录码"
              autoComplete="off"
              data-testid="member-code-input"
              disabled={creating}
            />
          </label>
          <button
            type="submit"
            className="btn btn-primary"
            disabled={creating}
            data-testid="member-create-btn"
          >
            {creating ? '添加中…' : '添加队员'}
          </button>
        </div>
        {formError ? (
          <p className="field-error" role="alert" data-testid="member-form-error">
            {formError}
          </p>
        ) : null}
      </form>

      {loading && members.length === 0 ? (
        <LoadingBlock text="正在加载队员列表…" />
      ) : error ? (
        <ErrorBlock message={error} onRetry={refresh} />
      ) : members.length === 0 ? (
        <EmptyBlock message="还没有队员数据。" />
      ) : (
        <div className="admin-table-wrap">
          <table className="admin-table" data-testid="admin-members-table">
            <thead>
              <tr>
                <th>姓名</th>
                <th>账号 key</th>
                <th>登录码</th>
                <th>角色</th>
                <th>操作</th>
              </tr>
            </thead>
            <tbody>
              {members.map((member) => {
                const adminRow = isAdminMember(member);
                const visible = showAll || revealed.has(member.key);
                const editing = editingKey === member.key;
                return (
                  <tr key={member.key} data-testid={`member-row-${member.key}`}>
                    <td>{member.name}</td>
                    <td>
                      <code>{member.key}</code>
                    </td>
                    <td>
                      <span className="admin-code" data-testid={`member-code-${member.key}`}>
                        {visible ? member.code : '••••••'}
                      </span>
                      <button
                        type="button"
                        className="link-btn admin-reveal-btn"
                        onClick={() => toggleReveal(member.key)}
                        disabled={showAll}
                        data-testid={`member-reveal-${member.key}`}
                      >
                        {showAll ? '显示中' : revealed.has(member.key) ? '隐藏' : '显示'}
                      </button>
                    </td>
                    <td>
                      {adminRow ? (
                        <span className="badge badge-ally">管理员</span>
                      ) : (
                        <span className="badge">队员</span>
                      )}
                    </td>
                    <td>
                      {adminRow ? (
                        <span className="field-hint">不可改码</span>
                      ) : editing ? (
                        <span className="admin-inline-edit">
                          <input
                            className="text-input"
                            value={editCode}
                            onChange={(event) => setEditCode(event.target.value)}
                            placeholder="手输新登录码"
                            autoComplete="off"
                            data-testid={`member-edit-input-${member.key}`}
                            disabled={savingKey === member.key}
                          />
                          <button
                            type="button"
                            className="btn btn-primary btn-small"
                            onClick={() => void saveEdit(member)}
                            disabled={savingKey === member.key}
                            data-testid={`member-edit-save-${member.key}`}
                          >
                            {savingKey === member.key ? '保存中…' : '保存'}
                          </button>
                          <button
                            type="button"
                            className="btn btn-secondary btn-small"
                            onClick={cancelEdit}
                            disabled={savingKey === member.key}
                            data-testid={`member-edit-cancel-${member.key}`}
                          >
                            取消
                          </button>
                        </span>
                      ) : (
                        <button
                          type="button"
                          className="btn btn-secondary btn-small"
                          onClick={() => startEdit(member)}
                          data-testid={`member-edit-${member.key}`}
                        >
                          改码
                        </button>
                      )}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}

      {editError ? (
        <p className="field-error" role="alert" data-testid="member-edit-error">
          {editError}
        </p>
      ) : null}
      {error && members.length > 0 ? (
        <p className="field-error" role="alert">
          {error}
        </p>
      ) : null}
    </section>
  );
}
