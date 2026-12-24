import hashlib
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

from classroom_app.db import schema_wechat_mp as mp_schema
from classroom_app.db.connection import LanShareSQLiteConnection
from classroom_app.dependencies import get_password_hash
from classroom_app.routers import classecho
from classroom_app.services import classecho_identity as identity
from classroom_app.services import wechat_mp_service as mp
from tools.classecho_lab.phase_b_fixture import device, seed

BASE = "/api/classecho/v1"
PASSWORD = "Lab-only-credential-93"


def key():
    return uuid4().hex


def command(v):
    return {
        "command_id": key(),
        "epoch": v["epoch"],
        "version": v["version"],
        "deadline": identity.now() + 60,
    }


class Startup(unittest.TestCase):
    def test_integrated_fresh_schema(self):
        from sqlite_database_fixture import isolated_sqlite_database

        from classroom_app.database import get_db_connection
        from classroom_app.db.schema_classecho import ensure_classecho_schema

        self.enterContext(isolated_sqlite_database())
        with get_db_connection() as c:
            tables = {
                x[0]
                for x in c.execute("SELECT name FROM sqlite_master WHERE type='table' AND name GLOB 'ce_*'")
            }
            self.assertTrue(
                {
                    "ce_devices",
                    "ce_runs",
                    "ce_challenges",
                    "ce_members",
                    "ce_events",
                    "ce_recordings",
                    "ce_segments",
                    "ce_revisions",
                    "ce_participants",
                    "ce_commands",
                    "ce_sync_receipts",
                    "ce_limits",
                }
                <= tables
            )
            ensure_classecho_schema(c)
            self.assertEqual(c.execute("PRAGMA quick_check").fetchone()[0], "ok")


