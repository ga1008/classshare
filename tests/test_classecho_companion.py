import os
import secrets
import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from classroom_app import dependencies as dep
from classroom_app.db import schema_wechat_mp
from classroom_app.db.connection import LanShareSQLiteConnection
from classroom_app.routers import classecho
from classroom_app.services import classecho_identity as auth
from classroom_app.services.classecho_companion import browser_channel
from tools.classecho_lab.companion.fixture import web
from tools.classecho_lab.phase_b_fixture import seed, device

BASE = "/api/classecho/v1/"
ORIGIN = "https://guardianangel.net.cn"


class CompanionFixture(unittest.TestCase):
    encoded = "test"
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, CLASSECHO_ENABLED="1", CLASSECHO_COMPANION_READ="1"))
        self.enterContext(patch.object(schema_wechat_mp, "_SCHEMA_READY", False))
        self.enterContext(patch.object(auth, "get_db_connection", self.db))
        self.enterContext(patch.object(dep, "get_db_connection", self.db))
        self.enterContext(patch.object(dep, "get_user_session", self.lookup))
        self.enterContext(patch.object(dep, "_session_cache_state", return_value=(None,0,False)))
        self.enterContext(patch.object(dep, "_cache_session_snapshot"))
        with self.db() as c:
            seed(c, self.encoded)
            self.teacher, self.student, self.other = (web(c), web(c,1,"student"), web(c,2))
            self.t, self.s = device(c,public=True)["token"], device(c,"student")["token"]
        app = FastAPI()
        app.include_router(classecho.router)
        self.client = self.enterContext(TestClient(app, base_url=ORIGIN))
        self.proof = secrets.token_hex(32)
        self.scope = {"channel":secrets.token_hex(16), "offering":11, "lesson":51}

    def db(self):
        c = sqlite3.connect(self.root / "lab.db", factory=LanShareSQLiteConnection, timeout=10)
        c.row_factory = sqlite3.Row
        return c

    def lookup(self, key):
        from classroom_app.db.sessions import get_user_session
        with self.db() as c:
            return get_user_session(key,conn=c)

    def post(self, op, body, token=None, cookie=None, **headers):
        h = {"origin":ORIGIN,"x-classecho-intent":"locate-v1"}
        if token:
            h["authorization"]="Bearer "+token
        if cookie:
            h["cookie"]="access_token="+cookie
        return self.client.post(BASE+"companion/"+op,json=body,headers={**h,**headers})

    def prepare(self, token=None):
        r = self.post("prepare",{**self.scope, "proof_digest":auth.digest(self.proof)},token or self.t)
        self.assertEqual(r.status_code,200,r.text)
        self.assertEqual(r.headers["cache-control"],"no-store")
        return {**self.scope,"ticket":r.json()["ticket"]}

    def approve(self, ticket, cookie=None):
        r=self.post("approve",ticket,cookie=cookie or self.teacher)
        self.assertEqual(r.status_code,200,r.text)
        self.assertEqual(r.json()["grant"],auth.digest("locate:"+auth.digest(self.proof)+ticket["ticket"]))
        return {**ticket,"proof":self.proof}

