import { useMemo, useState } from 'react';
import type { Team } from '../api/types';
import { toUserMessage } from '../lib/fields';

interface Props {
  teams: Team[];
  loading: boolean;
  error: string | null;
  value: string;
  onChange: (teamKey: string) => void;
  disabled?: boolean;
  onRetry?: () => void;
  /**
   * 「对手 / 队友」标记（docs/14 §5.1）：由父组件调 `PATCH /api/teams/{team_key}`，
   * 成功后父组件把新 teams 传回来，这里就地显示标记态。
   */
  onMark?: (teamKey: string, patch: { is_rival?: boolean; is_ally?: boolean }) => Promise<void>;
}

const TEAM_KEY_RE = /^\d{4,5}$/;

export function TeamPicker({
  teams,
  loading,
  error,
  value,
  onChange,
  disabled,
  onRetry,
  onMark,
}: Props) {
  const [manual, setManual] = useState(false);
  const [marking, setMarking] = useState<'' | 'rival' | 'ally'>('');
  const [markError, setMarkError] = useState('');
  const selected = useMemo(
    () => teams.find((team) => team.team_key === value),
    [teams, value],
  );
  const showManual = manual || teams.length === 0;

  const isRival = selected?.is_rival === true;
  const isAlly = selected?.is_ally === true;
  const canMark = typeof onMark === 'function' && TEAM_KEY_RE.test(value);

  const mark = async (kind: 'rival' | 'ally') => {
    if (!onMark || marking) return;
    setMarkError('');
    setMarking(kind);
    try {
      if (kind === 'rival') {
        // 对手与我方互斥：标成对手时顺手取消「我方」，否则两边都真
        await onMark(value, isRival ? { is_rival: false } : { is_rival: true, is_ally: false });
      } else {
        await onMark(value, isAlly ? { is_ally: false } : { is_ally: true, is_rival: false });
      }
    } catch (cause) {
      // 失败必须看得见：漏消息给用户人话，兜底提示「标记没成功」，不让页面静默
      setMarkError(`${toUserMessage(cause)}（标记没保存，可以再点一次）`);
    } finally {
      setMarking('');
    }
  };

  return (
    <div className="team-picker">
      {loading ? <p className="field-hint">正在加载队伍名单…</p> : null}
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

      {!showManual && teams.length > 0 ? (
        <>
          <select
            className="text-input"
            value={teams.some((team) => team.team_key === value) ? value : ''}
            disabled={disabled}
            data-testid="team-select"
            aria-label="选择队伍"
            onChange={(event) => onChange(event.target.value)}
          >
            <option value="">— 选择队伍 —</option>
            {teams.map((team) => (
              <option key={team.team_key} value={team.team_key}>
                {team.team_key}
                {team.team_name ? ` · ${team.team_name}` : ''}
                {team.is_ally ? '（我方）' : team.is_rival ? '（对手）' : ''}
              </option>
            ))}
          </select>
          <div className="team-picker-row">
            <span className="field-hint">
              {selected
                ? `${selected.team_key} · ${selected.team_name ?? '未命名'}`
                : '从已导入的队伍里选，数据最干净。'}
            </span>
            <button type="button" className="link-btn" disabled={disabled} onClick={() => setManual(true)}>
              手动输入队号
            </button>
          </div>
        </>
      ) : (
        <>
          <input
            className="text-input"
            type="text"
            inputMode="numeric"
            autoComplete="off"
            enterKeyHint="next"
            pattern="[0-9]*"
            maxLength={5}
            placeholder="4–5 位队号，例如 12345"
            value={value}
            disabled={disabled}
            data-testid="team-input"
            aria-label="手动输入队号"
            onChange={(event) => onChange(event.target.value.replace(/[^\d]/g, ''))}
          />
          <div className="team-picker-row">
            <span className="field-hint">
              {value && !selected ? '这个队号不在已导入名单里，提交时服务器可能拒绝。' : '4–5 位数字。'}
            </span>
            {teams.length > 0 ? (
              <button type="button" className="link-btn" disabled={disabled} onClick={() => setManual(false)}>
                从列表选
              </button>
            ) : null}
          </div>
        </>
      )}

      {canMark ? (
        <div className="team-mark-row" data-testid="team-mark-row">
          <span className="field-hint">这支队是：</span>
          <button
            type="button"
            className={`team-mark-btn${isRival ? ' is-on is-rival' : ''}`}
            aria-pressed={isRival}
            disabled={disabled || marking !== ''}
            data-testid="mark-rival"
            onClick={() => void mark('rival')}
          >
            {marking === 'rival' ? '标记中…' : isRival ? '✓ 对手' : '对手'}
          </button>
          <button
            type="button"
            className={`team-mark-btn${isAlly ? ' is-on is-ally' : ''}`}
            aria-pressed={isAlly}
            disabled={disabled || marking !== ''}
            data-testid="mark-ally"
            onClick={() => void mark('ally')}
          >
            {marking === 'ally' ? '标记中…' : isAlly ? '✓ 队友' : '队友'}
          </button>
        </div>
      ) : null}
      {markError ? (
        <p className="field-error" role="alert" data-testid="team-mark-error">
          {markError}
        </p>
      ) : null}
    </div>
  );
}
