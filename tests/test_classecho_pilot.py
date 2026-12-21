"""R5 changes affect the assistant only. No production account, media or network."""

import os
import unittest
from unittest.mock import patch

import anyio
import test_classecho_draw as fixture
from classroom_app.routers import classecho
from classroom_app.database import get_db_connection
from classroom_app.services import classecho_invitation_stream as stream
from tools.classecho_lab.resource_fixture import command, headers


class ClassroomPilot(unittest.TestCase):
    create = fixture.PrivateDraw.create
    control = fixture.PrivateDraw.control
    heartbeat = fixture.PrivateDraw.heartbeat
    frame = fixture.PrivateDraw.frame
    call = fixture.PrivateDraw.call
    start = fixture.PrivateDraw.start
    pick = fixture.PrivateDraw.pick
    action = fixture.PrivateDraw.action

    def setUp(self):
        fixture.PrivateDraw.setUp(self)
        self.enterContext(patch.dict(os.environ, CLASSECHO_COMPACT="1", CLASSECHO_INSIGHTS="1",
                                     CLASSECHO_ASSISTANT_PILOT="1", CLASSECHO_ASSISTANT_PROFILES="410=core"))
        self.enterContext(patch.object(stream, "_ms", side_effect=lambda: self.now))
        self.room = self.rid, self.epoch, self.version
        self.path = self.url + "/assistant/stop"

    def snap(self, who=None, **query):
        reply = self.client.get(self.url, headers=headers((who or self.host)["token"]),
                                params={"compact": "true", **query})
        self.assertEqual(reply.status_code, 200, reply.text)
        return reply.json()

    def stop(self, who=None, body=None, expected=200):
        r = self.client.post(self.path, headers=headers((who or self.host)["token"]),
                             json=body or command(epoch=self.epoch, version=self.version))
        self.assertEqual(r.status_code, expected, r.text)
        self.assertEqual(r.headers["cache-control"], "no-store")
        return r.json()

    def read(self, feature):
        return self.client.get(self.url+"/assistant/"+feature, headers=headers(self.host["token"]),
                               params=dict(epoch=self.epoch, version=self.version))

    def test_strict_configuration_isolated_from_normal_class(self):
        for raw in ("", "410=context,410=enhanced", "410=core,", "0410=core", "410=core,xyz", "410=all",
                    "411=core", "４１０=enhanced", "410=core,"+"9"*4096, None):
            with self.subTest(raw=(raw or "")[:16]), patch.dict(os.environ):
                if raw is None:
                    del os.environ["CLASSECHO_ASSISTANT_PROFILES"]
                else:
                    os.environ["CLASSECHO_ASSISTANT_PROFILES"] = raw
                self.assertNotIn("assistant_allowed", self.snap())
                self.assertNotIn("draw_allowed", self.snap(self.a))
                self.assertEqual(self.read("context").status_code, 404)
                self.assertEqual(self.read("insights").status_code, 404)
                self.call("status", expect=404)
                self.stop(expected=404)
        with patch.dict(os.environ, CLASSECHO_ASSISTANT="0"):
            self.assertNotIn("assistant_allowed", self.snap())
            self.stop(expected=404)
        with patch.dict(os.environ, CLASSECHO_COMPANION_OFFERINGS="411"):
            self.assertNotIn("assistant_allowed", self.snap())
            self.stop(expected=403)
        with patch.dict(os.environ):
            del os.environ["CLASSECHO_ASSISTANT_PILOT"]
            self.assertNotIn("assistant_allowed", self.snap())
            del os.environ["CLASSECHO_ASSISTANT_PROFILES"]
            self.assertEqual(self.snap()["assistant_profile"], "legacy")
        self.assertEqual(self.snap()["status"], "live")

    def test_saturated_insights_back_off_without_entering_database(self):
        with patch.object(classecho, "_insight_slots") as state, patch.object(classecho.insights, "read") as read:
            state.get.return_value.acquire = anyio.sleep_forever
            reply = self.read("insights")
            self.assertEqual(reply.status_code, 429)
            self.assertEqual(reply.headers["Retry-After"], "2")
            self.assertEqual(reply.headers["Cache-Control"], "no-store")
            read.assert_not_called()
            state.get.return_value.release.assert_not_called()
            self.assertEqual(self.snap()["status"], "live")

    def test_scopes_and_projection_revoke(self):
        core = self.snap()
        self.assertTrue(core["draw_allowed"])
        self.assertFalse(core["insights_allowed"])
        self.assertEqual(self.read("insights").status_code, 404)
        gen = fixture.key()
        self.assertTrue(stream._join(self.a["token"], self.room, gen))
        with patch.dict(os.environ, CLASSECHO_ASSISTANT_PROFILES="410=context,411=enhanced"):
            limited = self.snap(projection=core["projection"])
            self.assertTrue(limited["reset"] and limited["assistant_allowed"])
            self.assertNotIn("draw_allowed", limited)
            self.assertNotIn("draw_allowed", self.snap(self.a))
            self.call("status", expect=404)
            self.assertIsNone(stream._join(self.b["token"], self.room, fixture.key()))
            self.assertEqual(stream._room_state(self.room, {gen: self.now}), {})
        with patch.dict(os.environ, CLASSECHO_ASSISTANT_PROFILES="410=enhanced"):
            self.assertTrue(self.snap()["insights_allowed"])
            with patch.dict(os.environ, CLASSECHO_INSIGHTS="0"):
                self.assertFalse(self.snap()["insights_allowed"])
                self.assertEqual(self.read("insights").status_code, 404)

    def test_stop_revokes_invitation_and_cannot_resume_after_pause(self):
        self.start()
        self.pick(question="只发给一人", relay=True)
        invite = self.call("fetch", self.a)["invite"]
        self.action("received", invite, self.a)
        self.action("shown", invite, self.a)
        before, student = self.snap(), self.snap(self.a)
        body = command(epoch=1, version=1)
        result = self.stop(body=body)
        self.assertEqual(result["assistant_closed"], dict(total=1, confirmed=0, skipped=0, revoked=1, unconfirmed=1))
        self.assertEqual(self.stop(body=body), result)
        self.assertEqual(self.stop(), result)
        self.stop(body={**body, "deadline": body["deadline"]-1}, expected=409)
        after = self.snap(projection=before["projection"])
        for k in ("version", "epoch", "capabilities", "status", "members", "cursor_no"):
            self.assertEqual(after[k], before[k])
        self.assertEqual(after["assistant_closed"], result["assistant_closed"])
        self.assertTrue(after["reset"])
        self.assertNotIn("assistant_allowed", after)
        learner = self.snap(self.a, projection=student["projection"])
        self.assertTrue(learner["reset"])
        self.assertNotIn("assistant_closed", learner)
        self.assertNotIn("draw_allowed", learner)
        self.assertNotIn("assistant_closed", self.snap(self.second))
        self.assertEqual(stream._room_state(self.room, {}), {})
        self.assertIsNone(stream._join(self.a["token"], self.room, fixture.key()))
        self.call("fetch", self.a, expect=404)
        self.call("draw", round_id=self.round, expect=404)
        self.assertEqual(self.read("context").status_code, 404)
        with get_db_connection() as c:
            self.assertIsNone(c.execute("SELECT envelope FROM ce_draw_deliveries").fetchone()[0])
            self.assertFalse(c.execute("SELECT 1 FROM ce_draw_presence").fetchone())
            rows = c.execute("SELECT receipt FROM ce_commands WHERE action='assistant-stop'").fetchall()
            self.assertEqual(len(rows), 1)
            for secret in ("只发给一人", "S501", invite["result_id"]):
                self.assertNotIn(secret, rows[0][0])
        self.control(self.host, "pause")
        self.control(self.host, "resume")
        self.assertIn("assistant_closed", self.snap())
        self.assertEqual(self.control(self.host, "end")["handoff"]["oral_unconfirmed"], 1)
        self.rid = self.create()
        self.assertTrue(self.snap()["assistant_allowed"])

    def test_stale_and_wrong_device_cannot_stop_or_read_receipt(self):
        self.stop(self.a, expected=403)
        self.stop(self.second, expected=403)
        self.stop(body=command(epoch=1, version=2), expected=409)
        self.assertTrue(self.snap()["assistant_allowed"])
        self.start("oral")
        res = self.pick()
        self.action("confirm", res)
        body = command(epoch=1, version=1)
        closed = self.stop(body=body)["assistant_closed"]
        self.assertEqual((closed["total"], closed["confirmed"], closed["unconfirmed"]), (1, 1, 0))
        self.control(self.host, "transfer", target=self.second["device_id"])
        self.control(self.second, "resume")
        self.stop(body=body, expected=409)
        self.assertEqual(self.snap(self.second)["assistant_closed"], closed)
        self.assertNotIn("assistant_closed", self.snap())
