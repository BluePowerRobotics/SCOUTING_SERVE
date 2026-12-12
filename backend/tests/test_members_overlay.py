"""D-155：真实队员名单放 ``data/members.json``，覆盖仓库里的占位名单。

为什么要有这层：真实姓名属于个人信息，仓库是公开的（AGENTS §5），
所以仓库只留 20 条「队员01…」占位名单；本机 ``data/`` 已 gitignore。
"""

from __future__ import annotations

import json

from app.core.config_store import ConfigStore
from app.paths import effective_members_path, local_members_path, members_path

REAL_MEMBERS = [
    {"key": "member_aa", "name": "测试甲"},
    {"key": "member_bb", "name": "测试乙"},
    {"key": "admin", "name": "管理员"},
]


def test_local_members_override_repo_placeholders(runtime_root) -> None:
    local = local_members_path()
    local.parent.mkdir(parents=True, exist_ok=True)
    local.write_text(json.dumps(REAL_MEMBERS, ensure_ascii=False), encoding="utf-8")

    assert effective_members_path() == local
    store = ConfigStore()
    store.load()
    assert store.members == REAL_MEMBERS


def test_fallback_to_repo_placeholders_when_local_missing(runtime_root) -> None:
    assert not local_members_path().exists()
    assert effective_members_path() == members_path()

    store = ConfigStore()
    store.load()
    assert len(store.members) >= 1
    # 占位名单的 key 是 member_01 这种；真实名单是 member_ljt 这种
    assert store.members[0]["key"].startswith("member_")
