"""CSV 导入/导出（D-036 / D-048 / D-059 / D-086）。

- 导入：``utf-8-sig`` 优先（Excel 导出带 BOM），失败退 GBK；认表头别名（中文/英文）；
  行级错误只跳过该行并写进 ``skipped``，**不在第一个坏行上整体失败**（现场要能"先导进去"）。
- 导出：UTF-8 **BOM** 开头，Excel 双击才能正确显示中文；``\\r\\n`` 换行。
"""

from __future__ import annotations

import csv
import io
import json
import re
from typing import Any

from ..core.errors import ApiError
from .timeutil import normalize_csv_datetime

TEAM_KEY_RE = re.compile(r"^\d{4,5}$")

TEAM_HEADER_ALIASES: dict[str, tuple[str, ...]] = {
    "team_key": ("team_number", "team_key", "team_no", "number", "队号", "队伍编号", "队伍号", "编号"),
    "team_name": ("team_name", "name", "队名", "队伍名称", "名称"),
    # city / organization 已删（docs/22 §2.1）：老 CSV 里带这两列时按未识别列忽略。
    "is_ally": ("is_ally", "ally", "友军"),
    "is_rival": ("is_rival", "rival", "对手"),
    "note": ("note", "备注"),
}

MATCH_HEADER_ALIASES: dict[str, tuple[str, ...]] = {
    "match_label": ("match_label", "label", "场次", "场次编号", "场次标签", "比赛场次"),
    "match_no": ("match_no", "match_number", "场次号", "序号"),
    "scheduled_at": ("scheduled_at", "start_time", "time", "开始时间", "时间", "比赛时间"),
    "red_1": ("red_1", "red1", "红1", "红方1"),
    "red_2": ("red_2", "red2", "红2", "红方2"),
    "blue_1": ("blue_1", "blue1", "蓝1", "蓝方1"),
    "blue_2": ("blue_2", "blue2", "蓝2", "蓝方2"),
}

# docs/04 §14（D-164）：官方场均 RP 导入。来源是 FTCScout 的排行榜导出，
# 表头各版本不完全一样，所以别名放宽；「队号」列可能是纯数字，也可能是
# 「22406 上海xxx」这种带队名的单元格，用正则从里面抠 4~5 位数字。
RP_HEADER_ALIASES: dict[str, tuple[str, ...]] = {
    "team_key": ("team_number", "team_key", "team_no", "number", "team", "队伍", "队号", "队伍编号"),
    "rank": ("rank", "ranking", "rs_rank", "rank_rs", "排名", "名次", "排行"),
    "rp": ("rp", "rs", "avg_rp", "average_rp", "rp_per_match", "场均rp", "场均 rp", "rp/场"),
    "matches_played": ("matches_played", "played", "matches", "qual_matches_played", "场次", "已打场次", "出场"),
    "event_code": ("event_code", "event", "赛事代码", "赛事"),
}

# 队号单元格：``22406`` / ``#22406`` / ``22406 上海某队``。必须从开头就是队号，
# 允许前后空白——``abc1234`` 这种不认（宁可跳过让用户看到原因，也不猜）。
RP_TEAM_CELL_RE = re.compile(r"^\s*#?\s*(\d{4,5})(?=$|\s)")
RP_MAX_SANE = 10.0  # 场均 RP 的合理上限；超过多半不是「场均 RP」列，宁可不收



def decode_csv_text(data: bytes) -> str:
    for encoding in ("utf-8-sig", "utf-8", "gb18030"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    raise ApiError(400, "CSV_INVALID", "CSV 编码无法识别，请另存为 UTF-8 或 GBK 后重试", "file")


def _normalize_row(row: dict[str, Any], aliases: dict[str, tuple[str, ...]]) -> dict[str, str]:
    """把 CSV 表头映射成内部字段名（大小写/空格不敏感）。"""
    lookup: dict[str, str] = {}
    for canonical, names in aliases.items():
        for name in names:
            lookup[name.lower()] = canonical
    result: dict[str, str] = {}
    for raw_key, value in row.items():
        if raw_key is None:
            continue
        canonical = lookup.get(str(raw_key).strip().lower())
        if canonical:
            result[canonical] = (value or "").strip()
    return result


def _truthy(value: str) -> bool:
    return value.strip().lower() in {"1", "true", "yes", "y", "是", "友军", "对手"}


def _rows(text: str) -> list[tuple[int, dict[str, Any]]]:
    reader = csv.DictReader(io.StringIO(text))
    if not reader.fieldnames:
        raise ApiError(400, "CSV_INVALID", "CSV 是空的或没有表头行", "file")
    return list(enumerate(reader, start=2))  # start=2：第 1 行是表头


def parse_teams_csv(data: bytes) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    text = decode_csv_text(data)
    teams: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    seen: set[str] = set()
    for line, raw in _rows(text):
        row = _normalize_row(raw, TEAM_HEADER_ALIASES)
        if not any(row.values()):
            continue  # 空行不算错误
        key = row.get("team_key", "").strip()
        name = row.get("team_name", "").strip()
        if not key:
            skipped.append({"line": line, "reason": "缺少队号（team_number）"})
            continue
        if not TEAM_KEY_RE.match(key):
            # D-086：先 strip 再校验，不做 int() 转换，保留前导零
            skipped.append({"line": line, "reason": f"队号格式非法：{key!r}（必须是 4~5 位数字）"})
            continue
        if not name:
            skipped.append({"line": line, "reason": f"队号 {key} 缺少队名（team_name）"})
            continue
        if key in seen:
            skipped.append({"line": line, "reason": f"文件内队号重复：{key}"})
            continue
        seen.add(key)
        teams.append(
            {
                "team_key": key,
                "team_name": name,
                "is_ally": _truthy(row.get("is_ally", "")),
                "is_rival": _truthy(row.get("is_rival", "")),
                "note": row.get("note") or None,
            }
        )
    return teams, skipped


def parse_matches_csv(data: bytes) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[str]]:
    text = decode_csv_text(data)
    matches: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    warnings: list[str] = []
    seen: set[str] = set()
    for line, raw in _rows(text):
        row = _normalize_row(raw, MATCH_HEADER_ALIASES)
        if not any(row.values()):
            continue
        label = row.get("match_label", "").strip()
        if not label:
            skipped.append({"line": line, "reason": "缺少场次标识（match_label）"})
            continue
        if label in seen:
            skipped.append({"line": line, "reason": f"文件内场次重复：{label}"})
            continue
        seen.add(label)
        match_no: int | None = None
        if row.get("match_no"):
            try:
                match_no = int(float(row["match_no"]))
            except ValueError:
                skipped.append({"line": line, "reason": f"场次号不是数字：{row['match_no']!r}"})
                continue
        if not row.get("scheduled_at"):
            warnings.append(f"第 {line} 行（{label}）没有开始时间，将无法按时间排序")
        scheduled_at, ok = normalize_csv_datetime(row.get("scheduled_at"))
        if not ok:
            skipped.append(
                {"line": line, "reason": f"开始时间无法解析：{row['scheduled_at']!r}（建议 2026-12-10 14:00 或带时区）"}
            )
            continue
        entry: dict[str, Any] = {
            "match_label": label,
            "match_no": match_no,
            "scheduled_at": scheduled_at,
        }
        for slot in ("red_1", "red_2", "blue_1", "blue_2"):
            value = (row.get(slot) or "").strip()
            if not value:
                entry[slot] = None
                continue
            if not TEAM_KEY_RE.match(value):
                warnings.append(f"第 {line} 行 {slot} 队号格式非法：{value!r}，按空处理")
                entry[slot] = None
            else:
                entry[slot] = value  # 是否存在于 team 表由调用方校验（外键）
        matches.append(entry)
    return matches, skipped, warnings


