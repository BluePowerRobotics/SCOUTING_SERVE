"""(D-145) 场次 ↔ 队号必须对得上：一场固定四支队，拒绝幽灵比赛。

用户口径：每场比赛固定 4 支队、每支队固定数量的比赛。赛中观察一旦选了队号/场次，
另一个下拉就该只剩对应项；提交时服务端再拦一道，避免记录挂在队号根本没打过的场次上。
"""

from __future__ import annotations


def _seed(api) -> None:
    api.import_teams(
        [
            ("19725", "我方队"),
            ("20001", "对手甲"),
            ("20002", "对手乙"),
            ("20003", "对手丙"),
        ]
    )
    # 红1=19725 / 红2=20003 / 蓝1=20001 / 蓝2=空（空位常见：预选赛常有轮空）
    api.import_matches([("Q-1", "1", "2099-12-10 09:00", "19725", "20003", "20001", "")])


def test_on_field_accepts_team_in_this_match(api):
    _seed(api)
    for team_key in ("19725", "20003", "20001"):
        created = api.on_field(team_key, "Q-1", {"teleop_score": 10})
        assert created.status_code == 201, created.text


def test_on_field_rejects_ghost_pair(api):
    _seed(api)
    bad = api.on_field("20002", "Q-1", {"teleop_score": 10}, check=False)
    assert bad.status_code == 400, bad.text
    error = bad.json()["error"]
    assert error["code"] == "VALIDATION_ERROR"
    # 报在 team_key 上：现场最常见的错是队号按错，调下拉最直接
    assert error["field"] == "team_key"
    assert "20002" in error["message"]
    # 消息里给出这场的真实阵容，队员不用去翻赛程
    assert "红1 19725" in error["message"]
    assert "蓝1 20001" in error["message"]


def test_tactics_group_skips_pair_check(api):
    """「战术组」是队内演练的虚拟场次，不在赛程里，也不该被四队配对拦下。"""
    _seed(api)
    drills = api.on_field("20002", "战术组", {"teleop_score": 10})
    assert drills.status_code == 201, drills.text


def test_match_without_lineup_allows_any_team(api):
    """赛程导入时队伍库还没同步 → 四个位置全空，此时没法判断，放行。"""
    _seed(api)
    api.import_matches([("Q-9", "9", "2099-12-10 15:00", "", "", "", "")])
    created = api.on_field("20002", "Q-9", {"teleop_score": 10})
    assert created.status_code == 201, created.text


def test_unknown_match_label_still_reported_on_match_label(api):
    """配对校验不能抢走「场次不存在」的错误：这条仍然报 match_label。"""
    _seed(api)
    bad = api.on_field("19725", "Q-404", {"teleop_score": 10}, check=False)
    assert bad.status_code == 400
    error = bad.json()["error"]
    assert error["field"] == "match_label"
    assert "Q-404" in error["message"]


def test_pair_check_only_applies_to_on_field(api):
    """赛前观察没有场次，不该被配对校验波及。"""
    _seed(api)
    profile = api.off_field("20002", {"drivetrain": "mecanum"})
    assert profile.status_code == 201, profile.text
