import os
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch
from uuid import uuid4

from test_classecho_companion import BASE, CompanionFixture, auth, dep, device, web
from classroom_app.schemas import classecho as schema
from classroom_app.services import classecho_runs as runs, classecho_surface as surface
from classroom_app.db.schema_classecho import ensure_classecho_schema


class ClassroomSurface(CompanionFixture):
    def setUp(self):
        super().setUp()
        self.enterContext(patch.dict(os.environ, CLASSECHO_CLASSROOM_SURFACE="1", CLASSECHO_ASSISTANT="1"))
        with self.db() as c:
            for name in ("starts_at", "auto_close", "late_submission_enabled", "late_submission_until"):
                c.execute("ALTER TABLE assignments ADD COLUMN " + name + " TEXT")
            ensure_classecho_schema(c)
            self.second = device(c, public=True)["token"]
            run = runs.create(c, auth.bearer(c, self.t), schema.Create(
                command_id=uuid4().hex, offering=11, lesson=51, deadline=auth.now()+55))
        self.frame = {k:run[k] for k in ("offering","lesson","run_id","epoch","version")}
        self.page = dict(offering=11, lesson=51, page=surface.page_binding(dep.verify_token(self.teacher), 11))
        self.hello = dict(self.page, channel=uuid4().hex)

    def send(self, op, body, token=None, cookie=None, **headers):
        if not token and not cookie:
            cookie = self.teacher
        return self.post("surface/"+op, body, token, cookie, **{"x-classecho-intent":"surface-v2", **headers})

    def reserve(self, action="openAssistant"):
        self.assertEqual(self.send("prepare", self.hello, self.t).status_code, 200)
        intent = dict(self.hello, intent=action)
        reply = self.send("reserve", intent)
        self.assertEqual(reply.status_code, 200, reply.text)
        self.assertEqual(reply.headers["cache-control"], "no-store")
        self.assertEqual(list(reply.json()), ["ticket"])
        return {**intent, **reply.json()}

    def test_authorized_feature_projection(self):
        url = BASE + "runs/" + self.frame["run_id"] + "/assistant/features?epoch=1&version=1"
        headers = {"authorization":"Bearer " + self.t}
        device_reply = self.client.get(url, headers=headers)
        self.assertEqual(device_reply.status_code, 200, device_reply.text)
        self.assertEqual(device_reply.headers["cache-control"], "no-store")
        data = device_reply.json()
        self.assertEqual(set(data), {"schema","run_id","epoch","version","expires_at","features","reason_codes"})
        self.assertEqual(data["features"], {"openAssistant":True,"focusInteraction":True})
        self.assertEqual(self.client.get(url+"&epoch=2",headers=headers).status_code,422)
        self.assertEqual(self.client.get(url,headers={"authorization":"Bearer " + self.second}).status_code,403)
        self.assertEqual(self.send("features",self.hello).status_code,410)
        self.assertEqual(self.send("prepare",self.hello,self.t).status_code,200)
        self.assertEqual(self.send("features",self.hello).json()["features"],data["features"])
        with patch.dict(os.environ,CLASSECHO_ASSISTANT="0"):
            stopped = self.send("features",self.hello).json()
            self.assertEqual(stopped["features"],{"openAssistant":False,"focusInteraction":True})
            self.assertEqual(stopped["reason_codes"],["assistant_unavailable"])
            self.assertEqual(self.send("reserve",dict(self.hello,intent="openAssistant")).status_code,403)
        with patch.dict(os.environ,CLASSECHO_CLASSROOM_SURFACE="0"):
            self.assertEqual(self.client.get(url,headers=headers).status_code,404)

    def test_single_redemption_and_no_content(self):
        body = self.reserve()
        with ThreadPoolExecutor(8) as pool:
            replies = list(pool.map(lambda _:self.send("redeem",body,self.t), range(8)))
        self.assertEqual(sorted(r.status_code for r in replies), [200]+[410]*7)
        with self.db() as c:
            raw = dict(c.execute("SELECT * FROM ce_surface_tickets").fetchone())
            self.assertNotIn(body["ticket"], raw.values())
            self.assertNotIn(body["page"], raw.values())
            self.assertNotIn(body["channel"], raw.values())
            self.assertEqual(raw["state"], "redeemed")
        body.pop("intent")
        self.assertEqual(self.send("cancel",body).json(), {"state":"redeemed"})

    def test_scopes(self):
        body = self.reserve("focusInteraction")
        for changes in (dict(lesson=53),dict(offering=12),dict(channel=uuid4().hex),
                        dict(intent="openAssistant"),dict(page=surface.page_binding(dep.verify_token(self.teacher),11))):
            self.assertIn(self.send("redeem",{**body,**changes},self.t).status_code,(403,410))
        self.assertEqual(self.send("redeem",body,self.second).status_code,410)
        self.assertEqual(self.send("redeem",body,self.s).status_code,403)
        self.assertEqual(self.send("redeem",body,self.t).status_code,200)

    def test_envelope_and_identity(self):
        self.assertEqual(self.send("prepare",self.hello,self.t).status_code,200)
        data = dict(self.hello,intent="openAssistant")
        for extra in (dict(body="do not send"),dict(intent="publish"),dict(lesson=True)):
            r = self.send("reserve",{**data,**extra})
            self.assertEqual(r.status_code,422)
            self.assertNotIn("do not send",r.text)
        for opts in ({"origin":"https://example.invalid"},{"cookie":self.other},
                     {"cookie":self.student},{"x-classecho-intent":"locate-v1"}):
            self.assertEqual(self.send("reserve",data,**opts).status_code,403)
        self.assertEqual(self.send("reserve",data).status_code,200)
        self.assertEqual(self.send("reserve",data).status_code,410)

    def test_revoke_and_rollback(self):
        data = self.reserve()
        check = dict(self.hello,ticket=data["ticket"])
        with patch.dict(os.environ, CLASSECHO_CLASSROOM_SURFACE="0"):
            self.assertEqual(self.send("redeem",data,self.t).status_code,404)
            self.assertEqual(self.send("cancel",check).json()["state"],"cancelled")
            self.assertEqual(self.send("status",check).json()["state"],"cancelled")
            self.assertIsNone(surface.page_binding(dep.verify_token(self.teacher),11))
            self.approve(self.prepare())
        self.assertEqual(self.send("redeem",data,self.t).status_code,410)

    def test_expired(self):
        data=self.reserve()
        with self.db() as c:
            c.execute("UPDATE ce_surface_tickets SET expires=0")
        self.assertEqual(self.send("redeem",data,self.t).status_code,410)

    def test_snapshot_changed(self):
        data=self.reserve()
        with self.db() as c:
            c.execute("UPDATE ce_runs SET version=version+1")
        self.assertIn(self.send("redeem",data,self.t).status_code,(409,410))
        with self.db() as c:
            self.assertIsNone(c.execute("SELECT consumed FROM ce_surface_tickets").fetchone()[0])

    def test_exam_stop_and_session_change(self):
        data=self.reserve()
        with patch.object(surface.assistant,"exam_running",return_value=True):
            self.assertEqual(self.send("redeem",data,self.t).status_code,403)
        with patch.object(surface.pilot,"stopped",return_value={"assistant_closed":True}):
            self.assertEqual(self.send("redeem",data,self.t).status_code,403)
        with self.db() as c:
            web(c)
        self.assertEqual(self.send("redeem",data,self.t).status_code,403)

    def test_desktop_to_verified_web_once(self):
        self.assertEqual(self.send("return",self.frame,self.t).json(),{"state":"prepared"})
        self.assertEqual(self.send("pending",self.page,cookie=self.other).status_code,403)
        self.assertEqual(self.send("pending",dict(self.page,lesson=53)).json(),{"state":"empty"})
        self.assertEqual(self.send("pending",self.page).json(),{"state":"located"})
        self.assertEqual(self.send("pending",self.page).json(),{"state":"empty"})
