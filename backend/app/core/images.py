"""图片处理（D-056 / D-057 / D-093 / D-094 / D-096 / E-28）。

规则来自用户裁决：

- 长边压到 1600，质量 82 → 70 → 60 逐级降到 **目标 < 500KB**；
- **剥离全部 EXIF**（含 GPS）——重新编码天然不带元数据，再显式清空 exif/info；
- 320px 缩略图另存 ``<uuid>_thumb.jpg``（列表页只加载缩略图）；
- 原文件 > 10MB 直接 400 ``MEDIA_TOO_LARGE``；
- HEIC（iPhone 默认格式）**明确拒绝**并给中文操作提示（E-28）；
- 压缩失败也不报错，原图另存（现场宁可占空间也要留住照片）。
"""

from __future__ import annotations

import hashlib
import io
import uuid
from dataclasses import dataclass
from pathlib import Path

from PIL import Image, ImageOps, UnidentifiedImageError

from .errors import ApiError

MAX_UPLOAD_BYTES = 10 * 1024 * 1024  # 10MB，超了就是明显不是现场该做的事
MAX_IMAGES_PER_RESPONSE = 5
LONG_EDGE = 1600
THUMB_EDGE = 320
TARGET_BYTES = 500 * 1024
QUALITY_LADDER = (82, 70, 60)
JPEG_QUALITY = 82
THUMB_QUALITY = 75

# A5：显式设像素上限，挡住「一张 3 万×3 万」的压缩炸弹（解码要几个 GB 内存，
# 会直接把 Windows 小主机拖死）。4000 万像素对赛场大图足够。
MAX_IMAGE_PIXELS = 40_000_000  # ≈ 8000×5000
Image.MAX_IMAGE_PIXELS = MAX_IMAGE_PIXELS

# A5：uploads/ 总量配额。磁盘被刷满时 SQLite 会写不进去，比赛当场就废了。
MAX_UPLOADS_BYTES = 5 * 1024**3  # 5GB

_HEIC_BRANDS = {
    b"heic", b"heix", b"heim", b"heis", b"hevc", b"hevx", b"mif1", b"msf1", b"heif", b"avif",
}
_HEIC_SUFFIXES = {".heic", ".heif", ".avif"}
_ALLOWED_MIME = {"image/jpeg", "image/png", "image/webp"}

HEIC_HINT = (
    "iPhone 的 HEIC 照片暂不支持。请在手机「设置 → 相机 → 格式」里选「兼容性最佳」，"
    "或对照片截图后再上传；也可以改用安卓手机拍照上传。"
)


@dataclass
class ProcessedImage:
    jpeg: bytes
    thumb: bytes
    width: int
    height: int
    sha256: str
    fallback_original: bytes | None = None

    @property
    def mime(self) -> str:
        return "image/webp" if self.fallback_original else "image/jpeg"


def sniff_heic(data: bytes) -> bool:
    """靠文件头判断 HEIC/HEIF（不信扩展名，也不信浏览器给的 mime）。"""
    if len(data) < 12 or data[4:8] != b"ftyp":
        return False
    brand = data[8:12]
    return brand in _HEIC_BRANDS


def check_upload(data: bytes, filename: str | None, mime: str | None) -> None:
    if len(data) > MAX_UPLOAD_BYTES:
        raise ApiError(
            400,
            "MEDIA_TOO_LARGE",
            f"单张图片 {len(data) / 1024 / 1024:.1f}MB 超过 10MB 上限，请在手机相册里先压缩或裁切",
            "files",
        )
    suffix = Path(filename or "").suffix.lower()
    if suffix in _HEIC_SUFFIXES or sniff_heic(data):
        raise ApiError(400, "UNSUPPORTED_MIME", HEIC_HINT, "files")
    if not data:
        raise ApiError(400, "IMAGE_INVALID", "上传的文件是空的", "files")
    cloud = mime or ""
    if cloud and cloud not in _ALLOWED_MIME:
        raise ApiError(
            400,
            "UNSUPPORTED_MIME",
            f"只支持 JPEG / PNG / WebP 图片，收到 {cloud}",
            "files",
        )
    # mime 缺失（部分安卓浏览器）时放行，交给 Pillow 真正判断


def process_image(data: bytes, filename: str | None = None, mime: str | None = None) -> ProcessedImage:
    check_upload(data, filename, mime)
    try:
        with Image.open(io.BytesIO(data)) as opened:
            if opened.width * opened.height > MAX_IMAGE_PIXELS:
                raise ApiError(
                    400,
                    "MEDIA_TOO_LARGE",
                    f"图片像素 {opened.width}×{opened.height} 超过 4000 万像素上限，请先在手机相册里缩小",
                    "files",
                )
            opened.load()
            image = ImageOps.exif_transpose(opened) or opened
            if image.mode in ("RGBA", "LA", "P", "PA"):
                # 透明底铺白，否则 JPEG 会出现黑块
                rgba = image.convert("RGBA")
                background = Image.new("RGB", rgba.size, (255, 255, 255))
                background.paste(rgba, mask=rgba.split()[-1])
                image = background
            elif image.mode != "RGB":
                image = image.convert("RGB")
            else:
                image = image.copy()
    except Image.DecompressionBombError as exc:
        raise ApiError(400, "MEDIA_TOO_LARGE", "图片像素过大（疑似压缩炸弹），请缩小后再上传", "files") from exc
    except UnidentifiedImageError as exc:
        raise ApiError(400, "IMAGE_INVALID", "这个文件不是可识别的图片（JPEG/PNG/WebP）", "files") from exc
    except OSError as exc:
        raise ApiError(400, "IMAGE_INVALID", f"图片读取失败：{exc}", "files") from exc

    image = _resize_long_edge(image, LONG_EDGE)
    jpeg, fallback = _encode_with_ladder(image)
    thumb = _make_thumb(image)
    return ProcessedImage(
        jpeg=jpeg,
        thumb=thumb,
        width=image.width,
        height=image.height,
        sha256=hashlib.sha256(jpeg).hexdigest(),
        fallback_original=fallback,
    )


