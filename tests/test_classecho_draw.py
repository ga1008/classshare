"""R2 private invitation protocol tests. All users, devices and questions are synthetic."""

from concurrent.futures import ThreadPoolExecutor
from collections import Counter
from datetime import datetime, timedelta
import json
import os
import unittest
from unittest.mock import patch
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient

from classroom_app import config
from classroom_app.database import get_db_connection
from classroom_app.db.schema_classecho import ensure_classecho_schema
from classroom_app.routers import classecho
from classroom_app.services import assignment_student_window_service
from classroom_app.services import classecho_draw as draw
from classroom_app.services import classecho_draw_pool as pool
from classroom_app.services import classecho_identity as auth
from classroom_app.services import classecho_runs as runs
from classroom_app.services.academic_service import CHINA_TZ
from sqlite_database_fixture import isolated_sqlite_database
from tools.classecho_lab.phase_b_fixture import device, seed_activity
from tools.classecho_lab.resource_fixture import BASE, command, headers


def key():
    return uuid4().hex


class PrivateDraw(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, CLASSECHO_ENABLED="1", CLASSECHO_ASSISTANT="1",
                                     CLASSECHO_DRAW="1", CLASSECHO_DRAW_SEMESTER="0",
                                     CLASSECHO_COMPANION_ROLES="teacher,student", CLASSECHO_COMPANION_OFFERINGS="410"))
        self.enterContext(patch.object(config, "SECRET_KEY", key()))
        self.enterContext(patch.object(assignment_student_window_service, "_SCHEMA_READY", False))
        self.enterContext(isolated_sqlite_database())
        app = FastAPI()
        app.include_router(classecho.router)
        self.client = self.enterContext(TestClient(app))
        self.now = draw._now()
        self.enterContext(patch.object(draw, "_now", side_effect=lambda: self.now))
        with get_db_connection() as c:
            ensure_classecho_schema(c)
            seed_activity(c, "test")
            c.execute("UPDATE students SET name=student_id_number")
            c.execute("UPDATE class_offerings SET semester='2026-A'")
            self.host = device(c, "teacher", 101)
            self.second = device(c, "teacher", 101)
            self.a = device(c, "student", 501)
            self.b = device(c, "student", 502)
            self.twin = device(c, "student", 501)
        self.rid = self.create()
        self.epoch, self.version = 1, 1
        for who in (self.a, self.b, self.second, self.twin):
            self.control(who, "join")
        self.heartbeat(self.a)

    def create(self):
        result = self.client.post(BASE + "classroom-runs", headers=headers(self.host["token"]),
                                  json=command(offering=410, lesson=510))
        self.assertEqual(result.status_code, 200, result.text)
        self.url = BASE + "runs/" + result.json()["run_id"]
        return result.json()["run_id"]

    def control(self, who, op, **data):
        result = self.client.post(self.url + "/" + op, headers=headers(who["token"]),
                                  json=command(epoch=self.epoch, version=self.version, **data))
        self.assertEqual(result.status_code, 200, result.text[:200])
        self.epoch, self.version = result.json()["epoch"], result.json()["version"]
        return result.json()

    def heartbeat(self, *devices):
        with get_db_connection() as c:
            for d in devices:
                c.execute("""INSERT INTO ce_draw_presence(run_id,device_id,epoch,version,seen_ms)
                        VALUES (?,?,?,?,?) ON CONFLICT(run_id,device_id)
                        DO UPDATE SET seen_ms=excluded.seen_ms,epoch=excluded.epoch,version=excluded.version""",
                          (self.rid, d["device_id"], self.epoch, self.version, self.now))

    def semester(self):
        today = datetime.fromtimestamp(self.now / 1000, CHINA_TZ).date()
        with get_db_connection() as c:
            c.execute("""INSERT INTO academic_semesters(id,teacher_id,name,start_date,end_date,week_count)
                         VALUES (71,101,'2026-A',?,?,12)""",
                      ((today-timedelta(days=20)).isoformat(), (today+timedelta(days=60)).isoformat()))
            c.execute("UPDATE class_offerings SET semester_id=71 WHERE id=410")

    def frame(self, op, **fields):
        return {"op": op, "epoch": self.epoch, "version": self.version, "command_id": key(), **fields}

    def call(self, op, who=None, expect=200, **fields):
        response = self.client.post(self.url + "/draw", json=self.frame(op, **fields),
                                    headers=headers((who or self.host)["token"]))
        self.assertEqual(response.status_code, expect, (op, response.text[:300]))
        if expect == 200:
            self.assertEqual(response.headers["cache-control"], "no-store")
        return response.json()

    def start(self, mode="online", **fields):
        self.round = self.call("open", mode=mode, **fields)["round_id"]
        return self.round

    def pick(self, **fields):
        return self.call("draw", round_id=self.round, **fields)["result"]

    def action(self, op, item, who=None, **fields):
        return self.call(op, who, result_id=item["result_id"], revision=item["revision"], **fields)

    def test_no_side_effects_single_device_and_ack_order(self):
        def counts():
            with get_db_connection() as c:
                return {t: c.execute(f"SELECT COUNT(*) AS n FROM {t}").fetchone()["n"]
                        for t in ("ce_events", "ce_members", "ce_participants", "ce_lesson_reminders",
                                  "submissions", "login_attendance_access", "ce_commands", "assignments")}
        initial = counts()
        self.start()
        self.now += 5
        self.heartbeat(self.twin)
        view = self.call("status")
        self.assertEqual((view["present"], view["eligible"], view["remaining"]), (2, 1, 1))
        question = "为什么优先选更长的前缀？"
        result = self.pick(question=question, relay=True)
        self.assertEqual((result["name"], result["state"]), ("S501", "pending"))
        for actor in (self.a, self.b):
            self.assertIsNone(self.call("fetch", actor)["invite"])
            self.action("received", result, actor, expect=409)
            snap = self.client.get(self.url, headers=headers(actor["token"]))
            self.assertNotIn(question, snap.text)
            self.assertNotIn(result["result_id"], snap.text)
        with get_db_connection() as c:
            for name in ("ce_draw_commands", "ce_draw_results", "ce_draw_deliveries"):
                self.assertNotIn(question, repr([tuple(x) for x in c.execute("SELECT * FROM " + name)]))
        invite = self.call("fetch", self.twin)["invite"]
        self.assertEqual(invite["question"], question)
        self.assertNotIn("name", invite)
        self.action("shown", invite, self.twin, expect=409)
        first = key()
        self.action("received", invite, self.twin, command_id=first)
        self.action("ready", invite, self.twin, expect=409)
        self.action("shown", invite, self.twin)
        replay = self.action("received", invite, self.twin, command_id=first)
        self.assertEqual(replay["invite"]["state"], "shown")
        self.action("more", invite, self.twin)
        self.call("draw", round_id=self.round, expect=409)
        self.call("open", round_id=self.round, mode="online", expect=409)
        extended = self.action("extend", result)["result"]
        self.assertEqual(extended["state"], "shown")
        self.assertEqual(extended["expires_ms"], result["expires_ms"] + 10_000)
        self.action("extend", extended, expect=409)
        self.action("ready", invite, self.twin, expect=409)
        self.assertIsNone(self.action("ready", extended, self.twin)["invite"])
        self.assertIsNone(self.call("fetch", self.twin)["invite"])
        self.assertEqual(self.call("status")["result"]["answers"], 0)
        confirm_id = key()
        answered = self.action("confirm", extended, command_id=confirm_id)["result"]
        self.assertEqual(answered["answers"], 1)
        self.assertTrue(answered["confirmed"])
        fixed = self.action("correct", answered)["result"]
        self.assertFalse(fixed["confirmed"])
        self.assertEqual(self.action("confirm", extended, command_id=confirm_id)["result"], fixed)
        self.action("confirm", extended, expect=409)
        self.assertEqual(counts(), initial)

    def test_fence_and_parallel_retry(self):
        self.start()
        canceled = key()
        self.assertIsNone(self.call("status", target=canceled)["result"])
        self.assertEqual(self.call("cancel", target=canceled)["result"]["state"], "cancelled")
        self.assertEqual(self.pick(command_id=canceled)["state"], "cancelled")
        self.assertEqual(self.call("status")["remaining"], 1)
        msg = self.frame("draw", round_id=self.round)
        def go(_):
            return draw.execute(self.host["token"], self.rid, msg)["result"]
        with ThreadPoolExecutor(12) as jobs:
            replies = list(jobs.map(go, range(100)))
        self.assertEqual(len({r["result_id"] for r in replies}), 1)
        self.assertEqual(self.call("cancel", target=msg["command_id"])["result"], replies[0])
        self.call("draw", round_id=self.round, command_id=msg["command_id"],
                  question="changed", relay=True, expect=409)
        with get_db_connection() as c:
            self.assertEqual(c.execute("SELECT COUNT(*) FROM ce_draw_deliveries").fetchone()[0], 1)
        self.action("revoke", replies[0])
        self.action("received", replies[0], self.a, expect=409)
        self.assertEqual(go(None)["state"], "revoked")

    def test_lease_expiry_resend_and_no_unapproved_relay(self):
        self.start()
        self.call("draw", round_id=self.round, question="missing consent", expect=422)
        self.call("draw", round_id=self.round, relay=True, question="答案是 A", expect=422)
        with patch.object(config, "SECRET_KEY", "weak"):
            self.call("draw", round_id=self.round, relay=True, question="哪一页", expect=503)
        first = self.pick(relay=True, question="为什么")
        self.now += 5001
        self.call("fetch", self.a, expect=403)
        blocked = self.call("status")["result"]
        self.assertEqual(blocked["state"], "offline")
        self.heartbeat(self.twin)
        self.action("resend", blocked, expect=409)
        self.now = first["expires_ms"]
        self.heartbeat(self.twin)
        again = self.action("resend", blocked)["result"]
        self.assertEqual((again["state"], again["drawn"]), ("pending", 1))
        self.assertIsNone(self.call("fetch", self.a)["invite"])
        self.assertEqual(self.call("fetch", self.twin)["invite"]["question"], "")
        self.action("received", again, self.twin)
        self.action("shown", again, self.twin)
        self.now = again["expires_ms"]
        self.action("skip", again, self.twin, expect=409)
        end = self.call("status")["result"]
        self.assertTrue(end["shown"])
        self.assertEqual(end["state"], "expired")
        self.assertIsNone(self.call("fetch", self.twin)["invite"])
        self.assertEqual(end["answers"], 0)

    def test_rejoin_transfer_reopen_and_cancel(self):
        self.start()
        first = self.pick()
        self.heartbeat(self.b)
        self.assertEqual(self.call("status")["remaining"], 0)
        self.assertTrue(self.call("status")["exhausted"])
        self.control(self.a, "leave")
        self.assertEqual(self.call("status")["result"]["state"], "offline")
        self.control(self.a, "join")
        self.heartbeat(self.a)
        self.assertIsNone(self.call("fetch", self.a)["invite"])
        self.call("refresh", round_id=self.round)
        self.assertEqual(self.call("status")["remaining"], 1)
        second = self.pick()
        self.assertNotEqual(first["name"], second["name"])
        self.control(self.host, "transfer", target=self.second["device_id"])
        self.control(self.second, "resume")
        self.call("status", expect=403)
        self.host = self.second
        self.heartbeat(self.a, self.b)
        self.call("draw", round_id=self.round, command_id=first["command_id"], expect=409)
        view = self.call("status")
        self.assertEqual((view["round_id"],view["remaining"]), (self.round, 0))
        self.assertEqual(view["result"]["state"], "revoked")
        self.call("open", mode="oral", expect=409)
        self.start("oral", round_id=self.round)
        self.assertEqual(self.call("status")["remaining"], 2)

    def test_disabled_stale_and_revocation(self):
        self.call("fetch", self.host, expect=403)
        self.call("status", self.a, expect=403)
        self.call("status", self.second, expect=403)
        self.call("status", epoch=2, expect=409)
        self.call("status", version=2, expect=409)
        for flag in ("DRAW", "ASSISTANT", "ENABLED"):
            with patch.dict(os.environ, {"CLASSECHO_" + flag: "0"}):
                self.call("status", expect=404)
        self.start()
        denied = key()
        self.now += 6000
        self.assertFalse(self.call("status")["exhausted"])
        self.call("draw", round_id=self.round, command_id=denied, expect=409)
        self.heartbeat(self.a)
        self.call("draw", round_id=self.round, command_id=denied, expect=409)
        self.pick()
        with get_db_connection() as c:
            c.execute("""INSERT INTO assignments(course_id,class_offering_id,title,status,exam_paper_id,
                assessment_kind,availability_mode,due_at)
                VALUES(301,410,'Blocked','published','exam','final','countdown','2099-12-30')""")
        self.call("status", expect=403)
        self.call("fetch", self.a, expect=403)
        with get_db_connection() as c:
            c.execute("UPDATE assignments SET status='closed'")
            c.execute("UPDATE students SET enrollment_status='withdrawn' WHERE id=501")
        self.call("fetch", self.a, expect=403)
        self.assertEqual(self.call("status")["eligible"], 0)

    def test_oral_answer_scope_and_end(self):
        self.start("oral")
        self.assertFalse(self.call("status")["semester"])
        item = self.pick()
        self.assertEqual(item["state"], "oral")
        self.assertIsNone(self.call("fetch", self.a)["invite"])
        self.assertEqual(self.action("confirm",item)["result"]["answers"], 1)
        self.pick()
        self.call("draw", round_id=self.round, expect=409)
        closed = self.control(self.host,"end")
        self.assertEqual(closed["handoff"]["oral_unconfirmed"], 1)
        self.call("status", expect=409)
        self.assertEqual(self.control(self.host, "end")["handoff"], closed["handoff"])

    def test_semester_and_history(self):
        self.enterContext(patch.dict(os.environ, CLASSECHO_DRAW_SEMESTER="1"))
        self.assertFalse(self.call("status")["semester"])
        self.semester()
        self.start("oral")
        first = self.pick()
        self.action("confirm", first)
        self.start("oral",round_id=self.round)
        other = self.pick()
        self.assertNotEqual(first["name"], other["name"])
        self.assertTrue(self.call("status")["semester"])
        for _ in range(19):
            self.start("oral",round_id=self.round)
            self.pick()
        view = self.call("status")
        self.assertEqual(len(view["history"]),20)
        self.assertTrue(view["next_before"])
        older = self.call("status",history_before=view["next_before"])
        self.assertEqual(older["history"][0]["command_id"], first["command_id"])
        self.assertEqual(older["next_before"], "")
        self.assertEqual(self.action("correct", older["history"][0])["result"]["answers"], 0)
        with get_db_connection() as c:
            draw.cleanup(c, self.now + 8 * 86_400_000)
            self.assertEqual(c.execute("SELECT COUNT(*) FROM ce_draw_deliveries").fetchone()[0], 0)
            self.assertEqual(c.execute("SELECT COUNT(*) FROM ce_draw_results").fetchone()[0], 21)
            draw.cleanup(c, self.now + 62 * 86_400_000)
            self.assertEqual(c.execute("SELECT COUNT(*) FROM ce_draw_results").fetchone()[0], 0)
            self.assertEqual(c.execute("SELECT COUNT(*) FROM ce_draw_retention").fetchone()[0], 0)

    def test_command_expiry_without_round(self):
        self.call("cancel", target=key())
        self.call("draw", round_id=key(), expect=409)
        with get_db_connection() as c:
            self.assertEqual(c.execute("SELECT COUNT(*) FROM ce_draw_commands").fetchone()[0], 2)
            draw.cleanup(c, self.now + 8 * 86_400_000)
            for table in ("commands", "cancels", "retention"):
                self.assertEqual(c.execute("SELECT COUNT(*) FROM ce_draw_" + table).fetchone()[0], 0)

    def test_distribution(self):
        population = set(range(40))
        observed = Counter(pool.choose(population, set()) for _ in range(10000))
        print("40 actor first picks, 10000 independent rounds", json.dumps(observed,sort_keys=True))
        self.assertEqual(set(observed), population)
        self.assertTrue(all(abs(v - 250) <= 75 for v in observed.values()))
        self.assertEqual(pool.choose({1, 2}, {1}), 2)
        self.assertIsNone(pool.choose(set(), set()))
        self.assertIn(pool.choose({1, 2}, {1, 2}), {1,2})

    def test_forty_prune_refresh_exclude_and_linked_class(self):
        with get_db_connection() as c:
            c.execute("INSERT INTO classes(id,name,created_by_teacher_id) VALUES (211,'Linked',101)")
            c.execute("INSERT INTO classes(id,name,created_by_teacher_id) VALUES (212,'Other',101)")
            c.execute("INSERT INTO class_offering_class_links(offering_id,class_id,teacher_id) VALUES (410,211,101)")
            c.executemany(
                """INSERT INTO students(id,student_id_number,name,class_id,hashed_password,password_reset_required)
                   VALUES (?,?,?,?,?,0)""",
                [(i, str(9990000+i), "Linked" if i == 540 else "Same", 211 if i == 540 else 201, "test")
                 for i in range(503, 541)],
            )
            run = runs.row(c, self.rid)
            extra = [device(c, "student", i) for i in range(503,541)]
            for who in extra:
                runs._add(c, run, auth.bearer(c, who["token"], write=True))
        self.heartbeat(self.b, self.twin, *extra)
        self.start()
        self.assertEqual(self.call("status")["remaining"],40)
        with get_db_connection() as c:
            c.execute("UPDATE students SET enrollment_status='withdrawn' WHERE id=503")
            c.execute("UPDATE students SET class_id=212 WHERE id=504")
            c.execute("UPDATE students SET password_reset_required=1 WHERE id=505")
            c.execute("UPDATE students SET hashed_password='changed' WHERE id=506")
            c.execute("UPDATE ce_devices SET revoked=? WHERE role='student' AND actor=507", (auth.now(),))
            c.execute("DELETE FROM ce_draw_presence WHERE device_id=?", (extra[5]["device_id"],))
            c.execute("UPDATE ce_draw_presence SET seen_ms=? WHERE device_id=?", (self.now-5000,extra[6]["device_id"]))
        self.assertEqual(self.call("status")["remaining"],33)
        self.call("refresh",round_id=self.round)
        names = set()
        for number in range(1,34):
            student = self.pick()
            self.assertEqual(student["ordinal"], number)
            self.assertNotIn(student["name"], names)
            self.assertNotIn("9990", student["name"])
            names.add(student["name"])
            self.action("revoke",student)
        self.assertIn("Linked",names)
        self.assertEqual(len(names),33)
        self.assertEqual(self.call("status")["remaining"],0)
        self.assertFalse(self.call("status")["exhausted"])

    def test_skip_timer_and_cancel_commit_races(self):
        self.start()
        for _ in range(8):
            issue = self.frame("draw", round_id=self.round)
            fence = self.frame("cancel", target=issue["command_id"])
            with ThreadPoolExecutor(2) as jobs:
                a,b = list(jobs.map(lambda cmd: draw.execute(self.host["token"], self.rid,cmd)["result"],
                                    (issue, fence)))
            self.assertEqual(a["result_id"],b["result_id"])
            if a["state"]=="pending":
                self.action("revoke",a)
            else:
                self.assertEqual(a["state"], "cancelled")
            self.start(round_id=self.round)
        current = self.pick()
        for op in ("received","shown","skip"):
            self.action(op, current, self.a)
        self.assertIsNone(self.call("fetch", self.a)["invite"])
        self.assertEqual(self.call("status")["unconfirmed"],0)
        self.action("resend",current,expect=409)
        self.assertEqual(self.call("status")["result"]["answers"],0)

    def test_screen_presenter_block_and_membership_lease(self):
        self.start()
        self.pick(question="说说原因", relay=True)
        with get_db_connection() as c:
            c.execute("""INSERT INTO ce_lan_nodes(node,run_id,device_id,address,port,pin,expires)
                         VALUES ('local',?,?,'127.0.0.1',1,'fixture',?)""",
                      (self.rid,self.a["device_id"],auth.now()+90))
            c.execute("""INSERT INTO ce_lan_jobs(job,run_id,host,source,kind,phase,binding,issued,expires,epoch,version)
                         VALUES ('share',?,?,'local','present','live','',?,?,1,1)""",
                      (self.rid,self.host["device_id"],auth.now(),auth.now()+90))
        self.call("fetch",self.a,expect=403)
        result = self.call("status")
        self.assertEqual((result["eligible"],result["result"]["state"]),(0,"offline"))
        self.assertIsNone(self.call("fetch",self.a)["invite"])
        with get_db_connection() as c:
            self.assertIsNone(c.execute("SELECT envelope FROM ce_draw_deliveries").fetchone()["envelope"])

    def test_retention_and_incomplete_semester(self):
        self.start()
        self.pick(question="解释一下",relay=True)
        self.semester()
        with patch.dict(os.environ,CLASSECHO_DRAW_SEMESTER="1"):
            self.assertFalse(self.call("status")["semester"])
        self.now += 21_000
        with get_db_connection() as c:
            draw.cleanup(c,self.now)
            self.assertIsNone(c.execute("SELECT envelope FROM ce_draw_deliveries").fetchone()["envelope"])
        self.control(self.host, "end")
        with get_db_connection() as c:
            draw.cleanup(c,self.now + 8*86_400_000)
            for table in ("rounds","candidates","results","commands","cancels","presence","deliveries"):
                self.assertEqual(c.execute("SELECT COUNT(*) FROM ce_draw_"+table).fetchone()[0],0)
