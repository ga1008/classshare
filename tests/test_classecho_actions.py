"""Full HTTP contract, including the native-only write and browser-only receipt."""
from concurrent.futures import ThreadPoolExecutor
import os
import secrets
from unittest.mock import patch

from test_classecho_companion import CompanionFixture, BASE, ORIGIN, auth, dep
from classroom_app.db.sessions import delete_user_sessions

PASSWORD = "Lab-only-credential-93"


class Actions(CompanionFixture):
    @classmethod
    def setUpClass(cls):
        cls.encoded = dep.get_password_hash(PASSWORD)

    def setUp(self):
        super().setUp()
        self.enterContext(patch.dict(os.environ, CLASSECHO_COMPANION_ACTIONS="1"))

    def call(self, op, body, cookie=None, token=None, code=200, **headers):
        h = {"origin": ORIGIN,"x-classecho-intent":"classroom-v1",**headers}
        if cookie:
            h["cookie"] = "access_token="+cookie
        if token:
            h["authorization"] = "Bearer "+token
        response = self.client.post(BASE+"companion/actions/"+op,json=body,headers=h)
        if code is None:
            return response
        self.assertEqual(response.status_code,code,(op,response.status_code,response.text[:128]))
        return response.json()

    def prepare_action(self, action, cookie, device=None, **extra):
        scope = {"offering":11,"lesson":51,"action":action,**extra}
        reserved = self.call("reserve", {**scope,**({"password":PASSWORD} if action=="login" else {})},cookie)
        data = {**scope,"intent":reserved["intent"],"channel":secrets.token_hex(16)}
        proof = secrets.token_hex(32)
        stage = self.call("stage",{**data,"proof_digest":auth.digest(proof)},token=device)
        data["ticket"]=stage["ticket"]
        ok = self.call("approve",data,cookie)
        self.assertEqual(ok["grant"],auth.digest("action:"+auth.digest(proof)+stage["ticket"]))
        return {**data,"proof":proof}

    def apply_action(self, action, cookie, token):
        data = self.prepare_action(action,cookie,token)
        return self.call("apply",data,token=token)

    def login(self,cookie):
        data=self.prepare_action("login",cookie)
        t=self.call("apply",data)["device"]["token"]
        self.call("ack",data,token=t)
        return t

    def test_single_winner_and_acknowledgment(self):
        data=self.prepare_action("login",self.student)
        with ThreadPoolExecutor(40) as pool:
            replies=list(pool.map(lambda _:self.call("apply",data,code=None),range(40)))
        self.assertEqual(sorted(r.status_code for r in replies),[200]+[409]*39)
        grant=next(r.json()["device"] for r in replies if r.is_success)
        self.assertTrue(grant["public_device"])
        token=grant["token"]
        headers={"authorization":"Bearer "+token}
        with self.db() as c:
            self.assertNotIn(grant["device_id"],[d["device_id"] for d in auth.devices(c,dict(actor=1,role="student"))])
            self.assertLessEqual(c.execute("SELECT expires FROM ce_devices WHERE device_id=?",(grant["device_id"],)).fetchone()[0],auth.now()+60)
        self.assertEqual(self.client.get(BASE+"lessons?day=2026-12-14",headers=headers).status_code,401)
        for _ in range(2):
            self.assertEqual(self.call("ack",data,token=token)["state"],"done")
        self.assertEqual(self.client.get(BASE+"lessons?day=2026-12-14",headers=headers).status_code,200)
        with self.db() as c:
            self.assertEqual(c.execute("SELECT COUNT(*) FROM ce_devices WHERE stamp LIKE 'web1:%'").fetchone()[0],1)
            self.assertEqual([r[0] for r in c.execute("SELECT login_method FROM student_login_audit_logs")],["classecho_web"])
            self.assertNotIn(token,str(dict(c.execute("SELECT * FROM ce_handoffs").fetchone())))
            self.assertNotIn(PASSWORD,str(dict(c.execute("SELECT * FROM ce_handoffs").fetchone())))
            self.assertEqual(auth.bearer(c,token)["web_scope"],(11,51))
            self.assertIn(grant["device_id"],[d["device_id"] for d in auth.devices(c,dict(actor=1,role="student"))])
            delete_user_sessions("1","student",conn=c)
            self.assertTrue(c.execute("SELECT revoked FROM ce_devices WHERE device_id=?",(grant["device_id"],)).fetchone()[0])
            self.assertEqual(auth.bearer(c,self.s)["actor"],1)
        self.assertEqual(self.client.get(BASE+"lessons?day=2026-12-14",headers=headers).status_code,401)

    def test_lost_device_response_revokes_only_that_device(self):
        data=self.prepare_action("login",self.student)
        issued=self.call("apply",data)["device"]
        self.assertEqual(self.call("status",{"intent":data["intent"]},self.student)["state"],"pending")
        result=self.call("reconcile",data)
        self.assertEqual(result,{"state":"cancelled","action":"login"})
        self.call("ack",data,token=issued["token"],code=409)
        with self.db() as c:
            self.assertTrue(c.execute("SELECT revoked FROM ce_devices WHERE device_id=?",(issued["device_id"],)).fetchone()[0])
            self.assertFalse(c.execute("SELECT 1 FROM student_login_audit_logs").fetchone())
            auth.bearer(c,self.s)
        self.login(self.student)

    def test_classroom_roundtrip_and_receipt(self):
        teacher=self.login(self.teacher)
        create=self.prepare_action("create",self.teacher,teacher)
        created=self.call("apply",create,token=teacher)
        self.assertEqual(self.call("reconcile",create)["run_id"],created["run_id"])
        self.assertEqual(self.call("apply",create,token=teacher)["run_id"],created["run_id"])
        self.call("apply",{**create,"action":"join"},token=teacher,code=409)
        self.call("apply",{**create,"lesson":53},token=teacher,code=409)
        self.call("status",{"intent":create["intent"]},self.student,code=403)
        student=self.login(self.student)
        join=self.prepare_action("join",self.student,student)
        with ThreadPoolExecutor(20) as pool:
            rows=list(pool.map(lambda _:self.call("apply",join,token=student),range(20)))
        self.assertEqual({r["run_id"] for r in rows},{created["run_id"]})
        self.assertEqual(self.apply_action("join",self.student,student)["run_id"],created["run_id"])
        with self.db() as c:
            self.assertEqual(c.execute("SELECT COUNT(*) FROM ce_runs").fetchone()[0],1)
            self.assertEqual(c.execute("SELECT COUNT(*) FROM ce_members").fetchone()[0],2)
            self.assertEqual(c.execute("SELECT COUNT(*) FROM ce_commands WHERE action='join'").fetchone()[0],2)
            self.assertEqual(c.execute("SELECT COUNT(*) FROM login_attendance_access WHERE action_kind='operation'").fetchone()[0],1)
        late=self.prepare_action("join",self.student,student)
        self.assertEqual(self.apply_action("pause",self.teacher,teacher)["status"],"paused")
        self.call("apply",late,token=student,code=409)
        self.assertEqual(self.apply_action("resume",self.teacher,teacher)["status"],"live")
        self.assertEqual(self.apply_action("leave",self.student,student)["state"],"done")
        self.call("status",{"intent":join["intent"]},self.student,code=403)
        ended=self.prepare_action("end",self.teacher,teacher)
        self.assertEqual(self.call("apply",ended,token=teacher)["status"],"ended")
        result=self.call("status",{"intent":ended["intent"]},self.teacher)
        self.assertEqual(result,{"state":"done","action":"end","terminal":True})
        self.assertTrue(self.call("apply",ended,token=teacher)["terminal"])

    def test_cohort_switch_after_approval(self):
        data = self.prepare_action("login", self.student)
        for restriction in ({"ROLES":"teacher"}, {"OFFERINGS":"12"}, {"OFFERINGS":"11,bad"},
                            {"ROLES":""}, {"ENROLL":"0"}):
            with patch.dict(os.environ, {"CLASSECHO_COMPANION_"+k:v for k,v in restriction.items()}):
                self.call("apply", data, code=403)
        self.call("cancel", {"intent":data["intent"]}, self.student)
        with patch.dict(os.environ, CLASSECHO_COMPANION_ROLES="teacher", CLASSECHO_COMPANION_OFFERINGS="11, 12"):
            t = self.login(self.teacher)
            cmd = self.prepare_action("create", self.teacher, t)
            with patch.dict(os.environ, CLASSECHO_COMPANION_COMMANDS="0"):
                self.call("apply",cmd,token=t,code=403)
                self.call("cancel",{"intent":cmd["intent"]},self.teacher)

    def test_cancel_and_stale(self):
        for scenario in ("cancel","expired","reset"):
            data=self.prepare_action("login",self.student)
            self.call("apply",{**data,"channel":"a"*32},code=403)
            self.call("apply",{**data,"proof":"1"*64},code=403)
            if scenario=="cancel":
                self.call("cancel",{"intent":data["intent"]},self.student)
                self.call("apply",data,code=409)
            elif scenario=="expired":
                with patch.object(auth,"now",return_value=auth.now()+61):
                    self.call("apply",data,code=410)
            else:
                with self.db() as c:
                    c.execute("UPDATE students SET hashed_password='changed' WHERE id=1")
                self.call("apply",data,code=403)
        with self.db() as c:
            self.assertEqual(c.execute("SELECT COUNT(*) FROM ce_devices").fetchone()[0],2)

    def test_web_gate_origin_and_role(self):
        data=dict(action="login",offering=11,lesson=51,password=PASSWORD)
        self.call("reserve",data,self.student,origin="https://other.invalid",code=403)
        self.call("reserve",data,self.student,token=self.s,code=403)
        self.call("reserve",{**data,"password":"wrong"},self.student,code=403)
        self.call("reserve",{**data,"password":None},self.student,code=422)
        self.call("reserve",{**data,"role":"teacher"},self.student,code=422)
        self.call("reserve",dict(action="create",offering=11,lesson=51),self.student,code=403)
        with patch.dict(os.environ,CLASSECHO_COMPANION_ACTIONS="0"):
            self.call("reserve",data,self.student,code=404)
            self.assertNotIn("actions",self.client.get(BASE+"capabilities").json()["companion"])

    def test_bound_lesson_and_unknown_before_commit(self):
        teacher=self.login(self.teacher)
        other={"action":"create","offering":11,"lesson":53}
        other["intent"]=self.call("reserve",other,self.teacher)["intent"]
        self.call("stage",{**other,"channel":"a"*32,"proof_digest":"b"*64},token=teacher,code=403)
        with self.db() as c:
            self.assertEqual(auth.bearer(c,teacher)["web_scope"],(11,51))
        data=self.prepare_action("create",self.teacher,teacher)
        self.assertEqual(self.call("reconcile",data)["state"],"cancelled")
        self.call("apply",data,token=teacher,code=409)
        response=self.client.post(BASE+"classroom-runs",json=dict(offering=11,lesson=53,deadline=auth.now()+60,
                                    command_id=secrets.token_hex(16)),headers={"authorization":"Bearer "+teacher})
        self.assertEqual(response.status_code,403)
        self.assertEqual(self.apply_action("logout",self.teacher,teacher)["state"],"done")
        with self.db() as c:
            self.assertFalse(c.execute("SELECT 1 FROM ce_runs").fetchone())
            auth.bearer(c,self.t)

    def test_approval_revalidates_web_session(self):
        data=self.prepare_action("create",self.teacher,self.t)
        with self.db() as c:
            c.execute("UPDATE user_sessions SET session_id='stale' WHERE role='teacher'")
        self.call("apply",data,token=self.t,code=403)
        with self.db() as c:
            self.assertFalse(c.execute("SELECT 1 FROM ce_runs").fetchone())

    def test_expiry_recovery_and_emergency_disable(self):
        data=self.prepare_action("login",self.student)
        issued=self.call("apply",data)["device"]
        self.call("ack",data,token=issued["token"])
        headers={"authorization":"Bearer "+issued["token"]}
        with patch.object(auth,"now",return_value=issued["expires"]-1):
            self.assertEqual(self.client.get(BASE+"lessons?day=2026-12-14",headers=headers).status_code,200)
        with patch.object(auth,"now",return_value=issued["expires"]):
            self.assertEqual(self.client.get(BASE+"lessons?day=2026-12-14",headers=headers).status_code,401)
        with patch.dict(os.environ,CLASSECHO_COMPANION_ACTIONS="0"):
            self.assertEqual(self.client.get(BASE+"lessons?day=2026-12-14",headers=headers).status_code,401)
            with self.db() as c:
                auth.bearer(c,self.s)

    def test_enrollment_and_teacher_change_after_confirmation(self):
        teacher=self.login(self.teacher)
        self.apply_action("create",self.teacher,teacher)
        student=self.login(self.student)
        join=self.prepare_action("join",self.student,student)
        pause=self.prepare_action("pause",self.teacher,teacher)
        with self.db() as c:
            c.execute("UPDATE students SET class_id=900 WHERE id=1")
        self.call("apply",join,token=student,code=403)
        with self.db() as c:
            c.execute("UPDATE class_offerings SET teacher_id=2 WHERE id=11")
        self.call("apply",pause,token=teacher,code=403)
        with self.db() as c:
            self.assertEqual(c.execute("SELECT COUNT(*) FROM ce_members").fetchone()[0],1)
            self.assertEqual(c.execute("SELECT status FROM ce_runs").fetchone()[0],"live")

    def test_independent_intents_and_native_race(self):
        a=self.prepare_action("create",self.teacher,self.t)
        b=self.prepare_action("create",self.teacher,self.t)
        self.assertNotEqual(a["intent"],b["intent"])
        def race(body):
            if body:
                return self.call("apply",body,token=self.t,code=None).status_code
            return self.client.post(BASE+"classroom-runs",json=dict(offering=11,lesson=51,deadline=auth.now()+60,
                command_id=secrets.token_hex(16)),headers={"authorization":"Bearer "+self.t}).status_code
        with ThreadPoolExecutor(3) as pool:
            self.assertEqual(sorted(pool.map(race,[a,b,None])),[200,409,409])
        with self.db() as c:
            self.assertEqual(c.execute("SELECT COUNT(*) FROM ce_runs").fetchone()[0],1)
            self.assertEqual(c.execute("SELECT COUNT(*) FROM ce_participants").fetchone()[0],1)
