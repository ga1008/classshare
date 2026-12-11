"""Compressed thumbnail / preview variants for student attachment images.

Variants are built lazily from the stored attachment, encoded as JPEG or
negotiated WebP and cached in the global content-addressed file store under a
hash derived from the *source* hash, so a screenshot that is uploaded twice
(draft → final submission, or the same file in two assignments) shares one
cached variant and nothing has to be tracked in the database.
"""

from __future__ import annotations

import hashlib
import io
import math
import os
import threading
from pathlib import Path

from PIL import Image, features

from .chat_image_derivatives import (
    ChatImageDerivativeError,
    _encode_jpeg,
    _flatten_for_jpeg,
    load_normalized_chat_image,
    run_chat_image_processing,
)
from .file_service import global_file_write_path, resolve_global_file_path
from .submission_file_alignment import _file_hash_sha256

VARIANT_MIME_TYPE = "image/jpeg"
VARIANT_CACHE_VERSION = "v1"
IMAGE_VARIANTS: dict[str, dict[str, object]] = {
    "thumb": {"max_size": (360, 360), "quality": 80},
    "preview": {"max_size": (1600, 1600), "quality": 86},
}

WEBP_SUPPORTED = bool(features.check("webp"))
WEBP_VARIANT_CACHE_VERSION = "webp-v1"
WEBP_IMAGE_VARIANTS: dict[str, dict[str, object]] = {
    "thumb": {"max_size": (360, 360), "quality": 80},
    "preview": {"max_size": (1280, 1280), "quality": 82},
}
VARIANT_MIME_TYPES: dict[str, str] = {
    "jpeg": "image/jpeg",
    "webp": "image/webp",
}
_LOSSLESS_SOURCE_FORMATS = frozenset({"PNG", "GIF", "BMP", "TIFF"})
_WEBP_LOSSLESS_MAX_BYTES: dict[str, int] = {
    "thumb": 96 * 1024,
    "preview": 600 * 1024,
}


def normalize_variant(value: str | None) -> str:
    variant = str(value or "thumb").strip().lower()
    return variant if variant in IMAGE_VARIANTS else "thumb"


def normalize_variant_format(value: str | None) -> str:
    fmt = str(value or "jpeg").strip().lower()
    if fmt == "webp" and WEBP_SUPPORTED:
        return "webp"
    return "jpeg"


def negotiate_variant_format(accept: str | None) -> str:
    """Negotiate ``webp`` vs ``jpeg`` strictly from an explicit ``Accept: image/webp`` token."""
    if os.getenv("IMAGE_VARIANT_FORMAT", "").strip().lower() == "jpeg" or not WEBP_SUPPORTED:
        return "jpeg"
    if not accept:
        return "jpeg"
    qualities: dict[str, float] = {}
    for raw_item in str(accept).split(","):
        item = raw_item.strip()
        if not item:
            continue
        parts = [part.strip() for part in item.split(";")]
        media = parts[0].lower()
        if media not in {"image/webp", "image/jpeg", "image/*", "*/*"}:
            continue
        quality = 1.0
        valid = True
        for param in parts[1:]:
            if "=" not in param:
                continue
            key, val = param.split("=", 1)
            if key.strip().lower() != "q":
                continue
            try:
                quality = float(val.strip())
            except ValueError:
                valid = False
                break
            if not math.isfinite(quality) or quality < 0.0 or quality > 1.0:
                valid = False
                break
        if valid:
            qualities[media] = max(quality, qualities.get(media, 0.0))
    webp = qualities.get("image/webp", 0.0)
    jpeg = qualities.get("image/jpeg", qualities.get("image/*", qualities.get("*/*", 0.0)))
    if webp > 0 and webp >= jpeg:
        return "webp"
    return "jpeg"


def variant_cache_hash(source_hash: str, variant: str, image_format: str = "jpeg") -> str:
    normalized_format = normalize_variant_format(image_format)
    version = WEBP_VARIANT_CACHE_VERSION if normalized_format == "webp" else VARIANT_CACHE_VERSION
    key = f"lanshare-image-variant:{version}:{normalize_variant(variant)}:{source_hash.lower()}"
    return hashlib.sha256(key.encode("utf-8")).hexdigest()


def _write_bytes_atomically(target: Path, binary: bytes) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    temp_path = target.with_name(f"{target.name}.tmp-{os.getpid()}-{threading.get_ident()}")
    try:
        temp_path.write_bytes(binary)
        if target.exists():
            temp_path.unlink(missing_ok=True)
        else:
            os.replace(temp_path, target)
    finally:
        temp_path.unlink(missing_ok=True)