def _resize_long_edge(image: Image.Image, long_edge: int) -> Image.Image:
    longest = max(image.width, image.height)
    if longest <= long_edge:
        return image
    scale = long_edge / float(longest)
    size = (max(1, round(image.width * scale)), max(1, round(image.height * scale)))
    return image.resize(size, Image.LANCZOS)


def _sanitize(image: Image.Image) -> Image.Image:
    """剥离全部 EXIF / ICC / 文本块（D-056：手机照片带 GPS，公开仓库不能留）。"""
    clean = Image.new(image.mode, image.size)
    clean.putdata(list(image.getdata()))
    return clean


def _encode_with_ladder(image: Image.Image) -> tuple[bytes, bytes | None]:
    """按质量阶梯压到 < 500KB；阶梯到底还超就存原样（不报错）。"""
    clean = _sanitize(image)
    for quality in QUALITY_LADDER:
        buffer = io.BytesIO()
        clean.save(buffer, format="JPEG", quality=quality, optimize=True, progressive=True)
        data = buffer.getvalue()
        if len(data) <= TARGET_BYTES:
            return data, None
    # 极端情况：1600 长边 + q60 仍 > 500KB（噪点极多的照片）→ 再缩一次，仍不行就保原尺寸
    smaller = _resize_long_edge(clean, LONG_EDGE // 2)
    buffer = io.BytesIO()
    smaller.save(buffer, format="JPEG", quality=QUALITY_LADDER[-1], optimize=True, progressive=True)
    data = buffer.getvalue()
    if len(data) <= TARGET_BYTES:
        return data, None
    # 最后兜底：用阶梯最后一档的输出，宁可超 500KB 也要留住照片
    return _encode_once(clean, QUALITY_LADDER[-1]), None


def _encode_once(image: Image.Image, quality: int) -> bytes:
    buffer = io.BytesIO()
    image.save(buffer, format="JPEG", quality=quality, optimize=True, progressive=True)
    return buffer.getvalue()


def _make_thumb(image: Image.Image) -> bytes:
    thumb = image.copy()
    thumb.thumbnail((THUMB_EDGE, THUMB_EDGE), Image.LANCZOS)
    return _encode_once(thumb, THUMB_QUALITY)


def store_upload(processed: ProcessedImage, uploads_dir: Path) -> tuple[str, str, int]:
    """落盘到 uploads/<YYYYMM>/<uuid>.jpg + _thumb.jpg。

    返回 ``(rel_path, thumb_rel_path, bytes)``；rel_path 带 ``uploads/`` 前缀，
    与 docs/04 attachment.rel_path 注释、docs/03 报告页 ``images`` 示例一致。
    """
    from datetime import datetime  # 局部导入，避免与 timeutil 循环

    month = datetime.now().strftime("%Y%m")
    folder = uploads_dir / month
    folder.mkdir(parents=True, exist_ok=True)
    name = uuid.uuid4().hex
    rel_path = f"uploads/{month}/{name}.jpg"
    thumb_rel = f"uploads/{month}/{name}_thumb.jpg"
    (folder / f"{name}.jpg").write_bytes(processed.jpeg)
    (folder / f"{name}_thumb.jpg").write_bytes(processed.thumb)
    return rel_path, thumb_rel, len(processed.jpeg)


def uploads_abs(uploads_dir: Path, rel_path: str) -> Path:
    """把相对路径还原成绝对路径，并阻止 ../ 越界（兼容带/不带 uploads/ 前缀）。"""
    rel = rel_path.replace("\\", "/").lstrip("/")
    if rel.startswith("uploads/"):
        rel = rel[len("uploads/"):]
    candidate = (uploads_dir / rel).resolve()
    root = uploads_dir.resolve()
    if root != candidate and root not in candidate.parents:
        raise ApiError(404, "NOT_FOUND", "图片路径非法")
    return candidate


def uploads_total_bytes(uploads_dir: Path) -> int:
    """uploads/ 已占字节数（A5 配额检查用；按 jpg 计，站内只会写 jpg）。"""
    total = 0
    if not uploads_dir.is_dir():
        return 0
    for path in uploads_dir.rglob("*.jpg"):
        try:
            total += path.stat().st_size
        except OSError:
            continue
    return total
