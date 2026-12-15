import { Link, useSearchParams } from 'react-router-dom';
import { EmptyBlock } from '../components/StateBlocks';
import { PageShell } from '../components/PageShell';
import { isAdmin } from '../lib/auth';
import { AdminMaintenance } from './AdminMaintenance';
import { MembersPanel } from './admin/MembersPanel';
import { SubmissionsPanel } from './admin/SubmissionsPanel';
import { ConflictsPanel } from './admin/ConflictsPanel';

type AdminTab = 'maintenance' | 'members' | 'submissions' | 'conflicts';

const ADMIN_TABS: Array<{ key: AdminTab; label: string }> = [
  { key: 'maintenance', label: '系统维护' },
  { key: 'members', label: '队员管理' },
  { key: 'submissions', label: '填写日志' },
  { key: 'conflicts', label: '冲突裁决' },
];

function readTab(raw: string | null): AdminTab {
  if (raw === 'members' || raw === 'submissions' || raw === 'conflicts') return raw;
  // 默认停在「系统维护」，保持旧后台链接 /admin 直接看到导入、备份、时间偏移等维护区
  return 'maintenance';
}

/**
 * 管理员后台：系统维护（导入 CSV/RP、队伍标记、备份、重载配置、时间偏移）
 * + 队员管理 + 表单填写日志 + 冲突裁决，并给出赛程/备忘录/战术简报/队伍列表入口。
 * 仅管理员可用；普通队员访问时不会渲染任何后台内容。
 */
export function AdminPage() {
  const [searchParams, setSearchParams] = useSearchParams();

  if (!isAdmin()) {
    return (
      <PageShell title="无权限" subtitle="管理员后台" wide>
        <EmptyBlock message="只有管理员可以访问后台。请使用管理员登录码登录后再从首页进入管理员后台。" />
      </PageShell>
    );
  }

  const tab = readTab(searchParams.get('tab'));

  const selectTab = (next: AdminTab) => {
    const params = new URLSearchParams(searchParams);
    if (next === 'maintenance') params.delete('tab');
    else params.set('tab', next);
    setSearchParams(params, { replace: true });
  };

  return (
    <PageShell title="管理员后台" subtitle="队员管理 · 填写日志 · 冲突裁决 · 系统维护" wide>
      <nav className="admin-tabs" role="tablist" aria-label="管理员后台分区">
        {ADMIN_TABS.map((item) => (
          <button
            key={item.key}
            type="button"
            role="tab"
            aria-selected={tab === item.key}
            className={`admin-tab${tab === item.key ? ' is-active' : ''}`}
            onClick={() => selectTab(item.key)}
            data-testid={`admin-tab-${item.key}`}
          >
            {item.label}
          </button>
        ))}
      </nav>

      <nav className="admin-quick-links" aria-label="常用页面入口" data-testid="admin-quick-links">
        <span className="field-hint">快捷入口：</span>
        <Link to="/schedule">赛程表</Link>
        <Link to="/memo">备忘录</Link>
        <Link to="/tactic">战术简报</Link>
        <Link to="/teams">队伍列表</Link>
      </nav>

      <div className="admin-tab-panel" role="tabpanel" data-testid={`admin-panel-${tab}`}>
        {tab === 'maintenance' ? <AdminMaintenance /> : null}
        {tab === 'members' ? <MembersPanel /> : null}
        {tab === 'submissions' ? <SubmissionsPanel /> : null}
        {tab === 'conflicts' ? <ConflictsPanel /> : null}
      </div>
    </PageShell>
  );
}