def _source_image_format(source_path: Path) -> str:
    try:
        with Image.open(source_path) as probe:
            return str(probe.format or "").strip().upper()
    except OSError:
        return ""


def _prepare_for_webp(image: Image.Image) -> Image.Image:
    if image.mode in {"RGBA", "LA"} or (image.mode == "P" and "transparency" in image.info):
        return image if image.mode == "RGBA" else image.convert("RGBA")
    if image.mode != "RGB":
        return image.convert("RGB")
    return image


def _encode_webp(image: Image.Image, *, lossless: bool, quality: int, exact: bool = False) -> bytes:
    buffer = io.BytesIO()
    kwargs: dict[str, object] = {
        "format": "WEBP",
        "lossless": lossless,
        "quality": quality,
        "method": 4,
    }
    if lossless and exact:
        kwargs["exact"] = True
    image.save(buffer, **kwargs)
    return buffer.getvalue()


def _build_variant_bytes(source_path: Path, variant: str, image_format: str = "jpeg") -> bytes:
    normalized_variant = normalize_variant(variant)
    normalized_format = normalize_variant_format(image_format)
    if normalized_format == "jpeg":
        spec = IMAGE_VARIANTS[normalized_variant]
        source, _width, _height = load_normalized_chat_image(source_path)
        try:
            derivative = source.copy()
            resampling = getattr(Image, "Resampling", Image).LANCZOS
            derivative.thumbnail(tuple(spec["max_size"]), resampling)  # type: ignore[arg-type]
            derivative = _flatten_for_jpeg(derivative)
            return _encode_jpeg(derivative, quality=int(spec["quality"]))  # type: ignore[arg-type]
        finally:
            source.close()

    source_format = _source_image_format(source_path)
    spec = WEBP_IMAGE_VARIANTS[normalized_variant]
    source, _width, _height = load_normalized_chat_image(source_path)
    try:
        derivative = source.copy()
        resampling = getattr(Image, "Resampling", Image).LANCZOS
        derivative.thumbnail(tuple(spec["max_size"]), resampling)  # type: ignore[arg-type]
        derivative = _prepare_for_webp(derivative)
        if source_format in _LOSSLESS_SOURCE_FORMATS:
            binary = _encode_webp(derivative, lossless=True, quality=80, exact=True)
            if len(binary) > _WEBP_LOSSLESS_MAX_BYTES[normalized_variant]:
                lossy = _encode_webp(derivative, lossless=False, quality=90)
                if len(lossy) < len(binary) * 0.7:
                    return lossy
            return binary
        return _encode_webp(derivative, lossless=False, quality=int(spec["quality"]))  # type: ignore[arg-type]
    finally:
        source.close()


def _resolve_variant_sync(
    source_path: Path,
    source_hash: str,
    variant: str,
    image_format: str = "jpeg",
) -> Path | None:
    normalized_variant = normalize_variant(variant)
    normalized_format = normalize_variant_format(image_format)
    digest = str(source_hash or "").strip().lower()
    if len(digest) != 64:
        digest = _file_hash_sha256(source_path)
    cache_hash = variant_cache_hash(digest, normalized_variant, normalized_format)
    cached = resolve_global_file_path(cache_hash)
    if cached is not None:
        return cached
    try:
        binary = _build_variant_bytes(source_path, normalized_variant, normalized_format)
    except ChatImageDerivativeError:
        return None
    except (OSError, ValueError):
        return None
    target = global_file_write_path(cache_hash)
    _write_bytes_atomically(target, binary)
    return target


async def resolve_submission_image_variant(
    source_path: Path,
    source_hash: str,
    variant: str,
    image_format: str = "jpeg",
) -> Path | None:
    """Return the cached variant path, building it on first use.

    ``None`` means the source could not be decoded (corrupt, unsupported or
    oversized image) and the caller should fall back to the original file.
    """
    if not source_path or not Path(source_path).is_file():
        return None
    return await run_chat_image_processing(
        _resolve_variant_sync,
        Path(source_path),
        source_hash,
        variant,
        image_format,
    )


def build_variant_bytes_for_tests(binary: bytes, variant: str = "thumb") -> bytes:
    """Small helper used by tests to exercise the encoder without touching disk."""
    spec = IMAGE_VARIANTS[normalize_variant(variant)]
    with Image.open(io.BytesIO(binary)) as image:
        derivative = image.copy()
    resampling = getattr(Image, "Resampling", Image).LANCZOS
    derivative.thumbnail(tuple(spec["max_size"]), resampling)  # type: ignore[arg-type]
    return _encode_jpeg(_flatten_for_jpeg(derivative), quality=int(spec["quality"]))  # type: ignore[arg-type]
