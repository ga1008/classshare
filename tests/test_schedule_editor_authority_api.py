from contextlib import asynccontextmanager, nullcontext
import sqlite3
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

import httpx
from fastapi import FastAPI

from classroom_app.db import schema_schedule_availability, schema_schedule_editor
from classroom_app.dependencies import get_current_teacher
from classroom_app.routers.manage_parts import schedule_editor as routes
from classroom_app.services import academic_schedule_adjustment_adapter as adapter
from classroom_app.services import academic_schedule_draft_push_service as push
from tests.test_academic_schedule_adjustment_adapter import MockSchool, SEMESTER, request_row
from tests.test_schedule_editor import overview


class ApplicationSyncApiTests(IsolatedAsyncioTestCase):
    async def test_failed_second_page_preserves_drafts_then_complete_sync_replaces_only_selected_term(self):
        schema_schedule_editor.reset_schema_ready_for_tests()
        schema_schedule_availability.reset_schema_ready_for_tests()
        self.addCleanup(schema_schedule_editor.reset_schema_ready_for_tests)
        self.addCleanup(schema_schedule_availability.reset_schema_ready_for_tests)
        conn = sqlite3.connect(":memory:")
        conn.row_factory = sqlite3.Row
        self.addCleanup(conn.close)
        schema_schedule_editor.ensure_schedule_editor_schema(conn)
        for teacher, term in [(1, "1"), (1, "2"), (2, "1")]:
            conn.execute("""INSERT INTO teacher_schedule_edit_drafts
                (teacher_id, academic_year, academic_term, event_key, reason)
                VALUES (?, '2026-2027', ?, 'local', 'local intent')""", (teacher, term))
        conn.commit()

        remote = MockSchool(requests=[request_row(i, shzt="3", bkfjmc="proof.pdf", bkfjlj="remote-file") for i in range(3)])

        @asynccontextmanager
        async def login(_credentials):
            async with remote.client() as client:
                yield client, SimpleNamespace(school_code="gxufl"), None

        app = FastAPI()
        app.include_router(routes.router, prefix="/api/manage")
        app.dependency_overrides[get_current_teacher] = lambda: {"id": 1}
        for owner, name, value in (
            (routes, "get_db_connection", lambda: nullcontext(conn)),
            (push, "get_db_connection", lambda: nullcontext(conn)),
            (routes, "_load_overview", lambda *_: overview({})),
            (push, "_find_semester", lambda *_: SEMESTER),
            (push, "load_teacher_academic_access_method", lambda *_, **__: object()),
            (push, "open_authenticated_academic_client", login),
            (adapter, "PAGE_SIZE", 2),
        ):
            self.enterContext(patch.object(owner, name, value))

        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://editor.test") as client:
            async def sync():
                response = await client.post("/api/manage/academic/course-schedule/editor/applications/sync",
                                             json={"year": "2026-2027", "term": "1"})
                response.raise_for_status()
                return response.json()

            remote.change_response = lambda _, form, response: (
                httpx.Response(503) if form.get("queryModel.currentPage") == "2" else response)
            first = await sync()
            self.assertEqual(first["result"]["status"], "failed")
            self.assertEqual([d["event_key"] for d in first["drafts"]], ["local"])
            remote.change_response = None
            second = await sync()
            self.assertEqual(second["result"]["discarded"], 1)
            self.assertEqual(second["result"]["detail_count"], 3)
            self.assertEqual({d["remote_serial"] for d in second["drafts"]}, {f"TEST-SERIAL-{i}" for i in range(3)})
            self.assertTrue(all(d["remote_status"] == "approved" and d["remote_makeup_attachment_name"] == "proof.pdf"
                                for d in second["drafts"]))
            self.assertEqual([d["id"] for d in (await sync())["drafts"]], [d["id"] for d in second["drafts"]])
            remote.requests = []
            self.assertEqual((await sync())["drafts"], [])
        self.assertEqual([(row[0], row[1]) for row in conn.execute(
            "SELECT teacher_id, academic_term FROM teacher_schedule_edit_drafts ORDER BY teacher_id")], [(1, "2"), (2, "1")])
