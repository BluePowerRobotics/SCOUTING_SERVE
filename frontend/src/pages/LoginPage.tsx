import { useState } from 'react';
import { ApiError, login } from '../api/client';
import { saveAuth } from '../lib/auth';

/**
 * 登录页（D-122）：口令由队内统一发放，输一次换 1 小时令牌。
 * 只显示口令框——账号就是口令本身，现场少一步是一步。
 */
export function LoginPage() {
  const [password, setPassword] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');

  async function submit(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (busy) return;
    const value = password.trim();
    if (!value) {
      setError('请先输入队伍口令。');
      return;
    }
    setBusy(true);
    setError('');
    try {
      const result = await login(value);
      // 存完令牌立刻清空口令输入框，口令不留在页面状态里
      saveAuth(result.token, result.expires_in);
      setPassword('');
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
          <h1>输入队伍口令</h1>
          <p className="login-sub">口令由队里统一发放，输一次管 1 小时；手机换成自己的名字后再填表。</p>
          <form onSubmit={submit}>
            <label className="login-label" htmlFor="login-password">
              队伍口令
            </label>
            <input
              id="login-password"
              className="text-input"
              type="password"
              inputMode="text"
              autoComplete="current-password"
              autoFocus
              value={password}
              placeholder="例如：我们的机器人最棒"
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
            忘了口令或想换一个：让技术负责人双击 <code>deploy\set-password.bat</code> 重置，改完立即生效。
          </p>
        </div>
      </main>
    </div>
  );
}
