import type { ReactNode } from 'react';

export function LoadingBlock({ text = '加载中…' }: { text?: string }) {
  return (
    <div className="state-block" role="status" aria-live="polite">
      <span className="spinner" aria-hidden="true" />
      <span>{text}</span>
    </div>
  );
}

export function ErrorBlock({
  message,
  onRetry,
  children,
}: {
  message: string;
  onRetry?: () => void;
  children?: ReactNode;
}) {
  return (
    <div className="error-block" role="alert">
      <p>{message}</p>
      {onRetry ? (
        <button type="button" className="btn btn-secondary" onClick={onRetry}>
          重试
        </button>
      ) : null}
      {children}
    </div>
  );
}

export function EmptyBlock({ message }: { message: string }) {
  return <div className="empty-block">{message}</div>;
}