class Locator(CompanionFixture):
    def test_cohort_at_prepare_and_redemption(self):
        body = self.approve(self.prepare())
        with patch.dict(os.environ, CLASSECHO_COMPANION_OFFERINGS="12"):
            ref = {**self.scope, "proof_digest":auth.digest(self.proof)}
            self.assertEqual(self.post("prepare",ref,self.t).status_code,403)
            self.assertEqual(self.post("redeem",body,self.t).status_code,403)
        with patch.dict(os.environ, CLASSECHO_COMPANION_ROLES="student"):
            self.assertEqual(self.post("redeem",body,self.t).status_code,403)

    def test_public_teacher_single_use_concurrent(self):
        body=self.approve(self.prepare())
        with ThreadPoolExecutor(12) as pool:
            replies=list(pool.map(lambda _:self.post("redeem",body,self.t),range(12)))
        self.assertEqual(sorted(r.status_code for r in replies),[200]+[410]*11)
        self.assertEqual(next(r for r in replies if r.is_success).json()["lesson"],51)
        with self.db() as c:
            for t in ("ce_locators","ce_members","ce_commands","ce_runs","login_attendance_access","student_login_audit_logs"):
                self.assertEqual(c.execute("SELECT COUNT(*) FROM "+t).fetchone()[0],0)
            self.assertEqual(c.execute("SELECT count(*) FROM ce_devices").fetchone()[0],2)

    def test_student_and_web_logout(self):
        body=self.approve(self.prepare(self.s),self.student)
        self.assertIsNone(self.post("redeem",body,self.s).json()["run_id"])
        body=self.approve(self.prepare(self.s),self.student)
        with self.db() as c:
            c.execute("DELETE FROM user_sessions WHERE role='student'")
        self.assertEqual(self.post("redeem",body,self.s).status_code,403)
        with self.db() as c:
            self.assertEqual(c.execute("SELECT count(*) FROM login_attendance_access").fetchone()[0],0)

    def test_wrong_identity_origin_scope_and_proof(self):
        ticket=self.prepare()
        for cookie in [self.student,self.other]:
            r=self.post("approve",ticket,cookie=cookie)
            self.assertEqual(r.status_code,403)
            self.assertEqual(set(r.json()),{"detail"})
        for headers in [{"origin":"https://example.invalid"},{"origin":""},{"x-classecho-intent":""},
                        {"authorization":"Bearer "+self.t},{"sec-fetch-site":"cross-site"}]:
            self.assertEqual(self.post("approve",ticket,cookie=self.teacher,**headers).status_code,403)
        self.assertEqual(self.post("approve",{**ticket,"lesson":53},cookie=self.teacher).status_code,410)
        self.assertEqual(self.post("redeem",{**ticket,"proof":self.proof},self.t).status_code,410)
        body=self.approve(ticket)
        for changed in [{"proof":"0"*64},{"channel":"1"*32},{"lesson":52}]:
            self.assertIn(self.post("redeem",{**body,**changed},self.t).status_code,(410,403))
        self.assertEqual(self.post("redeem",body,self.s).status_code,403)
        self.assertEqual(self.post("redeem",body,self.t).status_code,200)

    def test_changed_after_approval(self):
        for stmt in ["UPDATE class_offering_sessions SET schedule_status='cancelled'",
                     "UPDATE class_offerings SET teacher_id=2",
                     "UPDATE teachers SET hashed_password='new'",
                     "UPDATE ce_devices SET revoked=1",
                     "UPDATE ce_locators SET expires=0",
                     "UPDATE user_sessions SET session_id='replaced'"]:
            with self.subTest(stmt=stmt):
                body=self.approve(self.prepare())
                with self.db() as c:
                    c.execute(stmt)
                self.assertIn(self.post("redeem",body,self.t).status_code,(401,403,409,410))
                with self.db() as c:
                    c.execute("UPDATE class_offering_sessions SET schedule_status='scheduled'")
                    c.execute("UPDATE class_offerings SET teacher_id=1 WHERE id=11")
                    c.execute("UPDATE teachers SET hashed_password='test'")
                    c.execute("UPDATE ce_devices SET revoked=NULL")

    def test_student_leaves(self):
        body=self.approve(self.prepare(self.s),self.student)
        with self.db() as c:
            c.execute("UPDATE students SET class_id=2 WHERE id=1")
        self.assertIn(self.post("redeem",body,self.s).status_code,(403,404))

    def test_student_exam_and_disabled_teacher(self):
        body=self.approve(self.prepare(self.s),self.student)
        teacher=self.prepare()
        with self.db() as c:
            c.execute("INSERT INTO assignments VALUES (1,11,'p','countdown','published','final','2099-01-01')")
            c.execute("UPDATE teachers SET is_active=0 WHERE id=1")
        self.assertEqual(self.post("redeem",body,self.s).status_code,403)
        self.assertEqual(self.post("approve",teacher,cookie=self.teacher).status_code,403)

    def test_wrong_class_and_moved_date(self):
        self.scope.update(offering=12,lesson=52)
        for device_token,cookie in [(self.s,self.student),(self.t,self.teacher)]:
            self.assertEqual(self.post("approve",self.prepare(device_token),cookie=cookie).status_code,403)
        self.scope.update(offering=11,lesson=51)
        body=self.approve(self.prepare())
        with self.db() as c:
            c.execute("UPDATE class_offering_sessions SET session_date='2027-01-01' WHERE id=51")
        self.assertEqual(self.post("redeem",body,self.t).json()["session_date"],"2027-01-01")

    def test_rate_limit_and_expiry(self):
        with patch.object(auth,"now",return_value=auth.now()):
            for _ in range(12):
                self.prepare()
            r=self.post("prepare",{**self.scope,"proof_digest":auth.digest(self.proof)},self.t)
            self.assertEqual(r.status_code,429)
            self.assertTrue(self.prepare(self.s))

    def test_disabled_and_contract(self):
        self.assertTrue(self.client.get(BASE+"capabilities").json()["companion"]["locate"])
        body={**self.scope, "proof_digest":auth.digest(self.proof)}
        for bad in [{"role":"teacher"},{"lesson":0},{"lesson":"51"},{"lesson":True},{"proof_digest":"bad"}]:
            self.assertEqual(self.post("prepare",{**body,**bad},self.t).status_code,422)
        with patch.dict(os.environ,CLASSECHO_COMPANION_READ="0"):
            self.assertNotIn("companion",self.client.get(BASE+"capabilities").json())
            self.assertEqual(self.post("prepare",body,self.t).status_code,404)


