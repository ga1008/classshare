"""Isolated private draw transport, expiry and fallback tests."""

import os
import unittest
from unittest.mock import patch

from starlette.websockets import WebSocketDisconnect

import test_classecho_draw as fixture
from classroom_app.database import get_db_connection
from classroom_app.services import classecho_invitation_stream as stream, scheduled_task_service as scheduler
from tools.classecho_lab.resource_fixture import headers


class InvitationStream(unittest.TestCase):
    # Share the test data and HTTP client, without executing the common cases twice.
    create = fixture.PrivateDraw.create
    control = fixture.PrivateDraw.control
    heartbeat = fixture.PrivateDraw.heartbeat
    frame = fixture.PrivateDraw.frame
    call = fixture.PrivateDraw.call
    start = fixture.PrivateDraw.start
    pick = fixture.PrivateDraw.pick

    def setUp(self):
        fixture.PrivateDraw.setUp(self)
        self.enterContext(patch.object(stream, "_ms", side_effect=lambda: self.now))
        self.room = (self.rid, self.epoch, self.version)
        self.route = self.url + "/draw/hints"

    def test_no_browser_no_query_no_teacher(self):
        for suffix, h in (("?token=forbidden", headers(self.a["token"])),
                          ("", {**headers(self.a["token"]), "Origin": "https://example.invalid"}),
                          ("", {})):
            with self.assertRaises(WebSocketDisconnect):
                with self.client.websocket_connect(self.route + suffix, headers=h):
                    self.fail("WebSocket accepted unsafe credentials")
        for identity, hello in ((self.host,"v1.1.1"), (self.a,"v1.1.2"), (self.a,"wrong")):
            with self.client.websocket_connect(self.route, headers=headers(identity["token"])) as sock:
                sock.send_text(hello)
                with self.assertRaises(WebSocketDisconnect):
                    sock.receive_text()

    def test_old_socket_cannot_renew_or_delete_replacement(self):
        old, new = fixture.key(), fixture.key()
        for generation in (old, new):
            self.assertEqual(stream._join(self.a["token"], self.room, generation), self.a["device_id"])
        stream._leave(self.rid, old)
        self.assertEqual(stream._room_state(self.room, {}), {new: None})
        self.start()
        res = self.pick(question="测试问题", relay=True)
        self.assertEqual(stream._room_state(self.room, {old:self.now}), {new:(res["result_id"], 1)})
        self.now += 5001
        self.assertEqual(stream._room_state(self.room, {old:self.now, new:self.now}), {})
        self.call("fetch", self.a, expect=403)
        stream._leave(self.rid, new)

    def test_remote_disable_fails_closed_and_maintenance_erases_ciphertext(self):
        gen = fixture.key()
        stream._join(self.a["token"], self.room, gen)
        self.start()
        res = self.pick(question="题干", relay=True)
        with patch.dict(os.environ, CLASSECHO_DRAW="0"):
            self.assertEqual(stream._room_state(self.room, {}), {})
            self.call("fetch", self.a, expect=404)
            reply = self.client.get(self.url, headers=headers(self.a["token"]))
            self.assertNotIn("draw_allowed", reply.json())
            with get_db_connection() as c:
                c.execute("UPDATE ce_draw_deliveries SET expires_ms=? WHERE result_id=?", (self.now-1, res["result_id"]))
            scheduler._sweep_draw_invitations()
            with get_db_connection() as c:
                self.assertIsNone(c.execute("SELECT envelope FROM ce_draw_deliveries WHERE result_id=?",
                                            (res["result_id"],)).fetchone()[0])

    def test_malformed_actions_are_private(self):
        for extra in ({"question":"private-123"}, {"question":"private-123","relay":1},
                      {"question":"private-123","relay":True,"actor":501}, {"revision":0}):
            response = self.client.post(self.url + "/draw", json=self.frame("draw", round_id=fixture.key(), **extra),
                                        headers=headers(self.host["token"]))
            self.assertEqual(response.status_code,422)
            self.assertNotIn("private-123",response.text)
            self.assertEqual(response.headers.get("cache-control"),"no-store")

    def test_handoff_never_implies_confirmation(self):
        self.start("oral")
        self.pick()
        self.assertEqual(self.control(self.host, "end")["handoff"]["oral_unconfirmed"], 1)
        with get_db_connection() as c:
            self.assertEqual(c.execute("SELECT SUM(confirmed) FROM ce_draw_results").fetchone()[0], 0)
            self.assertEqual(c.execute("SELECT COUNT(*) FROM ce_draw_presence").fetchone()[0], 0)
