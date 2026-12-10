import { useCallback, useEffect, useState } from 'react';
import {
  ApiError,
  backupNow,
  getTeams,
  importMatchesCsv,
  importTeamsCsv,
  patchTeam,
  reloadConfig,
} from '../api/client';
import type {
  BackupResult,
  ImportSkipItem,
  MatchImportResult,
  ReloadConfigResult,
  Team,
  TeamImportResult,
} from '../api/types';
import { PageShell } from '../components/PageShell';
import { EmptyBlock, ErrorBlock, LoadingBlock } from '../components/StateBlocks';
import { toUserMessage } from '../lib/fields';

type ImportOutcome = TeamImportResult | MatchImportResult;
type FlagField = 'is_ally' | 'is_rival';
type ImportKind = 'team' | 'match';

const TEAM_CSV_HEADER = 'team_number,team_name,city,organization';
const MATCH_CSV_HEADER = 'match_label,match_no,scheduled_at,red_1,red_2,blue_1,blue_2';

function numberText(value: unknown): string {
  return typeof value === 'number' && Number.isFinite(value) ? String(value) : '—';
}

function skippedOf(result: ImportOutcome): ImportSkipItem[] {
  return Array.isArray((result as TeamImportResult).skipped)
    ? ((result as TeamImportResult).skipped as ImportSkipItem[])
    : [];
}

function warningsOf(result: ImportOutcome): string[] {
  const raw = (result as MatchImportResult).warnings;
  return Array.isArray(raw) ? raw.filter((item): item is string => typeof item === 'string') : [];
}

function skipReason(item: ImportSkipItem): string {
  if (typeof item.reason === 'string' && item.reason.trim()) return item.reason.trim();
  try {
    return JSON.stringify(item);
  } catch {
    return '未知原因';
  }
}

function baseName(path?: string | null): string {
  if (!path) return '';
  const parts = path.split(/[\\/]/).filter(Boolean);
  return parts[parts.length - 1] ?? '';
}

function formatBytes(value?: number): string {
  if (typeof value !== 'number' || !Number.isFinite(value)) return '';
  if (value < 1024) return `${value} B`;
  if (value < 1024 * 1024) return `${(value / 1024).toFixed(1)} KB`;
  return `${(value / (1024 * 1024)).toFixed(1)} MB`;
}

function Metric({ label, value }: { label: string; value: string }) {
  return (
    <span className="admin-metric">
      <span className="admin-metric-label">{label}</span>
      <strong className="admin-metric-value">{value}</strong>
    </span>
  );
}

/** 导入结果：指标、警告、跳过行、原始 JSON 全部摊开，不做折叠。 */
function ImportResultPanel({ kind, result }: { kind: ImportKind; result: ImportOutcome }) {
  const warnings = warningsOf(result);
  const skipped = skippedOf(result);

  return (
    <section
      className="admin-result"
      aria-live="polite"
      data-testid={`${kind}-import-result`}
    >
      <h3 className="admin-result-title">导入完成</h3>
      <div className="admin-metrics">
        <Metric label="新增 imported" value={numberText(result.imported)} />
        <Metric label="更新 updated" value={numberText(result.updated)} />
        <Metric label="总行数 total_rows" value={numberText(result.total_rows)} />
        <Metric label="跳过 skipped" value={String(skipped.length)} />
      </div>

      {warnings.length > 0 ? (
        <div className="admin-warning-box" role="alert" data-testid={`${kind}-warnings`}>
          <strong className="admin-warning-title">
            ⚠ 有 {warnings.length} 条警告，务必逐条核对
          </strong>
          <p className="admin-warning-lead">
            赛程里引用的队伍如果还没导入，对应槽位会被<strong>置空</strong>；不是导入成功就代表对手还在。
          </p>
          <ul className="admin-warning-list">
            {warnings.map((warning, index) => (
              <li key={`${warning}-${index}`}>{warning}</li>
            ))}
          </ul>
        </div>
      ) : (
        <p className="admin-ok-line">warnings：无</p>
      )}

      {skipped.length > 0 ? (
        <div className="admin-skip-box" role="alert" data-testid={`${kind}-skipped`}>
          <strong>有 {skipped.length} 行被跳过，请补好 CSV 后重导：</strong>
          <ul className="admin-skip-list">
            {skipped.map((item, index) => (
              <li key={`${item.line ?? 'line'}-${index}`}>
                {typeof item.line === 'number' ? `第 ${item.line} 行：` : ''}
                {skipReason(item)}
              </li>
            ))}
          </ul>
        </div>
      ) : null}

      <div className="admin-raw">
        <p className="admin-raw-title">接口返回（原样）</p>
        <pre className="admin-raw-json">{JSON.stringify(result, null, 2)}</pre>
      </div>
    </section>
  );
}

