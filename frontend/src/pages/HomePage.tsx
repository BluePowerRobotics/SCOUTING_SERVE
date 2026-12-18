import { useCallback, useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import { getHealth, logout } from '../api/client';
import type { HealthResponse } from '../api/types';
import { MemberPicker } from '../components/MemberPicker';
import { clearAuth, getAuthMember, isAdmin, isEditorOrAdmin } from '../lib/auth';
import { useMember } from '../state/member';
import { useForms } from '../state/forms';
import { useMembers } from '../state/members';
import { visibleFields } from '../lib/fields';

interface FormEntry {
  formType: 'on_field' | 'off_field';
  to: string;
  fallbackLabel: string;
  fallbackDesc: string;
  icon: string;
}

// 路由与 form_type 是契约固定值；按钮文案优先用服务器配置里的 label（docs/03 §10.8 / D-124）
const FORM_ENTRIES: FormEntry[] = [
  {
    formType: 'on_field',
    to: '/form/on_field',
    fallbackLabel: '赛中观察',
    fallbackDesc: '看台上记单队一场',
    icon: '👁',
  },
  {
    formType: 'off_field',
    to: '/form/off_field',
    fallbackLabel: '赛前观察',
    fallbackDesc: 'Pits 区看机器人，一队一份档案',
    icon: '💬',
  },
];

export function HomePage() {
  const { member, setMember } = useMember();
  const { data: formsData, loading: formsLoading, error: formsError, reload: reloadForms } = useForms();

  const { members, loading: membersLoading, error: membersError, reload: reloadMembers } = useMembers();

  const [health, setHealth] = useState<HealthResponse | null>(null);
  const [healthError, setHealthError] = useState(false);
  const [gateMessage, setGateMessage] = useState('');

  // D-154：队员码登录后身份固定，首页直接显示「我是：姓名」，不再让页面改。
  const identity = getAuthMember();
  const admin = isAdmin();
  const editorOrAdmin = isEditorOrAdmin();
  const switchMember = useCallback(() => {
    void logout().catch(() => undefined);
    clearAuth();
  }, []);

  useEffect(() => {
    let alive = true;
    getHealth()
      .then((response) => {
        if (alive) {
          setHealth(response);
          setHealthError(false);
        }
      })
      .catch(() => {
        if (alive) setHealthError(true);
      });
    return () => {
      alive = false;
    };
  }, []);

  const guard = useCallback(
    (event: React.MouseEvent<HTMLAnchorElement>) => {
      if (member) {
        setGateMessage('');
        return;
      }
      event.preventDefault();
      setGateMessage('先在页面顶部选你的名字，再开始填表（提交记录要写是谁填的）。');
      window.setTimeout(() => {
        document.getElementById('member-block')?.scrollIntoView({ behavior: 'smooth', block: 'center' });
        document.getElementById('member-select')?.focus();
      }, 0);
    },
    [member],
  );

  const forms = formsData?.forms ?? {};
  const totalFields = FORM_ENTRIES.reduce(
    (sum, entry) => sum + visibleFields(forms[entry.formType]?.fields ?? []).length,
    0,
  );
  const drift = Number(health?.clock_drift_seconds ?? 0);

  return (
    <div className="home-page">
      <header className="home-hero">
        <p className="hero-kicker">FTC · SCOUTING</p>
        <h1>SCOUTING · 赛场情报</h1>
        <p className="hero-sub">看台上快速记，场间马上看。</p>
        {health?.season || health?.game ? (
          <p className="hero-meta">
            {[health?.season, health?.game].filter(Boolean).join(' · ')}
            {formsData?.config_ver ? ` · 配置 v${formsData.config_ver}` : ''}
          </p>
        ) : formsData?.config_ver ? (
          <p className="hero-meta">配置 v{formsData.config_ver}</p>
        ) : null}
      </header>

      <main className="home-main">
        {healthError ? (
          <div className="banner banner-warn" role="alert">
            连不上服务器。请确认手机还连着热点；恢复网络后本页可以直接继续用。
          </div>
        ) : null}
        {Math.abs(drift) > 120 ? (
          <div className="banner banner-warn" role="alert">
            服务器时间和网络授时相差 {Math.round(drift)} 秒，提交时间可能不准，请叫管理员检查。
          </div>
        ) : null}
        {formsError ? (
          <div className="banner banner-error" role="alert">
            <p>{formsError}</p>
            <button type="button" className="btn btn-secondary btn-small" onClick={reloadForms}>
              重试加载题目
            </button>
          </div>
        ) : null}

        <section className="card member-card" id="member-block">
          <label className="member-label" htmlFor="member-select">
            我是
          </label>
          {identity ? (
            <>
              <p className="member-fixed" data-testid="member-fixed">
                {identity.name}
              </p>
              <p className="field-hint">身份由登录码固定，报告里自动记这个名字。要换人请先退出再登。</p>
              <button type="button" className="link-btn" onClick={switchMember}>
                换人（退出）
              </button>
            </>
          ) : (
            <>
              <MemberPicker
                members={members}
                loading={membersLoading}
                error={membersError}
                value={member}
                large
                onChange={(name) => {
                  setMember(name);
                  if (name) setGateMessage('');
                }}
                onRetry={reloadMembers}
              />
              <p className="field-hint">
                {member ? `已记住：${member}。换人时直接改这里。` : '必须先选名字（E-10），报告里要能看出是谁记的。'}
              </p>
            </>
          )}
          {gateMessage ? (
            <p className="gate-message" role="alert" data-testid="gate-message">
              {gateMessage}
            </p>
          ) : null}
        </section>

        <nav className="form-list" aria-label="选择表单">
          {FORM_ENTRIES.map((entry) => {
            const form = forms[entry.formType];
            const label = form?.label ?? entry.fallbackLabel;
            const desc = form?.description ?? entry.fallbackDesc;
            const count = visibleFields(form?.fields ?? []).length;
            return (
              <Link
                key={entry.formType}
                to={entry.to}
                className="big-btn"
                data-testid={`nav-${entry.formType}`}
                onClick={guard}
              >
                <span className="big-btn-icon" aria-hidden="true">
                  {entry.icon}
                </span>
                <span className="big-btn-text">
                  <span className="big-btn-title">{label}</span>
                  <span className="big-btn-desc">{desc}</span>
                </span>
                <span className="big-btn-count">{formsLoading ? '…' : count > 0 ? `${count} 题` : ''}</span>
              </Link>
            );
          })}
        </nav>

        <nav className="home-links" aria-label="其它入口">
          <Link className="home-link" to="/tactic" data-testid="nav-tactic">
            <span aria-hidden="true">🎯</span>
            <span>
              <strong>战术简报</strong>
              <small>下一场打谁 · 对手能力与路径</small>
            </span>
          </Link>
          <Link className="home-link" to="/schedule" data-testid="nav-schedule">
            <span aria-hidden="true">📅</span>
            <span>
              <strong>赛程表</strong>
              <small>全部场次 · 时间 · 我方比赛高亮</small>
            </span>
          </Link>
          <Link className="home-link" to="/memo" data-testid="nav-memo">
            <span aria-hidden="true">📝</span>
            <span>
              <strong>备忘</strong>
              <small>临场提醒 · 按队伍或全局记</small>
            </span>
          </Link>
          <Link className="home-link" to="/report">
            <span aria-hidden="true">📊</span>
            <span>
              <strong>报告</strong>
              <small>总览表格 · 导出 CSV</small>
            </span>
          </Link>
          <Link className="home-link" to="/teams">
            <span aria-hidden="true">🏷</span>
            <span>
              <strong>队伍列表</strong>
              <small>队号 / 队名 / 我方与对手</small>
            </span>
          </Link>
          {admin ? (
            <Link className="home-link" to="/admin" data-testid="nav-admin">
              <span aria-hidden="true">🛠</span>
              <span>
                <strong>管理员后台</strong>
                <small>队员管理 · 填写日志 · 冲突裁决 · 系统维护</small>
              </span>
            </Link>
          ) : null}
          {editorOrAdmin ? (
            <Link className="home-link" to="/editor" data-testid="nav-editor">
              <span aria-hidden="true">✏️</span>
              <span>
                <strong>表单编辑器</strong>
                <small>预览 · 编辑 · 表单设置全局同步</small>
              </span>
            </Link>
          ) : null}
        </nav>

        <p className="home-footnote">
          {totalFields > 0
            ? `当前配置共 ${totalFields} 道题；题目全部来自服务器，页面不写死任何一题。`
            : '题目从服务器配置读取；加载失败时请点上面的「重试」。'}
        </p>
        <p className="home-footnote">
          照片只拍机器人，不要拍到人。报告页公网可访问，请勿转发给外队。
        </p>
      </main>
    </div>
  );
}
