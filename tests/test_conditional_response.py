import json
import unittest

from fastapi import Request
from fastapi.responses import JSONResponse

from classroom_app.services.conditional_response import (
    PRIVATE_NO_STORE,
    apply_etag_headers,
    conditional_json,
    classroom_snapshot_response,
    if_none_match_matches,
    not_modified,
    payload_etag,
    payload_etag_ignoring,
    token_etag,
)


def make_request(headers=None) -> Request:
    raw = [
        (str(name).lower().encode("latin-1"), str(value).encode("latin-1"))
        for name, value in (headers or {}).items()
    ]
    return Request({"type": "http", "method": "GET", "path": "/api/x", "headers": raw})


class ClassroomSnapshotTests(unittest.TestCase):
    def test_private_validator(self):
        user = {"id": 42, "role": "student", "session_id": "fixture-a"}
        def request(actor, data, value="", path="/polls/classrooms/3/snapshot"):
            r = make_request({"if-none-match": value})
            r.scope["path"] = path
            return classroom_snapshot_response(r, actor, data)
        response = request(user, {})
        tag = response.headers["etag"]
        self.assertEqual(response.headers["cache-control"], "private, no-store")
        self.assertNotIn("fixture-a", response.body.decode())
        self.assertEqual(304, request(user, {}, tag).status_code)
        for identity in ({"role": "teacher"}, {"id": 44}, {"session_id": "fixture-b"}):
            self.assertEqual(200, request(user | identity, {}, tag).status_code)
        self.assertEqual(200, request(user, {}, tag, "/polls/classrooms/4/snapshot").status_code)
        self.assertEqual(200, request(user, {"polls": [1]}, tag).status_code)
        self.assertEqual(200, request(user, {}, "*").status_code)


class PayloadEtagTests(unittest.TestCase):
    def test_same_payload_yields_same_weak_validator(self):
        payload = {"status": "success", "rows": [1, 2, 3]}
        self.assertEqual(payload_etag(payload), payload_etag(json.loads(json.dumps(payload))))
        self.assertTrue(payload_etag(payload).startswith('W/"'))

    def test_any_content_change_changes_the_validator(self):
        base = {"status": "success", "score": 90}
        self.assertNotEqual(payload_etag(base), payload_etag({**base, "score": 91}))
        self.assertNotEqual(payload_etag(base), payload_etag({"status": "success"}))
        self.assertNotEqual(payload_etag({}), payload_etag([]))

    def test_token_validator_is_stable_and_content_bound(self):
        self.assertEqual(token_etag("class:7:v12"), token_etag("class:7:v12"))
        self.assertNotEqual(token_etag("class:7:v12"), token_etag("class:7:v13"))

    def test_ignored_fields_keep_a_clock_volatile_payload_stable(self):
        base = {"status": "success", "assignment": {"id": 4, "server_now": "2026-12-11T10:00:00"}}
        later = {"status": "success", "assignment": {"id": 4, "server_now": "2026-12-11T10:00:01"}}
        ignore = {"assignment": frozenset({"server_now"})}
        self.assertEqual(
            payload_etag_ignoring(base, ignore=ignore),
            payload_etag_ignoring(later, ignore=ignore),
        )
        self.assertNotEqual(payload_etag(base), payload_etag(later))
        # A real change still rotates the validator.
        changed = {"status": "success", "assignment": {"id": 5, "server_now": "2026-12-11T10:00:01"}}
        self.assertNotEqual(
            payload_etag_ignoring(base, ignore=ignore),
            payload_etag_ignoring(changed, ignore=ignore),
        )


class IfNoneMatchTests(unittest.TestCase):
    def test_absent_header_never_matches(self):
        self.assertFalse(if_none_match_matches(make_request(), token_etag("v1")))

    def test_exact_and_weak_forms_match(self):
        etag = token_etag("v1")
        self.assertTrue(if_none_match_matches(make_request({"If-None-Match": etag}), etag))
        self.assertTrue(if_none_match_matches(make_request({"If-None-Match": etag[2:]}), etag))
        self.assertTrue(if_none_match_matches(make_request({"If-None-Match": f"W/{etag[2:]}"}), etag))

    def test_lists_and_wildcard_are_honoured(self):
        etag = token_etag("v1")
        self.assertTrue(if_none_match_matches(
            make_request({"If-None-Match": f'W/"other", {etag}'}), etag))
        self.assertTrue(if_none_match_matches(make_request({"If-None-Match": "*"}), etag))

    def test_unrelated_validator_does_not_match(self):
        etag = token_etag("v1")
        self.assertFalse(if_none_match_matches(
            make_request({"If-None-Match": token_etag("v2")}), etag))


class ConditionalJsonTests(unittest.TestCase):
    def test_first_request_returns_body_and_validator(self):
        payload = {"status": "success", "rows": [{"id": 1}]}
        response = conditional_json(make_request(), payload)
        self.assertEqual(200, response.status_code)
        self.assertEqual(payload, json.loads(response.body))
        self.assertEqual(payload_etag(payload), response.headers["etag"])
        self.assertEqual("private, no-cache", response.headers["cache-control"])
        self.assertIn("accept-encoding", response.headers["vary"].lower())

    def test_matching_request_returns_empty_304(self):
        payload = {"status": "success", "rows": [{"id": 1}]}
        etag = payload_etag(payload)
        response = conditional_json(make_request({"If-None-Match": etag}), payload)
        self.assertEqual(304, response.status_code)
        self.assertEqual(b"", response.body)
        self.assertEqual(etag, response.headers["etag"])
        self.assertEqual("private, no-cache", response.headers["cache-control"])

    def test_header_helper_marks_a_validated_200(self):
        response = JSONResponse({"ok": True})
        apply_etag_headers(response, token_etag("v1"))
        self.assertEqual(token_etag("v1"), response.headers["etag"])
        self.assertEqual("private, no-cache", response.headers["cache-control"])

    def test_not_modified_never_carries_a_body(self):
        response = not_modified(token_etag("v1"))
        self.assertEqual(304, response.status_code)
        self.assertEqual(b"", response.body)

    def test_custom_cache_control_supports_private_no_store(self):
        etag = token_etag("priv-v1")
        ok_resp = JSONResponse({"secret": True})
        apply_etag_headers(ok_resp, etag, cache_control=PRIVATE_NO_STORE)
        self.assertEqual(etag, ok_resp.headers["etag"])
        self.assertEqual("private, no-store", ok_resp.headers["cache-control"])
        self.assertIn("accept-encoding", ok_resp.headers["vary"].lower())

        not_mod = not_modified(etag, cache_control=PRIVATE_NO_STORE)
        self.assertEqual(304, not_mod.status_code)
        self.assertEqual(b"", not_mod.body)
        self.assertEqual(etag, not_mod.headers["etag"])
        self.assertEqual("private, no-store", not_mod.headers["cache-control"])


if __name__ == "__main__":
    unittest.main()
