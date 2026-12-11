"""Conditional ETag / 304 tests for private message GET endpoints (WP-05)."""
from __future__ import annotations

import unittest
from unittest.mock import patch

from fastapi import HTTPException, Request, Response

from classroom_app.routers import message_center as router
from classroom_app.services import agent_platform_request_registry as request_registry
from classroom_app.services.conditional_response import PRIVATE_NO_STORE


def _make_request(path: str, headers: dict[str, str] | None = None) -> Request:
    raw = [
        (str(name).lower().encode("latin-1"), str(value).encode("latin-1"))
        for name, value in (headers or {}).items()
    ]
    return Request({"type": "http", "method": "GET", "path": path, "headers": raw})


class _FakeConn:
    def __init__(self) -> None:
        self.commits = 0

    def commit(self) -> None:
        self.commits += 1

    def __enter__(self) -> "_FakeConn":
        return self

    def __exit__(self, *_exc) -> bool:
        return False


class PrivateMessageConditionalTests(unittest.TestCase):
    USER = {"role": "student", "id": 7, "name": "张三"}

    def test_private_contacts_conditional_200_304_and_rotation(self):
        contacts = [{"identity": "teacher:1", "display_name": "王老师", "unread_count": 1}]
        conn = _FakeConn()
        with patch.object(router, "get_db_connection", return_value=conn), \
             patch.object(router, "list_private_message_contacts", side_effect=lambda _c, _u: list(contacts)):
            resp1 = Response()
            body1 = router.api_private_message_contacts(
                request=_make_request("/api/message-center/private/contacts"),
                response=resp1,
                user=self.USER,
            )
            self.assertEqual(body1, {"status": "success", "contacts": contacts})
            etag1 = resp1.headers["etag"]
            self.assertTrue(etag1.startswith('W/"'))
            self.assertEqual(resp1.headers["cache-control"], PRIVATE_NO_STORE)
            self.assertIn("accept-encoding", resp1.headers["vary"].lower())

            resp2 = Response()
            not_mod = router.api_private_message_contacts(
                request=_make_request("/api/message-center/private/contacts", {"If-None-Match": etag1}),
                response=resp2,
                user=self.USER,
            )
            self.assertIsInstance(not_mod, Response)
            self.assertEqual(not_mod.status_code, 304)
            self.assertEqual(not_mod.body, b"")
            self.assertEqual(not_mod.headers["etag"], etag1)
            self.assertEqual(not_mod.headers["cache-control"], PRIVATE_NO_STORE)

            contacts[0] = {"identity": "teacher:1", "display_name": "王老师", "unread_count": 2}
            resp3 = Response()
            body3 = router.api_private_message_contacts(
                request=_make_request("/api/message-center/private/contacts", {"If-None-Match": etag1}),
                response=resp3,
                user=self.USER,
            )
            self.assertIsInstance(body3, dict)
            self.assertEqual(body3["contacts"][0]["unread_count"], 2)
            self.assertNotEqual(resp3.headers["etag"], etag1)
            self.assertEqual(resp3.headers["cache-control"], PRIVATE_NO_STORE)

    def test_classroom_private_contacts_conditional_200_304_and_errors(self):
        state = {
            "contacts": [{"identity": "teacher:1", "display_name": "王老师", "unread_count": 0}],
            "limits": {"max_attachment_count": 5, "max_attachment_bytes": 1024},
        }
        conn = _FakeConn()
        with patch.object(router, "get_db_connection", return_value=conn), \
             patch.object(router, "list_classroom_private_message_contacts", side_effect=lambda _c, _u, _oid: dict(state)):
            resp1 = Response()
            body1 = router.api_classroom_private_message_contacts(
                class_offering_id=42,
                request=_make_request("/api/classrooms/42/private/contacts"),
                response=resp1,
                user=self.USER,
            )
            self.assertEqual(body1["status"], "success")
            etag1 = resp1.headers["etag"]
            self.assertEqual(resp1.headers["cache-control"], PRIVATE_NO_STORE)

            not_mod = router.api_classroom_private_message_contacts(
                class_offering_id=42,
                request=_make_request("/api/classrooms/42/private/contacts", {"If-None-Match": etag1}),
                response=Response(),
                user=self.USER,
            )
            self.assertIsInstance(not_mod, Response)
            self.assertEqual(not_mod.status_code, 304)
            self.assertEqual(not_mod.body, b"")
            self.assertEqual(not_mod.headers["cache-control"], PRIVATE_NO_STORE)

        with patch.object(router, "get_db_connection", return_value=conn), \
             patch.object(router, "list_classroom_private_message_contacts", side_effect=PermissionError("forbidden")):
            with self.assertRaises(HTTPException) as ctx:
                router.api_classroom_private_message_contacts(
                    class_offering_id=42,
                    request=_make_request("/api/classrooms/42/private/contacts"),
                    response=Response(),
                    user=self.USER,
                )
            self.assertEqual(ctx.exception.status_code, 403)

    def test_private_conversation_preserves_mark_read_commit_on_304(self):
        conversation_state = {
            "contact": {"identity": "teacher:1", "display_name": "王老师"},
            "messages": [{"id": 10, "content": "你好"}],
        }
        summary_state = {"total_unread": 0, "private_unread": 0}
        conn = _FakeConn()
        conv_calls = 0

        def _fake_get_conv(_conn, _user, **_kwargs):
            nonlocal conv_calls
            conv_calls += 1
            return {
                "contact": dict(conversation_state["contact"]),
                "messages": [dict(m) for m in conversation_state["messages"]],
            }

        with patch.object(router, "get_db_connection", return_value=conn), \
             patch.object(router, "get_private_message_conversation", side_effect=_fake_get_conv), \
             patch.object(router, "get_message_center_summary", side_effect=lambda _c, _u: dict(summary_state)):
            resp1 = Response()
            body1 = router.api_private_message_conversation(
                request=_make_request("/api/message-center/private/conversation"),
                response=resp1,
                contact="teacher:1",
                scope=42,
                limit=120,
                user=self.USER,
            )
            self.assertEqual(body1["status"], "success")
            self.assertEqual(conv_calls, 1)
            self.assertEqual(conn.commits, 1)
            etag1 = resp1.headers["etag"]
            self.assertEqual(resp1.headers["cache-control"], PRIVATE_NO_STORE)

            not_mod = router.api_private_message_conversation(
                request=_make_request("/api/message-center/private/conversation", {"If-None-Match": etag1}),
                response=Response(),
                contact="teacher:1",
                scope=42,
                limit=120,
                user=self.USER,
            )
            self.assertIsInstance(not_mod, Response)
            self.assertEqual(not_mod.status_code, 304)
            self.assertEqual(not_mod.body, b"")
            self.assertEqual(not_mod.headers["etag"], etag1)
            self.assertEqual(not_mod.headers["cache-control"], PRIVATE_NO_STORE)
            # Mark-read side effect and commit still run before ETag short-circuit.
            self.assertEqual(conv_calls, 2)
            self.assertEqual(conn.commits, 2)

            conversation_state["messages"].append({"id": 11, "content": "新回复"})
            resp3 = Response()
            body3 = router.api_private_message_conversation(
                request=_make_request("/api/message-center/private/conversation", {"If-None-Match": etag1}),
                response=resp3,
                contact="teacher:1",
                scope=42,
                limit=120,
                user=self.USER,
            )
            self.assertIsInstance(body3, dict)
            self.assertEqual(len(body3["conversation"]["messages"]), 2)
            self.assertNotEqual(resp3.headers["etag"], etag1)
            self.assertEqual(conn.commits, 3)

    def test_agent_platform_capability_digest_matches_private_conversation(self):
        cap = next(c for c in request_registry.CAPABILITIES if c.key == "http.messages.private.open")
        self.assertEqual(
            request_registry.source_digest(router.api_private_message_conversation),
            cap.source_sha256,
        )


if __name__ == "__main__":
    unittest.main()
