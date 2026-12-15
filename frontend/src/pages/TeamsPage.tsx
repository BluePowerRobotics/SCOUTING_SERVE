import { useEffect, useState } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import { getTeams } from '../api/client';
import type { Team } from '../api/types';
import { PageShell } from '../components/PageShell';
import { EmptyBlock, ErrorBlock, LoadingBlock } from '../components/StateBlocks';
import { toUserMessage } from '../lib/fields';
import { isAdmin } from '../lib/auth';

export function TeamsPage() {
  const [searchParams, setSearchParams] = useSearchParams();
  const [query, setQuery] = useState(() => searchParams.get('q') ?? '');
  const [teams, setTeams] = useState<Team[]>([]);
  const [total, setTotal] = useState<number | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [nonce, setNonce] = useState(0);

  // 外部（返回键 / 别的入口）改了 ?q= 时同步输入框
  useEffect(() => {
    const urlQuery = searchParams.get('q') ?? '';
    setQuery((previous) => (previous === urlQuery ? previous : urlQuery));
  }, [searchParams]);

  // 输入后 400ms 再写回地址栏，避免每个按键都产生历史记录
  useEffect(() => {
    const timer = window.setTimeout(() => {
      const current = searchParams.get('q') ?? '';
      if (current === query.trim()) return;
      const next = new URLSearchParams(searchParams);
      if (query.trim()) next.set('q', query.trim());
      else next.delete('q');
      setSearchParams(next, { replace: true });
    }, 400);
    return () => window.clearTimeout(timer);
  }, [query, searchParams, setSearchParams]);

  useEffect(() => {
    let alive = true;
    setLoading(true);
    setError(null);
    const keyword = query.trim();
    const timer = window.setTimeout(
      () => {
        getTeams(keyword || undefined, 500)
          .then((response) => {
            if (!alive) return;
            setTeams(Array.isArray(response.items) ? response.items : []);
            setTotal(typeof response.total === 'number' ? response.total : null);
          })
          .catch((err) => {
            if (alive) setError(toUserMessage(err));
          })
          .finally(() => {
            if (alive) setLoading(false);
          });
      },
      keyword ? 250 : 0,
    );

    return () => {
      alive = false;
      window.clearTimeout(timer);
    };
  }, [query, nonce]);

  return (
    <PageShell
      title="队伍列表"
      subtitle="搜索队号前缀，例如 1234"
      wide
      actions={
        <Link className="icon-btn" to="/" aria-label="回首页">
          ⌂
        </Link>
      }
    >
      <div className="search-bar card">
        <label className="sr-only" htmlFor="team-search">
          搜索队伍
        </label>
        <input
          id="team-search"
          className="text-input"
          type="search"
          inputMode="search"
          autoComplete="off"
          placeholder="搜索队号 / 队名前缀"
          value={query}
          onChange={(event) => setQuery(event.target.value)}
          data-testid="team-search"
        />
        {query ? (
          <button
            type="button"
            className="link-btn"
            onClick={() => setQuery('')}
            data-testid="team-search-clear"
          >
            清空
          </button>
        ) : null}
      </div>

      <p className="teams-count" aria-live="polite">
        {loading && teams.length === 0
          ? '正在读取队伍…'
          : total !== null
            ? `共 ${total} 队${query.trim() ? `（搜索「${query.trim()}」）` : ''}`
            : `共 ${teams.length} 队${query.trim() ? `（搜索「${query.trim()}」）` : ''}`}
      </p>

      {error ? <ErrorBlock message={error} onRetry={() => setNonce((n) => n + 1)} /> : null}

      {loading && teams.length === 0 ? <LoadingBlock text="正在加载队伍列表…" /> : null}

      {!error && !loading && teams.length === 0 ? (
        <EmptyBlock
          message={
            query.trim()
              ? `没有找到队号以「${query.trim()}」开头的队伍。换个前缀试试，或回首页开始填写。`
              : '数据库里还没有队伍。可以先去观察表单手输队号，提交后队伍会自动入库（契约 §2）。'
          }
        />
      ) : null}

      {teams.length > 0 ? (
        <ul className="team-list" data-testid="team-list">
          {teams.map((team) => (
            <li className="team-card" key={team.team_key}>
              <div className="team-key">{team.team_key}</div>
              <div className="team-info">
                <strong>{team.team_name || '未命名队伍'}</strong>
                {team.note ? <span className="team-note">{team.note}</span> : null}
              </div>
              <div className="team-badges">
                {team.is_ally ? <span className="badge badge-ally">我方</span> : null}
                {team.is_rival ? <span className="badge badge-rival">对手</span> : null}
              </div>
            </li>
          ))}
        </ul>
      ) : null}

      <p className="field-hint">
        队伍来自提交过的队号。这一页只读；
        {isAdmin() ? (
          <>
            要导入队伍总表、改队名或标记我方/对手，去
            <Link to="/admin">管理员后台</Link>。
          </>
        ) : (
          <>要导入队伍总表、改队名或标记我方/对手，请联系管理员。</>
        )}
      </p>
    </PageShell>
  );
}
