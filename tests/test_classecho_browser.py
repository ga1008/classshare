"""Offline browser rounds. Production data, browser cookies and live models are never used."""
import base64
import io
import os
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import AsyncMock, Mock, patch
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image

from classroom_app import config
from classroom_app.database import get_db_connection
from classroom_app.db.schema_classecho import ensure_classecho_schema
from classroom_app.routers import classecho
from classroom_app.services import classecho_browser as pages
from classroom_app.services.assignment_student_window_service import ensure_student_window_schema
from sqlite_database_fixture import isolated_sqlite_database
from tools.classecho_lab.phase_b_fixture import device, seed_activity
from tools.classecho_lab.resource_fixture import BASE, headers


class PageTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, CLASSECHO_ENABLED="1", CLASSECHO_ASSISTANT="1",
                                     CLASSECHO_BROWSER_AI="1"))
        self.enterContext(patch.object(config, "SECRET_KEY", uuid4().hex))
        self.enterContext(patch("classroom_app.services.assignment_student_window_service._SCHEMA_READY", False))
        self.enterContext(isolated_sqlite_database())
        with get_db_connection() as c:
            ensure_classecho_schema(c)
            seed_activity(c, "test")
            ensure_student_window_schema(c)
            self.host, self.other = [device(c, "teacher", 101)["token"] for _ in range(2)]
            self.student = device(c, "student", 501)["token"]
        app = FastAPI()
        app.include_router(classecho.router)
        self.client = self.enterContext(TestClient(app))
        self.fake = self.enterContext(patch.object(pages.ai_client, "post", new_callable=AsyncMock))
        self.fake.return_value = Mock()
        self.body = dict(chain=uuid4().hex, question="总结本页", page="https://example.org/", visible="合成网页资料", steps=[])

    def call(self, status=200, who=None, **extra):
        result = self.client.post(BASE+"browser/analyze", headers=headers(who or self.host), json={**self.body, **extra})
        self.assertEqual(result.status_code, status, result.text[:400])
        self.assertIn("no-store", result.headers["cache-control"])
        return result.json()

    def plan(self, action="source", **extra):
        self.fake.return_value.json.return_value = dict(status="success", response_json={"plan":{"action":action, **extra}})

    def advance(self, action="source"):
        self.plan(action)
        result = self.call()
        self.body["ticket"] = result["ticket"]
        self.body["steps"].append(dict(plan=result["plan"], result="命中 2"))

    def test_three_steps_then_only_a_final_reply(self):
        for action in ("source", "network", "cache"):
            self.advance(action)
        self.fake.return_value.json.return_value = dict(status="success", response_text="综合三次核验")
        self.assertEqual(self.call(), dict(answer="综合三次核验"))
        self.assertEqual(self.fake.await_count, 4)
        args = self.fake.await_args.kwargs["json"]
        self.assertEqual(args["response_format"], "text")
        self.assertIn("总结本页", args["new_message"])
        self.assertNotIn(self.body["ticket"], str(args))
        self.assertNotIn(self.host, str(args))
        self.call(422, steps=self.body["steps"]*2)
        self.call(409)
        self.assertEqual(self.fake.await_count, 4)

    def test_tamper_binding_replay_and_expiry(self):
        self.advance()
        self.call(409, who=self.other)
        self.call(409, visible="另一页")
        self.call(409, question="换题")
        self.call(409, chain=uuid4().hex)
        self.call(409, steps=[dict(plan={"action":"refresh"}, result="OK")])
        with patch.object(pages.auth, "now", return_value=pages.auth.now()+500):
            self.call(409)
        self.advance("document")
        self.body["steps"][0]["result"]="篡改"
        self.call(409)
        self.assertEqual(self.fake.await_count, 2)

    def test_policy_size_and_downgrade(self):
        self.call(401, who="invalid")
        self.call(403, who=self.student, page="https://guardianangel.net.cn/assignments/1")
        with patch("classroom_app.services.ai_workspace_policy.students_with_active_exam", return_value={501}):
            self.call(403, who=self.student)
        self.call(422, page="file:///data")
        self.call(422, page="https://example.org/?token=secret")
        self.call(422, history="x"*4001)
        self.call(413, visible="x"*400000)
        self.call(422, arbitrary="raw request")
        self.call(422, ticket="unused")
        self.call(422, finish=True)
        with patch.dict(os.environ, CLASSECHO_BROWSER_AI="0"):
            self.call(404)
        self.assertFalse(self.fake.called)

    def test_reject_code_files_and_loop(self):
        for extra in (dict(action="shell"), dict(action="source", path="c:/temp"),
                      dict(action="source", regex="*"), dict(action="source", limit=10000)):
            self.plan(**extra)
            self.call(502, chain=uuid4().hex)
        self.advance("refresh")
        self.plan("refresh", group="image")
        response = self.call()
        self.assertIs(response["skip"], True)
        self.body["steps"].append(dict(plan=response["plan"], result="跳过"))
        self.fake.return_value.json.return_value = dict(status="success", response_text="按已有内容回答")
        self.assertEqual(self.call(ticket=response["ticket"]), dict(answer="按已有内容回答"))

    def test_capabilities_and_student_basic_chat(self):
        with patch.dict(os.environ, CLASSECHO_BROWSER_AI="0"):
            self.assertNotIn("browser_ai", self.client.get(BASE+"capabilities").json())
        self.assertEqual(self.client.get(BASE+"capabilities").json()["browser_ai"], 1)
        self.fake.return_value.json.return_value = dict(status="success", response_json={"answer":"有依据的回答"})
        self.assertEqual(self.call(who=self.student), dict(answer="有依据的回答"))

    def test_limit_concurrent_analysis_and_release_slots(self):
        import asyncio
        full, release = threading.Event(), threading.Event()
        waiting = 0

        async def slow(*args, **kwargs):
            nonlocal waiting
            waiting += 1
            if waiting == 6:
                full.set()
            while not release.is_set():
                await asyncio.sleep(.02)
            return self.fake.return_value

        self.fake.side_effect = slow
        self.fake.return_value.json.return_value = dict(status="success", response_json={"answer":"完成"})
        with ThreadPoolExecutor(max_workers=6) as callers:
            jobs = [callers.submit(self.call, chain=uuid4().hex) for _ in range(6)]
            try:
                self.assertTrue(full.wait(12))
                self.call(429)
            finally:
                release.set()
            for job in jobs:
                self.assertEqual(job.result(), {"answer":"完成"})
        self.assertEqual(self.call(), {"answer":"完成"})

    def test_early_finish_and_sensitive_material_never_persisted(self):
        self.advance("refresh")
        self.fake.return_value.json.return_value = dict(status="success", response_text="按已有内容回答")
        self.assertIn("answer", self.call(finish=True))
        with get_db_connection() as c:
            rows = c.execute("SELECT * FROM ce_limits").fetchall()
            self.assertNotIn("合成网页", str([tuple(x) for x in rows]))

    def test_vision_and_provider_failure(self):
        pic=io.BytesIO()
        Image.new("RGB",(64,32)).save(pic,format="JPEG")
        self.fake.return_value.json.return_value = dict(status="success", response_json={"answer":"画面"})
        self.call(image=base64.b64encode(pic.getvalue()).decode())
        payload=self.fake.await_args.kwargs["json"]
        self.assertEqual(payload["model_capability"], "vision")
        self.assertTrue(payload["base64_urls"][0].startswith("data:image/jpeg;base64,"))
        self.call(422, chain=uuid4().hex, image="!!!")
        self.fake.side_effect=TimeoutError()
        self.call(503, chain=uuid4().hex)

    def test_revoke_while_waiting(self):
        async def revoke(*args,**kwargs):
            with get_db_connection() as c:
                c.execute("UPDATE ce_devices SET revoked=1")
            self.fake.return_value.json.return_value = dict(status="success", response_json={"answer":"已撤回"})
            return self.fake.return_value
        self.fake.side_effect=revoke
        self.call(401)
