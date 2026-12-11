"""Negotiated WebP submission image variant tests (WP-06)."""
from __future__ import annotations

import asyncio
import hashlib
import os
import random
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi import Request
from PIL import Image

from classroom_app.routers import files as files_router
from classroom_app.routers.homework_parts import drafts as drafts_router
from classroom_app.services import file_service, submission_image_variants as variants


def _make_request(path: str, accept: str | None = None) -> Request:
    headers = []
    if accept is not None:
        headers.append((b"accept", accept.encode("latin-1")))
    return Request({"type": "http", "method": "GET", "path": path, "headers": headers})


class _DummyRowConn:
    def __init__(self, row: dict) -> None:
        self._row = row

    def execute(self, *_args, **_kwargs):
        row = self._row

        class _Cursor:
            def fetchone(self):
                return row

        return _Cursor()

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return False


class SubmissionImageVariantsWebpTests(unittest.TestCase):
    def test_negotiate_variant_format_accept_headers_and_env_override(self):
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("IMAGE_VARIANT_FORMAT", None)
            self.assertEqual(
                variants.negotiate_variant_format("image/avif,image/webp,image/apng,*/*;q=0.8"),
                "webp" if variants.WEBP_SUPPORTED else "jpeg",
            )
            self.assertEqual(
                variants.negotiate_variant_format("image/webp;q=0.5"),
                "webp" if variants.WEBP_SUPPORTED else "jpeg",
            )
            self.assertEqual(variants.negotiate_variant_format("image/webp;q=0"), "jpeg")
            self.assertEqual(variants.negotiate_variant_format("image/webp;q=0.0"), "jpeg")
            self.assertEqual(variants.negotiate_variant_format("image/webp;q=invalid"), "jpeg")
            self.assertEqual(variants.negotiate_variant_format("image/webp;q=0.4, image/jpeg"), "jpeg")
            self.assertEqual(variants.negotiate_variant_format("image/webp;q=0.4, image/*;q=0.9"), "jpeg")
            self.assertEqual(variants.negotiate_variant_format("image/png, */*;q=0.8"), "jpeg")
            self.assertEqual(variants.negotiate_variant_format(""), "jpeg")
            self.assertEqual(variants.negotiate_variant_format(None), "jpeg")

        with patch.dict(os.environ, {"IMAGE_VARIANT_FORMAT": "jpeg"}):
            self.assertEqual(variants.negotiate_variant_format("image/webp"), "jpeg")

    def test_jpeg_cache_hash_remains_backwards_compatible_and_isolated_from_webp(self):
        digest = "a" * 64
        expected_legacy = hashlib.sha256(f"lanshare-image-variant:v1:thumb:{digest}".encode("utf-8")).hexdigest()
        self.assertEqual(variants.variant_cache_hash(digest, "thumb"), expected_legacy)
        self.assertEqual(variants.variant_cache_hash(digest, "thumb", "jpeg"), expected_legacy)
        if variants.WEBP_SUPPORTED:
            webp_hash = variants.variant_cache_hash(digest, "thumb", "webp")
            expected_webp = hashlib.sha256(
                f"lanshare-image-variant:webp-v1:thumb:{digest}".encode("utf-8")
            ).hexdigest()
            self.assertEqual(webp_hash, expected_webp)
            self.assertNotEqual(webp_hash, expected_legacy)

    @unittest.skipUnless(variants.WEBP_SUPPORTED, "Pillow build lacks WebP encoder")
    def test_rgba_png_preserves_exact_pixels_including_alpha_zero_rgb(self):
        with tempfile.TemporaryDirectory(prefix="lanshare-webp-exact-") as tmp:
            root = Path(tmp)
            source = root / "ui.png"
            img = Image.new("RGBA", (64, 64), (10, 20, 30, 255))
            # Embed semi-transparent pixels and hidden non-zero RGB behind alpha=0.
            for x in range(16):
                for y in range(16):
                    img.putpixel((x, y), (123, 45, 67, 0))
            for x in range(16, 32):
                for y in range(16):
                    img.putpixel((x, y), (200, 150, 100, 128))
            img.save(source, format="PNG")
            expected_bytes = img.tobytes()

            with patch.object(file_service, "GLOBAL_FILES_DIR", root / "global"), \
                 patch.object(file_service, "GLOBAL_FILES_LEGACY_DIRS", ()):
                webp_path = asyncio.run(
                    variants.resolve_submission_image_variant(source, "", "thumb", image_format="webp")
                )
                jpeg_path = asyncio.run(
                    variants.resolve_submission_image_variant(source, "", "thumb", image_format="jpeg")
                )
                self.assertIsNotNone(webp_path)
                self.assertIsNotNone(jpeg_path)
                self.assertNotEqual(webp_path, jpeg_path)
                with Image.open(webp_path) as decoded:
                    self.assertEqual(decoded.format, "WEBP")
                    self.assertEqual(decoded.mode, "RGBA")
                    self.assertEqual(decoded.size, (64, 64))
                    self.assertEqual(decoded.tobytes(), expected_bytes)

    @unittest.skipUnless(variants.WEBP_SUPPORTED, "Pillow build lacks WebP encoder")
    def test_noisy_png_exceeding_lossless_cap_falls_back_to_lossy_webp(self):
        with tempfile.TemporaryDirectory(prefix="lanshare-webp-cap-") as tmp:
            root = Path(tmp)
            source = root / "noisy.png"
            rng = random.Random(42)
            raw = bytes(rng.getrandbits(8) for _ in range(360 * 360 * 3))
            img = Image.frombytes("RGB", (360, 360), raw)
            img.save(source, format="PNG")
            lossless_bytes = variants._encode_webp(img, lossless=True, quality=80, exact=True)
            self.assertGreater(len(lossless_bytes), variants._WEBP_LOSSLESS_MAX_BYTES["thumb"])

            with patch.object(file_service, "GLOBAL_FILES_DIR", root / "global"), \
                 patch.object(file_service, "GLOBAL_FILES_LEGACY_DIRS", ()):
                out = asyncio.run(
                    variants.resolve_submission_image_variant(source, "", "thumb", image_format="webp")
                )
                self.assertIsNotNone(out)
                self.assertLess(out.stat().st_size, int(len(lossless_bytes) * 0.7))
                with Image.open(out) as decoded:
                    self.assertEqual(decoded.format, "WEBP")

    @unittest.skipUnless(variants.WEBP_SUPPORTED, "Pillow build lacks WebP encoder")
    def test_jpeg_photo_encodes_as_lossy_webp_smaller_than_source(self):
        with tempfile.TemporaryDirectory(prefix="lanshare-webp-photo-") as tmp:
            root = Path(tmp)
            source = root / "photo.jpg"
            img = Image.new("RGB", (1600, 1200))
            pixels = img.load()
            for y in range(1200):
                for x in range(1600):
                    pixels[x, y] = ((x * 255) // 1600, (y * 255) // 1200, ((x + y) * 127) // 2800)
            img.save(source, format="JPEG", quality=95)

            with patch.object(file_service, "GLOBAL_FILES_DIR", root / "global"), \
                 patch.object(file_service, "GLOBAL_FILES_LEGACY_DIRS", ()):
                preview = asyncio.run(
                    variants.resolve_submission_image_variant(source, "", "preview", image_format="webp")
                )
                self.assertIsNotNone(preview)
                self.assertLess(preview.stat().st_size, source.stat().st_size)
                with Image.open(preview) as decoded:
                    self.assertEqual(decoded.format, "WEBP")
                    self.assertLessEqual(max(decoded.size), 1280)
                cached = asyncio.run(
                    variants.resolve_submission_image_variant(source, "", "preview", image_format="webp")
                )
                self.assertEqual(preview, cached)

    @unittest.skipUnless(variants.WEBP_SUPPORTED, "Pillow build lacks WebP encoder")
    def test_submission_and_draft_image_routes_negotiate_webp_and_vary_accept(self):
        with tempfile.TemporaryDirectory(prefix="lanshare-webp-routes-") as tmp:
            root = Path(tmp)
            source = root / "shot.png"
            Image.new("RGBA", (300, 200), (20, 120, 220, 255)).save(source, format="PNG")
            broken = root / "broken.png"
            broken.write_bytes(b"corrupt")

            file_info = {
                "id": 1,
                "stored_path": str(source),
                "relative_path": "shot.png",
                "original_filename": "shot.png",
                "mime_type": "image/png",
                "file_hash": "",
                "kind": "file",
            }
            user = {"role": "student", "id": 7}

            with patch.object(file_service, "GLOBAL_FILES_DIR", root / "global"), \
                 patch.object(file_service, "GLOBAL_FILES_LEGACY_DIRS", ()), \
                 patch.object(files_router, "get_db_connection", return_value=_DummyRowConn(file_info)), \
                 patch.object(files_router, "ensure_submission_file_access", return_value=file_info), \
                 patch.object(files_router, "_resolve_file_path", return_value=str(source)):
                resp_webp = asyncio.run(
                    files_router.get_submission_file_image(
                        1, variant="thumb", request=_make_request("/submission-files/1/image", "image/webp,*/*;q=0.8"), user=user
                    )
                )
                self.assertEqual(resp_webp.media_type, "image/webp")
                self.assertEqual(resp_webp.headers["vary"], "Accept")

                resp_jpeg = asyncio.run(
                    files_router.get_submission_file_image(
                        1, variant="thumb", request=_make_request("/submission-files/1/image", "image/jpeg"), user=user
                    )
                )
                self.assertEqual(resp_jpeg.media_type, "image/jpeg")
                self.assertEqual(resp_jpeg.headers["vary"], "Accept")

            broken_info = {**file_info, "stored_path": str(broken), "original_filename": "broken.png", "relative_path": "broken.png"}
            with patch.object(file_service, "GLOBAL_FILES_DIR", root / "global"), \
                 patch.object(file_service, "GLOBAL_FILES_LEGACY_DIRS", ()), \
                 patch.object(files_router, "get_db_connection", return_value=_DummyRowConn(broken_info)), \
                 patch.object(files_router, "ensure_submission_file_access", return_value=broken_info), \
                 patch.object(files_router, "_resolve_file_path", return_value=str(broken)):
                resp_fallback = asyncio.run(
                    files_router.get_submission_file_image(
                        1, variant="thumb", request=_make_request("/submission-files/1/image", "image/webp"), user=user
                    )
                )
                self.assertEqual(resp_fallback.media_type, "image/png")
                self.assertEqual(resp_fallback.headers["vary"], "Accept")

            with patch.object(file_service, "GLOBAL_FILES_DIR", root / "global"), \
                 patch.object(file_service, "GLOBAL_FILES_LEGACY_DIRS", ()), \
                 patch.object(drafts_router, "get_db_connection", return_value=_DummyRowConn(file_info)), \
                 patch.object(drafts_router, "resolve_submission_file_path", return_value=str(source)):
                draft_webp = asyncio.run(
                    drafts_router.get_assignment_draft_file_image(
                        "hw-1", 1, variant="thumb", request=_make_request("/assignments/hw-1/draft-files/1/image", "image/webp"), user=user
                    )
                )
                self.assertEqual(draft_webp.media_type, "image/webp")
                self.assertEqual(draft_webp.headers["vary"], "Accept")

                draft_jpeg = asyncio.run(
                    drafts_router.get_assignment_draft_file_image(
                        "hw-1", 1, variant="thumb", request=_make_request("/assignments/hw-1/draft-files/1/image", "image/png"), user=user
                    )
                )
                self.assertEqual(draft_jpeg.media_type, "image/jpeg")
                self.assertEqual(draft_jpeg.headers["vary"], "Accept")


if __name__ == "__main__":
    unittest.main()
