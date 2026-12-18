import { useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { ApiError, login } from '../api/client';
import { isAdmin, saveAuth } from '../lib/auth';

/**
 * 登录页（D-122 / D-154）：一个输入框，输公共口令或本人的队员码，换 1 小时令牌。
 * - 队员码登录：身份固定，首页显示"我是：姓名"，填表不用再选名字。
 * - 公共口令登录：身份不固定，进站后自己选名字（供管理员/临时帮忙用）。
 */
export function LoginPage() {
  const [password, setPassword] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const navigate = useNavigate();

  async function submit(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (busy) return;
    const value = password.trim();
    if (!value) {
      setError('请先输入口令或队员码。');
      return;
    }
    setBusy(true);
    setError('');
    try {
      const result = await login(value);
      // 存完令牌立刻清空输入框，口令/码不留在页面状态里
      saveAuth(result.token, result.expires_in, result.member ?? null);
      setPassword('');
      // 表单编辑口令登录：直接进编辑器首页（docs/03 §13.1）。
      if (result.member?.key === 'editor') {
        navigate('/editor', { replace: true });
      } else if (result.member?.key === 'admin' || isAdmin()) {
        // 管理员口令登录：直接进管理员后台；普通队员保持原来的首页行为。
        navigate('/admin', { replace: true });
      }
    } catch (err) {
      setError(err instanceof ApiError ? err.message : '登录失败，请重试。');
      setPassword('');
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="page-shell login-shell">
      <main className="page-main login-main">
        <div className="login-card">
          <p className="login-kicker">Blue Power · FTC 赛场情报</p>
          <h1>输入口令或队员口令</h1>
          <p className="login-sub">
            队员输自己的队员口令，进去后身份固定、填表不用再选名字；
            公共口令供管理员和临时帮忙用，进去后再选名字。令牌 1 小时有效。
          </p>
          <form onSubmit={submit}>
            <label className="login-label" htmlFor="login-password">
              口令 / 队员码
            </label>
            <input
              id="login-password"
              className="text-input"
              type="password"
              inputMode="text"
              autoComplete="current-password"
              autoFocus
              value={password}
              placeholder="口令或队员码"
              onChange={(event) => {
                setPassword(event.target.value);
                if (error) setError('');
              }}
            />
            {error ? (
              <p className="field-error" role="alert">
                {error}
              </p>
            ) : null}
            <button className="btn btn-primary btn-block" type="submit" disabled={busy}>
              {busy ? '登录中…' : '进入'}
            </button>
          </form>
          <p className="login-hint">
            忘了口令或队员码：联系技术负责人重置。
          </p>
        </div>
      </main>
    </div>
  );
}
