"""Authenticated desktop activity through the production schema, inbox and attendance readers."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
import json
import os
import time
import unittest
from unittest.mock import patch
from uuid import uuid4

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from classroom_app.db.connection import get_db_connection
from classroom_app.dependencies import get_password_hash
from classroom_app.routers import classecho
from classroom_app.services import assignment_student_window_service, behavior_inbox_service as inbox, behavior_tracking_service as tracking
from classroom_app.services import classecho_identity as auth, login_attendance_rules as rules
from classroom_app.services.classroom_activity_evidence_service import build_classroom_activity_evidence
from sqlite_database_fixture import isolated_sqlite_database
from tools.classecho_lab.phase_b_fixture import device, seed_activity

BASE = "/api/classecho/v1"
IP = "192.0.2.54"


def command():
    return dict(command_id=uuid4().hex, epoch=1, version=1, deadline=auth.now()+60)


def batch(*events):
    return dict(batch_id=uuid4().hex, epoch=1, events=list(events))


class DesktopActivity(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.password = "Local-only-activity-fixture"
        cls.hashed = get_password_hash(cls.password)

    def setUp(self):
        self.enterContext(patch.object(assignment_student_window_service, "_SCHEMA_READY", False))
        self.enterContext(isolated_sqlite_database())
        self.enterContext(patch.dict(os.environ, CLASSECHO_ENABLED="1", LOGIN_ATTENDANCE_ENABLED="1"))
        self.worker = inbox.BehaviorWritePipeline(tracking._record_behavior_batch_in_connection)
        self.enterContext(patch.object(self.worker, "start"))
        self.enterContext(patch.object(tracking, "_get_behavior_write_pipeline", return_value=self.worker))
        tracking.start_behavior_write_pipeline()
        app = FastAPI()
        app.include_router(classecho.router)
        self.http = self.enterContext(TestClient(app, client=(IP, 1717)))
        with get_db_connection() as c:
            seed_activity(c, self.hashed)
            self.teacher = device(c, actor=101)["token"]
            self.student = device(c, "student", 501)["token"]
            self.other = device(c, "student", 502)["token"]
        run = self.post("/classroom-runs", self.teacher, dict(
            command_id=uuid4().hex, offering=410, lesson=510, deadline=auth.now()+60))
        self.run = "/runs/"+run["run_id"]
        self.path = self.run+"/activity"
        self.post(self.run+"/join", self.student, command())
        # Seed elapsed lab time without accepting client timestamps as membership.
        self.now = int(time.time()*1000)
        with get_db_connection() as c:
            for table, column in (("ce_devices","created"), ("ce_runs","created"),
                                  ("ce_participants","joined"), ("ce_events","issued")):
                c.execute(f"UPDATE {table} SET {column}={column}-180")

    def post(self, path, token, body, status=200):
        result = self.http.post(BASE+path, headers={"Authorization": "Bearer "+token,
            "X-Forwarded-For": "198.51.100.99"}, json=body)
        self.assertEqual(result.status_code, status, result.text[:180])
        return result.json()

    def heartbeat(self):
        return dict(kind="heartbeat", at=self.now-1000, duration_ms=60000, idle_seconds=5)

    def test_duplicate_ack_network_evidence_and_web_union(self):
        msg = batch(dict(kind="enter", at=self.now-82000), dict(kind="refresh", at=self.now-64000),
                    self.heartbeat())
        with ThreadPoolExecutor(8) as pool:
            receipts = list(pool.map(lambda _: self.post(self.path, self.student, msg), range(12)))
        self.assertTrue(all(r == dict(batch_id=msg["batch_id"], count=3, saved=True) for r in receipts))
        self.post(self.path, self.student, dict(msg, events=[self.heartbeat()]), 409)
        self.assertTrue(self.worker._drain_once())
        # Web and terminal cover the exact same minute, including a lost response retry.
        self.post(self.path, self.student, msg)
        tracking.record_behavior_batch(class_offering_id=410, user_pk=501, user_role="student", display_name="Test",
            page_key="classroom_main", session_started_at=datetime.fromtimestamp(self.now/1000-180).isoformat(),
            events=[dict(action_type="presence_heartbeat", payload=dict(presence_version=2,
                interval_start_ms=self.now-61000, interval_end_ms=self.now-1000,
                idle_seconds=0, focused=True, visibility_state="visible"))], require_durable=True)
        self.assertTrue(self.worker._drain_once())
        with get_db_connection() as c:
            observations = [dict(r) for r in c.execute("SELECT * FROM login_attendance_access ORDER BY action_kind")]
            self.assertEqual([r["action_kind"] for r in observations], ["", "operation"])
            item = observations[0]
            self.assertEqual((item["student_id"],item["class_offering_hint"],item["auth_channel"],item["ip_address"]),
                             (501,410,"classecho",IP))
            self.assertEqual(item["action_kind"], "")
            self.assertGreaterEqual(item["received_at_ms"], self.now)
            for network, expected in (("192.0.2.0/24","PRESENT"), ("198.51.100.0/24","PENDING")):
                result = rules.evaluate_actual_roster([{"student_id":501}], observations, start_ms=self.now,
                    end_ms=self.now+60000, networks=[network], enforce_network=True)
                self.assertEqual(result["results"][501]["suggestion"], expected)
            events = list(c.execute("SELECT * FROM classroom_behavior_events ORDER BY id"))
            self.assertEqual([row["action_type"] for row in events], ["page_view","page_click"])
            self.assertTrue(all(json.loads(row["payload_json"])["source"] == "classecho" for row in events))
            details = [json.loads(row[0]) for row in c.execute("SELECT diagnostics_json FROM behavior_collection_observations")]
            self.assertCountEqual(details, [{"client":"classecho"}, {}])
            facts = build_classroom_activity_evidence(c,410,datetime.now()-timedelta(minutes=5),
                                                      datetime.now()+timedelta(seconds=5))
            pupil = next(x for x in facts["students"] if x["id"]==501)
            self.assertEqual(pupil["learning"]["measured_seconds"], 60)
            self.assertEqual(pupil["classroom_access"]["operation_record_count"], 1)
            self.assertEqual(pupil["classroom_access"]["authenticated_batch_count"], 2)
            self.assertEqual(rules.final_decision(pupil, {"observation_count":1, "matching_count":1,
                "matching_first_ms":self.now, "matching_last_ms":self.now}, reference_networks=[IP])[0],"PRESENT")

    def test_web_and_device_half_minute_overlap(self):
        msg = batch(self.heartbeat())
        self.post(self.path,self.student,msg)
        self.post(self.path,self.student,msg)
        self.assertTrue(self.worker._drain_once())
        tracking.record_behavior_batch(class_offering_id=410, user_pk=501, user_role="student", display_name="Test",
            page_key="classroom_main", session_started_at=datetime.fromtimestamp(self.now/1000-180).isoformat(),
            events=[dict(action_type="presence_heartbeat", payload=dict(presence_version=2,
                interval_start_ms=self.now-91000, interval_end_ms=self.now-31000,
                idle_seconds=0, focused=True, visibility_state="visible"))], require_durable=True)
        self.assertTrue(self.worker._drain_once())
        with get_db_connection() as c:
            facts = build_classroom_activity_evidence(c,410,datetime.now()-timedelta(minutes=5),
                                                      datetime.now()+timedelta(seconds=5))
            pupil = next(x for x in facts["students"] if x["id"]==501)
            self.assertEqual(pupil["learning"]["measured_seconds"],90)
            # Heartbeats add no clicks. Only the separate, server-observed join has an operation IP.
            self.assertEqual(pupil["classroom_access"]["operation_record_count"],0)
            self.assertEqual(c.execute("""SELECT COUNT(*) FROM login_attendance_access
                WHERE student_id=501 AND auth_channel='classecho' AND action_kind='operation'""").fetchone()[0],1)

    def test_access_scope_payload_and_time_bounds(self):
        valid = batch(self.heartbeat())
        self.post(self.path,self.other,valid,403)
        self.post(self.path,"wrong",valid,401)
        self.post(self.path,self.student,dict(valid,epoch=2),409)
        self.post(self.path,self.student,dict(valid,student_id=502),422)
        for item in (dict(kind="studio_click",at=self.now), dict(kind="control",at=self.now)):
            self.post(self.path,self.student,batch(item),403)
        for item in (dict(kind="other", at=self.now),dict(kind="refresh",at=self.now+9000),
                     dict(kind="refresh",at=self.now-181500),dict(kind="refresh",at=self.now,text="data"),
                     dict(self.heartbeat(),duration_ms=61000),dict(self.heartbeat(),idle_seconds=151),
                     dict(self.heartbeat(),at=self.now-122000)):
            self.post(self.path,self.student,batch(item),422)
        self.post(self.run+"/pause",self.teacher,command())
        self.post(self.path,self.student,valid,409)
        self.post(self.run+"/resume",self.teacher,dict(command(),version=2,epoch=2))
        self.post(self.path,self.student,valid,409)
        self.post(self.run+"/leave",self.student,dict(command(),version=3,epoch=3))
        self.post(self.path,self.student,dict(valid,epoch=3),403)
        with get_db_connection() as c:
            self.assertEqual(c.execute("SELECT COUNT(*) FROM behavior_write_inbox").fetchone()[0],0)
            self.assertEqual(c.execute("SELECT COUNT(*) FROM login_attendance_access WHERE action_kind!='operation'").fetchone()[0],0)

    def test_login_logout_and_revoke(self):
        login = dict(identifier="S501", role="student", password=self.password, label="Terminal")
        self.post("/device-login/password","",dict(login,password="incorrect"),403)
        token = self.post("/device-login/password","",login)["token"]
        self.post("/device/logout",token,{})
        self.post("/device/logout",token,{})
        self.post(self.path,token,batch(self.heartbeat()),401)
        with get_db_connection() as c:
            log, = c.execute("SELECT * FROM student_login_audit_logs")
            self.assertEqual((log["student_id"],log["login_method"],log["ip_address"],log["browser_name"]),
                             (501,"classecho_password",IP,"ClassEcho"))
            self.assertEqual(log["identifier_value"],"")
            self.assertEqual({(r["source"],r["action_kind"]) for r in c.execute("SELECT * FROM login_attendance_access WHERE action_kind!='operation'")},
                             {("login",""),("authenticated_request","logout")})

    def test_teacher_activity_never_votes_for_student(self):
        self.post(self.path,self.teacher,batch(dict(kind="control",at=self.now)))
        self.assertTrue(self.worker._drain_once())
        with get_db_connection() as c:
            self.assertEqual(c.execute("SELECT COUNT(*) FROM login_attendance_access WHERE student_id!=501 OR action_kind!='operation'").fetchone()[0],0)
            self.assertEqual(c.execute("SELECT user_role FROM classroom_behavior_events").fetchone()[0],"teacher")

    def test_no_partial_batch_or_poll_activity_and_revocation(self):
        headers = {"Authorization": "Bearer "+self.student}
        for _ in range(3):
            self.assertEqual(self.http.get(BASE+self.run, headers=headers).status_code, 200)
            self.post(self.run+"/join", self.student, command())
        msg = batch(self.heartbeat())
        with patch("classroom_app.services.classecho_activity.record_access", side_effect=HTTPException(503)):
            self.post(self.path,self.student,msg,503)
        with get_db_connection() as c:
            self.assertEqual(c.execute("SELECT COUNT(*) FROM behavior_write_inbox").fetchone()[0], 0)
            self.assertEqual(c.execute("SELECT COUNT(*) FROM login_attendance_access").fetchone()[0], 1)
        self.post(self.path,self.student,msg)
        self.assertTrue(self.worker._drain_once())
        with get_db_connection() as c:
            self.assertEqual(c.execute("SELECT COUNT(*) FROM classroom_behavior_events").fetchone()[0],0)
            c.execute("UPDATE students SET hashed_password='changed' WHERE id=501")
        self.post(self.path,self.student,msg,401)
        self.post("/device/logout",self.student,{})
        with get_db_connection() as c:
            self.assertEqual(c.execute("SELECT COUNT(*) FROM login_attendance_access WHERE action_kind='logout'").fetchone()[0],0)
