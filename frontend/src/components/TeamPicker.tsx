import { useMemo, useState } from 'react';
import type { Team } from '../api/types';

interface Props {
  teams: Team[];
  loading: boolean;
  error: string | null;
  value: string;
  onChange: (teamKey: string) => void;
  disabled?: boolean;
  onRetry?: () => void;
}

export function TeamPicker({
  teams,
  loading,
  error,
  value,
  onChange,
  disabled,
  onRetry,
}: Props) {
  const [manual, setManual] = useState(false);
  const selected = useMemo(
    () => teams.find((team) => team.team_key === value),
    [teams, value],
  );
  const showManual = manual || teams.length === 0;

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
    </div>
  );
}
