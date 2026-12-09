"""t11：并发 PATCH / refill 不得丢字段（读-合并-写竞态的回归测试）。

压测脚本 ``scripts/load_probe.py`` 的 L12 曾实测：5 个线程同时 PATCH 同一份
off_field 档案的 5 个不同字段，只有 2/5 保住，而 ``edit_log`` 仍记了 5 条。

这里不走 HTTP（TestClient 的并发语义受 httpx 线程池影响），而是按任务书允许的
方式**直接调 service 层函数**：每个线程一条独立 sqlite 连接，用 barrier 同时起跑，
复现同一竞争面。断言标准与现场一致：最终 payload 一个字段都不能少，且 edit_log
条数/内容必须等于真实发生的字段改动。
"""

from __future__ import annotations

import json
import threading
from typing import Any, Callable

from conftest import db_rows
from starlette.requests import Request

from app.api.responses import patch_response, refill_response
from app.api.schemas import RefillRequest, ResponsePatch
from app.db.connection import connection

THREADS = 5


def _request(app, method: str = "PATCH") -> Request:
    return Request(
        {
            "type": "http",
            "method": method,
            "path": "/api/responses/0",
            "headers": [],
            "app": app,
            "client": ("127.0.0.1", 12345),
        }
    )


def _field_samples(client) -> list[tuple[str, Any]]:
    """从 forms.json 真相源里挑 5 个类型各异的可写字段，并造合法值。"""
    forms = client.get("/api/config/forms").json()["forms"]
    picked: list[tuple[str, Any]] = []
    for field in forms["off_field"]["fields"]:
        ftype = field["type"]
        key = field["key"]
        if ftype == "single_choice":
            value: Any = field["options"][0]["key"]
        elif ftype == "multi_choice":
            value = [field["options"][0]["key"]]
        elif ftype == "boolean":
            value = True
        elif ftype == "number":
            value = field["min"] if field.get("min") is not None else 1
        elif ftype == "text":
            value = "并发补充"
        else:  # note / path_list / tap_dots 不适合做「单字段」并发样本
            continue
        picked.append((key, value))
        if len(picked) == THREADS:
            return picked
    raise AssertionError("off_field 找不到 5 个可并发测试的字段")


def _run_concurrently(work: Callable[[int, Any], None], count: int = THREADS) -> None:
    errors: list[BaseException] = []
    barrier = threading.Barrier(count)

    def worker(i: int) -> None:
        try:
            barrier.wait()  # 尽量让 5 个线程同时进入读-合并-写窗口
            with connection() as conn:
                work(i, conn)
        except BaseException as exc:  # noqa: BLE001 - 收集后统一断言
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(count)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
    assert not errors, errors
    assert not any(thread.is_alive() for thread in threads)


def _stored_payload(db, response_id: int) -> dict[str, Any]:
    row = db.execute("SELECT payload FROM raw_response WHERE id = ?", (response_id,)).fetchone()
    assert row is not None
    return json.loads(row["payload"])


def _assert_edit_log_matches(db, response_id: int, expected: dict[str, Any]) -> None:
    rows = db.execute(
        "SELECT field_key, old_value, new_value FROM edit_log WHERE response_id = ? ORDER BY id",
        (response_id,),
    ).fetchall()
    assert len(rows) == len(expected), f"edit_log 条数 {len(rows)} != 实际改动 {len(expected)}"
    assert {row["field_key"] for row in rows} == set(expected)
    for row in rows:
        key = row["field_key"]
        assert row["old_value"] is None, "档案从空开始，old_value 应为 None"
        value = expected[key]
        assert json.loads(row["new_value"]) == value


def test_concurrent_patch_keeps_all_five_fields_and_honest_edit_log(client, api):
    api.seed_two_teams()
    # 空档案起步：5 个字段都是新增，changed 集合必须恰好是 5 个 key
    response_id = api.off_field("20001", {}).json()["id"]
    pairs = _field_samples(client)
    expected = dict(pairs)

    def patch(i: int, conn) -> None:
        key, value = pairs[i]
        patch_response(
            response_id,
            ResponsePatch(payload={key: value}, edited_by=f"队员{i}"),
            _request(client.app),
            conn,
        )

    _run_concurrently(patch)

    db = db_rows(client)
    try:
        payload = _stored_payload(db, response_id)
        assert payload == expected, f"并发 PATCH 丢字段：{payload!r} != {expected!r}"
        _assert_edit_log_matches(db, response_id, expected)
    finally:
        db.close()

    # HTTP 回读同样完整（不给前端“显示已保存”却丢数据的机会）
    item = client.get(
        "/api/responses",
        params={"mode": "current_profile", "form_type": "off_field", "team_key": "20001"},
    ).json()["items"][0]
    assert item["payload"] == expected


def test_concurrent_refill_keeps_all_five_fields_and_honest_edit_log(client, api):
    api.seed_two_teams()
    response_id = api.off_field("20002", {}).json()["id"]
    pairs = _field_samples(client)
    expected = dict(pairs)

    def refill(i: int, conn) -> None:
        key, value = pairs[i]
        refill_response(
            response_id,
            _request(client.app, method="POST"),
            RefillRequest(submitter=f"队员{i}", payload={key: value}),
            conn,
        )

    _run_concurrently(refill)

    db = db_rows(client)
    try:
        payload = _stored_payload(db, response_id)
        assert payload == expected, f"并发 refill 丢字段：{payload!r} != {expected!r}"
        _assert_edit_log_matches(db, response_id, expected)
    finally:
        db.close()


def test_patch_and_refill_concurrently_keep_every_field(client, api):
    """场下真实用法：有人开 PATCH 补字段，有人直接 refill 同一份档案。"""
    api.seed_two_teams()
    response_id = api.off_field("20001", {}).json()["id"]
    pairs = _field_samples(client)
    expected = dict(pairs)

    def work(i: int, conn) -> None:
        key, value = pairs[i]
        if i % 2 == 0:
            patch_response(
                response_id,
                ResponsePatch(payload={key: value}, edited_by=f"队员{i}"),
                _request(client.app),
                conn,
            )
        else:
            refill_response(
                response_id,
                _request(client.app, method="POST"),
                RefillRequest(submitter=f"队员{i}", payload={key: value}),
                conn,
            )

    _run_concurrently(work)

    db = db_rows(client)
    try:
        payload = _stored_payload(db, response_id)
        assert payload == expected, f"PATCH/refill 混跑丢字段：{payload!r} != {expected!r}"
        _assert_edit_log_matches(db, response_id, expected)
    finally:
        db.close()
