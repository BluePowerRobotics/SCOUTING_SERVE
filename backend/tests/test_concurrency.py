"""t11：并发 PATCH / refill 不得丢字段（读-合并-写竞态的回归测试）。

压测脚本 ``scripts/load_probe.py`` 的 L12 曾实测：5 个线程同时 PATCH 同一份
off_field 档案的 5 个不同字段，只有 2/5 保住，而 ``edit_log`` 仍记了 5 条。

这里不走 HTTP（TestClient 的并发语义受 httpx 线程池影响），而是按任务书允许的
方式**直接调 service 层函数**：每个线程一条独立 sqlite 连接，用 barrier 同时起跑，
复现同一竞争面。断言标准与现场一致：最终 payload 一个字段都不能少，且 edit_log
条数/内容必须等于真实发生的字段改动。

v0.2 起 ``off_field``（赛前档案）只剩 3 个字段（D-123：照片 / 底盘 / 口述备注），
凑不出 5 个并发样本。两条竞态面因此分开测：

* **PATCH** 对任何行都是「读-合并-写」，用字段最多的 ``on_field`` 起 5 个线程；
* **refill** 只有 ``off_field`` 是原地合并（``on_field``/``direct`` 的 refill 是另起
  新行 + 作废旧的，本来就没有同一行的竞态），所以用它仅有的 2 个可写字段起 2 个线程。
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
MATCH_LABEL = "Q-1"
# 建行时先落一个字段（on_field 不接受空 payload），并发样本必须避开它，
# 否则「值没变」不会产生 edit_log 行，与断言口径不符。
SEED_FIELD = ("score_focus", "flower")
WRITABLE_TYPES = {"single_choice", "multi_choice", "boolean", "number", "text"}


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


def _field_samples(
    client,
    form_type: str = "on_field",
    count: int = THREADS,
    skip: tuple[str, ...] = (),
) -> list[tuple[str, Any]]:
    """从 forms.json 真相源里挑 ``count`` 个可写字段（尽量题型各异），并造合法值。"""
    forms = client.get("/api/config/forms").json()["forms"]
    picked: list[tuple[str, Any]] = []
    seen_types: set[str] = set()

    def sample(field: dict) -> Any:
        ftype = field["type"]
        if ftype == "single_choice":
            return field["options"][0]["key"]
        if ftype == "multi_choice":
            return [field["options"][0]["key"]]
        if ftype == "boolean":
            return True
        if ftype == "number":
            return field["min"] if field.get("min") is not None else 1
        return "并发补充"

    candidates: list[tuple[str, Any, str]] = []
    for field in forms[form_type]["fields"]:
        ftype = field["type"]
        key = field["key"]
        if key in skip or ftype not in WRITABLE_TYPES:
            continue  # image / path_list / tap_dots 不适合做「单字段」并发样本
        candidates.append((key, sample(field), ftype))

    for key, value, ftype in candidates:  # 先保证题型多样
        if ftype in seen_types:
            continue
        seen_types.add(ftype)
        picked.append((key, value))
        if len(picked) == count:
            return picked

    for key, value, _ftype in candidates:  # 再按顺序补满
        if len(picked) == count:
            break
        if any(key == existing for existing, _ in picked):
            continue
        picked.append((key, value))

    assert len(picked) == count, f"{form_type} 找不到 {count} 个可并发测试的字段"
    return picked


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


def _seed_on_field(api, team_key: str) -> int:
    created = api.on_field(team_key, MATCH_LABEL, {SEED_FIELD[0]: SEED_FIELD[1]}).json()
    return created["id"]


def test_concurrent_patch_keeps_all_five_fields_and_honest_edit_log(client, api):
    api.seed_two_teams()
    # 只带一个字段起步：其余 5 个字段都是新增，changed 集合必须恰好是 5 个 key
    response_id = _seed_on_field(api, "20001")
    pairs = _field_samples(client, skip=(SEED_FIELD[0],))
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
        assert payload == {**dict([SEED_FIELD]), **expected}, f"并发 PATCH 丢字段：{payload!r}"
        _assert_edit_log_matches(db, response_id, expected)
    finally:
        db.close()

    # HTTP 回读同样完整（不给前端“显示已保存”却丢数据的机会）
    item = next(
        row
        for row in client.get(
            "/api/responses",
            params={"mode": "all_records", "form_type": "on_field", "team_key": "20001"},
        ).json()["items"]
        if row["id"] == response_id
    )
    assert item["payload"] == {**dict([SEED_FIELD]), **expected}


def test_concurrent_refill_keeps_all_five_fields_and_honest_edit_log(client, api):
    """refill 的原地合并只发生在 off_field（赛前档案）；v0.2 它只剩 2 个可写字段。"""
    api.seed_two_teams()
    response_id = api.off_field("20001", {}).json()["id"]
    pairs = _field_samples(client, form_type="off_field", count=2)
    expected = dict(pairs)

    def refill(i: int, conn) -> None:
        key, value = pairs[i]
        refill_response(
            response_id,
            _request(client.app, method="POST"),
            RefillRequest(submitter=f"队员{i}", payload={key: value}),
            conn,
        )

    _run_concurrently(refill, count=len(pairs))

    db = db_rows(client)
    try:
        payload = _stored_payload(db, response_id)
        assert payload == expected, f"并发 refill 丢字段：{payload!r} != {expected!r}"
        _assert_edit_log_matches(db, response_id, expected)
    finally:
        db.close()


def test_patch_and_refill_concurrently_keep_every_field(client, api):
    """场上真实用法：有人开 PATCH 补字段，有人直接 refill 同一份档案。"""
    api.seed_two_teams()
    response_id = api.off_field("20002", {}).json()["id"]
    pairs = _field_samples(client, form_type="off_field", count=2)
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

    _run_concurrently(work, count=len(pairs))

    db = db_rows(client)
    try:
        payload = _stored_payload(db, response_id)
        assert payload == expected, f"PATCH/refill 混跑丢字段：{payload!r} != {expected!r}"
        _assert_edit_log_matches(db, response_id, expected)
    finally:
        db.close()