interface FlagButtonProps {
  active: boolean;
  disabled: boolean;
  pending: boolean;
  tone: 'ally' | 'rival';
  label: string;
  onClick: () => void;
}

function FlagButton({ active, disabled, pending, tone, label, onClick }: FlagButtonProps) {
  return (
    <button
      type="button"
      className={`admin-flag admin-flag-${tone}${active ? ' is-on' : ''}${pending ? ' is-pending' : ''}`}
      aria-pressed={active}
      aria-label={label}
      disabled={disabled}
      onClick={onClick}
    >
      {pending ? '保存中…' : active ? '是' : '否'}
    </button>
  );
}

export function AdminPage() {
  const [teams, setTeams] = useState<Team[]>([]);
  const [teamTotal, setTeamTotal] = useState<number | null>(null);
  const [teamsLoading, setTeamsLoading] = useState(true);
  const [teamListError, setTeamListError] = useState<string | null>(null);

  const [teamFile, setTeamFile] = useState<File | null>(null);
  const [teamImporting, setTeamImporting] = useState(false);
  const [teamImportResult, setTeamImportResult] = useState<TeamImportResult | null>(null);
  const [teamImportError, setTeamImportError] = useState<string | null>(null);

  const [matchFile, setMatchFile] = useState<File | null>(null);
  const [matchImporting, setMatchImporting] = useState(false);
  const [matchImportResult, setMatchImportResult] = useState<MatchImportResult | null>(null);
  const [matchImportError, setMatchImportError] = useState<string | null>(null);

  const [flagSaving, setFlagSaving] = useState<string | null>(null);

  const [backupRunning, setBackupRunning] = useState(false);
  const [backupResult, setBackupResult] = useState<BackupResult | null>(null);
  const [backupError, setBackupError] = useState<string | null>(null);

  const [reloadRunning, setReloadRunning] = useState(false);
  const [reloadResult, setReloadResult] = useState<ReloadConfigResult | null>(null);
  const [reloadError, setReloadError] = useState<string | null>(null);
  const [reloadErrors, setReloadErrors] = useState<string[]>([]);

  const busy = teamImporting || matchImporting || backupRunning || reloadRunning;
  const flagsDisabled = busy || flagSaving !== null;

  const refreshTeams = useCallback(async () => {
    setTeamsLoading(true);
    setTeamListError(null);
    try {
      const response = await getTeams(undefined, 200);
      setTeams(Array.isArray(response.items) ? response.items : []);
      setTeamTotal(typeof response.total === 'number' ? response.total : null);
    } catch (error) {
      setTeamListError(toUserMessage(error));
    } finally {
      setTeamsLoading(false);
    }
  }, []);

  useEffect(() => {
    void refreshTeams();
  }, [refreshTeams]);

  const handleTeamImport = async () => {
    if (!teamFile || busy) return;
    setTeamImporting(true);
    setTeamImportError(null);
    setTeamImportResult(null);
    try {
      const result = await importTeamsCsv(teamFile);
      setTeamImportResult(result);
      // 导完队伍立刻刷新表格，方便接着改标记/导赛程
      void refreshTeams();
    } catch (error) {
      setTeamImportError(toUserMessage(error));
    } finally {
      setTeamImporting(false);
    }
  };

  const handleMatchImport = async () => {
    if (!matchFile || busy) return;
    setMatchImporting(true);
    setMatchImportError(null);
    setMatchImportResult(null);
    try {
      setMatchImportResult(await importMatchesCsv(matchFile));
    } catch (error) {
      setMatchImportError(toUserMessage(error));
    } finally {
      setMatchImporting(false);
    }
  };

  const toggleFlag = async (team: Team, field: FlagField) => {
    if (flagsDisabled) return;
    const next = !Boolean(team[field]);
    const savingKey = `${team.team_key}:${field}`;
    setFlagSaving(savingKey);
    setTeamListError(null);
    try {
      const response = await patchTeam(team.team_key, { [field]: next });
      setTeams((previous) =>
        previous.map((item) =>
          item.team_key === response.team.team_key ? response.team : item,
        ),
      );
    } catch (error) {
      setTeamListError(`队伍 ${team.team_key} 保存失败：${toUserMessage(error)}`);
    } finally {
      setFlagSaving(null);
    }
  };

  const handleBackup = async () => {
    if (busy) return;
    setBackupRunning(true);
    setBackupError(null);
    setBackupResult(null);
    try {
      setBackupResult(await backupNow());
    } catch (error) {
      setBackupError(toUserMessage(error));
    } finally {
      setBackupRunning(false);
    }
  };

  const handleReload = async () => {
    if (busy) return;
    setReloadRunning(true);
    setReloadError(null);
    setReloadResult(null);
    setReloadErrors([]);
    try {
      const result = await reloadConfig();
      setReloadResult(result);
      setReloadErrors(Array.isArray(result.errors) ? result.errors : []);
    } catch (error) {
      setReloadError(toUserMessage(error));
      if (error instanceof ApiError) {
        const detail = error.details?.errors;
        setReloadErrors(Array.isArray(detail) ? detail.map((item) => String(item)) : []);
      }
    } finally {
      setReloadRunning(false);
    }
  };

  const backupVerified = backupResult?.verified === true;
  const backupFileName =
    baseName(backupResult?.backup_dir) || baseName(backupResult?.db_path);

  return (
    <PageShell title="后台维护" subtitle="赛前导入、标记、备份" wide>
      <section className="card admin-intro">
        <h2 className="admin-intro-title">现场维护后台</h2>
        <p>
          顺序很重要：<strong>先导入队伍 CSV，再导入赛程 CSV</strong>。赛程引用的队伍不存在时，
          对应槽位会被置空并在下方逐条警告。
        </p>
        <p className="admin-intro-warn">
          下面的操作会直接改服务器数据，点一次等结果，不要连点；导入和备份进行中按钮会禁用。
        </p>
      </section>

      {/* ---------------- 队伍导入 ---------------- */}
      <section className="card admin-section">
        <div className="admin-section-head">
          <h2 className="admin-section-title">1. 导入队伍 CSV</h2>
          <p className="admin-section-desc">
            表头固定为 <code>{TEAM_CSV_HEADER}</code>。重复队号会计入 updated，不会重复建队。
          </p>
        </div>
        <label className="admin-file-label" htmlFor="team-csv">
          选择队伍 CSV 文件
        </label>
        <input
          id="team-csv"
          className="admin-file-input"
          type="file"
          accept=".csv,text/csv"
          disabled={busy}
          data-testid="team-csv"
          onChange={(event) => {
            setTeamFile(event.target.files?.[0] ?? null);
            event.target.value = '';
          }}
        />
        <p className="admin-file-name" data-testid="team-file-name">
          {teamFile ? `已选：${teamFile.name}` : '未选择文件'}
        </p>
        <button
          type="button"
          className="btn btn-primary btn-block"
          disabled={!teamFile || busy}
          data-testid="team-import-btn"
          onClick={() => void handleTeamImport()}
        >
          {teamImporting ? '正在导入队伍…' : '导入队伍 CSV'}
        </button>
        {teamImportError ? <ErrorBlock message={teamImportError} /> : null}
        {teamImportResult ? (
          <ImportResultPanel kind="team" result={teamImportResult} />
        ) : null}
      </section>

      {/* ---------------- 赛程导入 ---------------- */}
      <section className="card admin-section">
        <div className="admin-section-head">
          <h2 className="admin-section-title">2. 导入赛程 CSV</h2>
          <p className="admin-section-desc">
            表头固定为 <code>{MATCH_CSV_HEADER}</code>。必须在队伍导入之后做；同一场次重复导入会计入
            updated（幂等）。
          </p>
        </div>
        <label className="admin-file-label" htmlFor="match-csv">
          选择赛程 CSV 文件
        </label>
        <input
          id="match-csv"
          className="admin-file-input"
          type="file"
          accept=".csv,text/csv"
          disabled={busy}
          data-testid="match-csv"
          onChange={(event) => {
            setMatchFile(event.target.files?.[0] ?? null);
            event.target.value = '';
          }}
        />
        <p className="admin-file-name" data-testid="match-file-name">
          {matchFile ? `已选：${matchFile.name}` : '未选择文件'}
        </p>
        <button
          type="button"
          className="btn btn-primary btn-block"
          disabled={!matchFile || busy}
          data-testid="match-import-btn"
          onClick={() => void handleMatchImport()}
        >
          {matchImporting ? '正在导入赛程…' : '导入赛程 CSV'}
        </button>
        {matchImportError ? <ErrorBlock message={matchImportError} /> : null}
        {matchImportResult ? (
          <ImportResultPanel kind="match" result={matchImportResult} />
        ) : null}
      </section>

      {/* ---------------- 队伍标记 ---------------- */}
      <section className="card admin-section">
        <div className="admin-section-head admin-section-head-row">
          <div>
            <h2 className="admin-section-title">3. 队伍列表与标记</h2>
            <p className="admin-section-desc">
              点「是/否」就地切换，立即保存。「我方/盟友」都记在 is_ally 这一个标记上。
            </p>
          </div>
          <button
            type="button"
            className="btn btn-secondary btn-small"
            disabled={teamsLoading}
            data-testid="teams-refresh-btn"
            onClick={() => void refreshTeams()}
          >
            {teamsLoading ? '刷新中…' : '刷新名单'}
          </button>
        </div>

        <p className="admin-muted" aria-live="polite">
          {teamsLoading && teams.length === 0
            ? '正在读取队伍…'
            : teamTotal !== null
              ? `共 ${teamTotal} 队${teamTotal > 200 ? '，本页显示前 200 队' : ''}`
              : `共 ${teams.length} 队`}
        </p>

        {teamListError ? (
          <ErrorBlock message={teamListError} onRetry={() => void refreshTeams()} />
        ) : null}

        {teamsLoading && teams.length === 0 ? (
          <LoadingBlock text="正在加载队伍列表…" />
        ) : null}

        {!teamsLoading && !teamListError && teams.length === 0 ? (
          <EmptyBlock message="还没有队伍。先在上面导入队伍 CSV。" />
        ) : null}

        {teams.length > 0 ? (
          <div className="table-scroll admin-table-scroll">
            <table
              className="report-table admin-teams-table"
              data-testid="admin-teams-table"
            >
              <thead>
                <tr>
                  <th scope="col">队号</th>
                  <th scope="col">队名</th>
                  <th scope="col">城市</th>
                  <th scope="col">组织</th>
                  <th scope="col">是否我方/盟友</th>
                  <th scope="col">是否对手</th>
                </tr>
              </thead>
              <tbody>
                {teams.map((team) => {
                  const allyKey = `${team.team_key}:is_ally`;
                  const rivalKey = `${team.team_key}:is_rival`;
                  return (
                    <tr key={team.team_key}>
                      <td>{team.team_key}</td>
                      <td>{team.team_name || '—'}</td>
                      <td>{team.city || '—'}</td>
                      <td>{team.organization || '—'}</td>
                      <td>
                        <FlagButton
                          active={Boolean(team.is_ally)}
                          disabled={flagsDisabled}
                          pending={flagSaving === allyKey}
                          tone="ally"
                          label={`队伍 ${team.team_key} 是否我方或盟友`}
                          onClick={() => void toggleFlag(team, 'is_ally')}
                        />
                      </td>
                      <td>
                        <FlagButton
                          active={Boolean(team.is_rival)}
                          disabled={flagsDisabled}
                          pending={flagSaving === rivalKey}
                          tone="rival"
                          label={`队伍 ${team.team_key} 是否对手`}
                          onClick={() => void toggleFlag(team, 'is_rival')}
                        />
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        ) : null}
      </section>

      {/* ---------------- 备份 ---------------- */}
      <section className="card admin-section">
        <div className="admin-section-head">
          <h2 className="admin-section-title">4. 立即备份</h2>
          <p className="admin-section-desc">
            备份数据库快照和全部现场照片。只有返回 <code>verified: true</code> 才算成功。
          </p>
        </div>
        <button
          type="button"
          className="btn btn-primary btn-block"
          disabled={busy}
          data-testid="backup-btn"
          onClick={() => void handleBackup()}
        >
          {backupRunning ? '正在备份并校验…' : '立即备份'}
        </button>

        {backupError ? <ErrorBlock message={backupError} /> : null}

        {backupResult ? (
          <div
            className={backupVerified ? 'admin-ok-box' : 'admin-danger-box'}
            role={backupVerified ? 'status' : 'alert'}
            aria-live="polite"
            data-testid="backup-result"
          >
            <strong>
              {backupVerified ? '备份校验通过，可以放心' : '备份校验失败，不要删数据'}
            </strong>
            <p>
              verified：<code>{String(backupResult.verified)}</code>
            </p>
            <p>
              文件名：<code>{backupFileName || '（接口未返回文件名）'}</code>
            </p>
            {typeof backupResult.db_bytes === 'number' ? (
              <p>数据库大小：{formatBytes(backupResult.db_bytes)}</p>
            ) : null}
            <p className="admin-break">
              路径：<code>{backupResult.backup_dir || backupResult.db_path || '—'}</code>
            </p>
            {!backupVerified ? (
              <p className="admin-danger-note">
                接口没有返回 verified=true。请把这段结果发给技术同学，先不要清理任何旧数据。
              </p>
            ) : null}
          </div>
        ) : null}
      </section>

      {/* ---------------- 重载配置 ---------------- */}
      <section className="card admin-section">
        <div className="admin-section-head">
          <h2 className="admin-section-title">5. 重载表单配置</h2>
          <p className="admin-section-desc">
            改完 forms.json / members.json 后点这里，不用重启服务。校验失败会保留旧配置。
          </p>
        </div>
        <button
          type="button"
          className="btn btn-secondary btn-block"
          disabled={busy}
          data-testid="reload-btn"
          onClick={() => void handleReload()}
        >
          {reloadRunning ? '正在重载配置…' : '重载表单配置'}
        </button>

        {reloadError ? <ErrorBlock message={reloadError} /> : null}

        {reloadResult ? (
          <div
            className="admin-ok-box"
            role="status"
            aria-live="polite"
            data-testid="reload-result"
          >
            <strong>配置重载成功</strong>
            <p>
              config_ver：<code>{reloadResult.config_ver || '—'}</code>
            </p>
            <p>
              表单数量：{numberText(reloadResult.forms_count ?? reloadResult.forms)}；队员数量：
              {numberText(reloadResult.members_count ?? reloadResult.members)}
            </p>
            <p>
              errors：
              {reloadErrors.length === 0 ? '无' : null}
            </p>
            {reloadErrors.length > 0 ? (
              <ul className="admin-error-list">
                {reloadErrors.map((item, index) => (
                  <li key={`${item}-${index}`}>{item}</li>
                ))}
              </ul>
            ) : null}
          </div>
        ) : null}

        {reloadError && reloadErrors.length > 0 ? (
          <div className="admin-danger-box" role="alert" data-testid="reload-errors">
            <strong>配置校验失败，旧配置仍然生效</strong>
            <ul className="admin-error-list">
              {reloadErrors.map((item, index) => (
                <li key={`${item}-${index}`}>{item}</li>
              ))}
            </ul>
          </div>
        ) : null}
      </section>

      <p className="admin-muted admin-foot">
        本页只调用既有管理端点，不新增后端功能。导入/备份进行中请等按钮恢复再操作。
      </p>
    </PageShell>
  );
}
