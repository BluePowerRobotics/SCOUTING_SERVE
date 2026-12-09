import { Link } from 'react-router-dom';
import { PageShell } from '../components/PageShell';

export function NotFoundPage() {
  return (
    <PageShell title="页面不存在">
      <div className="state-block">
        <p>这个地址没有对应的页面，可能是链接输入错了。</p>
        <Link className="btn btn-primary" to="/">
          回首页
        </Link>
      </div>
    </PageShell>
  );
}

interface PlaceholderPageProps {
  title: string;
  note: string;
}

/**
 * 契约 §8 里有、但本期测试版未实现的后台页：显式标注 TODO(未实现)，避免静默 404。
 * 目前没有调用方（/memo 已落地），保留给后续新增未实现页时直接用。
 */
export function PlaceholderPage({ title, note }: PlaceholderPageProps) {
  return (
    <PageShell title={title}>
      <div className="state-block">
        <p>{note}</p>
        <p className="field-hint">TODO(未实现)：本期测试版优先保证现场观察、报告和队伍列表可用。</p>
        <Link className="btn btn-primary" to="/">
          回首页
        </Link>
      </div>
    </PageShell>
  );
}