class Flow(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.encoded = get_password_hash(PASSWORD)

    def setUp(self):
        self.box = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(
            patch.dict(os.environ, CLASSECHO_ENABLED="1", CLASSECHO_MP="1", CLASSECHO_EVIDENCE="1")
        )
        self.enterContext(patch.object(mp_schema, "_SCHEMA_READY", False))
        self.enterContext(patch.object(identity, "get_db_connection", self.conn))
        with self.conn() as c:
            seed(c, self.encoded)
            self.t = device(c)
            self.s = device(c, "student")
            self.other = device(c, "teacher", 2)
            self.mobile = mp.issue_mp_session(c, user_role="teacher", user_pk=1, openid="teacher")
            self.phone = mp.issue_mp_session(c, user_role="student", user_pk=1, openid="student")
        app = FastAPI()
        app.include_router(classecho.router)
        self.http = self.enterContext(TestClient(app))
        self.create = {"command_id": key(), "offering": 11, "lesson": 51, "deadline": identity.now() + 60}

    def conn(self):
        c = sqlite3.connect(self.box / "test.sqlite", factory=LanShareSQLiteConnection, timeout=12)
        c.row_factory = sqlite3.Row
        c.execute("PRAGMA foreign_keys=ON")
        return c

    def api(self, path, actor=None, body=None, status=200, method=None):
        token = actor["token"] if isinstance(actor, dict) else actor or ""
        resp = self.http.request(
            method or ("GET" if body is None else "POST"),
            BASE + path,
            headers={"Authorization": "Bearer " + token},
            json=body,
        )
        if status is None:
            return resp
        self.assertEqual(resp.status_code, status, (path, resp.text[:180]))
        return resp.json()

    def open(self):
        self.r = self.api("/classroom-runs", self.t, self.create)
        self.url = "/runs/" + self.r["run_id"]
        return self.r

    def challenge(self):
        q = self.api("/device-login/challenges", body={"label": "Lab 21"})
        self.assertTrue(q["qr_png"].startswith("iVBOR"))
        body = {"ticket": q["ticket"]}
        self.assertEqual(self.api("/device-login/inspect", self.mobile, body)["label"], "Lab 21")
        return dict(**body, pin=q["pin"], allow=True), dict(**body, proof=q["proof"])

    def test_password_and_separate_auth(self):
        for role, name in (("teacher", "t1@example.invalid"), ("student", "n1")):
            login = {"label": "Lab", "identifier": name, "password": PASSWORD, "role": role}
            d = self.api("/device-login/password", body=login)
            self.assertTrue(d["public_device"])
            self.assertEqual(d["role"], role)
            self.api("/device-login/password", body={**login, "password": "incorrect"}, status=403)
            self.api("/mobile/devices", d, status=401)
            self.api("/device/logout", d, {})
            self.api("/lessons?day=2026-12-14", d, status=401)
        self.api("/lessons?day=2026-12-14", self.mobile, status=401)
        with self.conn() as c:
            self.assertTrue(mp.resolve_mp_session(c, self.mobile))
            self.assertFalse(c.execute("SELECT 1 FROM ce_devices WHERE digest=?", (d["token"],)).fetchone())

    def test_recording_local_unlock_is_native_teacher_only(self):
        header = {"X-ClassEcho-Local-Unlock": "1"}
        login = {"label": "Lab", "role": "teacher", "identifier": "t1@example.invalid", "password": PASSWORD}
        field = "local_unlock_v1"
        with patch.dict(os.environ, CLASSECHO_LOCAL_UNLOCK="1"), patch.object(classecho.config, "SECRET_KEY", key()):
            self.assertNotIn(field, self.api("/device-login/password", body=login))
            response = self.http.post(BASE + "/device-login/password", headers=header, json=login)
            self.assertEqual(response.status_code, 200)
            self.assertIn("no-store", response.headers["cache-control"])
            local = response.json()[field]
            self.assertRegex(local, r"^[0-9a-f]{64}$")
            self.assertNotEqual(local, response.json()["owner_key"])
            student = dict(login, role="student", identifier="n1")
            self.assertNotIn(field, self.http.post(BASE + "/device-login/password", headers=header, json=student).json())
            approval, proof = self.challenge()
            waiting = self.http.post(BASE + "/device-login/redeem", headers=header, json=proof)
            self.assertNotIn(field, waiting.json())
            self.api("/device-login/confirm", self.mobile, approval)
            issued = self.http.post(BASE + "/device-login/redeem", headers=header, json=proof)
            self.assertEqual(issued.json()[field], local)
            self.assertNotIn(local, str(self.api("/mobile/devices", self.mobile)))
            with patch.dict(os.environ, CLASSECHO_LOCAL_UNLOCK="0"):
                self.assertNotIn(field, self.http.post(BASE + "/device-login/password", headers=header, json=login).json())

    def test_qr_one_winner_logout_remote(self):
        approval, proof = self.challenge()
        self.api("/device-login/redeem", body={**proof, "proof": "a" * 43}, status=403)
        self.assertEqual(self.api("/device-login/redeem", body=proof)["state"], "waiting")
        self.api("/device-login/confirm", self.mobile, approval)
        self.api("/device-login/confirm", self.mobile, approval, 409)
        with ThreadPoolExecutor(10) as pool:
            r = list(pool.map(lambda _: self.api("/device-login/redeem", body=proof, status=None), range(16)))
        self.assertEqual(sorted(x.status_code for x in r), [200] + [410] * 15)
        issued = next(x.json() for x in r if x.status_code == 200)
        self.api("/mobile/revoke", self.phone, {"device_id": issued["device_id"]})
        self.api("/lessons?day=2026-12-14", issued)
        self.api("/mobile/revoke", self.mobile, {"device_id": issued["device_id"]})
        self.api("/lessons?day=2026-12-14", issued, status=401)
        self.api("/mobile/devices", self.mobile)

    def test_rebind_and_expiry(self):
        a, p = self.challenge()
        self.api("/device-login/confirm", self.mobile, a)
        issued = self.api("/device-login/redeem", body=p)
        a, p = self.challenge()
        self.api("/device-login/confirm", self.mobile, a)
        with self.conn() as c:
            mp.create_binding(c, user_role="teacher", user_pk=1, openid="teacher")
        self.api("/device-login/redeem", body=p, status=401)
        self.api("/lessons?day=2026-12-14", issued, status=401)
        with patch.object(identity, "now", return_value=identity.now() + 100):
            self.api("/device-login/redeem", body=p, status=410)

    def test_refusal_cancel_pin_and_student_verification(self):
        a, p = self.challenge()
        self.api("/device-login/confirm", self.phone, a, 403)
        self.api("/device-login/confirm", self.phone, dict(**a, password=PASSWORD))
        self.assertEqual(self.api("/device-login/redeem", body=p)["role"], "student")
        a, p = self.challenge()
        self.api("/device-login/cancel", body=p)
        self.api("/device-login/confirm", self.phone, a, 410)
        a, p = self.challenge()
        self.api("/device-login/confirm", self.mobile, {**a, "allow": False})
        self.api("/device-login/redeem", body=p, status=410)
        a, p = self.challenge()
        for _ in range(3):
            self.api("/device-login/confirm", self.mobile, {**a, "pin": ""}, 403)
        self.api("/device-login/redeem", body=p, status=410)

    def test_start_races_and_lesson_integrity(self):
        with self.conn() as c:
            second = device(c)
        self.api("/classroom-runs", self.s, self.create, 403)
        self.api("/classroom-runs", self.other, self.create, 403)
        self.api("/classroom-runs", self.t, {**self.create, "lesson": 52}, 404)
        with ThreadPoolExecutor(8) as pool:
            all_runs = list(
                pool.map(
                    lambda d: self.api("/classroom-runs", d, self.create, status=None), [self.t, second] * 6
                )
            )
        self.assertEqual(len({r.json()["run_id"] for r in all_runs if r.status_code == 200}), 1)
        self.assertEqual(sum(r.status_code == 409 for r in all_runs), 6)
        with self.conn() as c:
            c.execute("UPDATE class_offering_sessions SET order_index=88 WHERE id=51")
        self.assertEqual(self.api("/lessons?day=2026-12-14", self.s)["items"][0]["order_index"], 88)

    def test_access_and_merged_membership(self):
        r = self.open()
        with self.conn() as c:
            alt = device(c, "student")
            extra = device(c, "student", 200)
            stranger = device(c, "student", 201)
        self.api(self.url + "/join", stranger, command(r), 403)
        for d in (self.s, extra, alt):
            self.api(self.url + "/join", d, command(r))
        self.assertEqual(self.api(self.url, self.t)["members"], 2)
        self.api(self.url + "/leave", alt, command(r))
        self.api(self.url, alt, status=403)
        self.api(self.url + "/end", self.s, command(r), 403)
        with self.conn() as c:
            c.execute("UPDATE students SET class_id=2 WHERE id=1")
        self.api(self.url, self.s, status=403)
        self.assertEqual(self.api(self.url, self.t)["members"], 1)
        with self.conn() as c:
            c.execute("UPDATE class_offering_sessions SET schedule_status='cancelled'")
        self.api(self.url, extra, status=409)
        self.api(self.url + "/end", self.t, command(r))

    def test_transfer_orphan_and_scope(self):
        r = self.open()
        with self.conn() as c:
            second = device(c)
        self.api(self.url + "/join", second, command(r))
        self.api(self.url + "/recover", second, command(r), 409)
        v = self.api(self.url + "/transfer", self.t, {**command(r), "target": second["device_id"]})
        self.assertEqual(v["status"], "paused")
        self.api(self.url + "/resume", self.t, command(v), 403)
        v = self.api(self.url + "/resume", second, command(v))
        self.api("/mobile/revoke", self.mobile, {"device_id": second["device_id"]})
        self.assertFalse(self.api(self.url, self.t)["host_valid"])
        r = self.api(self.url + "/recover", self.t, command(v))
        self.assertGreater(r["epoch"], v["epoch"])
        self.api(self.url + "/end", self.t, command(r))

    def test_policy_and_event_replay(self):
        r = self.open()
        self.api(self.url + "/join", self.s, command(r))
        cmd = dict(**command(r), seconds=30, capabilities=["watch", "poll"])
        v = self.api(self.url + "/policy", self.t, cmd, method="PATCH")
        self.assertEqual(v, self.api(self.url + "/policy", self.t, cmd, method="PATCH"))
        self.api(self.url + "/policy", self.t, {**cmd, "seconds": 31}, 409, "PATCH")
        s = self.api(self.url + "?after=1", self.s)
        self.assertEqual(s["capabilities"], ["poll", "watch"])
        self.assertEqual(len(s["events"]), 1)
        self.assertNotIn("targets", s)
        with patch.object(identity, "now", return_value=identity.now() + 31):
            self.assertEqual(self.api(self.url, self.s)["capabilities"], [])
        self.api(self.url + "/pause", self.t, command(r), 409)
        v = self.api(self.url + "/pause", self.t, command(v))
        self.assertFalse(self.api(self.url, self.s)["capabilities"])
        self.api(self.url + "/resume", self.t, {**command(v), "deadline": 1}, 409)
        v = self.api(self.url + "/resume", self.t, command(v))
        end = command(v)
        with ThreadPoolExecutor(6) as pool:
            results = list(pool.map(lambda _: self.api(self.url + "/end", self.t, end), range(6)))
        self.assertTrue(all(x == results[0] for x in results))
        self.api(self.url, self.s, status=410)
        self.assertEqual(self.api("/classroom-runs", self.t, self.create)["status"], "ended")
        with self.conn() as c:
            self.assertEqual(c.execute("SELECT COUNT(*) FROM ce_events WHERE kind='ended'").fetchone()[0], 1)

    def test_public_session_and_expiry(self):
        with self.conn() as c:
            self.t = device(c, public=True)
        r = self.open()
        self.api("/classroom-runs", self.t, {**self.create, "command_id": key(), "lesson": 53}, 409)
        final = command(r)
        receipt = self.api(self.url + "/end", self.t, final)
        self.assertEqual(receipt, self.api(self.url + "/end", self.t, final))
        self.assertEqual(receipt, self.api(self.url + "/end", self.t, command(r)))
        self.api("/lessons?day=2026-12-14", self.t, status=401)
        with self.conn() as c:
            self.assertEqual(c.execute("SELECT COUNT(*) FROM ce_runs").fetchone()[0], 1)

    def test_inactive_exam_and_reset(self):
        r = self.open()
        with self.conn() as c:
            c.execute(
                "INSERT INTO assignments VALUES (1,11,'p','countdown','published','final','2099-01-01')"
            )
        self.api(self.url + "/join", self.s, command(r), 403)
        with self.conn() as c:
            c.execute("DELETE FROM assignments")
            c.execute("UPDATE students SET password_reset_required=1")
        self.api(self.url + "/join", self.s, command(r), 403)
        with self.conn() as c:
            c.execute("UPDATE teachers SET is_active=0 WHERE id=1")
        self.api(self.url, self.t, status=403)

    def test_evidence_watermark_consent_revision_withdraw(self):
        r = self.open()
        rec = "/recordings/" + key()
        reg = {
            "request_id": key(),
            "run_id": r["run_id"],
            "storage_confirmed": True,
            "model_ok": True,
            "base_rev": 0,
        }
        self.api(rec + "/register", self.t, {**reg, "storage_confirmed": False}, 403)
        self.api(rec + "/register", self.s, reg, 403)
        self.api(rec + "/register", self.t, reg)
        self.api(rec, self.other, status=404)
        s1 = {
            "seq": 1,
            "start_ms": 10,
            "end_ms": 50,
            "body": "示例",
            "origin": "teacher",
            "uncertain": False,
            "prior": [],
        }
        s2 = {**s1, "seq": 2, "origin": "ai", "start_ms": 51, "end_ms": 99}
        batch = {"request_id": key(), "rev": 1, "segments": [s2]}
        self.assertEqual(self.api(rec + "/batches", self.t, batch)["watermark"], 0)
        self.api(rec + "/batches", self.t, {**batch, "segments": [s1]}, 409)
        checksum = hashlib.sha256(
            "".join(identity.canonical(s) + "\n" for s in (s1, s2)).encode()
        ).hexdigest()
        seal = {"request_id": key(), "total": 2, "digest": checksum, "rev": 1, "duration_ms": 100}
        self.api(rec + "/seal", self.t, seal, 409)
        self.assertEqual(
            self.api(rec + "/batches", self.t, {**batch, "request_id": key(), "segments": [s1]})["watermark"],
            2,
        )
        self.assertEqual(self.api(rec + "/batches", self.t, batch)["watermark"], 0)
        self.api(rec + "/seal", self.t, {**seal, "digest": "0" * 64}, 409)
        self.api(rec + "/seal", self.t, seal)
        self.assertTrue(self.api(rec + "/evidence/1/1", self.t)["style_candidate"])
        self.assertFalse(self.api(rec + "/evidence/1/2", self.t)["style_candidate"])
        with patch.dict(os.environ, CLASSECHO_EVIDENCE="0"):
            self.api(rec + "/revoke-model", self.other, {}, 404)
            self.api(rec + "/revoke-model", self.t, {})
        self.api(rec + "/evidence/1/1", self.t, status=403)
        self.assertEqual(self.api(rec + "?after=1&rev=1", self.t)["segments"], [s2])
        self.api(rec + "?after=1", self.t, status=409)
        self.assertEqual(self.api(self.url + "/recordings", self.t)["items"][0]["watermark"], 2)
        self.api(rec + "/register", self.t, {**reg, "request_id": key(), "base_rev": 1, "model_ok": False})
        self.api(rec + "/evidence/1/1", self.t, status=409)
        self.api(rec + "/evidence/2/1", self.t, status=403)
        self.api(rec + "/register", self.t, {**reg, "request_id": key(), "base_rev": 1}, 409)
        for _ in range(2):
            self.api(rec + "/withdraw", self.t, {})
        self.api(rec, self.t, status=410)
        with self.conn() as c:
            self.assertEqual(c.execute("SELECT COUNT(*) FROM ce_segments").fetchone()[0], 0)

    def test_malformed_and_switches(self):
        resp = self.api(
            "/device-login/password", body={"password": "do-not-echo", "attachment": "secret"}, status=None
        )
        self.assertEqual(resp.status_code, 422)
        self.assertNotIn("do-not-echo", resp.text)
        self.assertEqual(resp.headers["Cache-Control"], "no-store")
        self.api("/recordings/" + key() + "/batches", self.t, {"media": "x" * 135000}, 413)
        with patch.dict(os.environ, CLASSECHO_MP="0", CLASSECHO_EVIDENCE="0"):
            self.api("/device-login/challenges", body={"label": "Lab"}, status=403)
            self.api("/recordings/" + key(), self.t, status=403)
        with patch.dict(os.environ, CLASSECHO_ENABLED="0"):
            self.api("/capabilities", status=404)

    def test_admission_and_new_teacher(self):
        r = self.open()
        self.api(self.url + "/join", self.s, command(r))
        v = self.api(self.url + "/admission", self.t, dict(**command(r), allow_join=False))
        with self.conn() as c:
            second = device(c, "student", 2)
        self.api(self.url + "/join", second, command(v), 409)
        self.assertFalse(self.api(self.url, self.s)["allow_join"])
        v = self.api(self.url + "/admission", self.t, dict(**command(v), allow_join=True))
        self.api(self.url + "/join", second, command(v))
        with self.conn() as c:
            c.execute("UPDATE class_offerings SET teacher_id=2 WHERE id=11")
        self.api(self.url + "/end", self.t, command(v), 403)
        self.api(self.url + "/join", self.other, command(v))
        self.assertFalse(self.api(self.url, self.s)["host_valid"])
        new = self.api(self.url + "/recover", self.other, command(v))
        self.assertEqual(new["status"], "paused")
        self.api(self.url + "/end", self.other, command(new))

    def test_credential_transition_and_attempt_limit(self):
        from classroom_app.services.account_credentials_service import (
            credentials_changed,
        )

        a, p = self.challenge()
        self.api("/device-login/confirm", self.mobile, a)
        with (
            self.conn() as c,
            patch("classroom_app.services.remember_login_service.revoke_remember_tokens", return_value=0),
        ):
            for table in ["agent_task_delegations", "agent_persistent_authorizations"]:
                c.execute(
                    f"CREATE TABLE {table}(actor_role TEXT, actor_id INTEGER,status TEXT,revoked_at INTEGER,revoke_reason TEXT)"
                )
            credentials_changed(c, role="teacher", user_id=1)
        self.api("/device-login/redeem", body=p, status=410)
        self.api("/lessons?day=2026-12-14", self.t, status=401)
        self.api("/lessons?day=2026-12-14", self.s)
        bad = {"label": "Lab", "identifier": "n999", "password": PASSWORD, "role": "student"}
        with patch.object(identity, "now", return_value=1000):
            for _ in range(8):
                self.api("/device-login/password", body=bad, status=403)
            r = self.api("/device-login/password", body=bad, status=None)
            self.assertEqual(r.status_code, 429)
            self.assertGreater(int(r.headers["Retry-After"]), 0)

    def test_expired_run_and_rollback(self):
        r = self.open()
        from classroom_app.services import classecho_runs

        with (
            patch.object(classecho_runs, "_event", side_effect=RuntimeError("test")),
            self.assertRaises(RuntimeError),
        ):
            self.api(self.url + "/pause", self.t, command(r))
        self.assertEqual(self.api(self.url, self.t)["version"], 1)
        with self.conn() as c:
            c.execute("UPDATE ce_runs SET expires=1")
        self.api(self.url, self.t, status=410)
        self.api("/lessons?day=2026-12-14", self.t)
        with self.conn() as c:
            self.assertEqual(
                c.execute("SELECT COUNT(*) FROM ce_participants WHERE departed IS NULL").fetchone()[0], 0
            )
        r2 = self.api("/classroom-runs", self.t, {**self.create, "command_id": key()})
        self.assertNotEqual(r2["run_id"], r["run_id"])
        with self.conn() as c:
            self.assertEqual(
                c.execute("SELECT COUNT(*) FROM ce_events WHERE kind='expired'").fetchone()[0], 1
            )

    def test_recording_draft_repair_and_privacy(self):
        run = self.open()
        rec = "/recordings/" + key()
        reg = {"request_id": key(), "run_id": run["run_id"], "storage_confirmed": True, "base_rev": 0}
        self.api(rec + "/register", self.t, reg)
        line = {"seq": 1, "start_ms": 0, "end_ms": 11, "origin": "unknown", "uncertain": True, "body": "demo"}
        for extra in (
            {"voiceprint": "x"},
            {"body": "file:///private"},
            {"body": "data:audio/wav;base64,AAA"},
            {"body": "C:/local/file"},
        ):
            self.api(
                rec + "/batches",
                self.t,
                {"request_id": key(), "rev": 1, "segments": [{**line, **extra}]},
                422,
            )
        b = {"request_id": key(), "rev": 1, "segments": [line]}
        self.api(rec + "/batches", self.t, b)
        self.api(rec + "/register", self.t, {**reg, "request_id": key(), "base_rev": 1}, 409)
        self.api(
            rec + "/register", self.t, {**reg, "request_id": key(), "base_rev": 1, "replace_unsealed": True}
        )
        self.api(rec + "/batches", self.t, {**b, "request_id": key()}, 409)
        self.api(
            rec + "/batches",
            self.t,
            {"request_id": key(), "rev": 2, "segments": [{**line, "prior": [1]}]},
            409,
        )
        self.api(rec + "/batches", self.t, {**b, "request_id": key(), "rev": 2})
        receipt = self.api(self.url + "/end", self.t, command(run))
        self.assertEqual(receipt["handoff"]["unsealed"], 1)
        checksum = hashlib.sha256((identity.canonical(dict(**line, prior=[])) + "\n").encode()).hexdigest()
        self.api(
            rec + "/seal",
            self.t,
            {"request_id": key(), "rev": 2, "total": 1, "duration_ms": 11, "digest": checksum},
        )
        self.api(rec + "/evidence/2/1", self.t, status=403)
        self.api(rec + "/withdraw", self.other, {}, 404)
        self.api(rec + "/withdraw", self.t, {})
