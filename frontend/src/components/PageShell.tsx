import { Link, useNavigate } from 'react-router-dom';
import type { ReactNode } from 'react';

interface PageShellProps {
  title: string;
  subtitle?: ReactNode;
  children: ReactNode;
  /** 返回按钮目标；默认回首页 */
  backTo?: string;
  /** 右上角附加内容 */
  actions?: ReactNode;
  /** 顶栏第二行（D-162：战术简报的队伍导航）。有值时顶栏变成两行并保持吸顶 */
  subnav?: ReactNode;
  /** 宽表页（报告/后台/队伍列表）：≥1024px 时容器放宽到 1240px；手机端无任何影响 */
  wide?: boolean;
}

export function PageShell({
  title,
  subtitle,
  children,
  backTo = '/',
  actions,
  subnav,
  wide,
}: PageShellProps) {
  const navigate = useNavigate();
  return (
    <div className="page-shell">
      <header className={subnav ? 'topbar has-subnav' : 'topbar'}>
        <button
          type="button"
          className="icon-btn"
          aria-label="返回"
          onClick={() => {
            if (window.history.length > 1) navigate(-1);
            else navigate(backTo);
          }}
        >
          ←
        </button>
        <div className="topbar-title">
          <h1>{title}</h1>
          {subtitle ? <p>{subtitle}</p> : null}
        </div>
        <div className="topbar-actions">
          {actions ?? (
            <Link className="icon-btn" to={backTo} aria-label="回首页">
              ⌂
            </Link>
          )}
        </div>
        {subnav ? subnav : null}
      </header>
      <main className={wide ? 'page-main is-wide' : 'page-main'}>{children}</main>
    </div>
  );
}
