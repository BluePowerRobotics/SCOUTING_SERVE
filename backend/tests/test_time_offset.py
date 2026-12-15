"""P5 逻辑时间偏移（docs/17 §6）：管理端点、健康检查字段、下一场推进。"""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest


@pytest.fixture(autouse=True)
def _reset_time_offset():
    from app.core import timeoffset

    timeoffset.clear_offset()
    yield
    timeoffset.clear_offset()


def _seed(api) -> None:
    api.import_teams([("19725", "我方队"), ("20001", "对手甲")])


def test_get_default_zero(client, admin_headers):
    body = client.get("/api/admin/time-offset", headers=admin_headers).json()
    assert body["offset_seconds"] == 0
    assert body["max_offset_seconds"] == 7 * 24 * 3600
    assert body["time"] == body["real_time"]


def test_set_and_clear(client, admin_headers):
    set_resp = client.put(
        "/api/admin/time-offset", json={"offset_seconds": 7200}, headers=admin_headers
    )
    assert set_resp.status_code == 200, set_resp.text
    body = set_resp.json()
    assert body["ok"] is True
    assert body["offset_seconds"] == 7200

    logical = datetime.fromisoformat(body["time"])
    real = datetime.fromisoformat(body["real_time"])
    assert abs((logical - real).total_seconds() - 7200) <= 2

    # 健康检查同报偏移；time 是逻辑时间、real_time 是真实时间
    health = client.get("/api/health").json()
    assert health["time_offset_seconds"] == 7200
    health_logic = datetime.fromisoformat(health["time"])
    health_real = datetime.fromisoformat(health["real_time"])
    assert abs((health_logic - health_real).total_seconds() - 7200) <= 2

    cleared = client.put(
        "/api/admin/time-offset", json={"offset_seconds": 0}, headers=admin_headers
    ).json()
    assert cleared["offset_seconds"] == 0
    assert client.get("/api/health").json()["time_offset_seconds"] == 0


def test_offset_moves_next_match(api, client, admin_headers):
    _seed(api)
    soon = (datetime.now() + timedelta(hours=1)).strftime("%Y-%m-%d %H:%M")
    later = (datetime.now() + timedelta(hours=3)).strftime("%Y-%m-%d %H:%M")
    api.import_matches(
        [
            ("Q-A", "1", soon, "19725", "", "20001", ""),
            ("Q-B", "2", later, "20001", "", "19725", ""),
        ]
    )
    assert client.get("/api/matches", params={"upcoming": 1}).json()["upcoming"]["match_label"] == "Q-A"

    # 往后拨 3 小时：Q-A 结束（= Q-B 开始前 10 秒），下一场应跳到 Q-B
    client.put(
        "/api/admin/time-offset", json={"offset_seconds": 3 * 3600}, headers=admin_headers
    )
    body = client.get("/api/matches", params={"upcoming": 1}).json()
    assert body["upcoming"] is not None
    assert body["upcoming"]["match_label"] == "Q-B"

    # 清零后回到 Q-A（证明偏移不是改写数据，只是逻辑时间）
    client.put("/api/admin/time-offset", json={"offset_seconds": 0}, headers=admin_headers)
    assert client.get("/api/matches", params={"upcoming": 1}).json()["upcoming"]["match_label"] == "Q-A"


def test_offset_validation(client, admin_headers):
    # 管理接口限流已放宽到 60 次/60 秒（后台一次操作会连发多个请求）；仍按需复位计数
    from app.core.ratelimit import LIMITER

    LIMITER.reset()
    too_far = client.put(
        "/api/admin/time-offset",
        json={"offset_seconds": 7 * 24 * 3600 + 1},
        headers=admin_headers,
    )
    assert too_far.status_code == 400
    assert too_far.json()["error"]["code"] == "VALIDATION_ERROR"

    non_int = client.put(
        "/api/admin/time-offset", json={"offset_seconds": 1.5}, headers=admin_headers
    )
    assert non_int.status_code == 400

    boolean = client.put(
        "/api/admin/time-offset", json={"offset_seconds": True}, headers=admin_headers
    )
    assert boolean.status_code == 400

    missing = client.put("/api/admin/time-offset", json={}, headers=admin_headers)
    assert missing.status_code == 400

    unknown = client.put(
        "/api/admin/time-offset",
        json={"offset_seconds": 60, "x": 1},
        headers=admin_headers,
    )
    assert unknown.status_code == 400

    # 边界值本身合法
    LIMITER.reset()
    edge = client.put(
        "/api/admin/time-offset",
        json={"offset_seconds": 7 * 24 * 3600},
        headers=admin_headers,
    )
    assert edge.status_code == 200
    assert edge.json()["offset_seconds"] == 7 * 24 * 3600
    client.put("/api/admin/time-offset", json={"offset_seconds": 0}, headers=admin_headers)
