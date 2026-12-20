"""Full synthetic LanShare schema. No business action is performed by a handoff."""

import hashlib
import os
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch
from uuid import uuid4

import test_classecho_resources as resources

from classroom_app.database import get_db_connection
from classroom_app.services import classecho_identity as auth
from tools.classecho_lab import resource_fixture as lab


class Learning(unittest.TestCase):
    call = resources.Resources.call
    pulse = resources.Resources.pulse

    def setUp(self):
        self.enterContext(
            patch.dict(os.environ, CLASSECHO_EVIDENCE="1", CLASSECHO_LEARNING="1")
        )
        resources.Resources.setUp(self)
        self.scope = {"offering": 410, "lesson": 510}
        self.path = "runs/" + self.run + "/"
        self.frame = {"epoch": 1, "version": 2}

    def web(self, op="", i=0, status=200, **body):
        r = self.client.post(
            lab.BASE + "companion/lesson" + op,
            headers={
                "origin": lab.ORIGIN,
                "Cookie": "access_token=" + self.people[i][1],
                "x-classecho-intent": "lesson-v1",
            },
            json=body,
        )
        self.assertEqual(r.status_code, status, r.text[:160])
        return r.json()

    def snap(self, i=1, extra=""):
        r = self.client.get(
            lab.BASE + self.path + "?invitations=true&compact=true" + extra,
            headers=lab.headers(self.people[i][0]),
        )
        self.assertEqual(r.status_code, 200, r.text[:160])
        return r.json()

    def follow(self, key, i=1, status=303):
        r = self.client.get(
            lab.BASE + "visit/" + key,
            headers={"Cookie": "access_token=" + self.people[i][1]},
            follow_redirects=False,
        )
        self.assertEqual(r.status_code, status, r.text[:160])
        return r.headers.get("location")

    def test_no_passive_learning_or_network_credit(self):
        from types import SimpleNamespace

        from classroom_app import dependencies
        from classroom_app.services import login_attendance_access_service as ledger

        user = {"role": "student", "id": 1}
        response = SimpleNamespace(
            status_code=200, headers={"content-type": "application/json"}
        )
        paths = [
            ("GET", lab.BASE + "runs/" + self.run, False),
            ("GET", lab.BASE + "resource-stream/" + uuid4().hex, False),
            ("POST", lab.BASE + "resource-actions", False),
            ("POST", lab.BASE + "companion/lesson", False),
            ("POST", lab.BASE + "recordings/" + uuid4().hex + "/withdraw", False),
            ("GET", "/api/software-tools/" + uuid4().hex + "/download", False),
            ("GET", "/api/materials/42/content", True),
            ("GET", "/materials/document-preview/42", True),
            ("GET", "/materials/download/42", True),
            ("POST", "/api/polls/1/vote", True),
        ]
        for method, path, expected in paths:
            req = SimpleNamespace(
                method=method,
                url=SimpleNamespace(path=path),
                headers={"X-ClassEcho-Intent": "lesson-v1"},
                state=SimpleNamespace(attendance_user=user),
            )
            self.assertEqual(
                ledger.completed_operation(req, response) is user, expected, path
            )
            if path.startswith(lab.BASE):
                with (
                    patch.object(
                        dependencies, "validate_authenticated_user_identity"
                    ) as verify,
                    patch.object(ledger, "observe_authenticated_request") as observe,
                ):
                    dependencies._observe_active_student(req, user)
                    verify.assert_not_called()
                    observe.assert_not_called()

        def counts():
            with get_db_connection() as c:
                return [
                    c.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                    for table in (
                        "login_attendance_access",
                        "behavior_write_inbox",
                        "classroom_behavior_events",
                        "student_login_audit_logs",
                        "ce_commands",
                        "ce_participants",
                        "poll_ballots",
                        "classroom_live_responses",
                    )
                ]

        before = counts()
        with ThreadPoolExecutor(5) as pool:
            list(pool.map(self.snap, [1, 2, 3, 4, 5] * 2))
        for i in range(1, 6):
            self.pulse(i)
        self.web(action="studio", **self.scope)
        self.assertEqual(before, counts())

    def test_shared_web_replay_and_session_change(self):
        from tools.classecho_lab.companion.fixture import web

        action = "companion/lesson/claim"
        key = self.web(action="archive", **self.scope)
        self.call(0, action, action="archive", **self.scope, **key)
        self.web("/archive", **key)
        with get_db_connection() as c:
            digest = c.execute(
                "SELECT web_digest FROM ce_lesson_links WHERE link_id=?",
                (auth.digest(key["intent"]),),
            ).fetchone()[0]
            auth.mark_shared_web(
                c, {"public_device": True, "role": "teacher", "actor": 101}, digest
            )
        self.call(0, action, action="archive", **self.scope, **key)
        self.web("/archive", status=403, **key)
        fresh = self.web(action="archive", **self.scope)
        self.call(0, action, action="archive", **self.scope, **fresh)
        self.web("/archive", **fresh)
        with get_db_connection() as c:
            web(c, 101)
        self.call(0, action, 403, action="archive", **self.scope, **fresh)

    def test_limited_invites(self):
        a = self.snap()
        self.assertEqual(a["invitations"], [])
        delta = self.snap(extra="&i=1")
        path = self.path + "reminders"
        args = dict(
            kind="remind", target=self.nodes[1], request_id=uuid4().hex, **self.frame
        )
        self.call(1, path, 403, **args)
        answer = self.call(0, path, **args)
        self.assertEqual(answer, self.call(0, path, **args))
        b = self.snap(extra="&projection=" + a["projection"])
        self.assertTrue(b["same"])
        self.assertEqual(b["invitations"][0]["kind"], "remind")
        changed = self.snap(extra="&i=1&projection="+delta["projection"])
        self.assertEqual(changed["invitations"], b["invitations"])
        tag = "&i=1&projection=" + changed["projection"]
        same = self.snap(extra=tag)
        self.assertTrue(same["same"])
        self.assertNotIn("invitations", same)
        with patch.dict(os.environ, CLASSECHO_COMPANION_ROLES="teacher"):
            self.assertEqual(self.snap(extra=tag)["invitations"], [])
        self.assertEqual(self.snap(2)["invitations"], [])
        self.call(0, path, kind="stop", request_id=args["request_id"], **self.frame)
        self.assertFalse(self.snap()["invitations"])
        self.assertEqual(self.snap(extra=tag)["invitations"], [])
        self.call(0, path, 409, **args)
        key = uuid4().hex
        self.call(0, path, kind="discussion", request_id=key, **self.frame)
        item = self.snap()["invitations"][0]
        v = dict(kind=item["kind"], ref=item["ref"], **self.frame)
        self.call(2, self.path + "visit", 409, **v)
        link = self.call(1, self.path + "visit", **v)["link"]
        self.follow(link, 2, 403)
        self.assertEqual(self.follow(link), "/classroom/410?tab=discussion")
        self.follow(link, status=409)
        link = self.call(1, self.path + "visit", **v)["link"]
        self.call(0, path, kind="stop", request_id=key, **self.frame)
        self.follow(link, status=409)
        self.call(1, self.path + "visit", 409, **v)
        with patch.dict(os.environ, CLASSECHO_LEARNING="0"):
            self.assertNotIn("invitations", self.snap())
            self.call(1, self.path + "visit", 404, **v)

    @patch("classroom_app.services.classecho_learning.secrets.randbelow", return_value=0)
    def test_expired_reminders_and_exam_at_browser_handoff(self, force_cleanup):
        from fastapi import HTTPException

        from classroom_app.services import classecho_runs

        rid = uuid4().hex
        self.call(
            0, self.path + "reminders", kind="discussion", request_id=rid, **self.frame
        )
        item = self.snap()["invitations"][0]
        candidate = {"kind": "discussion", "ref": item["ref"], **self.frame}
        ticket = self.call(1, self.path + "visit", **candidate)["link"]
        with patch.object(
            classecho_runs,
            "ensure_ai_workspace_access",
            side_effect=HTTPException(403, "考试"),
        ):
            self.follow(ticket, status=403)
            self.call(1, self.path + "visit", 403, **candidate)
        with get_db_connection() as c:
            c.execute("UPDATE ce_lesson_reminders SET expires=1")
        self.assertFalse(self.snap()["invitations"])
        self.follow(ticket, status=409)
        self.call(
            0,
            self.path + "reminders",
            409,
            kind="discussion",
            request_id=rid,
            **self.frame,
        )
        self.call(1, self.path + "visit", 422, **{**candidate, "kind": "submit"})
        self.call(1, self.path + "visit", 422, **candidate, url="file:///irrelevant")

    def test_poll_and_quiz(self):
        with get_db_connection() as c:
            c.execute("""INSERT INTO polls(id,owner_role,owner_user_pk,owner_name,title,description,vote_type,status,origin,origin_class_offering_id,audience_scope,allow_change,max_changes,result_visibility,created_at,updated_at,settings_json)
            VALUES(1,'teacher',101,'Teacher','secret','body','single','active','classroom',410,'custom',0,0,'closed','1','1','{}')""")
            c.execute(
                "INSERT INTO poll_assignments(poll_id,class_offering_id,assigned_by_role,assigned_by_user_pk,created_at) VALUES(1,410,'teacher',101,'1')"
            )
            c.execute(
                "INSERT INTO poll_participants(poll_id,student_id,created_at) VALUES(1,1,'1')"
            )
            c.execute("""INSERT INTO classroom_live_activities(class_offering_id,kind,title,prompt,status,allow_anonymous,show_results,created_by_teacher_id,created_by_name,created_at,updated_at,started_at,settings_json)
            VALUES(410,'quiz','secret','secret','active',1,'closed',101,'Teacher','1','1','1','{}')""")
        with ThreadPoolExecutor(5) as pool:
            cards = list(pool.map(lambda i: self.snap(i)["invitations"], range(1, 6)))
        self.assertNotIn("secret", str(cards))
        self.assertEqual([len(x) for x in cards], [2, 1, 1, 1, 1])
        for item in cards[0]:
            self.assertEqual(set(item), {"kind", "ref", "expires"})
            v = dict(kind=item["kind"], ref=item["ref"], **self.frame)
            link = self.call(1, self.path + "visit", **v)["link"]
            self.assertEqual(
                self.follow(link),
                "/classroom/410?tab="
                + ("polls" if item["kind"] == "poll" else "interaction"),
            )
        with get_db_connection() as c:
            for table in ["poll_ballots", "classroom_live_responses"]:
                self.assertEqual(
                    c.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0], 0
                )
            c.execute("UPDATE polls SET audience_scope='class'")
            c.execute("CREATE TABLE IF NOT EXISTS classroom_retake_students(class_offering_id INTEGER,student_id INTEGER,status TEXT)")
            c.execute("INSERT INTO classroom_retake_students(class_offering_id,student_id,status) VALUES(410,2,'confirmed')")
        self.assertEqual([i["kind"] for i in self.snap(2)["invitations"]], ["quiz"])
        self.assertEqual([i["kind"] for i in self.snap(3)["invitations"]], ["quiz","poll"])
        with get_db_connection() as c:
            c.execute("UPDATE polls SET deadline_at='2000-01-01T00:00:00+00:00'")
            c.execute("UPDATE classroom_live_activities SET status='closed'")
        self.assertFalse(self.snap()["invitations"])
        self.call(1, self.path + "visit", 409, **v)

    def test_identity_and_frozen_frame(self):
        op = "companion/lesson/claim"
        self.web(i=1, status=403, action="studio", **self.scope)
        for act in ("studio", "bookmark"):
            q = dict(action=act, **self.scope)
            q.update(self.web(**q))
            self.call(1, op, 403, **q)
            self.call(0, op, 403, **{**q, "action": "archive"})
            self.call(0, op, 403, **{**q, "lesson": 511})
            result = self.call(0, op, **q)
            self.assertEqual(result["run_id"], self.run)
            if act == "bookmark":
                self.assertFalse(result["replay"])
                self.assertTrue(self.call(0, op, **q)["replay"])
        with get_db_connection() as c:
            c.execute("UPDATE ce_runs SET version=version+1")
        self.call(0, op, 409, **q)
        with get_db_connection() as c:
            c.execute("UPDATE ce_lesson_links SET expires=1")
        self.call(0, op, 410, **q)

    def test_archive(self):
        op = "companion/lesson/claim"
        key = self.web(action="archive", **self.scope)
        self.call(0, op, action="archive", preview=True, **self.scope, **key)
        self.web("/archive", status=403, **key)
        self.call(0, op, action="archive", **self.scope, **key)
        self.web("/archive", i=1, status=403, **key)
        with patch.dict(os.environ, CLASSECHO_RECORDING_LINK="0"):
            self.web("/archive", status=404, **key)
            self.web(action="review", rec=uuid4().hex, rev=1, seq=1, status=404, **self.scope)
        with patch.dict(os.environ, CLASSECHO_COMPANION_OFFERINGS="411"):
            self.web("/archive", status=403, **key)
        rec = uuid4().hex
        base = "recordings/" + rec + "/"
        self.call(
            0,
            base + "register",
            request_id=uuid4().hex,
            run_id=self.run,
            base_rev=0,
            storage_confirmed=True,
        )
        rows = [
            {
                "seq": i + 1,
                "start_ms": i * 4000,
                "end_ms": (i + 1) * 4000,
                "origin": "teacher",
                "uncertain": False,
                "body": "<script>secret</script>",
                "prior": [],
            }
            for i in range(12)
        ]
        digest = hashlib.sha256(
            "".join(auth.canonical(x) + "\n" for x in rows).encode()
        ).hexdigest()
        self.call(0, base + "batches", request_id=uuid4().hex, rev=1, segments=rows)
        detail = dict(rec=rec, rev=1, **key)
        self.web("/archive", status=409, **detail)
        self.assertFalse(self.web("/archive", **key)["items"])
        self.call(
            0,
            base + "seal",
            request_id=uuid4().hex,
            rev=1,
            total=12,
            duration_ms=48000,
            digest=digest,
            notes=[],
        )
        self.assertEqual(len(self.web("/archive", **key)["items"]), 1)
        self.assertFalse(self.web("/archive", **detail)["agent_ok"])
        self.call(0, base + "grant-model", rev=1, digest=digest, grant_version=0)
        self.assertTrue(self.web("/archive", **detail)["agent_ok"])
        self.call(0, base + "revoke-model")
        self.assertFalse(self.web("/archive", **detail)["agent_ok"])
        self.assertEqual(len(self.web("/archive", **detail)["segments"]), 10)
        self.assertEqual(len(self.web("/archive", after=10, **detail)["segments"]), 2)
        self.web("/archive", status=409, **{**detail, "rev": 2})
        q = self.web(action="review", rec=rec, rev=1, seq=11, **self.scope)
        review = dict(action="review", **self.scope, **q)
        result = self.call(0, op, **review)
        self.assertNotIn("secret", str(result))
        self.assertEqual(
            (result["seq"], result["start_ms"], result["digest"]), (11, 40000, digest)
        )
        with get_db_connection() as c:
            c.execute("UPDATE ce_devices SET public_device=1 WHERE role='teacher'")
        self.call(0, op, 403, **review)
        self.web("/archive", status=403, **detail)
        self.call(0, base + "grant-model", 403, rev=1, digest=digest, grant_version=0)
        with get_db_connection() as c:
            c.execute("UPDATE ce_devices SET public_device=0")
        self.call(0, base + "withdraw")
        self.call(0, op, 410, **review)
        self.web("/archive", status=410, **detail)