class ClassroomTemplate(unittest.TestCase):
    def test_enabled_once_for_teacher_and_student(self):
        import gc
        from sqlite_database_fixture import isolated_sqlite_database
        from classroom_app.database import get_db_connection
        from classroom_app.db import schema_session_knowledge_trees
        from classroom_app.app import app
        from classroom_app.routers.ui_parts import classroom
        from classroom_app.services import behavior_tracking_service as tracking
        from tools.classecho_lab.phase_b_fixture import seed_activity

        self.enterContext(patch.object(schema_session_knowledge_trees,"_SCHEMA_READY",False))
        self.enterContext(isolated_sqlite_database())
        self.addCleanup(gc.collect)
        self.addCleanup(tracking.stop_behavior_write_pipeline)
        self.enterContext(patch.object(classroom,"maybe_enqueue_teacher_daily_checkin_sync",return_value=None))
        self.enterContext(patch.object(dep,"_cache_session_snapshot"))
        self.enterContext(patch.object(dep,"_session_cache_state",return_value=(None,0,False)))
        self.enterContext(patch.dict(os.environ,CLASSECHO_ENABLED="1"))
        with get_db_connection() as c:
            seed_activity(c, "test")
            actors = [web(c,101),web(c,501,"student")]
        client=TestClient(app,base_url=ORIGIN)
        self.addCleanup(client.close)
        for cookie in actors:
            for enabled,actions in ((0,0),(0,1),(1,0),(1,1)):
                with patch.dict(os.environ,CLASSECHO_COMPANION_READ=str(enabled),CLASSECHO_COMPANION_ACTIONS=str(actions)):
                    r=client.get("/classroom/410?session_id=510",headers={"cookie":"access_token="+cookie},follow_redirects=False)
                    self.assertEqual(r.status_code,200)
                    self.assertEqual(r.text.count('id="ce-locate"'),enabled)
                    self.assertEqual(r.text.count('id="ce-state"'),enabled)
                    self.assertEqual(r.text.count('id="ce-actions"'),enabled*actions)
                    self.assertEqual(r.text.count('id="ce-password"'),enabled*actions)
                    self.assertEqual(r.text.count('<option value="create">开课'),enabled*actions*(cookie==actors[0]))


class BrowserChannelTests(unittest.TestCase):
    def test_stores_are_independent_and_fail_closed(self):
        from starlette.requests import Request

        def pick(ua):
            return browser_channel(Request({"type": "http", "headers": [(b"user-agent", ua)]}))

        with patch.dict(os.environ, clear=True):
            self.assertEqual(pick(b"Chrome/120")["store"], "")
            os.environ["CLASSECHO_EDGE_EXTENSION_ID"] = "a" * 32
            self.assertIsNone(pick(b"Chrome/120"))
            self.assertIsNone(pick(b"Firefox/120"))
            self.assertEqual(pick(b"Chrome/120 Edg/120")["store"],
                             "https://microsoftedge.microsoft.com/addons/detail/" + "a" * 32)
            for invalid in ("", "Q" * 32, "a" * 32 + "/other", "https://example.org"):
                os.environ["CLASSECHO_CHROME_EXTENSION_ID"] = invalid
                self.assertIsNone(pick(b"Chrome/120"))
            os.environ["CLASSECHO_CHROME_EXTENSION_ID"] = "b" * 32
            self.assertEqual(pick(b"Chrome/120")["store"],
                             "https://chromewebstore.google.com/detail/" + "b" * 32)


