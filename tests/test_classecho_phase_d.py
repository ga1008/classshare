"""No LAN access: synthetic authorization and receipt contracts."""

import hashlib
import hmac
import os
import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient

from classroom_app import config
from classroom_app.db import schema_wechat_mp as mp_schema
from classroom_app.db.connection import LanShareSQLiteConnection
from classroom_app.routers import classecho
from classroom_app.services import classecho_identity as auth
from tools.classecho_lab.phase_b_fixture import device, seed, seed_groups


def key():
    return uuid4().hex


class LanFlow(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(
            patch.dict(
                os.environ,
                CLASSECHO_ENABLED="1",
                CLASSECHO_LAN="1",
                CLASSECHO_LAN_CIDRS="127.0.0.0/24",
            )
        )
        self.enterContext(patch.object(config, "SECRET_KEY", "local-only-test"))
        self.enterContext(patch.object(auth, "get_db_connection", self.db))
        self.enterContext(patch.object(mp_schema, "_SCHEMA_READY", False))
        with self.db() as c:
            seed(c, "lab")
            self.devices = [device(c)] + [
                device(c, "student", i) for i in (1, 2, 3, 201)
            ]
            seed_groups(c)
        app = FastAPI()
        app.include_router(classecho.router)
        self.client = self.enterContext(TestClient(app))
        self.url = "/api/classecho/v1"
        r = self.call(
            0,
            "/classroom-runs",
            {
                "command_id": key(),
                "offering": 11,
                "lesson": 51,
                "deadline": auth.now() + 90,
            },
        )
        self.url += "/runs/" + r["run_id"]
        self.ver = 1
        for i in (1, 2, 3):
            self.call(i, "/join", self.cmd())
        self.call(
            0,
            "/policy",
            self.cmd(
                capabilities=["submit", "group_transfer", "watch", "share_request"],
                seconds=300,
            ),
            method="PATCH",
        )
        self.ver = 2
        self.nodes = {}
        for i in range(4):
            self.nodes[i] = self.pulse(i)["node"]

    def db(self):
        c = sqlite3.connect(
            self.root / "lab.db", timeout=10, factory=LanShareSQLiteConnection
        )
        c.row_factory = sqlite3.Row
        c.execute("PRAGMA foreign_keys=ON")
        return c

    def cmd(self, **kw):
        return {
            "command_id": key(),
            "version": self.ver,
            "epoch": 1,
            "deadline": auth.now() + 60,
        } | kw

    def call(self, uid, path, data, status=200, method="POST"):
        res = self.client.request(
            method,
            self.url + path,
            json=data,
            headers={"Authorization": "Bearer " + self.devices[uid]["token"]},
        )
        self.assertEqual(res.status_code, status, (path, res.text[:180]))
        return res.json()

    def pulse(self, i, status=200, **kw):
        return self.call(
            i,
            "/lan/pulse",
            {
                "version": self.ver,
                "epoch": 1,
                "node": self.nodes.get(i),
                "pin": str(i) * 64,
                "address": "127.0.0.1",
                "port": 18000 + i,
            }
            | kw,
            status,
        )

    def act(self, i, action, status=200, **kw):
        return self.call(
            i, "/lan/command", self.cmd(node=self.nodes[i], action=action, **kw), status
        )

    @patch.dict(os.environ, CLASSECHO_COMPACT="1")
    def test_compact_run_not_an_event_cursor(self):
        def get(i, prior=None, after=None, status=200):
            path = "?compact=1"
            if prior:
                path += "&projection=" + prior["projection"] + "&after=" + str(
                    prior["cursor_no"] if after is None else after)
            return self.call(i, path, None, status, "GET")

        first = get(0)
        small = get(0, first)
        self.assertTrue(small["same"])
        self.assertNotIn("targets", small)
        self.assertEqual(3, small["members"])
        self.assertTrue(get(0, first, after=1000)["reset"])
        student = get(1, first)
        self.assertTrue(student["reset"])
        self.assertFalse({"targets", "members"} & student.keys())
        with self.db() as c:
            c.execute("UPDATE ce_participants SET departed=? WHERE actor=1 AND role='student'", (auth.now(),))
        get(1, student, status=403)
        changed = get(0, small)
        self.assertEqual(small["cursor_no"], changed["cursor_no"])
        self.assertEqual(2, changed["members"])
        self.assertTrue(changed["reset"])
        self.call(0, "/policy", self.cmd(capabilities=["watch"], seconds=90), method="PATCH")
        policy = get(0, changed)
        self.assertEqual(["watch"], policy["capabilities"])
        self.assertTrue(policy["reset"])
        with self.db() as c:
            rid = policy["run_id"]
            for seq in range(4, 55):
                c.execute("INSERT INTO ce_events(run_id,seq,kind,epoch,version,issued) VALUES(?,?,'policy',1,3,?)",
                          (rid, seq, auth.now()))
            c.execute("UPDATE ce_runs SET cursor_no=54 WHERE run_id=?", (rid,))
        self.assertTrue(get(0, policy)["reset"])
        with patch.dict(os.environ, CLASSECHO_COMPACT="0"):
            legacy = get(0, policy)
            self.assertIn("targets", legacy)
            self.assertNotIn("projection", legacy)

    @patch.dict(os.environ, CLASSECHO_COMPACT="1", CLASSECHO_LAN_HINTS="1")
    def test_each_edge_has_its_own_lease(self):
        self.act(0, "present")
        full = self.pulse(0, compact=True)
        self.assertEqual(3, len(full["items"]))
        with self.db() as c:
            c.execute("UPDATE ce_lan_nodes SET expires=? WHERE node=?", (auth.now()+7, self.nodes[1]))
        tiny = self.pulse(0, compact=True, projection=full["projection"])
        self.assertTrue(tiny["same"])
        self.assertEqual(3, len(tiny["deadlines"]))
        self.assertLess(min(tiny["deadlines"].values()), tiny["expires"])
        self.assertFalse({"peers", "items", "receipts", "secret", "hint_key"} & tiny.keys())
        with patch.object(config, "SECRET_KEY", "rotated-in-lab"):
            rotated = self.pulse(0, compact=True, projection=tiny["projection"])
            self.assertNotEqual(rotated["items"][0]["secret"], full["items"][0]["secret"])
        with self.db() as c:
            c.execute("UPDATE students SET class_id=2 WHERE id=1")
        changed = self.pulse(0, compact=True, projection=tiny["projection"])
        self.assertEqual(2, len(changed["items"]))
        self.pulse(1, 403, compact=True, projection=tiny["projection"])
        legacy = self.pulse(0)
        self.assertIn("items", legacy)
        self.assertNotIn("projection", legacy)

    @patch.dict(os.environ, CLASSECHO_COMPACT="1", CLASSECHO_LAN_HINTS="1")
    def test_private_hints_and_replay(self):
        from classroom_app.services import classecho_hints as hints
        from starlette.websockets import WebSocketDisconnect
        path = self.url + "/lan/hints"
        rid = self.url.split("/")[-1]
        start = self.pulse(1, compact=True, want_hint=True)
        with self.client.websocket_connect(path) as ws:
            nonce = ws.receive_text()
            mac = hmac.new(start["hint_key"].encode(), nonce.encode(), hashlib.sha256).hexdigest()
            proof = f'{self.nodes[1]}.{start["server_time"]}.{mac}'
            ws.send_text(proof)
            self.assertEqual("r1", ws.receive_text())
            before = hints.room_views(rid, 1, 2)
            job = self.act(0, "present", source=self.nodes[1])["job"]
            self.assertEqual("r2", ws.receive_text())
            after = hints.room_views(rid, 1, 2)
            self.assertEqual(before[self.nodes[2]], after[self.nodes[2]])
            self.act(1, "ready", job=job)
            self.act(0, "show", job=job)
            self.assertNotEqual(after[self.nodes[2]], hints.room_views(rid, 1, 2)[self.nodes[2]])
        with self.assertRaises(WebSocketDisconnect), self.client.websocket_connect(path) as ws:
            self.assertNotEqual(nonce, ws.receive_text())
            ws.send_text(proof)
            ws.receive_text()
        with self.assertRaises(WebSocketDisconnect), self.client.websocket_connect(path, headers={"origin": "https://example.invalid"}):
            pass
        with patch.dict(os.environ, CLASSECHO_LAN_HINTS="0"):
            self.assertNotIn("hint_key", self.pulse(1, compact=True, want_hint=True))

    def test_private_preview_consent_relay_stop(self):
        j = self.act(0, "present", source=self.nodes[1])["job"]
        self.assertEqual(self.pulse(2)["items"], [])
        self.assertNotIn("secret", self.pulse(1)["items"][0])
        self.act(2, "ready", 403, job=j)
        self.act(0, "show", 403, job=j)
        self.act(1, "ready", job=j)
        self.assertEqual(self.pulse(3)["items"], [])
        self.act(0, "show", job=j)
        presenter, viewer = (self.pulse(i)["items"][0] for i in (1, 2))
        self.assertNotEqual(viewer["secret"], presenter["secret"])
        self.assertEqual(viewer["port"], 18000)
        self.assertEqual(presenter["side"], "send")
        self.assertNotIn(self.nodes[1], str(viewer))
        self.act(0, "present", 409)
        self.act(2, "stop", 403, job=j)
        self.act(1, "stop", job=j)
        self.assertFalse(self.pulse(2)["items"])

    def test_offers_and_private_receipts(self):
        for kind in ("collect", "direct", "group", "distribute"):
            a, b = (
                (1, 0)
                if kind == "collect"
                else (0, 2)
                if kind == "distribute"
                else (1, 2)
            )
            args = {"target": self.nodes[b or a]}
            if a and b:
                args["source"] = self.nodes[a]
            j = self.act(0, kind, **args)["job"]
            source = self.pulse(a)["items"][0]
            self.assertNotIn("secret", source)
            edge = {"job": j, "edge": source["edge"]}
            if a:
                self.act(b, "accept", 409, **edge)
                self.act(a, "offer", **edge)
            self.assertEqual(self.pulse(3)["items"], [])
            self.act(3, "accept", 403, **edge)
            self.act(b, "accept", **edge)
            self.assertEqual(
                self.pulse(a)["items"][0]["secret"], self.pulse(b)["items"][0]["secret"]
            )
            self.act(a, "received", 409, **edge)
            command = self.cmd(node=self.nodes[b], action="received", **edge)
            for _ in range(2):
                self.call(b, "/lan/command", command)
            self.assertEqual(
                next(x for x in self.pulse(0)["receipts"] if x["job"] == j)["received"],
                1,
            )
            report = next(x for x in self.pulse(0)["receipts"] if x["job"] == j)
            self.assertEqual(report["details"][0]["result"], "已收到")
            self.assertIn(source["edge"][:8], report["details"][0]["label"])
            self.assertFalse(self.pulse(a)["items"])
        self.assertFalse(self.pulse(2)["receipts"])

    def test_group_change_revokes(self):
        self.act(0, "group", 403, source=self.nodes[1], target=self.nodes[3])
        j = self.act(0, "group", source=self.nodes[1], target=self.nodes[2])["job"]
        edge = self.pulse(1)["items"][0]["edge"]
        self.act(1, "offer", job=j, edge=edge)
        self.act(2, "accept", job=j, edge=edge)
        with self.db() as c:
            c.execute("UPDATE study_group_members SET status='left' WHERE student_id=2")
        self.assertFalse(self.pulse(1)["items"])
        self.assertFalse(self.pulse(2)["items"])
        self.act(2, "received", 403, job=j, edge=edge)

    def test_fences_no_body_and_no_other_class(self):
        self.pulse(4, 403)
        self.pulse(1, 409, node=self.nodes[2])
        self.pulse(1, 409, port=3000)
        self.pulse(1, 403, address="8.8.8.8")
        self.act(1, "present", 403)
        self.act(0, "distribute", 422, filename="never.txt")
        self.act(0, "present", 422, frame="no")
        self.act(0, "present")
        with patch.dict(os.environ, CLASSECHO_LAN="0"):
            self.pulse(0, 403)
        self.call(1, "/leave", self.cmd())
        self.call(1, "/join", self.cmd())
        self.pulse(1, 409)
        self.assertFalse(self.pulse(1, node=None)["items"])
        self.call(0, "/pause", self.cmd())
        self.pulse(2, 409)
        with self.db() as c:
            self.assertEqual(
                c.execute("SELECT COUNT(*) FROM ce_lan_nodes").fetchone()[0], 0
            )
            self.assertEqual(
                c.execute("SELECT phase FROM ce_lan_jobs").fetchone()[0], "stopped"
            )

    def test_offline_timeout_and_change_of_enrollment(self):
        self.act(0, "present")
        with self.db() as c:
            c.execute("UPDATE students SET class_id=2 WHERE id=1")
        self.pulse(1, 403)
        self.assertEqual(len(self.pulse(0)["items"]), 2)
        with patch.object(auth, "now", return_value=auth.now() + 19):
            self.pulse(2, 409)
            self.pulse(0, 409)

    def test_double_click_and_replay(self):
        cmd = self.cmd(node=self.nodes[0], action="present")
        with ThreadPoolExecutor(max_workers=6) as pool:
            results = list(
                pool.map(lambda _: self.call(0, "/lan/command", cmd), range(12))
            )
        self.assertEqual(len({x["job"] for x in results}), 1)
        self.call(0, "/lan/command", cmd | {"action": "collect"}, 409)
        self.act(0, "stop", job=results[0]["job"])
        self.call(0, "/end", self.cmd())
        self.pulse(1, 409)

    def test_exam_interrupts_existing_viewers_and_recovery_requires_consent(self):
        self.act(0, "present")
        with self.db() as c:
            c.execute(
                "INSERT INTO assignments VALUES (1,11,'p','countdown','published','final','2099-01-01')"
            )
        self.assertFalse(self.pulse(0)["items"])
        self.pulse(1, 403)
        with self.db() as c:
            c.execute("DELETE FROM assignments")
        self.assertFalse(self.pulse(1)["items"])

    def test_invitations_expire_and_replayed_handshake_does_not_stop_the_class(self):
        original = self.nodes[1]
        job = self.act(0, "present", source=original)["job"]
        self.assertEqual(self.pulse(1, node=None)["node"], original)
        self.act(1, "ready", job=job)
        now = auth.now()
        for advance in (11, 22, 31):
            with patch.object(auth, "now", return_value=now + advance):
                self.pulse(0)
                self.pulse(1)
        with patch.object(auth, "now", return_value=now + 31):
            self.act(0, "show", 409, job=job)
            self.assertFalse(self.pulse(1)["items"])

    def test_node_binding_and_zone_change(self):
        self.pulse(1, 409, port=18007)
        self.pulse(1, 409, node=self.nodes[2])
        self.act(0, "collect", target=self.nodes[1])
        self.act(1, "close")
        self.assertEqual(self.pulse(0)["receipts"][0]["phase"], "stopped")
        with patch.dict(os.environ, CLASSECHO_LAN_CIDRS="127.0.0.0/24,192.168.3.0/24"):
            self.pulse(1, 409, node=None, address="192.168.3.5")
            self.nodes[0] = self.pulse(0, node=None, address="192.168.3.6")["node"]
            self.assertFalse(self.pulse(0, address="192.168.3.6")["peers"])
            self.act(0, "present", 409)
            self.pulse(2, 409)
        with patch.dict(os.environ, CLASSECHO_LAN_CIDRS="192.168.3.0/24,8.8.8.0/24"):
            self.pulse(0, 403)

    def test_limited_policy_and_active_job_cap(self):
        self.call(
            0, "/policy", self.cmd(capabilities=["submit"], seconds=100), method="PATCH"
        )
        self.ver += 1
        for i in (0, 1):
            self.nodes[i] = self.pulse(i, node=None)["node"]
        self.act(0, "present", 403)
        for _ in range(8):
            self.act(0, "collect")
        self.act(0, "distribute", 409)
        self.assertTrue(all("secret" not in x for x in self.pulse(1)["items"]))

    def test_new_host_endpoint_forces_fresh_admission(self):
        self.act(0, "present")
        old = self.nodes[0]
        reply = self.pulse(0, node=None, pin="a" * 64)
        self.assertNotEqual(old, reply["node"])
        self.assertEqual(reply["peers"], [])
        self.assertEqual(reply["items"], [])
        self.pulse(2, 409)
        self.assertEqual(self.pulse(2, node=None)["items"], [])
        self.act(0, "close", 403)
