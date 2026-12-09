"""契约 §4：图片上传（压缩 / 剥 EXIF / 缩略图 / HEIC 拒绝）。"""

from __future__ import annotations

import io

from PIL import Image

from conftest import db_rows


def _jpeg_bytes(size=(2400, 1200), *, exif: bool = False, color=(200, 60, 60)) -> bytes:
    image = Image.new("RGB", size, color)
    buffer = io.BytesIO()
    if exif:
        meta = Image.Exif()
        meta[0x0112] = 6  # Orientation：手机竖拍常见
        meta[0x010F] = "TestPhone"
        image.save(buffer, format="JPEG", quality=95, exif=meta)
    else:
        image.save(buffer, format="JPEG", quality=95)
    return buffer.getvalue()


def _upload(client, response_id: int, files: list[tuple[str, bytes, str]]):
    return client.post(
        f"/api/responses/{response_id}/images",
        files=[("files", item) for item in files],
    )


def test_upload_compresses_and_strips_exif(api, client):
    api.seed_two_teams()
    created = api.off_field("20001", {"launcher_type": "flywheel"}).json()

    resp = _upload(client, created["id"], [("pit.jpg", _jpeg_bytes(exif=True), "image/jpeg")])
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["max"] == 5
    uploaded = body["uploaded"][0]
    assert uploaded["width"] <= 1600 and uploaded["height"] <= 1600
    assert uploaded["mime"] == "image/jpeg"
    assert uploaded["clean_exif"] is True
    assert uploaded["url"].startswith("/uploads/")
    assert uploaded["thumb_url"].endswith("_thumb.jpg")
    assert body["remaining_slots"] == 4

    uploads = client.runtime_root / "uploads"
    stored = uploads / uploaded["rel_path"].replace("uploads/", "", 1).replace("/", "\\")
    thumb = uploads / uploaded["thumb_rel_path"].replace("uploads/", "", 1).replace("/", "\\")
    assert stored.exists() and stored.stat().st_size > 0
    assert thumb.exists()
    with Image.open(stored) as saved:
        assert saved.size[0] <= 1600
        assert len(saved.getexif()) == 0, "EXIF 必须被剥掉（含 GPS/设备信息）"
    with Image.open(thumb) as saved_thumb:
        assert max(saved_thumb.size) <= 320

    # payload 的 image 字段指向新文件，pending_media 归零
    profile = client.get("/api/responses", params={"mode": "current_profile"}).json()["items"][0]
    assert profile["payload"]["pit_photos"] == [uploaded["rel_path"]]
    assert profile["pending_media"] is False

    listed = client.get(f"/api/responses/{created['id']}/images").json()
    assert listed["total"] == 1
    assert listed["items"][0]["rel_path"] == uploaded["rel_path"]


def test_rejects_heic_with_chinese_hint(api, client):
    api.seed_two_teams()
    created = api.off_field("20001", {"launcher_type": "flywheel"}).json()
    heic = b"\x00\x00\x00\x18ftypheic\x00\x00\x00\x00mif1heic" + b"\x00" * 64
    resp = _upload(client, created["id"], [("IMG_0001.HEIC", heic, "image/heic")])
    assert resp.status_code == 400
    body = resp.json()
    assert body["error"]["code"] == "UNSUPPORTED_MIME"
    message = body["error"]["message"]
    assert "HEIC" in message
    assert "兼容性最佳" in message or "截图" in message


def test_rejects_garbage_and_oversize(api, client):
    api.seed_two_teams()
    created = api.off_field("20001", {"launcher_type": "flywheel"}).json()

    garbage = _upload(client, created["id"], [("x.jpg", b"definitely not an image", "image/jpeg")])
    assert garbage.status_code == 400
    assert garbage.json()["error"]["code"] == "IMAGE_INVALID"

    oversize = _upload(client, created["id"], [("big.jpg", b"\xff" * (10 * 1024 * 1024 + 1), "image/jpeg")])
    assert oversize.status_code == 400
    assert oversize.json()["error"]["code"] == "MEDIA_TOO_LARGE"


def test_images_per_response_cap(api, client):
    api.seed_two_teams()
    created = api.on_field("20001", "Q-1", {"teleop_score": 1}).json()

    five = _upload(client, created["id"], [(f"p{i}.jpg", _jpeg_bytes((640, 480)), "image/jpeg") for i in range(5)])
    assert five.status_code == 200, five.text
    assert five.json()["remaining_slots"] == 0

    sixth = _upload(client, created["id"], [("p6.jpg", _jpeg_bytes((320, 240)), "image/jpeg")])
    assert sixth.status_code == 400
    assert sixth.json()["error"]["code"] == "TOO_MANY_IMAGES"


def test_upload_to_missing_response(api, client):
    api.seed_two_teams()
    resp = _upload(client, 987654, [("pit.jpg", _jpeg_bytes((100, 100)), "image/jpeg")])
    assert resp.status_code == 404
    assert resp.json()["error"]["code"] == "RESPONSE_NOT_FOUND"


def test_attachment_rows_written(api, client):
    api.seed_two_teams()
    created = api.off_field("20001", {"launcher_type": "flywheel"}).json()
    _upload(client, created["id"], [("a.jpg", _jpeg_bytes((800, 600)), "image/jpeg")])
    db = db_rows(client)
    try:
        row = db.execute("SELECT * FROM attachment").fetchone()
        assert row["response_id"] == created["id"]
        assert row["mime"] == "image/jpeg"
        assert row["sha256"]
    finally:
        db.close()