def parse_rp_csv(data: bytes) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[str]]:
    """解析官方场均 RP（FTCScout 排行榜导出）。

    行级坏数据只跳过该行并写 ``skipped``（和队伍/赛程导入同一条纪律）；``rank`` 与
    ``matches_played`` 是可选统计，坏值降级为 None 并写 ``warnings``，不连累 RP 本身。
    """
    text = decode_csv_text(data)
    rows_out: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    warnings: list[str] = []
    seen: set[str] = set()
    for line, raw in _rows(text):
        row = _normalize_row(raw, RP_HEADER_ALIASES)
        if not any(row.values()):
            continue
        match = RP_TEAM_CELL_RE.match(row.get("team_key", ""))
        if match is None:
            skipped.append(
                {
                    "line": line,
                    "reason": f"队号列应以 4~5 位数字开头：{row.get('team_key', '')!r}（例如 22406 或 22406 上海某队）",
                }
            )
            continue
        key = match.group(1)
        if key in seen:
            skipped.append({"line": line, "reason": f"文件内队号重复：{key}"})
            continue
        rp_text = row.get("rp", "").strip()
        if not rp_text:
            skipped.append({"line": line, "reason": f"队号 {key} 缺少 RP（rs/场均rp）"})
            continue
        try:
            rp = float(rp_text)
        except ValueError:
            skipped.append({"line": line, "reason": f"队号 {key} 的 RP 不是数字：{rp_text!r}"})
            continue
        if not (0.0 <= rp <= RP_MAX_SANE):
            skipped.append({"line": line, "reason": f"队号 {key} 的 RP={rp:g} 不在 0~{RP_MAX_SANE:g}（多半不是场均 RP）"})
            continue

        rank: int | None = None
        rank_text = row.get("rank", "").strip().lstrip("#")
        if rank_text:
            try:
                rank = int(float(rank_text))
            except ValueError:
                warnings.append(f"第 {line} 行（{key}）排名无法解析：{rank_text!r}，按空处理")
                rank = None
            else:
                if rank <= 0:
                    warnings.append(f"第 {line} 行（{key}）排名不是正数：{rank}，按空处理")
                    rank = None

        played: int | None = None
        played_text = row.get("matches_played", "").strip()
        if played_text:
            try:
                played = int(float(played_text))
            except ValueError:
                warnings.append(f"第 {line} 行（{key}）场次无法解析：{played_text!r}，按空处理")
                played = None
            else:
                if played < 0:
                    warnings.append(f"第 {line} 行（{key}）场次是负数：{played}，按空处理")
                    played = None

        seen.add(key)
        rows_out.append(
            {
                "team_key": key,
                "rank": rank,
                "rp": round(rp, 4),
                "matches_played": played,
                "event_code": row.get("event_code", "").strip(),
            }
        )
    return rows_out, skipped, warnings


# ---------------------------------------------------------------------- 导出
# A8：CSV 公式注入——以 = + - @ 或制表/回车开头的文本，Excel/WPS 打开会当公式执行。
_DANGEROUS_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


def cell(value: Any) -> str:
    """把库里的 JSON 值转成 Excel 里可读的单元格文本（不写 0/空 伪造未观察）。

    A8：疑似公式开头一律前置单引号，让它按纯文本显示（导出后不能触发公式）。
    """
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (list, dict)):
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    text = str(value)
    if text.startswith(_DANGEROUS_PREFIXES):
        return "'" + text
    return text


def build_csv(headers: list[str], rows: list[list[Any]]) -> bytes:
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\r\n")
    writer.writerow(headers)
    for row in rows:
        writer.writerow([cell(item) for item in row])
    return ("\ufeff" + buffer.getvalue()).encode("utf-8")