class StationSignIn(CompanionFixture):
    station = "e" * 64

    def setUp(self):
        super().setUp()
        self.enterContext(patch.dict(os.environ, CLASSECHO_STATION="1"))
        self.enterContext(patch.object(classecho, "verify_login_password", return_value=True))
        with self.db() as c:
            for name in ("name", "ip", "last_login", "updated_at"):
                if name not in [r[1] for r in c.execute("PRAGMA table_info(user_sessions)")]:
                    c.execute(f"ALTER TABLE user_sessions ADD COLUMN {name} TEXT")

    def send(self, op, token=None, status=200, **data):
        headers = {"Authorization": "Bearer " + token} if token else {}
        data.setdefault("station", self.station)
        res = self.client.post(BASE+"station/"+op, headers=headers, json=data)
        self.assertEqual(res.status_code, status, res.text[:80])
        return res.json()

    def login(self, identifier="n1"):
        return self.send("password", identifier=identifier, role="student", label="test", password="synthetic")

    def bind(self, identifier="n1", code="abC123"):
        result = self.login(identifier)
        self.assertTrue(result["public_device"])
        self.send("setup", result["token"], setup=result["setup"], code=code, repeat=code.upper())
        return result

    def test_switch_unlock_and_logout(self):
        result = self.bind()
        self.send("setup", result["token"], 401, setup=result["setup"], code="A12345", repeat="A12345")
        self.bind("n2","M45678")
        self.send("unlock", result["token"], 401, code="M45678")
        self.send("unlock", result["token"], code="abc123")
        self.send("pin", status=403, station="a"*64, code="abc123")
        paired = self.send("pin", code="ABC123")
        self.assertEqual(paired["name"],"S1")
        self.assertIsNone(paired["setup"])
        self.send("unlock", result["token"], 401, code="abc123")
        res = self.client.post(BASE+"device/logout", json={}, headers={"Authorization":"Bearer "+paired["token"]})
        self.assertEqual(res.status_code,200)
        self.assertFalse(self.lookup("student:1"))

    def test_reset_limit_stamp_and_collision(self):
        self.bind()
        second = self.login("n2")
        for code, repeat, expected in [("ABC123","ABC123",409),("ABCDEF","ABCDEF",422),
                                       ("111111","111111",422),("Ａ1B2C3","Ａ1B2C3",422),
                                       ("AA@1BB","AA@1BB",422),("AA1BBB","AA1BBC",422)]:
            self.send("setup", second["token"], expected, setup=second["setup"], code=code, repeat=repeat)
        for i in range(5):
            self.send("pin",status=401 if i < 4 else 403, code="A00000")
        self.send("pin", status=403, code="abc123")
        self.bind(code="NEW123")
        self.send("pin", status=401, code="abc123")
        self.send("pin",code="new123")
        with self.db() as c:
            c.execute("UPDATE students SET hashed_password='changed' WHERE id=1")
        self.send("pin", status=401, code="new123")

    def test_old_logout_cannot_end_new_web_and_expired_device_logs_out(self):
        stale = self.bind()
        current = self.send("pin", code="ABC123")
        with self.db() as c:
            c.execute("UPDATE ce_devices SET expires=0 WHERE device_id=?", (current["device_id"],))
        for who,expected in [(stale,True), (current,False), (current,False)]:
            res = self.client.post(BASE+"device/logout", json={}, headers={"Authorization":"Bearer "+who["token"]})
            self.assertEqual(res.status_code,200)
            self.assertEqual(bool(self.lookup("student:1")), expected)

    def test_expired_setup_and_disabled_feature(self):
        first = self.login()
        with self.db() as c:
            c.execute("UPDATE ce_station_links SET setup_until=0")
        self.send("setup", first["token"], 401, setup=first["setup"], code="AA1234", repeat="AA1234")
        with patch.dict(os.environ, CLASSECHO_STATION="0"):
            self.send("pin", status=404, code="AA1234")
            self.assertNotIn("station",self.client.get(BASE+"capabilities").json())

    def test_concurrent_claim_on_one_station(self):
        people = [self.login("n1"),self.login("n2")]
        def claim(who):
            body = dict(station=self.station,setup=who["setup"],code="A3B4C5",repeat="a3b4c5")
            return self.client.post(BASE+"station/setup", json=body,
                                    headers={"Authorization":"Bearer "+who["token"]}).status_code
        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(sorted(pool.map(claim,people)), [200,409])
        with self.db() as c:
            self.assertEqual(c.execute("SELECT count(*) FROM ce_station_keys").fetchone()[0],1)

    def test_station_teacher_handover_ends_previous_grant(self):
        self.enterContext(patch.dict(os.environ,CLASSECHO_TEACHER_REMOTE="1"))
        def login(identifier):
            return self.send("password",role="teacher",label="station",password="synthetic",identifier=identifier)
        old=login("t1@example.invalid")
        new=login("t2@example.invalid")
        self.assertIsNone(dep.verify_token(old["access"]))
        self.assertTrue(dep.verify_token(self.teacher))
        self.assertTrue(dep.verify_token(new["access"]))
        self.assertTrue(dep.verify_token(self.other))
        self.assertEqual(self.client.post(BASE+"device/logout",json={},headers={"Authorization":"Bearer "+new["token"]}).status_code,200)
        self.assertIsNone(dep.verify_token(new["access"]))
        self.assertTrue(dep.verify_token(self.other))

    def test_station_and_teacher_browser_are_independent(self):
        self.enterContext(patch.dict(os.environ,CLASSECHO_TEACHER_REMOTE="1"))
        old=self.lookup("teacher:1")
        def signin():
            return self.send("password",identifier="t1@example.invalid",role="teacher",label="station",password="synthetic")
        one=signin()
        self.assertTrue(dep.verify_token(one["access"]))
        self.assertTrue(dep.verify_token(self.teacher))
        self.assertEqual(self.lookup("teacher:1"),old)
        first=self.prepare(one["token"])
        self.assertEqual(self.post("approve",first,cookie=self.teacher).status_code,403)
        self.approve(first,one["access"])
        with self.db() as c:
            other=dep.create_access_token(dict(id=1,role="teacher",name="T1"),"127.0.0.1",conn=c)
        self.assertIsNone(dep.verify_token(self.teacher))
        self.assertTrue(dep.verify_token(one["access"]))
        self.assertTrue(dep.verify_token(other))
        two=signin()
        self.assertIsNone(dep.verify_token(one["access"]))
        stale={"Authorization":"Bearer "+one["token"]}
        self.assertEqual(self.client.post(BASE+"device/logout",json={},headers=stale).status_code,200)
        self.assertTrue(dep.verify_token(two["access"]))
        with self.db() as c:
            dep.logout_web_session(c,dep.verify_token(other))
        self.assertIsNone(dep.verify_token(other))
        self.assertTrue(dep.verify_token(two["access"]))
        with self.db() as c:
            dep.invalidate_session_for_user("1","teacher",conn=c,revoke_remembered=False)
        self.assertIsNone(dep.verify_token(two["access"]))

    def test_shared_teacher_login_and_web_revocation(self):
        student = self.bind()
        first = self.send("password", identifier="t1@example.invalid", role="teacher", label="test", password="synthetic")
        self.send("setup", first["token"], setup=first["setup"], code="Tea321", repeat="tea321")
        other = self.send("pin", code="TEA321")
        self.assertEqual(other["role"], "teacher")
        self.assertTrue(other["public_device"])
        with self.db() as c:
            live = self.lookup("teacher:1")
            digest = auth.digest(live["session_id"])
            self.assertEqual(c.execute("SELECT web_digest FROM ce_shared_teacher_web WHERE actor=1").fetchone()[0],digest)
            dep.invalidate_session_for_user("1", "teacher", conn=c, revoke_remembered=False)
        self.send("unlock", other["token"], 401, code="TEA321")
        self.send("unlock", student["token"], code="ABC123")
