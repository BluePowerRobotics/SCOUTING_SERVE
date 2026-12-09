interface Props {
  members: string[];
  loading: boolean;
  error: string | null;
  value: string;
  onChange: (name: string) => void;
  onRetry?: () => void;
  id?: string;
  large?: boolean;
}

/**
 * 队员选择：主路径是下拉（D-007），名单加载失败时退化为手输，不让现场卡死。
 */
export function MemberPicker({
  members,
  loading,
  error,
  value,
  onChange,
  onRetry,
  id = 'member-select',
  large,
}: Props) {
  const unmatched = value !== '' && members.length > 0 && !members.includes(value);
  const useManual = members.length === 0;

  return (
    <div className={`member-picker${large ? ' is-large' : ''}`}>
      {useManual ? (
        <input
          id={id}
          className="text-input"
          type="text"
          autoComplete="off"
          placeholder={loading ? '正在加载队员名单…' : '输入你的名字'}
          value={value}
          disabled={loading}
          data-testid="member-input"
          onChange={(event) => onChange(event.target.value)}
        />
      ) : (
        <select
          id={id}
          className="text-input"
          value={members.includes(value) ? value : ''}
          data-testid="member-select"
          aria-label="选择你的名字"
          onChange={(event) => onChange(event.target.value)}
        >
          <option value="">— 先选你的名字 —</option>
          {members.map((name) => (
            <option key={name} value={name}>
              {name}
            </option>
          ))}
        </select>
      )}
      {error ? (
        <div className="inline-error">
          <span>{error}</span>
          {onRetry ? (
            <button type="button" className="link-btn" onClick={onRetry}>
              重试
            </button>
          ) : null}
        </div>
      ) : null}
      {unmatched ? (
        <p className="field-hint">上次选的名字「{value}」不在当前名单里，请重新选。</p>
      ) : null}
    </div>
  );
}
