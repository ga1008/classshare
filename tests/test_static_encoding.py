import tempfile
import unittest
from pathlib import Path

from classroom_app.services.static_encoding import accepted_encodings, select_precompressed


class StaticEncodingTests(unittest.TestCase):
    def test_static_mount_and_middleware_negotiate_the_same_representation(self):
        import gzip
        from fastapi import FastAPI
        from starlette.testclient import TestClient
        from classroom_app.app import CacheControlStaticFiles, StreamingAwareGZipMiddleware

        body = self.asset.read_bytes()
        (self.root / "a.js.gz").write_bytes(gzip.compress(body))
        (self.root / "a.js.br").unlink()
        app = FastAPI()
        app.mount("/static", CacheControlStaticFiles(directory=self.root))
        app.add_middleware(StreamingAwareGZipMiddleware, minimum_size=128)
        with TestClient(app) as client:
            for preferences, encoding, status in [
                ("gzip;q=0, identity;q=1", None, 200),
                ("identity;q=1, gzip;q=0.2", None, 200),
                ("*;q=1, identity;q=0", "gzip", 200),
                ("*;q=0", None, 406),
            ]:
                response = client.get("/static/a.js", headers={"Accept-Encoding": preferences})
                self.assertEqual((response.status_code, response.headers.get("content-encoding")), (status, encoding))
                self.assertIn("Accept-Encoding", response.headers["vary"])
                if status == 200:
                    self.assertEqual(body, response.content)
            partial = client.get("/static/a.js", headers={"Range": "bytes=0-9", "Accept-Encoding": "gzip"})
            self.assertEqual((206, body[:10]), (partial.status_code, partial.content))
            self.assertNotIn("content-encoding", partial.headers)
            identity = client.get("/static/a.js", headers={"Accept-Encoding": "identity"})
            changed = client.get("/static/a.js", headers={
                "Accept-Encoding": "gzip", "If-None-Match": identity.headers["etag"],
                "If-Modified-Since": identity.headers["last-modified"],
            })
            self.assertEqual((200, body), (changed.status_code, changed.content))
            self.assertNotEqual(identity.headers["etag"], changed.headers["etag"])
            exists = client.get("/static/a.js", headers={"Accept-Encoding": "gzip", "If-None-Match": "*"})
            self.assertEqual((304, b""), (exists.status_code, exists.content))
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.asset = self.root / "a.js"
        self.asset.write_bytes(b"console.log('hello');\n" * 50)
        (self.root / "a.js.br").write_bytes(b"br-small")
        (self.root / "a.js.gz").write_bytes(b"gz-slightly-larger")

    def test_prefers_br_over_gzip_when_both_accepted(self):
        selected = select_precompressed(
            str(self.asset), self.asset.stat().st_size, "gzip, deflate, br"
        )
        self.assertIsNotNone(selected)
        enc, path, stat_result = selected
        self.assertEqual("br", enc)
        self.assertEqual(str(self.root / "a.js.br"), path)
        self.assertEqual(len(b"br-small"), stat_result.st_size)

    def test_q_zero_excludes_br_and_falls_back_to_gzip(self):
        selected = select_precompressed(
            str(self.asset), self.asset.stat().st_size, "br;q=0, gzip"
        )
        self.assertIsNotNone(selected)
        enc, path, _ = selected
        self.assertEqual("gzip", enc)
        self.assertEqual(str(self.root / "a.js.gz"), path)

    def test_invalid_q_is_treated_as_zero(self):
        parsed = accepted_encodings("br;q=invalid, gzip;q=0.8, deflate;q=1.5")
        self.assertEqual(0.0, parsed["br"])
        self.assertEqual(0.8, parsed["gzip"])
        self.assertEqual(0.0, parsed["deflate"])
        selected = select_precompressed(
            str(self.asset), self.asset.stat().st_size, "br;q=invalid, gzip;q=0.8"
        )
        self.assertIsNotNone(selected)
        self.assertEqual("gzip", selected[0])

    def test_skips_sidecars_that_are_not_smaller_than_original(self):
        big_sidecar = b"x" * (self.asset.stat().st_size + 10)
        (self.root / "a.js.br").write_bytes(big_sidecar)
        (self.root / "a.js.gz").write_bytes(big_sidecar)
        self.assertIsNone(
            select_precompressed(str(self.asset), self.asset.stat().st_size, "br, gzip")
        )

    def test_missing_header_or_identity_returns_none(self):
        self.assertIsNone(
            select_precompressed(str(self.asset), self.asset.stat().st_size, "")
        )
        self.assertIsNone(
            select_precompressed(str(self.asset), self.asset.stat().st_size, "identity")
        )


if __name__ == "__main__":
    unittest.main()
