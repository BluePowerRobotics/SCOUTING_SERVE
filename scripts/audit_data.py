"""数据库构成与字段来源体检（docs/17 §2.2-A，只读）。

用法：
    python scripts/audit_data.py                      # 人看摘要
    python scripts/audit_data.py --json out.json      # 全量细节给文档/机器
    python scripts/audit_data.py --db 其他.db         # 指定库

设计约束：
- **只读**：以 ``mode=ro`` 打开，任何写操作都会失败；不碰 uploads/ 文件内容，只数文件。
- 不依赖后端进程：只读 SQLite 与两份配置（forms.json / members.json）。
- 所有计数都能在 ``--json`` 里复查，报告里的每个数字都应有出处。
"""

from __future__ import annotations

import argparse
import json
import re
import sqlite3
import statistics
import sys
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DB = ROOT / "data" / "scouting.db"
FORMS_JSON = ROOT / "backend" / "config" / "forms.json"
MEMBERS_JSON = ROOT / "backend" / "config" / "members.json"
UPLOADS = ROOT / "uploads"

TABLES = ("app_config", "team", "event_match", "raw_response", "attachment", "edit_log", "memo", "team_pick")


def connect_ro(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def load_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def parse_ts(text: str | None) -> datetime | None:
    if not text:
        return None
    try:
        return datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def jdump(value: Any, limit: int = 120) -> str:
    """给摘要用的短字符串，超长截断（不追求完整，完整走 --json）。"""
    text = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    return text if len(text) <= limit else text[: limit - 1] + "…"


# --------------------------------------------------------------------------- 库结构


def table_info(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for name in TABLES:
        cols = [dict(r) for r in conn.execute(f"PRAGMA table_info({name})")]
        rows = conn.execute(f"SELECT count(*) FROM {name}").fetchone()[0]
        out.append({"name": name, "rows": rows, "columns": cols})
    return out


def db_health(conn: sqlite3.Connection) -> dict[str, Any]:
    return {
        "user_version": conn.execute("PRAGMA user_version").fetchone()[0],
        "journal_mode": conn.execute("PRAGMA journal_mode").fetchone()[0],
        "integrity": conn.execute("PRAGMA integrity_check").fetchone()[0],
        "foreign_key_violations": [dict(r) for r in conn.execute("PRAGMA foreign_key_check")],
        "page_size": conn.execute("PRAGMA page_size").fetchone()[0],
        "page_count": conn.execute("PRAGMA page_count").fetchone()[0],
        "freelist_count": conn.execute("PRAGMA freelist_count").fetchone()[0],
    }


# ------------------------------------------------------------------ 配置（今天的题库）


def current_fields() -> dict[str, dict[str, Any]]:
    """{form_type: {key: field_def}}，外加 order 序号。"""
    forms = load_json(FORMS_JSON).get("forms", {})
    out: dict[str, dict[str, Any]] = {}
    for form_type, form in forms.items():
        bucket: dict[str, Any] = {}
        for idx, field in enumerate(form.get("fields", [])):
            item = dict(field)
            item["_order"] = idx + 1
            item["_core"] = bool(field.get("core"))
            bucket[field["key"]] = item
        out[form_type] = bucket
    return out


def members() -> list[dict[str, Any]]:
    """members.json 是裸数组（[{key,name}]），不是 {members:[...]}。"""
    data = load_json(MEMBERS_JSON)
    if isinstance(data, list):
        return data
    return data.get("members", [])


# ---------------------------------------------------------------------- 取值统计


def value_stats(values: list[Any], field: dict[str, Any] | None) -> dict[str, Any]:
    """给一个字段的出现值算分布。values 里已剔除「键不存在」，但保留 None。"""
    present = [v for v in values if v is not None]
    out: dict[str, Any] = {
        "present": len(present),
        "null": len(values) - len(present),
        "absent": 0,  # 由调用方补
        "unique": len({jdump(v, 400) for v in present}),
    }
    kinds = {type(v).__name__ for v in present}
    out["kinds"] = sorted(kinds)

    if not present:
        return out

    ftype = (field or {}).get("type", "")
    # 规则：按字段类型给「人看得懂」的分布；字段类型缺失（旧键）时按值的形状猜
    if ftype in ("single_choice", "select") or all(isinstance(v, str) for v in present):
        out["top"] = Counter(present).most_common(12)
        out["distinct_str"] = len(set(present))
    elif ftype in ("multi_choice", "multi_select") or all(isinstance(v, list) for v in present):
        flat = Counter()
        for item in present:
            if isinstance(item, list):
                for sub in item:
                    flat[jdump(sub, 60) if isinstance(sub, (dict, list)) else str(sub)] += 1
            else:
                flat[str(item)] += 1
        out["top"] = flat.most_common(15)
        out["empty_list"] = sum(1 for v in present if isinstance(v, list) and not v)
    elif ftype == "boolean" or all(isinstance(v, bool) for v in present):
        out["top"] = Counter("true" if v is True else "false" if v is False else jdump(v) for v in present).most_common(5)
    elif ftype == "number" or all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in present):
        nums = [float(v) for v in present if isinstance(v, (int, float)) and not isinstance(v, bool)]
        out.update(
            min=min(nums),
            max=max(nums),
            median=round(statistics.median(nums), 3),
            mean=round(statistics.fmean(nums), 3),
            integral=sum(1 for n in nums if n == int(n)),
        )
        if field:
            lo, hi = field.get("min"), field.get("max")
            if lo is not None and hi is not None:
                out["out_of_range"] = sum(1 for n in nums if n < lo or n > hi)
                out["range"] = [lo, hi]
        buckets = Counter(int(n // 10 * 10) for n in nums)
        out["hist_by_10"] = sorted(buckets.items())
    elif ftype == "path_list":
        shapes = []
        for v in present:
            if isinstance(v, list):
                shapes.append(len(v))
        pts = []
        for v in present:
            for p in v if isinstance(v, list) else []:
                if isinstance(p, dict) and isinstance(p.get("points"), list):
                    pts.append(len(p["points"]))
                elif isinstance(p, list):
                    pts.append(len(p))
        out["paths_per_record"] = dict(sorted(Counter(shapes).items()))
        out["points_per_path"] = dict(sorted(Counter(pts).items()))
        out["sample"] = present[:2]
    elif ftype in ("dots", "point_list"):
        counts = [len(v) if isinstance(v, list) else 0 for v in present]
        out["dots_per_record"] = dict(sorted(Counter(counts).items()))
        out["sample"] = present[:2]
    else:
        lens = [len(v) if isinstance(v, (str, list)) else 0 for v in present]
        out["max_len"] = max(lens)
        out["empty"] = sum(1 for n in lens if n == 0)
        out["sample"] = [jdump(v, 160) for v in present[:3]]
    return out


# ------------------------------------------------------------------ raw_response


def audit_responses(conn: sqlite3.Connection, fields: dict[str, dict[str, Any]]) -> dict[str, Any]:
    rows = [dict(r) for r in conn.execute("SELECT * FROM raw_response ORDER BY id")]
    by_form: Counter = Counter(r["form_type"] for r in rows)
    per_key: dict[str, dict[str, Any]] = defaultdict(dict)
    legacy: dict[str, dict[str, Any]] = defaultdict(dict)
    current_keys = fields

    for form_type in by_form:
        subset = [r for r in rows if r["form_type"] == form_type]
        payloads = [json.loads(r["payload"]) for r in subset]
        key_counts: Counter = Counter(k for p in payloads for k in p)
        defs = current_keys.get(form_type, {})
        for key, n in sorted(key_counts.items(), key=lambda kv: (-kv[1], kv[0])):
            values = [p.get(key) for p in payloads if key in p]
            fdef = defs.get(key)
            stats = value_stats(values, fdef)
            stats["absent"] = len(subset) - n
            stats["in_forms"] = fdef is not None
            stats["first_seen"] = min(r["created_at"] for r, p in zip(subset, payloads) if key in p)
            stats["last_seen"] = max(r["created_at"] for r, p in zip(subset, payloads) if key in p)
            if fdef is not None:
                stats.update(type=fdef.get("type"), label=fdef.get("label"), order=fdef.get("_order"),
                             core=fdef.get("_core"), required=fdef.get("required", False))
                per_key[form_type][key] = stats
            else:
                stats.update(type="(legacy)", label="(不在当前 forms.json)")
                legacy[form_type][key] = stats
        # 今天有、库里从没出现过 → 空题（也要报）
        for key, fdef in defs.items():
            if key not in key_counts:
                per_key[form_type][key] = {
                    "present": 0, "absent": len(subset), "null": 0,
                    "in_forms": True, "type": fdef.get("type"), "label": fdef.get("label"),
                    "order": fdef.get("_order"), "core": fdef.get("_core"), "never_seen": True,
                }

    submitters = Counter(r["submitter"] for r in rows)
    known = {m.get("name") for m in members()}
    ips = Counter(r["client_ip"] or "(null)" for r in rows)
    uas = Counter((r["user_agent"] or "(null)")[:60] for r in rows)
    by_day: Counter = Counter((r["created_at"] or "")[:10] for r in rows)
    dup_groups = [
        dict(r)
        for r in conn.execute(
            """SELECT form_type, team_key, coalesce(match_label,'-') AS ml, submitter, count(*) AS n,
                      min(created_at) AS first, max(created_at) AS last, group_concat(id) AS ids
               FROM raw_response
               GROUP BY form_type, team_key, ml, submitter HAVING n > 1
               ORDER BY n DESC, ids"""
        )
    ]
    notes = [r for r in rows if (r["field_notes"] or "").strip()]
    note_keys: Counter = Counter()
    for r in notes:
        try:
            for k in json.loads(r["field_notes"]).keys():
                note_keys[k] += 1
        except ValueError:
            note_keys["(invalid json)"] += 1

    out = {
        "count": len(rows),
        "by_form": dict(by_form),
        "by_day": dict(sorted(by_day.items())),
        "superseded": sum(1 for r in rows if r["is_superseded"]),
        "superseded_ids": [r["id"] for r in rows if r["is_superseded"]],
        "pending_media": sum(1 for r in rows if r["pending_media"]),
        "flagged": sum(1 for r in rows if r["flagged"]),
        "flag_reasons": Counter(r["flag_reason"] or "(null)" for r in rows if r["flagged"]).most_common(),
        "with_field_notes": len(notes),
        "field_notes_keys": note_keys.most_common(),
        "submitters": submitters.most_common(),
        "unknown_submitters": [s for s, _ in submitters.most_common() if s not in known],
        "client_ips": ips.most_common(10),
        "user_agents": uas.most_common(6),
        "created_first": rows[0]["created_at"] if rows else None,
        "created_last": rows[-1]["created_at"] if rows else None,
        "dup_groups": dup_groups[:30],
        "dup_group_count": len(dup_groups),
        "match_label_null": sum(1 for r in rows if not r["match_label"]),
        "payload_keys": dict(per_key),
        "legacy_keys": dict(legacy),
        "samples": {},
    }
    # 每种表单留 2 条完整样本（截断到 1500 字符），供人肉核对"这个键长什么样"
    for form_type in by_form:
        picked = [r for r in rows if r["form_type"] == form_type][:2]
        out["samples"][form_type] = [
            {"id": r["id"], "team_key": r["team_key"], "match_label": r["match_label"],
             "submitter": r["submitter"], "created_at": r["created_at"],
             "payload": jdump(json.loads(r["payload"]), 1500)}
            for r in picked
        ]
    return out


# ------------------------------------------------------------ 其余表


def audit_teams(conn: sqlite3.Connection) -> dict[str, Any]:
    rows = [dict(r) for r in conn.execute("SELECT * FROM team ORDER BY team_key")]
    placeholder = [r for r in rows if re.fullmatch(r"队伍\d+", r["team_name"] or "")]
    return {
        "count": len(rows),
        "placeholder_names": len(placeholder),
        "placeholder_sample": [r["team_key"] for r in placeholder[:5]],
        "ally": [r["team_key"] for r in rows if r["is_ally"]],
        "rival": [r["team_key"] for r in rows if r["is_rival"]],
        # v3 起 team 不再有 city/organization 两列，老库也能跑（缺列给 None）
        "with_city": sum(1 for r in rows if r.get("city")),
        "with_organization": sum(1 for r in rows if r.get("organization")),
        "with_note": sum(1 for r in rows if (r["note"] or "").strip()),
        "samples": rows[:3],
        "updated_last": max((r["updated_at"] or "") for r in rows) if rows else None,
    }


def audit_matches(conn: sqlite3.Connection) -> dict[str, Any]:
    rows = [dict(r) for r in conn.execute("SELECT * FROM event_match ORDER BY id")]
    times = [parse_ts(r["scheduled_at"]) for r in rows if r["scheduled_at"]]
    times = [t for t in times if t]
    gaps = [round((b - a).total_seconds()) for a, b in zip(times, times[1:])]
    team_keys = {r["team_key"] for r in conn.execute("SELECT team_key FROM team")}
    missing_refs = []
    for r in rows:
        for slot in ("red_1", "red_2", "blue_1", "blue_2"):
            if r[slot] and r[slot] not in team_keys:
                missing_refs.append({"id": r["id"], "slot": slot, "team_key": r[slot]})
    return {
        "count": len(rows),
        "labels": [r["match_label"] for r in rows[:3]] + ["…", rows[-1]["match_label"]] if rows else [],
        "status": dict(Counter(r["status"] for r in rows)),
        "with_scheduled": sum(1 for r in rows if r["scheduled_at"]),
        "without_scheduled": [r["match_label"] for r in rows if not r["scheduled_at"]],
        "first_at": times[0].isoformat() if times else None,
        "last_at": times[-1].isoformat() if times else None,
        "gap_seconds": {"min": min(gaps) if gaps else None, "max": max(gaps) if gaps else None,
                        "median": statistics.median(gaps) if gaps else None},
        "missing_refs": missing_refs,
        "empty_slot_matches": [r["match_label"] for r in rows
                               if not all(r[s] for s in ("red_1", "red_2", "blue_1", "blue_2"))],
        "samples": [{k: r[k] for k in ("id", "match_label", "scheduled_at", "red_1", "red_2", "blue_1", "blue_2")}
                    for r in rows[:2]],
    }


def audit_attachments(conn: sqlite3.Connection) -> dict[str, Any]:
    rows = [dict(r) for r in conn.execute("SELECT * FROM attachment ORDER BY id")]
    on_disk: list[Path] = []
    if UPLOADS.is_dir():
        on_disk = [p for p in UPLOADS.rglob("*") if p.is_file()]
    disk_rel = {p.relative_to(ROOT).as_posix() for p in on_disk}
    refs = set()
    missing = []
    for r in rows:
        refs.add(r["rel_path"])
        if r["thumb_rel_path"]:
            refs.add(r["thumb_rel_path"])
        if r["rel_path"] not in disk_rel:
            missing.append(r["rel_path"])
    ext = Counter(p.suffix.lower() for p in on_disk)
    return {
        "rows": len(rows),
        "files_on_disk": len(on_disk),
        "files_bytes": sum(p.stat().st_size for p in on_disk),
        "orphan_files": len(disk_rel - refs),
        "orphan_samples": sorted(disk_rel - refs)[:8],
        "missing_files": missing,
        "ext": ext.most_common(),
        "rows_detail": rows[:5],
        "responses_with_attachment": sorted({r["response_id"] for r in rows}),
    }


def audit_edit_log(conn: sqlite3.Connection) -> dict[str, Any]:
    rows = [dict(r) for r in conn.execute("SELECT * FROM edit_log ORDER BY id")]
    return {
        "rows": len(rows),
        "responses_touched": len({r["response_id"] for r in rows}),
        "by_field": Counter(r["field_key"] for r in rows).most_common(10),
        "by_editor": Counter(r["edited_by"] for r in rows).most_common(10),
        "first": rows[0]["edited_at"] if rows else None,
        "last": rows[-1]["edited_at"] if rows else None,
        "samples": [{"response_id": r["response_id"], "field_key": r["field_key"],
                     "old": (r["old_value"] or "")[:40], "new": (r["new_value"] or "")[:40]}
                    for r in rows[:5]],
    }


def audit_small(conn: sqlite3.Connection) -> dict[str, Any]:
    memo = [dict(r) for r in conn.execute("SELECT * FROM memo ORDER BY id")]
    pick = [dict(r) for r in conn.execute("SELECT * FROM team_pick ORDER BY team_key")]
    cfg = dict(conn.execute("SELECT * FROM app_config WHERE id = 1").fetchone() or {})
    return {
        "memo": {"rows": len(memo), "teams": [r["team_key"] for r in memo],
                 "bodies": [(r["body"] or "")[:60] for r in memo],
                 "created_by": [r["created_by"] for r in memo]},
        "team_pick": {"rows": len(pick), "detail": pick},
        "app_config": cfg,
    }


# ------------------------------------------------------------------------ 摘要


def print_summary(data: dict[str, Any]) -> None:
    print("== 库 ==")
    for k, v in data["db_health"].items():
        if k == "foreign_key_violations":
            print(f"  foreign_key_violations: {len(v)}")
        else:
            print(f"  {k}: {v}")
    print("  tables:", ", ".join(f"{t['name']}={t['rows']}" for t in data["tables"]))

    rp = data["responses"]
    print("\n== raw_response ==")
    print(f"  总数 {rp['count']}  按表单 {rp['by_form']}")
    print(f"  作废 {rp['superseded']}  pending_media {rp['pending_media']}  flagged {rp['flagged']}")
    print(f"  带补充说明 {rp['with_field_notes']}  重复组 {rp['dup_group_count']}")
    print(f"  时间 {rp['created_first']} → {rp['created_last']}")
    print("  按日:", rp["by_day"])
    print("  提交人:", rp["submitters"][:12])
    for ft, keys in rp["payload_keys"].items():
        print(f"\n  [{ft}] 当前字段 {len(keys)} 个（★=part1 core）")
        for key, st in sorted(keys.items(), key=lambda kv: kv[1].get("order", 99)):
            if st.get("never_seen"):
                print(f"    {key:<22} 从未出现  {st['label']}")
                continue
            extra = ""
            if st.get("top"):
                extra = "  " + " ".join(f"{k}×{v}" for k, v in st["top"][:5])
            elif "median" in st:
                extra = f"  min={st['min']} med={st['median']} max={st['max']}"
            star = "★" if st.get("core") else " "
            print(f"    {star}{key:<22} n={st['present']:<3} null={st['null']:<3} {st['type']}{extra}")
    for ft, keys in rp["legacy_keys"].items():
        print(f"\n  [{ft}] 遗留键 {len(keys)} 个（不在 forms.json）")
        for key, st in keys.items():
            print(f"    {key:<22} n={st['present']:<3} {jdump(st.get('top') or st.get('sample') or '-', 90)}")

    print("\n== team ==", data["teams"]["count"], "占位名", data["teams"]["placeholder_names"],
          "我方", data["teams"]["ally"], "对手", data["teams"]["rival"])
    m = data["matches"]
    print("== event_match ==", m["count"], m["status"], "gap", m["gap_seconds"], "缺失引用", len(m["missing_refs"]))
    a = data["attachments"]
    print("== attachment ==", a["rows"], "行 /", a["files_on_disk"], "文件 / 孤儿", a["orphan_files"], "缺失", a["missing_files"])
    e = data["edit_log"]
    print("== edit_log ==", e["rows"], "行, 涉及", e["responses_touched"], "条响应; 字段", e["by_field"][:6])
    print("== memo ==", data["small"]["memo"]["rows"], "行; team_pick", data["small"]["team_pick"]["rows"])


def main() -> int:
    ap = argparse.ArgumentParser(description="数据库构成与字段来源体检（只读）")
    ap.add_argument("--db", default=str(DEFAULT_DB))
    ap.add_argument("--json", default="")
    args = ap.parse_args()

    db_path = Path(args.db)
    if not db_path.is_file():
        print(f"找不到数据库：{db_path}", file=sys.stderr)
        return 2

    conn = connect_ro(db_path)
    fields = current_fields()
    data = {
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "db_path": str(db_path),
        "db_bytes": db_path.stat().st_size,
        "db_health": db_health(conn),
        "tables": table_info(conn),
        "forms_config_ver": load_json(FORMS_JSON).get("config_ver"),
        "members_count": len(members()),
        "teams": audit_teams(conn),
        "matches": audit_matches(conn),
        "responses": audit_responses(conn, fields),
        "attachments": audit_attachments(conn),
        "edit_log": audit_edit_log(conn),
        "small": audit_small(conn),
    }
    conn.close()
    print_summary(data)
    if args.json:
        Path(args.json).write_text(json.dumps(data, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
        print(f"\n已写 {args.json}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
