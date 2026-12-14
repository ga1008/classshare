import hashlib
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlite_database_fixture import isolated_sqlite_database
from tools.software_library_probe import seed

from classroom_app import config
from classroom_app.database import get_db_connection
from classroom_app.dependencies import get_current_user
from classroom_app.routers import software_tools
from classroom_app.services import download_policy, file_service, software_library, software_uploads

BASE = "/api/software-tools"
FILE = b"synthetic classroom package; never executed"
META = dict(name="合成工具", platform="Windows", version="1.0", introduction="测试 <script>hidden()</script>", instructions="示例")


class Library(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.enterClassContext(isolated_sqlite_database())
        with get_db_connection() as conn:
            seed(conn)

    def setUp(self):
        self.box = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(file_service, "GLOBAL_FILES_DIR", self.box / "files"))
        self.enterContext(patch.object(file_service, "GLOBAL_FILES_LEGACY_DIRS", ()))
        self.enterContext(patch.object(config, "CHUNKED_UPLOADS_DIR", self.box / "stage"))
        self.enterContext(patch.object(software_uploads, "CHUNK", 24))
        self.user()
        with get_db_connection() as conn:
            for table in ("software_tool_classes", "software_tools", "software_uploads", "teacher_organization_memberships"):
                conn.execute("DELETE FROM " + table)
        app = FastAPI()
        app.include_router(software_tools.router)
        app.dependency_overrides[get_current_user] = lambda: self.actor
        self.client = self.enterContext(TestClient(app))

    def user(self, identity=101, role="teacher"):
        self.actor = {"role": role, "id": identity, "name": f"合成{identity}"}

    def call(self, method, path="", expected=200, **kw):
        response = self.client.request(method, BASE + path, **kw)
        self.assertEqual(response.status_code, expected, response.text[:400] if response.status_code != expected else path)
        return response

    def prepare(self, file=FILE, **kw):
        nonce = self.call("GET", "/challenge").json()["challenge"]
        return dict(filename="示例工具.zip", size=len(file), digest=hashlib.sha256(file).hexdigest(),
                    challenge=nonce, proof=hashlib.sha256(nonce.encode() + file).hexdigest()) | kw

    def staged(self, file=FILE):
        result = self.call("POST", "/prepare", json=self.prepare(file)).json()
        path = "/uploads/" + result["upload_id"]
        for offset in range(result["received"], len(file), result["chunk_size"]):
            self.part(path, offset, file[offset:offset + result["chunk_size"]])
        return self.call("POST", path + "/complete").json()["upload_id"]

    def part(self, path, offset, block, expected=200):
        self.call("PUT", path + "?offset=" + str(offset), expected, content=block,
                  headers={"Content-Type": "application/octet-stream"})

    def publish(self, ticket=None, **extra):
        body = dict(META, upload_id=ticket or self.staged()) | extra
        return "/" + self.call("POST", json=body).json()["id"]

    def test_visibility_matrix_and_revocation(self):
        path = self.publish()
        with get_db_connection() as conn:
            orgs = {v[0]: k for k, v in software_library.organizations(conn, 101).items()}
        for rev, (level, allowed) in enumerate([("class", [1, 3]), ("department", [1, 2]), ("college", [1, 2, 3]),
                                                 ("school", [1, 2, 3, 4]), ("public", [1, 2, 3, 4, 5]), ("private", [])], 1):
            self.user()
            self.call("PATCH", path, json=dict(META, revision=rev, scope_level=level, organization=orgs.get(level, ""),
                                               class_ids=[1, 3] if level == "class" else []))
            for person in range(1, 6):
                self.user(person, "student")
                visible = person in allowed
                with self.subTest(person=person, scope=level):
                    self.assertEqual(len(self.call("GET").json()["items"]), int(visible))
                    self.call("GET", path, 200 if visible else 404)
                    self.call("HEAD", path + "/download", 200 if visible else 404)
                    self.call("GET", path + "/download", 206 if visible else 404, headers={"Range": "bytes=0-1"})
        self.call("GET", "/challenge", 403)
        self.call("POST", expected=403, json=dict(META, upload_id=path[1:]))
        self.call("DELETE", path + "?revision=7", 403)
        self.user()
        self.call("PATCH", path, 409, json=dict(META, revision=1))
        self.call("DELETE", path + "?revision=1", 409)
        self.call("PATCH", path, 403, json=dict(META, revision=7, scope_level="class", class_ids=[5]))
        self.call("PATCH", path, 403, json=dict(META, revision=7, scope_level="school", organization="forged"))
        self.call("PATCH", path, 422, json=dict(META, revision=7, scope_level="class"))
        self.call("PATCH", path, 422, json=dict(META, revision=7, teacher_id=102))

    def test_distinct_owners_instant_copy_and_source_removal(self):
        original = self.publish(scope_level="public")
        self.assertEqual(self.publish(original[1:], scope_level="public"), original)
        self.call("POST", expected=409, json=dict(META, upload_id=original[1:]))
        self.assertEqual(self.call("POST", "/prepare", json=self.prepare()).json()["existing_id"], original[1:])
        self.user(102)
        ticket = self.call("POST", "/prepare", json=self.prepare()).json()
        self.assertTrue(ticket["reused"] and ticket["ready"])
        self.assertEqual(ticket["template"], META)
        duplicate = self.publish(ticket["upload_id"], name="另一份")
        self.assertNotEqual(duplicate, original)
        self.assertEqual(len(self.call("GET", "?mine=1").json()["items"]), 1)
        self.call("PATCH", original, 404, json=dict(META, revision=1))
        self.call("DELETE", original + "?revision=1", 404)
        self.user()
        self.call("GET", duplicate, 404)
        self.call("DELETE", original + "?revision=1")
        self.user(102)
        self.assertEqual(self.call("GET", duplicate + "/download").content, FILE)
        with get_db_connection() as conn:
            self.assertEqual(file_service.count_global_file_references(conn, hashlib.sha256(FILE).hexdigest()), 1)
        self.assertEqual(len([p for p in self.box.rglob("*") if p.is_file()]), 1)

    def test_private_proof_collision_and_ticket_theft(self):
        path = self.publish()
        request = self.prepare()
        self.user(102)
        self.call("POST", "/prepare", 409, json=request)
        bad = self.call("POST", "/prepare", json=self.prepare(proof="0"*64)).json()
        self.assertFalse(bad["ready"])
        self.assertIsNone(bad["template"])
        self.call("POST", expected=409, json=dict(META, upload_id=bad["upload_id"]))
        self.call("GET", path + "/download", 404)
        self.user(103)
        self.part("/uploads/" + bad["upload_id"], 0, FILE[:24], 404)
        self.call("DELETE", "/uploads/" + bad["upload_id"], 404)
        self.user(102)
        verified = self.call("POST", "/prepare", json=self.prepare()).json()
        self.assertTrue(verified["ready"])
        self.assertIsNone(verified["template"])
        self.user(103)
        self.call("POST", expected=409, json=dict(META, upload_id=verified["upload_id"]))

    def test_retry_corrupt_recovery_stale_and_cancel(self):
        for filename in ("../bad.zip", "tool.html", "bad.exe\n.zip", "NUL.exe", "demo\u202e.zip"):
            self.call("POST", "/prepare", 422, json=self.prepare(filename=filename))
        ticket = self.call("POST", "/prepare", json=self.prepare()).json()
        path = "/uploads/" + ticket["upload_id"]
        with patch.object(software_tools, "_PART_SLOTS") as slots:
            slots.acquire.return_value = False
            self.part(path, 0, FILE[:24], 429)
        self.part(path, 0, b"bad", 422)
        self.part(path, 0, b"1" * 25, 413)
        self.part(path, 0, b"X" * 24)
        self.part(path, 0, FILE[:24], 409)
        self.call("POST", path + "/complete", 409)
        self.assertEqual(self.call("POST", "/prepare", json=self.prepare()).json()["received"], 24)
        self.part(path, 24, FILE[24:])
        self.call("POST", path + "/complete", 422)
        self.assertFalse(file_service.resolve_global_file_path(hashlib.sha256(FILE).hexdigest()))
        self.assertEqual(self.staged(), ticket["upload_id"])
        self.call("DELETE", path)
        self.call("POST", expected=409, json=dict(META, upload_id=ticket["upload_id"]))
        payload = self.prepare(b"Z"*26)
        key = self.call("POST", "/prepare", json=payload).json()["upload_id"]
        self.part("/uploads/" + key, 0, b"Z"*24)
        with get_db_connection() as conn:
            conn.execute("UPDATE software_uploads SET expires=0")
        software_uploads.expire()
        self.assertFalse(software_uploads._stage(key).exists())

    def test_org_revocation_and_download_contract(self):
        with get_db_connection() as conn:
            conn.execute("""INSERT INTO teacher_organization_memberships(teacher_id,school_code,school_name)
                         VALUES(101,'remote','另一所学校'),(101,'local','本校')""")
            key = next(k for k,v in software_library.organizations(conn,101).items() if v[1]["school_code"] == "remote")
        path = self.publish(scope_level="school", organization=key)
        self.user(103)
        self.call("GET", path)
        self.user(5, "student")
        meta = self.call("GET", path).json()
        self.assertNotIn("teacher_id", meta)
        self.assertNotIn("class_ids", meta)
        self.assertNotIn("organization", meta)
        response = self.call("GET", path + "/download", 206, headers={"Range": "bytes=3-11"})
        self.assertEqual(response.content, FILE[3:12])
        self.assertIn("attachment", response.headers["Content-Disposition"])
        self.assertEqual(response.headers["etag"].strip('"'), meta["file_hash"])
        self.call("GET", path + "/download", 416, headers={"Range": "bytes=0-2,5-8"})
        with patch.multiple(download_policy, CLASSROOM_DOWNLOAD_LIMIT_ACTIVE=True, CLASSROOM_DOWNLOAD_MAX_SIZE_BYTES=1):
            self.assertFalse(self.call("GET", path).json()["download_allowed"])
            self.call("GET", path + "/download", 403)
        self.user()
        with get_db_connection() as conn:
            conn.execute("UPDATE teacher_organization_memberships SET is_active=0 WHERE school_code='remote'")
        self.call("PATCH", path, 403, json=dict(META, revision=1, scope_level="school", organization=key))

    def test_publish_race_search_and_html(self):
        ticket = self.staged()
        with ThreadPoolExecutor(max_workers=5) as pool:
            paths = list(pool.map(lambda _: self.publish(ticket, scope_level="public"), range(8)))
        self.assertEqual(len(set(paths)), 1)
        self.assertEqual(len(self.call("GET", "?q=合成&platform=Windows").json()["items"]), 1)
        self.assertFalse(self.call("GET", "?q=%25").json()["items"])
        self.assertFalse(self.call("GET", "?platform=Linux").json()["items"])
        for url in ["", "?mode=new", "?tool=" + ticket, "?mode=edit&tool=" + ticket]:
            response = self.client.get("/manage/library/tools" + url)
            self.assertEqual(response.status_code, 200)
            self.assertNotIn("<script>hidden()", response.text)
        self.user(1, "student")
        for url in ["/tools", "/tools?tool=" + ticket]:
            response = self.client.get(url)
            self.assertEqual(response.status_code, 200)
            self.assertNotIn('id="sw-remove"', response.text)
            self.assertNotIn("上传工具", response.text)
        self.assertEqual(self.client.get("/tools?mode=new").status_code, 403)
        self.assertEqual(self.client.get("/manage/library/tools").status_code, 403)

    def test_archiving_class_and_student_transfer_revoke_old_link(self):
        path = self.publish(scope_level="class", class_ids=[1])
        self.user(1, "student")
        self.call("GET", path)
        try:
            with get_db_connection() as c:
                c.execute("UPDATE students SET class_id=2 WHERE id=1")
            self.call("GET", path + "/download", 404)
            with get_db_connection() as c:
                c.execute("UPDATE students SET class_id=1 WHERE id=1")
                c.execute("UPDATE classes SET archived_at='2026-12-14' WHERE id=1")
            self.call("GET", path, 404)
            self.user()
            self.call("PATCH", path, 403, json=dict(META, revision=1, scope_level="class", class_ids=[1]))
            self.call("PATCH", path, json=dict(META, revision=1, scope_level="private"))
        finally:
            with get_db_connection() as c:
                c.execute("UPDATE students SET class_id=1 WHERE id=1")
                c.execute("UPDATE classes SET archived_at=NULL WHERE id=1")

    def test_simultaneous_first_uploads_and_unavailable_source(self):
        tickets = {}
        for teacher in (101, 102):
            self.user(teacher)
            ticket = self.call("POST", "/prepare", json=self.prepare()).json()["upload_id"]
            tickets[teacher] = ticket
            self.part("/uploads/" + ticket, 0, FILE[:24])
            self.part("/uploads/" + ticket, 24, FILE[24:])
        with ThreadPoolExecutor(max_workers=2) as pool:
            responses = list(pool.map(lambda uid: software_uploads.complete(uid, tickets[uid]), tickets))
        self.assertTrue(all(r["ready"] for r in responses))
        for teacher, ticket in tickets.items():
            self.user(teacher)
            path = self.publish(ticket)
        self.assertEqual(len([p for p in self.box.rglob("*") if p.is_file()]), 1)
        source = file_service.resolve_global_file_path(hashlib.sha256(FILE).hexdigest())
        source.write_bytes(b"truncated")
        self.call("GET", path + "/download", 410)
        self.user(103)
        self.assertFalse(self.call("POST", "/prepare", json=self.prepare()).json()["ready"])

    def test_paging_filters_before_limit_and_public_requires_login(self):
        with TestClient(FastAPI()) as anon:
            anon.app.include_router(software_tools.router)
            self.assertEqual(anon.get(BASE).status_code, 401)
        for n in range(14):
            self.publish(self.staged(file=f"sample-{n}".encode()), scope_level="public" if n < 13 else "private",
                         name=f"工具 {n}")
        self.user(1, "student")
        first = self.call("GET").json()
        second = self.call("GET", "?page=2").json()
        self.assertTrue(first["more"])
        self.assertFalse(second["more"])
        self.assertEqual(len({r["id"] for r in first["items"] + second["items"]}), 13)
        self.assertFalse(self.call("GET", "?q=工具 13").json()["items"])
