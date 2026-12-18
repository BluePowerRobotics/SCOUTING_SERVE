"""运行时路径解析（docs/04-数据库设计.md §12，D-110）。

纪律：
1. 所有路径从**仓库根**解析，不依赖当前工作目录（用 Path(__file__).resolve() 推算）。
2. 四个运行时目录 data/ uploads/ backups/ logs/ 不存在时自动创建；
   创建失败要拒绝启动并说清是哪个目录。
3. 测试/特殊部署可用环境变量 ``SCOUTING_DATA_ROOT`` 覆盖「运行时根」，
   四个运行时目录统一落在其下（生产不设该变量 → 就是仓库根）。
4. 配置目录默认 ``backend/config``，可用 ``SCOUTING_CONFIG_DIR`` 覆盖（测试用）。
"""

from __future__ import annotations

import os
from pathlib import Path

# backend/app/paths.py -> parents[0]=app, [1]=backend, [2]=仓库根
REPO_ROOT: Path = Path(__file__).resolve().parents[2]


def data_root() -> Path:
    """运行时根目录。生产 = 仓库根；测试可通过环境变量指到临时目录。"""
    raw = os.environ.get("SCOUTING_DATA_ROOT")
    if raw:
        return Path(raw).expanduser().resolve()
    return REPO_ROOT


def db_path() -> Path:
    """主数据库（docs/04 §12：data\\scouting.db）。"""
    return data_root() / "data" / "scouting.db"


def auth_path() -> Path:
    """登录口令文件（scrypt 派生值，D-122）：``data/auth.json``，不入库、不进 git。

    只在 ``scripts/set-password.py`` 里写；服务端每次登录都现读，改口令不需要重启。
    """
    return data_root() / "data" / "auth.json"


def identities_path() -> Path:
    """队员登录码文件（D-154）：``data/identities.json``，不入库、不进 git。

    由 ``scripts/member-codes.py`` 生成/轮换；服务端每次登录现读，改码不需要重启。
    """
    return data_root() / "data" / "identities.json"


def verdicts_path() -> Path:
    """冲突裁决独立存储（2026-12-15 用户裁决）：``data/verdicts.json``，**不进数据库**。

    结构 ``{"version": 1, "items": [...]}``；由管理员后台的裁决接口读写，
    文件缺失 = 暂无裁决。SCOUTING_DATA_ROOT 同样控制测试路径。
    """
    return data_root() / "data" / "verdicts.json"


def forms_history_dir() -> Path:
    """在线表单编辑器的发布历史目录（docs/03 §13.4 / docs/29 §9）。

    ``<数据根>/data/forms-history/``：按表 append-only 的 JSONL 历史 + 旧 forms.json
    原始字节备份（``backups/`` 子目录）。与 scouting.db 同级，尊重 SCOUTING_DATA_ROOT，
    落在 git 忽略的 ``data/`` 下，**绝不写入 git 跟踪路径**；测试不会碰真实 data/。
    """
    return data_root() / "data" / "forms-history"


def forms_history_path(form_type: str) -> Path:
    """某张表的发布历史文件：``data/forms-history/<form_type>.jsonl``。"""
    return forms_history_dir() / f"{form_type}.jsonl"


def forms_history_backups_dir() -> Path:
    """每次写入 forms.json 前另存的旧文件原始字节备份目录。"""
    return forms_history_dir() / "backups"


def report_history_dir() -> Path:
    """报告编辑器的发布历史目录（docs/03 §14.6 / D-185）。

    ``<数据根>/data/report-history/``：按报告类型 append-only 的 JSONL 历史 + 旧
    reports.json 原始字节备份（``backups/`` 子目录）。与 scouting.db 同级，尊重
    SCOUTING_DATA_ROOT，落在 git 忽略的 ``data/`` 下，**绝不写入 git 跟踪路径**。
    """
    return data_root() / "data" / "report-history"


def report_history_path(report_type: str) -> Path:
    """某份报告的历史文件：``data/report-history/<report_type>.jsonl``。"""
    return report_history_dir() / f"{report_type}.jsonl"


def report_history_backups_dir() -> Path:
    """每次写入 reports.json 前另存的旧文件原始字节备份目录。"""
    return report_history_dir() / "backups"


def reports_path() -> Path:
    """报告配置（docs/03 §14 / D-182）：``config_dir()/reports.json``。"""
    return config_dir() / "reports.json"


def uploads_dir() -> Path:
    """图片原图 + 缩略图目录（按 YYYYMM 分子目录）。"""
    return data_root() / "uploads"


def backups_dir() -> Path:
    """备份快照目录（backups/<时间戳>/scouting.db + uploads.tar）。"""
    return data_root() / "backups"


def logs_dir() -> Path:
    """日志目录（app-YYYYMMDD.log）。"""
    return data_root() / "logs"


def config_dir() -> Path:
    """配置目录：forms.json（唯一字段真相源）与 members.json。"""
    raw = os.environ.get("SCOUTING_CONFIG_DIR")
    if raw:
        return Path(raw).expanduser().resolve()
    return REPO_ROOT / "backend" / "config"


def forms_path() -> Path:
    return config_dir() / "forms.json"


def members_path() -> Path:
    return config_dir() / "members.json"


def local_members_path() -> Path:
    """真实队员名单（姓名不上公网仓库）：``data/members.json``，不入库、不进 git。

    存在时优先于 ``backend/config/members.json``（占位名单，供新克隆/测试兜底）。
    """
    return data_root() / "data" / "members.json"


def effective_members_path() -> Path:
    """实际生效的名单：本机 ``data/members.json`` 优先，缺失则用仓库里的占位名单。"""
    local = local_members_path()
    return local if local.exists() else members_path()


def frontend_dist() -> Path:
    """前端构建产物（生产由 StaticFiles 挂到 /）。"""
    return REPO_ROOT / "frontend" / "dist"


def runtime_dirs() -> dict[str, Path]:
    """要确保存在的四个**目录**（注意 db 这里是 data\\ 目录，不是 .db 文件本身）。"""
    return {
        "db": db_path().parent,
        "media": uploads_dir(),
        "backup": backups_dir(),
        "logs": logs_dir(),
    }


def ensure_runtime_dirs() -> dict[str, Path]:
    """创建运行时目录；失败抛 RuntimeError 并指明目录（现场最常见是权限/磁盘满）。"""
    targets = runtime_dirs()
    for label, path in targets.items():
        try:
            path.mkdir(parents=True, exist_ok=True)
        except OSError as exc:  # pragma: no cover - 权限/磁盘故障路径
            raise RuntimeError(
                f"无法创建运行时目录 {label}={path}（{exc.__class__.__name__}: {exc}）。"
                "请检查磁盘空间与目录权限后重启。"
            ) from exc
    return targets
