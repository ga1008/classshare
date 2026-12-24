"""Isolated teacher phone / station protocol and retention checks."""

import os
import unittest
from unittest.mock import patch

import test_classecho_quiz as fx
from starlette.websockets import WebSocketDisconnect

from classroom_app.database import get_db_connection
from classroom_app.services import classecho_remote as remote
from tools.classecho_lab.resource_fixture import BASE, headers


class Remote(unittest.TestCase):
    post = fx.Quiz.post

    def setUp(self):
        from classroom_app.services import assignment_student_window_service

        self.enterContext(patch.object(assignment_student_window_service, "_SCHEMA_READY", False))
        fx.Quiz.setUp(self)
        self.enterContext(
            patch.dict(
                os.environ,
                CLASSECHO_TEACHER_REMOTE="1",
                CLASSECHO_DRAW="1",
                CLASSECHO_COMPANION_ROLES="teacher,student",
                CLASSECHO_COMPANION_READ="0",
                CLASSECHO_QUIZ_DRAFTS="0",
            )
        )
        self.root = BASE + self.path + "/remote"
        self.frame = {"epoch": 1, "version": 1}
        self.h = headers(self.teacher["token"])
        self.web = {"Origin": "http://testserver", "Cookie": "access_token=" + self.cookie}
        self.create()

    def create(self):
        r = self.client.post(self.root + "/pairs", headers=self.h, json=self.frame)
        self.assertEqual(r.status_code, 200, r.text[:140])
        self.data = r.json()
        self.url = self.root + "/pairs/" + self.data["pair"]

    def claim(self, want=200, **kw):
        r = self.client.post(
            BASE + "remote/claim",
            headers={**self.web, "X-ClassEcho-Intent": "remote-v1", **kw},
            json={"code": self.data["code"]},
        )
        self.assertEqual(r.status_code, want, r.text[:150])
        return r.json()

    def confirm(self, code, want=200):
        r = self.client.post(self.url + "/confirm", headers=self.h, json=dict(self.frame, check=code))
        self.assertEqual(r.status_code, want, r.text[:140])

    def connect(self):
        info = self.claim()
        self.claim(409)
        host = self.enterContext(self.client.websocket_connect(self.root))
        phone = self.enterContext(self.client.websocket_connect(self.root, headers=self.web))

        def send(ws, op="sync", **more):
            ws.send_json(dict(op=op, **more))
            return ws.receive_json()

        self.host = lambda *a, **kw: send(host, *a, **kw)
        self.phone = lambda *a, **kw: send(phone, *a, **kw)
        self.assertFalse(self.phone(pair=info["pair"], proof=info["proof"])["online"])
        answer = self.host(pair=info["pair"], token=self.teacher["token"])
        self.assertEqual(info["check"], answer["check"])
        self.confirm(str((int(info["check"]) + 1) % 1000000).zfill(6), 409)
        self.confirm(info["check"])
        self.assertTrue(self.phone()["online"])
        self.assertTrue(self.host()["online"])
        return info

    def test_safe_projection_urgent_stop_and_restore(self):
        self.connect()
        self.assertTrue(self.host(private=True)["private"])
        key, stop = fx.rid(), fx.rid()
        self.phone("ask", id=key, seq=1, value="本课范围")
        self.assertEqual(self.host(private=True)["value"], "本课范围")
        self.phone("interrupt", id=stop)
        self.assertEqual(self.host(private=True)["interrupt"], stop)
        self.host("ack", private=True, id=key, state="done", value="本课 · 第 5 页", stopped=stop)
        result = self.phone()
        self.assertEqual((result["stopped"], result["text"]), (stop, "本课 · 第 5 页"))
        self.host(private=False, near="lab.invalid")
        view = self.phone()
        self.assertFalse(view["private"] or view["near"] or view["draw"])
        self.assertNotIn("text", view)
        for op in ("draw", "dictate", "ask", "prepare", "suggest", "text", "preview", "mic"):
            self.assertTrue(self.phone(op, id=fx.rid(), seq=2, value="")["denied"])
        key = fx.rid()
        self.phone("timer", id=key, seq=2, value="")
        self.assertTrue(self.host(private=False)["dispatch"])
        self.host("ack", private=False, state="done", id=key)
        self.assertEqual(self.phone()["progress"], "done")
        self.host(private=True)
        key = fx.rid()
        self.phone("suggest", id=key, seq=3, value="")
        self.host(private=True)
        self.host("ack", private=False, state="done", id=key, value="未获准")
        self.assertNotIn("text", self.phone())
        self.host(private=True)
        self.assertNotIn("text", self.phone())
        from classroom_app.services.classecho_recovery import revoke_restored_grants

        with get_db_connection() as c:
            self.assertEqual(revoke_restored_grants(c)["pairs"], 1)
            self.assertEqual(revoke_restored_grants(c)["pairs"], 0)
            self.assertTrue(c.execute("SELECT 1 FROM ce_runs").fetchone())
        with self.assertRaises(WebSocketDisconnect):
            self.phone()

    def test_scoped_password_phone_has_no_web_login(self):
        from classroom_app.routers import classecho

        def attempt(want, ok):
            with patch.object(classecho, "verify_login_password", return_value=ok):
                response = self.client.post(
                    BASE + "remote/claim",
                    headers={"Origin": "http://testserver", "X-ClassEcho-Intent": "remote-v1"},
                    json={"code": self.data["code"], "password": "synthetic"},
                )
            self.assertEqual(response.status_code, want, response.text[:70])
            return response

        attempt(403, False)
        response = attempt(200, True)
        cookie = response.headers["set-cookie"]
        self.assertIn("Secure", cookie)
        self.assertIn("HttpOnly", cookie)
        self.assertNotIn("access_token", cookie)
        self.assertTrue(remote.quiz.dependencies.verify_token(self.cookie))
        info = response.json()
        hello = dict(pair=info["pair"], proof=info["proof"], op="sync")
        for authorized in (False, True):
            h = {"Origin": "http://testserver"}
            if authorized:
                h["Cookie"] = cookie.split(";")[0]
            ws = self.enterContext(self.client.websocket_connect(self.root, headers=h))
            ws.send_json(hello)
            if not authorized:
                with self.assertRaises(WebSocketDisconnect):
                    ws.receive_json()
            else:
                self.assertEqual(ws.receive_json()["state"], "claimed")
        self.confirm(info["check"])
        ws.send_json({"op": "sync"})
        self.assertEqual(ws.receive_json()["state"], "active")
        with get_db_connection() as c:
            c.execute("UPDATE teachers SET hashed_password='different' WHERE id=101")
        ws.send_json(dict(op="timer", seq=1, id=fx.rid(), value=""))
        with self.assertRaises(WebSocketDisconnect):
            ws.receive_json()

    def test_verified_phone_is_independent_of_subsequent_web_login(self):
        response = self.client.post(
            BASE + "remote/claim",
            headers={**self.web, "X-ClassEcho-Intent": "remote-v1", "X-ClassEcho-Remote": "2"},
            json={"code": self.data["code"]},
        )
        self.assertEqual(response.status_code, 200)
        info = response.json()
        with get_db_connection() as c:
            fx.web(c, 101)
        ws = self.enterContext(
            self.client.websocket_connect(
                self.root,
                headers={
                    "Origin": self.web["Origin"],
                    "Cookie": response.headers["set-cookie"].split(";")[0],
                },
            )
        )
        ws.send_json(dict(pair=info["pair"], proof=info["proof"], op="sync"))
        self.assertEqual(ws.receive_json()["state"], "claimed")
        self.confirm(info["check"])
        ws.send_json(dict(op="sync"))
        self.assertEqual(ws.receive_json()["state"], "active")

    def test_mobile_prepare_is_preview_only_and_invalidated_when_projecting(self):
        self.connect()
        self.host(private=True)
        resp = self.client.post(
            BASE + self.path + "/draw",
            headers=self.h,
            json={**self.frame, "op": "open", "mode": "oral", "command_id": fx.rid()},
        )
        self.assertEqual(resp.status_code, 200)
        key = fx.rid()
        self.phone("prepare", seq=1, id=key, value="最长前缀是什么？")
        self.assertEqual(self.host(private=True)["value"], "最长前缀是什么？")
        self.host("ack", private=True, id=key, state="review", round=resp.json()["round_id"], value="")
        preview = self.phone()
        self.assertEqual(preview["question"], "")
        self.assertTrue(preview["nonce"])
        self.host(private=False)
        self.assertTrue(self.phone("draw", id=fx.rid(), seq=2, value=preview["nonce"])["denied"])
        with get_db_connection() as c:
            self.assertFalse(c.execute("SELECT 1 FROM ce_draw_results").fetchone())

    def test_identity_lease_and_replace(self):
        self.claim(403, Cookie="access_token=" + self.pupil)
        self.claim(403, Origin="https://other.invalid")
        self.connect()
        old = self.phone
        self.create()
        self.connect()
        with self.assertRaises(WebSocketDisconnect):
            old()
        self.assertEqual(
            self.client.request("DELETE", self.url, headers=self.h, json=self.frame).status_code, 200
        )
        with self.assertRaises(WebSocketDisconnect):
            self.phone()

    def test_action_once_and_clear(self):
        self.connect()
        key = fx.rid()
        msg = {"id": key, "seq": 1, "value": "从最长前缀说起"}
        self.assertEqual(self.phone("text", **msg)["progress"], "sent")
        self.assertEqual(self.host()["value"], msg["value"])
        self.assertEqual(self.host("ack", id=key, state="done")["progress"], "done")
        self.assertEqual(self.phone("text", **msg)["progress"], "done")
        self.assertFalse(self.host().get("dispatch"))
        with get_db_connection() as c:
            self.assertEqual(c.execute("SELECT slot FROM ce_remote_pairs").fetchone()[0], "")
            self.assertEqual(c.execute("SELECT COUNT(*) FROM ce_remote_commands").fetchone()[0], 1)
        self.post(self.path + "/pause", epoch=1, version=1)
        with self.assertRaises(WebSocketDisconnect):
            self.host()

    def test_flags_and_expiry(self):
        with patch.object(remote.auth, "now", return_value=self.data["expires"]):
            self.claim(409)
        self.connect()
        with patch.dict(os.environ, CLASSECHO_TEACHER_REMOTE="0"), self.assertRaises(WebSocketDisconnect):
            self.host()
        with get_db_connection() as c:
            remote.sweep(c, remote.auth.now() + 200000)
            self.assertIsNone(c.execute("SELECT 1 FROM ce_remote_pairs").fetchone())

    def test_reject_unknown_and_near(self):
        self.connect()
        self.assertEqual(self.phone("mic", id=fx.rid(), seq=1, value="")["progress"], "failed")
        self.assertEqual(self.phone("timer", id=fx.rid(), seq=2, value="")["progress"], "sent")
        with self.assertRaises(WebSocketDisconnect):
            self.host("end")

    def test_stale_pending(self):
        self.connect()
        self.phone("timer", id=fx.rid(), seq=1, value="")
        with get_db_connection() as c:
            c.execute("UPDATE ce_remote_pairs SET deadline=1")
        self.assertEqual(self.host()["progress"], "unknown")
        with self.assertRaises(WebSocketDisconnect):
            self.phone("draw", id=fx.rid(), seq=2, value=fx.rid())

    def test_original_draw_receipt(self):
        self.connect()
        path = BASE + self.path + "/draw"

        def draw(expect=200, **params):
            r = self.client.post(path, headers=self.h, json={**self.frame, **params})
            self.assertEqual(r.status_code, expect, r.text[:200])
            return r.json()

        first = draw(command_id=fx.rid(), op="open", mode="oral")
        self.assertGreater(first["remaining"], 0)
        key = fx.rid()
        self.phone("preview", id=key, seq=1, value="")
        self.assertTrue(self.host()["dispatch"])
        self.host("ack", state="review", id=key, round=first["round_id"], value="")
        action = self.phone()
        self.assertEqual(action["count"], first["remaining"])
        draw_id = fx.rid()
        self.phone("draw", id=draw_id, seq=2, value=action["nonce"])
        self.assertTrue(self.host()["dispatch"])
        params = {"op": "draw", "round_id": first["round_id"], "remote_pair": self.data["pair"]}
        draw(expect=409, command_id=fx.rid(), **params)
        result = draw(command_id=draw_id, **params)["result"]
        receipt = self.phone()
        self.assertEqual(receipt["receipt"], result["result_id"])
        self.assertNotIn("name", receipt)
        self.assertEqual(draw(command_id=draw_id, **params)["result"]["result_id"], result["result_id"])
        self.assertEqual(self.host()["progress"], "done")

    def test_no_media_schema_or_raw_body(self):
        self.connect()
        key = fx.rid()
        self.phone("text", id=key, seq=1, value="已授权的临时文字")
        with get_db_connection() as c:
            row = c.execute("SELECT * FROM ce_remote_pairs").fetchone()
            self.assertNotIn("临时文字", str(dict(row)))
            self.assertNotIn(self.data["code"], str(dict(row)))
            self.assertTrue(row["slot"])
            remote.sweep(c, remote.auth.now() + 10)
            self.assertFalse(c.execute("SELECT slot FROM ce_remote_pairs").fetchone()[0])
        with self.assertRaises(WebSocketDisconnect):
            self.phone("audio", id=fx.rid(), seq=2, value="abc")

    def test_withdraw_while_live_and_wrong_device(self):
        with self.client.websocket_connect(self.root) as bad:
            bad.send_json({"op": "sync", "pair": self.data["pair"], "token": self.other["token"]})
            with self.assertRaises(WebSocketDisconnect):
                bad.receive_json()
        self.connect()
        self.assertEqual(self.phone("bye")["state"], "revoked")
        with self.assertRaises(WebSocketDisconnect):
            self.host()
        with get_db_connection() as c:
            p = dict(c.execute("SELECT * FROM ce_remote_pairs").fetchone())
            self.assertIsNone(p["proof"])
            self.assertFalse(p["slot"])

    def test_mic_fenced_independent_from_controls(self):
        with patch.dict(os.environ, CLASSECHO_TEACHER_NEAR_MIC="1", CLASSECHO_NEAR_HOSTS="room.invalid"):
            self.connect()
            self.assertFalse(self.host(near="untrusted.invalid").get("near"))
            self.assertEqual(self.host(near="room.invalid")["near"], "room.invalid")
            key = fx.rid()
            self.phone("mic", id=key, seq=1, value="")
            self.assertEqual(self.host(near="room.invalid")["action"], "mic")
            nonce = fx.rid()
            self.host("ack", id=key, state="ready", near="room.invalid", value=nonce)
            self.assertEqual(self.phone()["nonce"], nonce)
        self.assertEqual(self.phone("listen", id=fx.rid(), seq=2, value=nonce)["progress"], "failed")
        self.assertEqual(self.phone("stop", id=fx.rid(), seq=3, value="")["progress"], "sent")

    def test_resume_and_old_generation(self):
        info = self.connect()
        self.phone("timer", id=fx.rid(), seq=1, value="")
        with self.client.websocket_connect(self.root, headers=self.web) as phone:
            phone.send_json({"op": "sync", "pair": info["pair"], "proof": info["proof"]})
            self.assertEqual(phone.receive_json()["progress"], "unknown")
            with self.assertRaises(WebSocketDisconnect):
                self.phone()
            self.assertFalse(self.host().get("dispatch"))

    def test_migrations_and_query_plans(self):
        from classroom_app.db.schema_classecho import ensure_classecho_schema

        with get_db_connection() as c:
            ensure_classecho_schema(c)
            ensure_classecho_schema(c)
            for sql in (
                "SELECT revision FROM ce_remote_pairs WHERE pair_id='x'",
                "SELECT state FROM ce_remote_commands WHERE pair_id='x' AND sequence=1",
                "SELECT pair_id FROM ce_remote_pairs WHERE purge<=1 ORDER BY purge LIMIT 100",
            ):
                self.assertIn("INDEX", str([item[3] for item in c.execute("EXPLAIN QUERY PLAN " + sql)]))
