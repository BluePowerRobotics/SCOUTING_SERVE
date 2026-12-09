import { Component, type ErrorInfo, type ReactNode } from 'react';

interface Props {
  children: ReactNode;
}

interface State {
  error: Error | null;
}

/**
 * 现场最怕白屏。任何渲染异常都退化成一句中文 + 刷新按钮。
 */
export class ErrorBoundary extends Component<Props, State> {
  state: State = { error: null };

  static getDerivedStateFromError(error: Error): State {
    return { error };
  }

  componentDidCatch(error: Error, info: ErrorInfo) {
    console.error('[scouting] 页面渲染异常', error, info.componentStack);
  }

  render() {
    if (this.state.error) {
      return (
        <div className="fatal-box">
          <h1>页面出错了</h1>
          <p>这不是你填错了，是页面自己出了问题。先刷新试试；还不行就把手机给管理员。</p>
          <button type="button" className="btn btn-primary" onClick={() => window.location.reload()}>
            刷新页面
          </button>
          <details>
            <summary>技术信息（给管理员看）</summary>
            <pre>{this.state.error.message}</pre>
          </details>
        </div>
      );
    }
    return this.props.children;
  }
}
