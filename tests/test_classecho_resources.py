"""ClassEcho M4 on the complete synthetic schema including the tool library."""

import os
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlite_database_fixture import isolated_sqlite_database

from classroom_app.database import get_db_connection
from classroom_app.routers import classecho
from classroom_app.services import file_service
from tools.classecho_lab import resource_fixture as lab

DATA = b"synthetic-only"


class Resources(unittest.TestCase):
    def setUp(self):
        from classroom_app import config, dependencies

        self.enterContext(patch.object(dependencies, "active_sessions", {}))
        from classroom_app.services import assignment_student_window_service

        self.enterContext(patch.object(config, "SECRET_KEY", "test-resources"))
        self.enterContext(
            patch.object(assignment_student_window_service, "_SCHEMA_READY", False)
        )
        self.enterContext(isolated_sqlite_database())
        box = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(file_service, "GLOBAL_FILES_DIR", box))
        self.enterContext(patch.object(file_service, "GLOBAL_FILES_LEGACY_DIRS", ()))
        self.enterContext(patch.dict(os.environ, lab.FLAGS))
        app = FastAPI()
        app.include_router(classecho.router)
        self.client = self.enterContext(TestClient(app, base_url=lab.ORIGIN))
        with get_db_connection() as c:
            self.people = lab.seed(c, DATA)
        self.run = lab.classroom(self.client, self.people)
        self.nodes = {}
        for i in range(6):
            self.nodes[i] = self.pulse(i)["node"]

    def call(self, i, endpoint, status=200, **kw):
        r = self.client.post(
            lab.BASE + endpoint, headers=lab.headers(self.people[i][0]), json=kw
        )
        self.assertEqual(r.status_code, status, (endpoint, r.text[:240]))
        return r.json()

    def pulse(self, i, g=None, **kw):
        return self.call(
            i,
            "runs/" + self.run + "/lan/pulse",
            node=self.nodes.get(i),
            pin=str(i) * 64,
            version=2,
            epoch=1,
            address="127.0.0.1",
            port=18000 + i,
            resource_client=True,
            resource_grant=g,
            **kw,
        )

    def reserve(self, i, purpose="save"):
        r = lab.intent(self.client, self.people[i][1], purpose)
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()["intent"]

    def grant(self, i, status=200, **kw):
        return self.call(
            i,
            "resource-grants",
            status,
            run_id=self.run,
            version=2,
            epoch=1,
            node=self.nodes[i],
            **kw,
        )

    def act(self, i, g, op, status=200, **kw):
        return self.call(i, "resource-actions", status, grant_id=g, action=op, **kw)

    def test_grant_source_and_recheck(self):
        nonce = self.reserve(1)
        self.grant(2, 403, intent=nonce)
        with ThreadPoolExecutor(2) as pool:

            def consume(_):
                return self.client.post(
                    lab.BASE + "resource-grants",
                    headers=lab.headers(self.people[1][0]),
                    json={
                        "run_id": self.run,
                        "epoch": 1,
                        "version": 2,
                        "node": self.nodes[1],
                        "intent": nonce,
                    },
                )

            results = sorted(pool.map(consume, range(2)), key=lambda r: r.status_code)
        self.assertEqual([r.status_code for r in results], [200, 410])
        grant = results[0].json()
        key = grant["grant_id"]

        def stream(i=1, method="GET", **extra):
            return self.client.request(
                method,
                lab.BASE + "resource-stream/" + key,
                headers=lab.headers(self.people[i][0]) | extra,
            )

        self.assertEqual(stream().status_code, 403)
        self.act(1, key, "origin")
        self.assertEqual(stream(2).status_code, 403)
        g2 = self.grant(2, intent=self.reserve(2))
        self.act(2, g2["grant_id"], "origin", 429)
        tag = '"' + grant["digest"] + '"'
        self.assertEqual(stream(method="HEAD").headers["etag"], tag)
        for val in ["bytes=0-1,2-3", "bytes=-0", "bytes=500-", "bytes=-", "bytes=5-1"]:
            self.assertEqual(stream(Range=val).status_code, 416)
        self.assertEqual(
            stream(Range="bytes=0-", **{"If-Range": "v0"}).status_code, 412
        )
        for val, data in [
            ("bytes=1-3", DATA[1:4]),
            ("bytes=-1", DATA[-1:]),
            ("bytes=4-", DATA[4:]),
        ]:
            r = stream(Range=val, **{"If-Range": tag})
            self.assertEqual((r.status_code, r.content), (206, data))
        self.assertEqual(stream().content, DATA)
        with patch.dict(os.environ, CLASSECHO_RESOURCE_ORIGIN="0"):
            self.assertEqual(stream().status_code, 403)
        with get_db_connection() as c:
            c.execute("UPDATE software_tools SET revision=2 WHERE id=?", (lab.TOOL,))
        self.assertEqual(stream().status_code, 410)
        self.act(1, key, "check", 410)

    def test_envelope(self):
        for i in range(6):
            cookie = self.people[i][1]
            self.assertEqual(
                lab.intent(self.client, cookie, item=lab.PRIVATE).status_code, 404
            )
            self.assertEqual(
                lab.intent(self.client, cookie, kind="course").status_code, 422
            )
        self.assertEqual(lab.intent(self.client, "").status_code, 401)
        self.assertEqual(
            lab.intent(self.client, self.people[1][1], "share").status_code, 403
        )
        for level, allowed in [
            ("class", [1]),
            ("department", [1, 2]),
            ("college", [1, 2, 3]),
            ("school", [1, 2, 3, 4]),
            ("public", [1, 2, 3, 4, 5]),
            ("private", []),
        ]:
            with get_db_connection() as c:
                c.execute(
                    "UPDATE software_tools SET scope_level=? WHERE id=?",
                    (level, lab.TOOL),
                )
            for i in range(1, 6):
                self.assertEqual(
                    lab.intent(self.client, self.people[i][1]).status_code,
                    200 if i in allowed else 404,
                    (level, i),
                )
        self.assertEqual(
            lab.intent(self.client, self.people[0][1], "share").status_code, 403
        )

    def test_share_admission_receipt_and_revocation(self):
        grant = self.grant(0, intent=self.reserve(0, "share"))
        offer, sha = grant["grant_id"], grant["digest"]
        self.act(0, offer, "share", 403, digest="0" * 64)
        self.act(0, offer, "share", digest=sha, source="cache")
        with patch.dict(os.environ, CLASSECHO_LAN_RESOURCE="0"):
            self.assertFalse(self.pulse(1).get("resource"))
            self.grant(1, 403, offer=offer)
            self.assertEqual(self.act(0, offer, "status")["state"], "sharing")
        owners = {}
        for i in range(1, 6):
            self.assertEqual(self.pulse(i)["resource"]["offer"], offer)
            g = self.grant(i, offer=offer)
            self.act(i, g["grant_id"], "queue")
            owners[g["grant_id"]] = i
        first = self.pulse(0, offer, compact=True)
        edges = first["resource"]["edges"]
        self.assertEqual(len(edges), 3)
        k = edges[0]["edge"]
        actor = owners[k]
        edge = self.pulse(actor, k)["resource"]["edges"][0]
        self.assertEqual(edge["secret"], edges[0]["secret"])
        self.act(actor, k, "saved", 403, digest="0" * 64, source="lan")
        self.act(actor, k, "release", digest=sha, source="lan")
        self.assertEqual(self.grant(actor, offer=offer)["previous"], "delivering")
        for _ in range(2):
            self.act(actor, k, "saved", digest=sha, source="lan")
        self.assertEqual(self.act(actor, k, "status")["state"], "saved")
        self.assertEqual(self.grant(actor, offer=offer)["previous"], "saved")
        self.act(0, k, "status", 403)
        p = self.pulse(0, offer, compact=True, projection=first["projection"])
        self.assertTrue(p["same"])
        self.assertEqual(p["resource"]["received"], 1)
        self.assertEqual(len(p["resource"]["edges"]), 3)
        with get_db_connection() as c:
            c.execute(
                "UPDATE software_tools SET scope_level='private' WHERE id=?",
                (lab.TOOL,),
            )
        self.assertIsNone(self.pulse(2)["resource"])
        self.assertIsNone(self.pulse(0, offer)["resource"])

        self.act(0, offer, "cancel")
        self.assertIsNone(self.pulse(0, offer)["resource"])

    def test_web_revocation_no_automatic_origin_and_switch_off(self):
        from tools.classecho_lab.companion.fixture import web

        before = self.reserve(1)
        with get_db_connection() as c:
            web(c, 1, "student")
        self.grant(1, 403, intent=before)
        teacher = self.grant(0, intent=self.reserve(0, "share"))
        item = teacher["grant_id"]
        self.act(0, item, "share", digest=teacher["digest"], source="cache")
        seat = self.grant(2, offer=item)
        k = seat["grant_id"]
        self.act(2, k, "queue")
        self.act(0, item, "cancel")
        self.assertIsNone(self.pulse(2, k)["resource"])
        self.act(2, k, "release", 410, digest=seat["digest"], source="lan")
        with patch.dict(os.environ, CLASSECHO_RESOURCE_ORIGIN="0"):
            self.act(2, k, "origin", 403)
        with patch.dict(os.environ, CLASSECHO_RESOURCES="0"):
            self.act(2, k, "check", 404)
            self.assertIsNone(self.pulse(2, k)["resource"])
            self.assertEqual(
                lab.intent(self.client, self.people[2][1]).status_code, 404
            )
        with get_db_connection() as c:
            self.assertEqual(
                c.execute("SELECT COUNT(*) FROM ce_resource_slots").fetchone()[0], 0
            )
            c.execute(
                "UPDATE ce_devices SET revoked=42 WHERE role='student' AND actor=2"
            )
        self.act(2, k, "check", 401)
