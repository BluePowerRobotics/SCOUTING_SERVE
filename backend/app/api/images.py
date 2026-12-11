"""图片接口（契约 §4 末两节）：上传（压缩 + 去 EXIF + 缩略图）、列出元数据。

上传是「答卷之后再补图」的独立步骤：现场 Wi-Fi 烂，先把文字存下来，图片慢慢传。
"""

from __future__ import annotations

import json
import sqlite3
from typing import Any

from fastapi import APIRouter, Depends, File, Request, UploadFile
from starlette.concurrency import run_in_threadpool

from ..core.errors import ApiError
from ..core.images import (
    MAX_IMAGES_PER_RESPONSE,
    MAX_UPLOADS_BYTES,
    process_image,
    store_upload,
    uploads_total_bytes,
)
from ..core.logging_setup import log_event
from ..core.timeutil import utc_now
from ..db.connection import transaction
from ..db.repo import payload_of
from ..db.rows import attachment_dict
from .deps import get_ctx, get_db
from .responses import get_response_or_404

router = APIRouter(prefix="/api", tags=["images"])


@router.get("/responses/{response_id}/images")
def list_images(response_id: int, conn: sqlite3.Connection = Depends(get_db)) -> dict[str, Any]:
    get_response_or_404(conn, response_id)
    rows = conn.execute(
        "SELECT * FROM attachment WHERE response_id = ? ORDER BY sort_order, id", (response_id,)
    ).fetchall()
    return {
        "response_id": response_id,
        "total": len(rows),
        "max": MAX_IMAGES_PER_RESPONSE,
        "remaining_slots": max(0, MAX_IMAGES_PER_RESPONSE - len(rows)),
        "items": [attachment_dict(row) for row in rows],
    }


@router.post("/responses/{response_id}/images")
async def upload_images(
    response_id: int,
    request: Request,
    files: list[UploadFile] = File(..., description="图片文件，可多选；单张 ≤10MB，最多 5 张"),
    conn: sqlite3.Connection = Depends(get_db),
) -> dict[str, Any]:
    ctx = get_ctx(request)
    get_response_or_404(conn, response_id)
    if not files:
        raise ApiError(400, "VALIDATION_ERROR", "没有收到任何文件", "files")

    existing_rows = conn.execute(
        "SELECT * FROM attachment WHERE response_id = ? ORDER BY sort_order, id", (response_id,)
    ).fetchall()
    if len(existing_rows) + len(files) > MAX_IMAGES_PER_RESPONSE:
        raise ApiError(
            400,
            "TOO_MANY_IMAGES",
            f"每份答卷最多 {MAX_IMAGES_PER_RESPONSE} 张图（已有 {len(existing_rows)} 张，本次传 {len(files)} 张）",
            "files",
        )

    # A5：先检查磁盘配额（用原始字节估算，压缩后只会更小），满了就明确拒绝
    datas: list[bytes] = []
    for upload in files:
        datas.append(await upload.read())
    if uploads_total_bytes(ctx.uploads) + sum(len(data) for data in datas) > MAX_UPLOADS_BYTES:
        raise ApiError(
            400,
            "MEDIA_TOO_LARGE",
            "服务器图片总量已达 5GB 上限，请联系技术负责人备份后清理旧图",
            "files",
        )

    # 先全部处理（压缩/校验），任何一张不合格就整批不落盘，避免"传了一半"。
    # A5：PIL 解码是 CPU 密集的同步操作，放进线程池，别卡住整个事件循环。
    processed = []
    for upload, data in zip(files, datas):
        processed.append(
            (
                upload.filename or "upload",
                await run_in_threadpool(process_image, data, upload.filename, upload.content_type),
            )
        )

    next_order = max((int(row["sort_order"]) for row in existing_rows), default=-1) + 1
    uploaded: list[dict[str, Any]] = []
    now = utc_now()
    try:
        with transaction(conn):
            for index, (filename, image) in enumerate(processed):
                rel_path, thumb_rel, size = store_upload(image, ctx.uploads)
                cursor = conn.execute(
                    """
                    INSERT INTO attachment
                        (response_id, rel_path, thumb_rel_path, width, height, bytes, mime, sha256, sort_order, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        response_id,
                        rel_path,
                        thumb_rel,
                        image.width,
                        image.height,
                        size,
                        image.mime,
                        image.sha256,
                        next_order + index,
                        now,
                    ),
                )
                uploaded.append(
                    {
                        "id": int(cursor.lastrowid),
                        "rel_path": rel_path,
                        "thumb_rel_path": thumb_rel,
                        "url": f"/{rel_path}",
                        "thumb_url": f"/{thumb_rel}",
                        "width": image.width,
                        "height": image.height,
                        "bytes": size,
                        "mime": image.mime,
                        "clean_exif": True,
                        "filename": filename,
                    }
                )

            # 图片字段在 payload 里同步成 rel_path 数组（契约：image 存 rel_path）
            row = get_response_or_404(conn, response_id)
            payload = payload_of(row)
            rel_paths = [item["rel_path"] for item in uploaded]
            all_paths = [r["rel_path"] for r in existing_rows] + rel_paths
            image_fields = [
                field["key"]
                for field in ctx.config.fields(row["form_type"]).values()
                if field["type"] == "image"
            ]
            for key in image_fields:
                payload[key] = all_paths
            conn.execute(
                "UPDATE raw_response SET payload = ?, pending_media = 0, updated_at = ? WHERE id = ?",
                (json.dumps(payload, ensure_ascii=False, sort_keys=True), now, response_id),
            )
    except sqlite3.Error as exc:
        log_event("image_store_error", response_id=response_id, error=str(exc))
        raise ApiError(
            500, "IMAGE_INVALID", "图片入库失败，请重试；持续失败请联系技术负责人查看日志"
        ) from exc

    total = len(existing_rows) + len(uploaded)
    log_event(
        "images_upload",
        response_id=response_id,
        count=len(uploaded),
        total=total,
        bytes=sum(item["bytes"] for item in uploaded),
    )
    return {
        "response_id": response_id,
        "uploaded": uploaded,
        "total": total,
        "max": MAX_IMAGES_PER_RESPONSE,
        "remaining_slots": max(0, MAX_IMAGES_PER_RESPONSE - total),
    }
