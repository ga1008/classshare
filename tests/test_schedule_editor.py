"""课表编辑模式：本地草稿校验/装饰 + 教务草稿保存适配器（只保存、不提交）。"""
from __future__ import annotations

import io
import json
import re
import sqlite3
import unittest
import zipfile
from contextlib import asynccontextmanager, contextmanager
from datetime import date
from pathlib import Path
from unittest.mock import AsyncMock, patch
from urllib.parse import parse_qs

import httpx

from classroom_app.db import schema_schedule_availability, schema_schedule_editor
from classroom_app.services import academic_schedule_draft_push_service as push
from classroom_app.services import schedule_editor_service as editor


def lesson(key, *, week, weekday, sections, room="（知新楼B310）金融科技综合实验室", course="计算机网络原理",
           jxb="JXB-0003", extra=None):
    return {
        "event_key": key, "teaching_class_id": jxb, "teaching_class_name": f"{course}-0003", "course_name": course,
        "class_label": "计算机科学2606班", "weekday": weekday, "sections": list(sections), "section_label": "",
        "classroom": room, "actual_date": f"2026-09-{10 + week:02d}", "week_index": week, "counts_towards_total": True,
        **(extra or {}),
    }


def overview(lessons_by_week, *, max_week=19, editable=True):
    weeks = []
    for index in range(1, max_week + 1):
        rows = lessons_by_week.get(index, [])
        weeks.append({"week_index": index, "label": f"第{index}周", "is_current": index == 5, "lessons": rows,
                      "lesson_count": len(rows), "total_hours": sum(len(r["sections"]) for r in rows), "date_range_label": ""})
    return {
        "schedule_source": "academic" if editable else "smart", "has_data": True,
        "selected_term": {"year": "2026-2027", "term": "1", "max_week": max_week, "week1_monday": "2026-03-02", "focus_week": 5},
        "section_range": {"min": 1, "max": 11}, "weeks": weeks, "terms": [],
    }


class ScheduleEditorServiceTests(unittest.TestCase):
    def setUp(self):
        schema_schedule_editor.reset_schema_ready_for_tests()
        schema_schedule_availability.reset_schema_ready_for_tests()
        clock = patch.object(editor, "china_today", return_value=date(2026, 3, 1))
        clock.start()
        self.addCleanup(clock.stop)
        self.conn = sqlite3.connect(":memory:")
        self.conn.row_factory = sqlite3.Row
        self.addCleanup(self.conn.close)
        schema_schedule_editor.ensure_schedule_editor_schema(self.conn)
        self.a = lesson("ev-a", week=5, weekday=4, sections=(4, 5))
        self.b = lesson("ev-b", week=5, weekday=5, sections=(2, 3), course="Python程序设计", jxb="JXB-0004")
        self.c = lesson("ev-c", week=6, weekday=4, sections=(4, 5))
        self.overview = overview({5: [self.a, self.b], 6: [self.c]})

    def save(self, **payload):
        return editor.save_draft(self.conn, 1, self.overview, {"event_key": "ev-a", **payload})

    def test_move_within_week_records_original_and_proposed_with_dates(self):
        draft = self.save(week=5, weekday=2, start_section=6, reason="调休")
        self.assertEqual(draft["status"], "draft")
        self.assertEqual(draft["change_kind"], "move")
        self.assertEqual(draft["original"], {"week": 5, "weekday": 4, "sections": [4, 5], "date": "2026-09-15",
                                             "room": self.a["classroom"], "room_id": ""})
        self.assertEqual(draft["proposed"]["sections"], [6, 7])
        self.assertEqual(draft["proposed"]["date"], "2026-03-31")  # 第5周周二
        self.assertEqual(draft["proposed"]["room"], self.a["classroom"])
        self.assertEqual(draft["proposed_label"], "第5周 周二 第6-7节 · （知新楼B310）金融科技综合实验室")
        self.assertEqual(draft["reason"], "调休")

    def test_first_section_and_overflow_and_span_mismatch_are_rejected(self):
        with self.assertRaisesRegex(editor.ScheduleEditError, "早读"):
            self.save(week=5, weekday=2, start_section=1)
        with self.assertRaisesRegex(editor.ScheduleEditError, "超出"):
            self.save(week=5, weekday=2, start_section=11)
        with self.assertRaisesRegex(editor.ScheduleEditError, "数量必须一致"):
            self.save(week=5, weekday=2, sections=[6, 7, 8])
        with self.assertRaisesRegex(editor.ScheduleEditError, "周次须在"):
            self.save(week=20, weekday=2, start_section=6)
        with self.assertRaisesRegex(editor.ScheduleEditError, "没有变化"):
            self.save(week=5, weekday=4, start_section=4)
        # 两小节为单位：起始节只能是 2/4/6/8/10
        with self.assertRaisesRegex(editor.ScheduleEditError, "两小节"):
            self.save(week=5, weekday=2, start_section=3)
        # 已过去的日期不可放置（时钟固定在 2026-03-01，第 1 周周一 = 2026-03-02，往前一周即过去）
        with self.assertRaisesRegex(editor.ScheduleEditError, "已经过去"):
            with patch.object(editor, "china_today", return_value=date(2026, 4, 1)):
                self.save(week=5, weekday=2, start_section=6)  # 2026-03-31 < 04-01
        # 节假日不可放置：第 6 周周六 = 2026-04-11？不是；第 5 周周六 2026-04-04 清明节
        with self.assertRaisesRegex(editor.ScheduleEditError, "节假日"):
            self.save(week=5, weekday=6, start_section=6)
        # 已上过的课次不能调整
        with patch.object(editor, "china_today", return_value=date(2026, 12, 1)):
            with self.assertRaisesRegex(editor.ScheduleEditError, "已经上过"):
                self.save(week=5, weekday=2, start_section=6)

    def test_overlap_with_own_lesson_or_other_draft_is_rejected_but_vacated_slot_is_free(self):
        with self.assertRaisesRegex(editor.ScheduleEditError, "重叠.*Python"):
            self.save(week=5, weekday=5, start_section=2)
        # b moves away first; its old slot becomes available for a
        editor.save_draft(self.conn, 1, self.overview, {"event_key": "ev-b", "week": 5, "weekday": 1, "start_section": 8})
        self.save(week=5, weekday=5, start_section=2)
        # but a cannot land on b's new position
        with self.assertRaisesRegex(editor.ScheduleEditError, "已计划调至此处"):
            self.save(week=5, weekday=1, start_section=8)

    def test_cross_week_move_replaces_existing_draft_and_room_only_change_is_kind_room(self):
        first = self.save(week=5, weekday=2, start_section=6)
        second = self.save(week=7, weekday=1, start_section=2)
        self.assertEqual(first["id"], second["id"])
        self.assertEqual(len(editor.list_drafts(self.conn, 1, "2026-2027", "1")), 1)
        room_only = self.save(week=5, weekday=4, start_section=4, room="（大成楼C108）AI数智财务创新中心", room_id="130C108")
        self.assertEqual(room_only["change_kind"], "room")
        self.assertEqual(room_only["proposed"]["room_id"], "130C108")

    def test_decoration_marks_source_and_adds_ghost_in_target_week(self):
        self.save(week=7, weekday=1, start_section=2)
        payload = editor.build_editor_payload(self.conn, 1, self.overview)
        week5 = next(w for w in payload["overview"]["weeks"] if w["week_index"] == 5)
        week7 = next(w for w in payload["overview"]["weeks"] if w["week_index"] == 7)
        source = next(l for l in week5["lessons"] if l["event_key"] == "ev-a")
        self.assertEqual(source["edit_draft"]["status"], "draft")
        ghost = next(l for l in week7["lessons"] if l.get("edit_ghost"))
        self.assertEqual((ghost["weekday"], ghost["sections"], ghost["source_event_key"]), (1, [2, 3], "ev-a"))
        self.assertFalse(ghost["counts_towards_total"])
        self.assertEqual(week7["draft_count"], 1)
        self.assertTrue(payload["editable"])
        self.assertEqual(payload["rules"], {"min_section": 2, "max_section": 11, "max_week": 19, "pair_starts": [2, 4, 6, 8, 10], "pair_unit": 2})
        self.assertEqual(payload["today"], "2026-03-01")
        self.assertTrue(any(d["date"] == "2026-04-04" and d["kind"] == "holiday" for d in payload["calendar"]["days"]))
        self.assertIn("ttksq_cxTtksqIndex", payload["zf_entry_url"])

    def test_pushed_draft_is_locked_until_withdrawn(self):
        draft = self.save(week=5, weekday=2, start_section=6)
        editor.update_draft_remote_state(self.conn, draft["id"], status="pushed", remote_ttk_id="T", remote_detail_id="D", pushed=True)
        with self.assertRaisesRegex(editor.ScheduleEditError, "先「从教务撤回」"):
            self.save(week=5, weekday=3, start_section=6)
        with self.assertRaisesRegex(editor.ScheduleEditError, "先「从教务撤回」"):
            editor.delete_draft(self.conn, 1, draft["id"])
        self.assertTrue(editor.get_draft(self.conn, 1, draft["id"])["pushed_at"])

    def test_non_academic_source_and_pending_proposal_cannot_be_edited(self):
        with self.assertRaisesRegex(editor.ScheduleEditError, "同步教务课表"):
            editor.save_draft(self.conn, 1, overview({5: [self.a]}, editable=False), {"event_key": "ev-a", "week": 5, "weekday": 2, "start_section": 6})
        pending = lesson("ev-p", week=5, weekday=3, sections=(6, 7), extra={"counts_towards_total": False, "adjustment": {"phase": "pending"}})
        with self.assertRaisesRegex(editor.ScheduleEditError, "待审核"):
            editor.save_draft(self.conn, 1, overview({5: [pending]}), {"event_key": "ev-p", "week": 5, "weekday": 2, "start_section": 6})


FORM_PAGE = """
<html><body>
<form id="subForm">
<input type="hidden" id="jxb_id" name="jxb_id" value="JXB-0003"/>
<input type="hidden" id="xqh_id" name="xqh_id" value="1"/>
<input type="hidden" id="xnm" name="xnm" value="2026"/><input type="hidden" id="xqm" name="xqm" value="3"/>
<input type="hidden" id="kkbm_id" name="kkbm_id" value="0403"/><input type="hidden" id="xsxy2" name="xsxy2" value="04"/>
<input type="hidden" id="ttk_id" name="ttk_id" value="TTK-DRAFT"/><input type="hidden" id="skzdzc" name="skzdzc" value="17"/>
<input type="hidden" id="dqjc" name="dqjc" value="11"/><input type="hidden" id="sfzf" name="sfzf" value=""/>
<select id="tdlb" name="tdlb"><option value="01" spl_id="TKGL_TK">调课</option><option value="03" spl_id="TKGL_ZTK">停课</option></select>
</form>
<script>
 modelList = eval([{"select_id":"1","xqj":"4","zc":"65511","jcarr":"4,5","cd_id":"136B310","jxdd":"（知新楼B310）金融科技综合实验室","jgh_id":"JGH-1","jsxm":"张老师"},
   {"select_id":"3","xqj":"4","zc":"65536","jcarr":"8,9","cd_id":"130C108","jxdd":"（大成楼C108）AI数智财务创新中心","jgh_id":"JGH-1","jsxm":"张老师"},
   {"select_id":"4","xqj":"5","zc":"65535","jcarr":"2,3","cd_id":"136B310","jxdd":"（知新楼B310）金融科技综合实验室","jgh_id":"JGH-1","jsxm":"张老师"}]);
 tjModelList=eval();
 tkxxList = eval([{"select_id":1,"xqj":5,"zcarr":"5","jcarr":"2,3","cd_id":"136B310","ttkxx_id":"DETAIL-OLD"}]);
</script></body></html>
"""


def form_page(*, jxb_id="JXB-0003", ttk_id="TTK-DRAFT", details=None):
    page = FORM_PAGE.replace('value="JXB-0003"', f'value="{jxb_id}"')
    page = page.replace('value="TTK-DRAFT"', f'value="{ttk_id}"')
    if details is not None:
        page = re.sub(r"tkxxList = eval\(\[.*?\]\);", "tkxxList = eval(" + json.dumps(details) + ");", page)
    return page


class DraftPushAdapterTests(unittest.TestCase):
    def test_module_never_references_the_submit_endpoint(self):
        source = Path(push.__file__).read_text(encoding="utf-8")
        self.assertNotIn("tj" + "Ttksq", source)
        # cxUpdateTkyy only stores the application's 原因/附件 (教务 runs it *before* the separate submit).
        self.assertIn("ttksq_cxUpdateTkyy.html", source)

    def test_bitmasks_follow_zf_week_and_section_encoding(self):
        self.assertEqual(push.week_bitmask(5), 16)
        self.assertEqual(push.week_bitmask([1, 2, 3]), 7)
        self.assertEqual(push.section_bitmask([4, 5]), 24)
        self.assertEqual(push.describe_conflict(6), "教师冲突，场地冲突")

    def test_parse_form_page_reads_ids_slots_and_existing_details(self):
        page = push.parse_form_page(FORM_PAGE)
        self.assertEqual((page["ttk_id"], page["jxb_id"], page["xnm"], page["xqm"], page["kkbm_id"]), ("TTK-DRAFT", "JXB-0003", "2026", "3", "0403"))
        self.assertEqual(len(page["slots"]), 3)
        self.assertEqual(page["existing_details"][0]["ttkxx_id"], "DETAIL-OLD")
        original = {"week": 6, "weekday": 4, "sections": [4, 5]}
        self.assertEqual(push.find_original_slot(page["slots"], original)["cd_id"], "136B310")
        self.assertIsNone(push.find_original_slot(page["slots"], {"week": 5, "weekday": 4, "sections": [4, 5]}))  # week 5 not in 65511
        self.assertIsNone(push.find_original_slot(page["slots"], {"week": 5, "weekday": 4, "sections": [8, 9]}))  # week 5 bit not in 65536
        self.assertIsNotNone(push.find_existing_detail(page["existing_details"], {"week": 5, "weekday": 5, "sections": [2, 3]}))
        with self.assertRaisesRegex(push.DraftPushError, "缺少字段"):
            push.parse_form_page("<html><input id='xnm' value='2026'></html>")

    def test_detail_form_mirrors_browser_payload(self):
        page = push.parse_form_page(FORM_PAGE)
        slot = page["slots"][0]
        draft = {"original": {"week": 5, "weekday": 4, "sections": [4, 5], "room": "x", "room_id": ""},
                 "proposed": {"week": 6, "weekday": 2, "sections": [6, 7], "room": "（大成楼C108）AI数智财务创新中心", "room_id": "130C108"},
                 "reason": "调休", "note": ""}
        fields = dict(push.build_detail_form(page, slot, draft))
        self.assertEqual(fields["tklxdm"], "01")
        self.assertEqual(fields["spl_id"], "TKGL_TK")
        self.assertEqual((fields["yzcd"], fields["yxqj"], fields["yjc"]), ("16", "4", "24"))
        self.assertEqual((fields["xzcd"], fields["xxqj"], fields["xjc"]), ("32", "2", "96"))
        self.assertEqual((fields["zcd"], fields["xqj"], fields["jc"]), (fields["xzcd"], fields["xxqj"], fields["xjc"]))
        self.assertEqual((fields["ycd_id"], fields["xcd_id"], fields["yjgh_id"], fields["xjgh_id"]), ("136B310", "130C108", "JGH-1", "JGH-1"))
        self.assertEqual(fields["tkyy"], "调休")
        self.assertEqual(fields["sfyxsgt"], "1")


    def test_detail_and_header_preserve_existing_school_notes_reason_category_and_unchecked_communication(self):
        page = push.parse_form_page(FORM_PAGE)
        page["draft_details"] = [{"tkyy": "已有原因", "tksm": "已有备注", "sfyxsgt": "否", "yylb": "04", "jxnr": "实验"}]
        draft = {"reason": "新原因", "note": "新备注", "original": {"week": 5, "weekday": 4, "sections": [4, 5]},
                 "proposed": {"week": 6, "weekday": 2, "sections": [6, 7]}}
        state = push._application_header_state(page)
        reason, note = push.build_application_reason([draft], state["reason"], state["note"])
        header = {key: part[1] for key, part in push._application_form(page, reason, note, None)}
        details = dict(push.build_detail_form(page, page["slots"][0], draft))
        for form in (header, details):
            self.assertEqual((form["tkyy"], form["tksm"], form["yylb"], form["jxnr"]), ("已有原因；新原因", "已有备注；新备注", "04", "实验"))
            self.assertNotIn("sfyxsgt", form)
            self.assertNotIn("myFile", form)
        with self.assertRaisesRegex(push.DraftPushError, "上限"):
            push.build_application_reason([draft], "旧" * 180)


class DraftPushFlowTests(unittest.IsolatedAsyncioTestCase):
    """End-to-end push against a fake 教务 transport: view → conflict check → save."""

    def setUp(self):
        schema_schedule_editor.reset_schema_ready_for_tests()
        schema_schedule_availability.reset_schema_ready_for_tests()
        clock = patch.object(editor, "china_today", return_value=date(2026, 3, 1))
        clock.start()
        self.addCleanup(clock.stop)
        self.conn = sqlite3.connect(":memory:")
        self.conn.row_factory = sqlite3.Row
        schema_schedule_editor.ensure_schedule_editor_schema(self.conn)
        base = overview({6: [lesson("ev-a", week=6, weekday=4, sections=(4, 5))]})
        self.draft = editor.save_draft(self.conn, 1, base, {"event_key": "ev-a", "week": 7, "weekday": 2, "start_section": 6, "reason": "调休"})
        self.conn.commit()
        self.calls: list[tuple[str, str, dict]] = []
        conn = self.conn

        @contextmanager
        def db():
            # The service closes the connection when the context ends; keep the
            # in-memory database alive across calls by only committing here.
            yield conn

        self.read_school = AsyncMock(return_value=[])
        for target in (patch.object(push, "_read_applications", self.read_school), patch.object(push, "get_db_connection", db),
                       patch.object(push, "load_teacher_academic_access_method", return_value={"username": "u", "password": "p", "school_code": "gxufl"})):
            target.start()
            self.addCleanup(target.stop)
        self.addCleanup(self.conn.close)

    def fake_client(self, *, conflict_num=0, save_response=None, form_response=None,
                    delete_response=None, exit_error=None, header_echo=True, approval_only=False, makeup_echo=True):
        calls = self.calls
        header = {}

        def handler(request: httpx.Request) -> httpx.Response:
            path = request.url.path
            form = {}
            body = request.content.decode("utf-8", "ignore")
            for name in ("yzcd", "yxqj", "yjc", "xzcd", "xxqj", "xjc", "ttk_id", "jxb_id", "xcd_id", "sfctttk", "tkyy", "tksm", "sfqxtj"):
                marker = f'name="{name}"'
                if marker in body:
                    tail = body.split(marker, 1)[1].split("\r\n\r\n", 1)[1]
                    form[name] = tail.split("\r\n", 1)[0]
            if request.headers.get("content-type", "").startswith("application/x-www-form-urlencoded"):
                form.update({key: values[0] for key, values in parse_qs(body).items()})
            calls.append((request.method, path, form))
            if path.endswith("ttksq_cxTtksqIndex.html"):
                return httpx.Response(200, text=f"<script>var ttkbkfjsfshtghsc='{int(approval_only)}', ttkbkfjscsjkz='';</script>")
            if path.endswith("ttksq_cxTtksqjgList.html"):
                row = {**header, "ttk_id": "TTK-DRAFT", "jxb_id": "JXB-0003", "xnm": "2026", "xqm": "3", "shzt": "0"}
                return httpx.Response(200, json={"items": [row], "currentPage": 1, "totalPage": 1, "totalResult": 1})
            if path.endswith("ttksq_cxScfjView.html"):
                return httpx.Response(200, text=(
                    '<form id="multipartForm" method="post" enctype="multipart/form-data" action="ttksq_bcBkfj.html">'
                    '<input type="hidden" name="ttk_id" value="TTK-DRAFT"><input type="file" name="schoolFile"></form>'))
            if path.endswith("ttksq_bcBkfj.html"):
                name = re.search(r'name="schoolFile"; filename="([^"]+)"', body).group(1)
                self.assertEqual(form["ttk_id"], "TTK-DRAFT")
                form["schoolFile"] = name
                if makeup_echo:
                    header.update(bkfjmc=name, bkfjlj="school-file-key")
                return httpx.Response(200, text="上传成功")
            if path.endswith("ttksq_cxTtksqView.html"):
                page = form_response(request) if form_response else FORM_PAGE
                if header and header_echo:
                    page = page.replace("tjModelList=eval();", "tjModelList=eval(" + json.dumps([header]) + ");")
                return httpx.Response(200, text=page)
            if path.endswith("ttksq_cxUpdateTkyy.html"):
                match = re.search(r'name="myFile"; filename="([^"]*)"', body)
                form["myFile"] = match.group(1) if match else None
                header.update(tkyy=form.get("tkyy", ""), tksm=form.get("tksm", ""), tksmfjm="1" if form["myFile"] else "0", fjm=form["myFile"] or "")
                return httpx.Response(200, text="")
            if path.endswith("ttksq_cxConflictCtzt.html"):
                if conflict_num:
                    return httpx.Response(200, json={"conflictNum": conflict_num, "ctxxList": [{"x": 1}]})
                response = save_response(form) if callable(save_response) else save_response
                return httpx.Response(200, json={"conflictNum": 0, **(response if response is not None else {"ttkxx_id": "DETAIL-NEW"})})
            if path.endswith("ttksq_cxSaveTtksj.html"):
                response = save_response(form) if callable(save_response) else save_response
                return httpx.Response(200, json=response or {"bcName": "星期四第4-5节{5周}→星期二第6-7节{6周}", "ttkxx_id": "DETAIL-NEW"})
            if path.endswith("ttksq_scTtksqsj.html"):
                return httpx.Response(200, text=delete_response(form) if delete_response else "1")
            raise AssertionError(f"unexpected 教务 call {path}")

        @asynccontextmanager
        async def opener(_credential):
            transport = httpx.MockTransport(handler)
            async with httpx.AsyncClient(base_url="https://jwxt.gxufl.com", transport=transport) as client:
                yield client, type("Profile", (), {"school_code": "gxufl"})(), {"status": "verified"}
            if exit_error:
                raise exit_error

        return patch.object(push, "open_authenticated_academic_client", opener)

    def saved_form(self):
        return [form for _m, path, form in self.calls if path.endswith(("ttksq_cxConflictCtzt.html", "ttksq_cxSaveTtksj.html"))][-1]

    def add_second_draft(self, *, jxb_id="JXB-0003"):
        base = overview({7: [lesson("ev-b", week=7, weekday=4, sections=(4, 5), jxb=jxb_id)]})
        draft = editor.save_draft(self.conn, 1, base,
                                  {"event_key": "ev-b", "week": 8, "weekday": 3, "start_section": 6, "reason": "教学安排"})
        self.conn.commit()
        return draft

    def mark_pushed(self, draft=None, *, detail_id="DETAIL-ONE", ttk_id="TTK-DRAFT"):
        draft = draft or self.draft
        editor.update_draft_remote_state(self.conn, draft["id"], status="pushed", remote_ttk_id=ttk_id,
                                         remote_detail_id=detail_id, pushed=True)
        self.conn.commit()
        original = draft["original"]
        return {"ttkxx_id": detail_id, "jxb_id": draft["teaching_class_id"], "xqj": original["weekday"],
                "zcarr": str(original["week"]), "jcarr": ",".join(map(str, original["sections"]))}

    async def test_push_saves_draft_detail_and_records_remote_ids(self):
        with self.fake_client():
            result = await push.push_drafts_to_academic_system(1, year="2026-2027", term="1")
        self.assertEqual(result["status"], "success", result)
        paths = [path for _method, path, _form in self.calls]
        self.assertEqual(paths, ["/tkgl/ttksq_cxTtksqIndex.html", "/tkgl/ttksq_cxTtksqView.html",
                                 "/tkgl/ttksq_cxConflictCtzt.html",
                                 "/tkgl/ttksq_cxUpdateTkyy.html", "/tkgl/ttksq_cxTtksqView.html"])
        save_form = self.saved_form()
        self.assertEqual((save_form["yzcd"], save_form["xzcd"], save_form["xjc"], save_form["ttk_id"], save_form["tkyy"]), ("32", "64", "96", "TTK-DRAFT", "调休"))
        self.assertNotIn("sfctttk", save_form)
        stored = editor.get_draft(self.conn, 1, self.draft["id"])
        self.assertEqual((stored["status"], stored["remote_ttk_id"], stored["remote_detail_id"]), ("pushed", "TTK-DRAFT", "DETAIL-NEW"))
        self.assertIn("提交申请", result["message"])

    async def test_conflict_stops_without_saving_unless_forced(self):
        with self.fake_client(conflict_num=4):
            result = await push.push_drafts_to_academic_system(1, year="2026-2027", term="1")
        self.assertEqual(result["status"], "failed")
        self.assertNotIn("/tkgl/ttksq_cxSaveTtksj.html", [p for _m, p, _f in self.calls])
        stored = editor.get_draft(self.conn, 1, self.draft["id"])
        self.assertEqual(stored["status"], "conflict")
        self.assertEqual(stored["remote_conflict"]["conflict_num"], 4)
        self.assertIn("场地冲突", stored["remote_message"])
        self.calls.clear()
        with self.fake_client(conflict_num=4):
            forced = await push.push_drafts_to_academic_system(1, year="2026-2027", term="1", force=True, force_note="已协调")
        self.assertEqual(forced["status"], "success", forced)
        self.assertEqual(self.saved_form()["sfctttk"], "1")
        self.assertEqual(editor.get_draft(self.conn, 1, self.draft["id"])["status"], "pushed")

    async def test_hard_conflict_is_never_forced(self):
        with self.fake_client(conflict_num=8):
            result = await push.push_drafts_to_academic_system(1, year="2026-2027", term="1", force=True)
        self.assertEqual(result["status"], "failed")
        self.assertNotIn("/tkgl/ttksq_cxSaveTtksj.html", [p for _m, p, _f in self.calls])
        self.assertTrue(editor.get_draft(self.conn, 1, self.draft["id"])["remote_conflict"]["hard"])

    async def test_original_only_remote_detail_is_neither_linked_nor_duplicated(self):
        base = overview({5: [lesson("ev-b", week=5, weekday=5, sections=(2, 3))]})
        editor.save_draft(self.conn, 1, base, {"event_key": "ev-b", "week": 9, "weekday": 1, "start_section": 4})
        self.conn.commit()
        with self.fake_client():
            checked = await push.check_drafts_conflicts(1, year="2026-2027", term="1")
            result = await push.push_drafts_to_academic_system(1, year="2026-2027", term="1", force=True)
        existing_check = next(r for r in checked["results"] if r["original_label"].startswith("第5周 周五"))
        unlinked = next(r for r in result["results"] if r["original_label"].startswith("第5周 周五"))
        self.assertEqual((existing_check["status"], unlinked["status"]), ("unchecked", "failed"))
        self.assertNotIn("detail_id", unlinked)
        self.assertIn("无法核对完整拟安排", unlinked["message"])
        stored = editor.get_draft(self.conn, 1, unlinked["draft_id"])
        self.assertEqual((stored["status"], stored["remote_detail_id"], stored["proposed"]["week"]), ("failed", "", 9))
        self.assertEqual(sum(1 for _m, p, _f in self.calls if p.endswith("ttksq_cxConflictCtzt.html")), 1)

    async def test_preview_only_reads_applications_and_never_invokes_the_school_save_action(self):
        with self.fake_client():
            result = await push.check_drafts_conflicts(1, year="2026-2027", term="1")
        self.assertEqual(result["status"], "success", result)
        self.assertEqual(result["results"][0]["status"], "unchecked")
        self.read_school.assert_awaited_once()
        self.assertEqual(self.calls, [])
        self.assertEqual(editor.get_draft(self.conn, 1, self.draft["id"])["status"], "draft")

    async def test_withdraw_deletes_remote_detail_and_unlocks_local_draft(self):
        details = [self.mark_pushed()]

        def delete(form):
            self.assertEqual(form, {"ttkxx_id": "DETAIL-ONE"})
            details.clear()
            return "1"

        with self.fake_client(form_response=lambda _request: form_page(details=details), delete_response=delete):
            result = await push.withdraw_draft_from_academic_system(1, self.draft["id"])
        self.assertEqual(result["status"], "success", result)
        self.assertIn("/tkgl/ttksq_scTtksqsj.html", [p for _m, p, _f in self.calls])
        self.assertEqual(editor.get_draft(self.conn, 1, self.draft["id"])["status"], "draft")

    async def test_same_class_changes_share_one_application_and_keep_distinct_details(self):
        second = self.add_second_draft()
        saved = []

        def save(form):
            saved.append(form)
            return {"ttkxx_id": f"DETAIL-{len(saved)}"}

        with self.fake_client(save_response=save):
            result = await push.push_drafts_to_academic_system(1, year="2026-2027", term="1")
        self.assertEqual((result["status"], result["pushed"]), ("success", 2))
        self.assertEqual([form["ttk_id"] for form in saved], ["TTK-DRAFT", "TTK-DRAFT"])
        # one form open for the details + one read-back after writing the application's 原因/附件
        self.assertEqual(sum(path.endswith("ttksq_cxTtksqView.html") for _m, path, _f in self.calls), 2)
        self.assertEqual({row["teaching_class_id"] for row in result["results"]}, {"JXB-0003"})
        drafts = [editor.get_draft(self.conn, 1, item["id"]) for item in (self.draft, second)]
        self.assertEqual([draft["remote_detail_id"] for draft in drafts], ["DETAIL-1", "DETAIL-2"])
        self.assertEqual({draft["remote_ttk_id"] for draft in drafts}, {"TTK-DRAFT"})

    async def test_same_course_name_different_classes_never_share_an_application(self):
        self.add_second_draft(jxb_id="JXB-OTHER")
        saved = []

        def view(request):
            jxb_id = request.url.params["jxb_id"]
            return form_page(jxb_id=jxb_id, ttk_id="TTK-" + jxb_id, details=[])

        def save(form):
            saved.append(form)
            return {"ttkxx_id": "DETAIL-" + form["jxb_id"]}

        with self.fake_client(form_response=view, save_response=save):
            result = await push.push_drafts_to_academic_system(1, year="2026-2027", term="1")
        self.assertEqual(result["pushed"], 2)
        self.assertEqual({row["course_name"] for row in result["results"]}, {"计算机网络原理"})
        self.assertEqual({(form["jxb_id"], form["ttk_id"]) for form in saved},
                         {("JXB-0003", "TTK-JXB-0003"), ("JXB-OTHER", "TTK-JXB-OTHER")})
        self.assertEqual(sum(path.endswith("ttksq_cxTtksqView.html") for _m, path, _f in self.calls), 4)

    async def test_withdraw_only_one_detail_of_shared_application(self):
        second = self.add_second_draft()
        details = [self.mark_pushed(detail_id="DETAIL-ONE"), self.mark_pushed(second, detail_id="DETAIL-TWO")]

        def delete(form):
            self.assertEqual(form["ttkxx_id"], "DETAIL-ONE")
            details[:] = [row for row in details if row["ttkxx_id"] != form["ttkxx_id"]]
            return "1"

        with self.fake_client(form_response=lambda _request: form_page(details=details), delete_response=delete):
            result = await push.withdraw_draft_from_academic_system(1, self.draft["id"])
        self.assertEqual(result["status"], "success")
        self.assertEqual([row["ttkxx_id"] for row in details], ["DETAIL-TWO"])
        first_stored = editor.get_draft(self.conn, 1, self.draft["id"])
        second_stored = editor.get_draft(self.conn, 1, second["id"])
        self.assertEqual((first_stored["status"], first_stored["remote_ttk_id"], first_stored["remote_detail_id"]), ("draft", "", ""))
        self.assertEqual((second_stored["status"], second_stored["remote_ttk_id"], second_stored["remote_detail_id"]),
                         ("pushed", "TTK-DRAFT", "DETAIL-TWO"))

    async def test_withdraw_refuses_changed_application_or_detail_identity_before_deleting(self):
        original = self.mark_pushed()
        cases = [form_page(ttk_id="NEW-APPLICATION", details=[]), form_page(details=[]),
                 form_page(details=[{**original, "xqj": 1}]),
                 form_page(details=[{**original, "zcarr": "6,7"}]),
                 form_page(details=[{**original, "jxb_id": "OTHER-CLASS"}]),
                 form_page(details=[original, original])]
        for page in cases:
            with self.subTest(page=cases.index(page)), self.fake_client(form_response=lambda _request: page):
                result = await push.withdraw_draft_from_academic_system(1, self.draft["id"])
            self.assertEqual(result["status"], "failed")
            self.assertEqual(editor.get_draft(self.conn, 1, self.draft["id"])["status"], "pushed")
        self.assertFalse(any(path.endswith("ttksq_scTtksqsj.html") for _m, path, _f in self.calls))

    async def test_withdraw_keeps_local_lock_when_post_delete_application_changes_or_detail_remains(self):
        original = self.mark_pushed()
        for after in (form_page(ttk_id="NEW-APPLICATION", details=[]), form_page(details=[original])):
            pages = iter([form_page(details=[original]), after])
            with self.fake_client(form_response=lambda _request: next(pages)):
                result = await push.withdraw_draft_from_academic_system(1, self.draft["id"])
            self.assertEqual(result["status"], "failed")
            stored = editor.get_draft(self.conn, 1, self.draft["id"])
            self.assertEqual((stored["status"], stored["remote_ttk_id"], stored["remote_detail_id"]),
                             ("pushed", "TTK-DRAFT", "DETAIL-ONE"))

    async def test_withdraw_requires_both_saved_ids_and_teacher_ownership(self):
        for ttk_id, detail_id in (("", "DETAIL-ONE"), ("TTK-DRAFT", "")):
            self.mark_pushed(ttk_id=ttk_id, detail_id=detail_id)
            with self.fake_client():
                result = await push.withdraw_draft_from_academic_system(1, self.draft["id"])
            self.assertEqual(result["status"], "failed")
            self.assertEqual(editor.get_draft(self.conn, 1, self.draft["id"])["status"], "pushed")
        self.mark_pushed()
        with self.fake_client():
            result = await push.withdraw_draft_from_academic_system(2, self.draft["id"])
        self.assertEqual(result["status"], "not_found")
        self.assertEqual(self.calls, [])

    async def test_withdraw_refuses_a_changed_known_original_room(self):
        original = self.mark_pushed()
        local = {**self.draft["original"], "room_id": "EXPECTED-ROOM"}
        self.conn.execute("UPDATE teacher_schedule_edit_drafts SET original_json=? WHERE id=?",
                          (json.dumps(local), self.draft["id"]))
        self.conn.commit()
        with self.fake_client(form_response=lambda _request: form_page(details=[{**original, "cd_id": "OTHER-ROOM"}])):
            result = await push.withdraw_draft_from_academic_system(1, self.draft["id"])
        self.assertEqual(result["status"], "failed")
        self.assertFalse(any(path.endswith("ttksq_scTtksqsj.html") for _m, path, _f in self.calls))

    async def test_successful_detail_survives_later_batch_exception(self):
        second = self.add_second_draft()
        saves = []

        def save(form):
            saves.append(form)
            if len(saves) == 2:
                raise RuntimeError("synthetic transport interruption")
            return {"ttkxx_id": "DETAIL-CONFIRMED"}

        with self.fake_client(save_response=save), self.assertLogs(push.logger, level="ERROR"):
            result = await push.push_drafts_to_academic_system(1, year="2026-2027", term="1")
        self.assertEqual((result["status"], result["pushed"], result["failed"]), ("partial", 1, 1))
        self.assertEqual(len(result["results"]), 2)
        self.assertNotIn("未保存任何", result["message"])
        self.assertTrue(result["batch_error"])
        first_stored = editor.get_draft(self.conn, 1, self.draft["id"])
        self.assertEqual((first_stored["status"], first_stored["remote_detail_id"]), ("pushed", "DETAIL-CONFIRMED"))
        self.assertEqual(editor.get_draft(self.conn, 1, second["id"])["status"], "failed")

    async def test_successful_save_is_persisted_when_client_exit_fails(self):
        with self.fake_client(exit_error=ValueError("synthetic session close failure")):
            result = await push.push_drafts_to_academic_system(1, year="2026-2027", term="1")
        self.assertEqual((result["status"], result["pushed"], result["failed"]), ("partial", 1, 0))
        stored = editor.get_draft(self.conn, 1, self.draft["id"])
        self.assertEqual((stored["status"], stored["remote_detail_id"]), ("pushed", "DETAIL-NEW"))
        self.assertIn("session close", result["batch_error"])

    def school_request(self, local=None, status="draft", rid="R", detail_id="D"):
        local = local or self.draft
        return {"request_id": rid, "serial": "流水号", "status": status, "kind": "move",
                "teaching_class_id": local["teaching_class_id"], "course_name": local["course_name"],
                "teaching_class_name": local["teaching_class_name"], "reason": "校方原因", "attachment_name": "校方.pdf",
                "details": [{"detail_id": detail_id, "original": local["original"], "proposed": local["proposed"]}]}

    async def test_authority_refresh_replaces_history_removes_local_files_and_is_idempotent(self):
        self.use_proof_root()
        self.attach_proof(self.draft, "discard.pdf")
        proof = editor.get_draft(self.conn, 1, self.draft["id"])["proofs"][0]
        path = editor.draft_proof_path(1, self.draft["id"], proof["stored"])
        self.read_school.return_value = [self.school_request(status="rejected"), self.school_request(rid="R2", status="approved")]
        with self.fake_client():
            result = await push.sync_application_status(1, year="2026-2027", term="1")
            self.assertEqual((result["discarded"], result["detail_count"]), (1, 2))
            self.assertFalse(path.exists())
            first = editor.list_drafts(self.conn, 1, "2026-2027", "1")
            self.assertEqual({r["remote_status"] for r in first}, {"rejected", "approved"})
            self.assertTrue(all(r["remote_attachment_name"] == "校方.pdf" and not r["can_withdraw"] for r in first))
            await push.sync_application_status(1, year="2026-2027", term="1")
            self.assertEqual([d["id"] for d in first], [d["id"] for d in editor.list_drafts(self.conn, 1, "2026-2027", "1")])
            self.read_school.return_value = [self.school_request(status="pending")]
            await push.sync_application_status(1, year="2026-2027", term="1")
            second = editor.list_drafts(self.conn, 1, "2026-2027", "1")
            self.assertEqual([(r["remote_ttk_id"], r["remote_status"]) for r in second], [("R", "pending")])
            self.read_school.return_value = []
            await push.sync_application_status(1, year="2026-2027", term="1")
        self.assertFalse(editor.list_drafts(self.conn, 1, "2026-2027", "1"))

    async def test_retry_finds_prior_school_save_before_writing_and_discards_unselected_draft(self):
        other = self.add_second_draft(jxb_id="OTHER")
        self.read_school.return_value = [self.school_request(status="pending")]
        with self.fake_client():
            result = await push.push_drafts_to_academic_system(1, year="2026-2027", term="1", draft_ids=[self.draft["id"]])
        self.assertEqual((result["pushed"], result["discarded"]), (1, 1))
        self.assertTrue(result["results"][0]["already"])
        self.assertFalse(any(p.endswith("Ttksj.html") or p.endswith("ConflictCtzt.html") for _, p, _ in self.calls))
        self.assertIsNone(editor.get_draft(self.conn, 1, other["id"]))
        self.assertEqual(editor.get_draft(self.conn, 1, self.draft["id"])["remote_status"], "pending")

    async def test_incomplete_read_and_busy_term_do_not_clear_or_push(self):
        self.read_school.side_effect = ValueError("教务明细不完整")
        with self.fake_client():
            result = await push.push_drafts_to_academic_system(1, year="2026-2027", term="1")
            self.assertEqual(result["status"], "failed")
            self.assertFalse(self.calls)
            with push._remote_operation(1, "2026-2027", "1"):
                result = await push.sync_application_status(1, year="2026-2027", term="1")
                self.assertEqual(result["status"], "busy")
                with self.assertRaises(editor.ScheduleEditError):
                    editor.delete_draft(self.conn, 1, self.draft["id"])
        self.assertEqual(editor.get_draft(self.conn, 1, self.draft["id"])["status"], "draft")

    async def test_different_existing_open_move_is_never_forced_or_overwritten(self):
        request = self.school_request()
        request["details"][0]["proposed"] = {**self.draft["proposed"], "weekday": 3}
        self.read_school.return_value = [request]
        with self.fake_client():
            result = await push.push_drafts_to_academic_system(1, year="2026-2027", term="1", force=True)
        self.assertEqual(result["results"][0]["status"], "conflict")
        self.assertTrue(result["results"][0]["conflict"]["hard"])
        self.assertFalse(any(p.endswith("cxConflictCtzt.html") for _, p, _ in self.calls))
        self.assertEqual(len(editor.list_drafts(self.conn, 1, "2026-2027", "1")), 2)

    async def test_approved_proof_retry_only_updates_makeup_slot_after_verification(self):
        self.use_proof_root()
        self.read_school.return_value = [self.school_request(status="approved")]
        with self.fake_client():
            await push.sync_application_status(1, year="2026-2027", term="1")
        record = editor.list_drafts(self.conn, 1, "2026-2027", "1")[0]
        self.assertTrue(record["can_upload_makeup"])
        self.attach_proof(record, "补课.pdf")
        target = "classroom_app.services.academic_schedule_attachment_adapter.upload_makeup_attachment"
        for error in (ValueError("教务尚未开放上传"), None):
            with patch(target, new_callable=AsyncMock, side_effect=error) as upload, self.fake_client():
                result = await push.sync_application_reasons(1, year="2026-2027", term="1", draft_ids=[record["id"]])
            upload.assert_awaited_once()
            item = editor.get_draft(self.conn, 1, record["id"])
            self.assertEqual(result["status"], "failed" if error else "success")
            self.assertEqual(item["remote_attachment_name"], "校方.pdf")
            self.assertEqual(item["remote_makeup_attachment_name"], "" if error else "补课.pdf")
            self.assertEqual(bool(item["proofs"]), bool(error))
        self.assertEqual(self.calls, [])

    async def test_withdrawn_import_discards_old_school_metadata_and_can_be_reimported(self):
        req = self.school_request()
        self.read_school.return_value = [req]
        with self.fake_client():
            await push.sync_application_status(1, year="2026-2027", term="1")
        saved = editor.list_drafts(self.conn, 1, "2026-2027", "1")[0]
        details = [{"ttkxx_id": "D", "xqj": 4, "zcarr": "6", "jcarr": "4,5"}]
        def delete(_form):
            details.clear()
            return "1"
        with self.fake_client(form_response=lambda _: form_page(ttk_id="R", details=details), delete_response=delete):
            result = await push.withdraw_draft_from_academic_system(1, saved["id"])
        self.assertEqual(result["status"], "success")
        unlocked = editor.get_draft(self.conn, 1, saved["id"])
        self.assertEqual((unlocked["remote_status"], unlocked["remote_attachment_name"], unlocked["pushed_at"]), ("", "", ""))
        with self.fake_client():
            await push.sync_application_status(1, year="2026-2027", term="1")
        self.assertEqual(len(editor.list_drafts(self.conn, 1, "2026-2027", "1")), 1)

    async def test_no_receipt_never_sends_the_second_write(self):
        with self.fake_client(save_response={}):
            result = await push.push_drafts_to_academic_system(1, year="2026-2027", term="1")
        self.assertEqual((result["status"], result["failed"]), ("failed", 1))
        self.assertFalse(any(p.endswith("cxSaveTtksj.html") for _, p, _ in self.calls))

    def attach_proof(self, draft, name, content=b"proof"):
        editor.add_draft_proof(self.conn, 1, draft["id"], filename=name, content=content)
        self.conn.commit()

    def use_proof_root(self):
        import tempfile
        holder = tempfile.TemporaryDirectory()
        self.addCleanup(holder.cleanup)
        target = patch.object(editor, "_proof_root", return_value=Path(holder.name))
        target.start()
        self.addCleanup(target.stop)

    async def test_push_writes_application_reason_and_attachment_then_reads_them_back(self):
        self.use_proof_root()
        self.attach_proof(self.draft, "证明.pdf")
        with self.fake_client():
            result = await push.push_drafts_to_academic_system(1, year="2026-2027", term="1")
        update = [form for _m, path, form in self.calls if path.endswith("ttksq_cxUpdateTkyy.html")]
        self.assertEqual(len(update), 1)
        self.assertEqual((update[0]["ttk_id"], update[0]["tkyy"], update[0]["sfqxtj"], update[0]["myFile"]),
                         ("TTK-DRAFT", "调休", "0", "证明.pdf"))
        item = result["results"][0]
        self.assertEqual(item["application"]["status"], "synced", item)
        self.assertIn("调动原因和附件已写入", item["message"])
        self.assertEqual(item["application"]["attachment_name"], "证明.pdf")
        self.assertEqual(item["application"]["makeup_attachment_name"], "证明.pdf")
        self.assertFalse(any("tjTtksq" in path for _m, path, _f in self.calls))

    async def test_proof_requires_downloadable_makeup_result_and_respects_approval(self):
        self.use_proof_root()
        self.attach_proof(self.draft, "材料.pdf")
        draft = editor.get_draft(self.conn, 1, self.draft["id"])
        page = push.parse_form_page(FORM_PAGE)
        for options, error, uploads in (({"approval_only": True}, "审核通过", 0),
                                        ({"makeup_echo": False}, "下载记录", 1)):
            with self.subTest(options=options), self.fake_client(**options):
                self.calls.clear()
                async with push.open_authenticated_academic_client({}) as (client, _, _):
                    result = await push._sync_application(client, page, 1, [draft])
                self.assertEqual(result["status"], "failed")
                self.assertIn(error, result["message"])
                self.assertEqual(sum(p.endswith("ttksq_bcBkfj.html") for _, p, _ in self.calls), uploads)

    def test_class_proof_copied_to_two_lessons_uses_one_school_file_and_one_size_allowance(self):
        self.use_proof_root()
        second = self.add_second_draft()
        data = b"x" * (6 * 1024 * 1024)
        for draft in (self.draft, second):
            self.attach_proof(draft, "监考通知.pdf", data)
        drafts = editor.list_drafts(self.conn, 1, "2026-2027", "1")
        self.assertEqual(push.build_application_attachment(1, drafts), (("监考通知.pdf", data), ""))

    def test_proof_archive_keeps_distinct_contents_and_names_without_overwriting_original_entries(self):
        self.use_proof_root()
        second = self.add_second_draft()
        self.attach_proof(self.draft, "材料.pdf", b"A")
        self.attach_proof(second, "材料.pdf", b"B")
        self.attach_proof(second, "2-材料.pdf", b"A")
        attachment, warning = push.build_application_attachment(1, editor.list_drafts(self.conn, 1, "2026-2027", "1"))
        self.assertEqual(warning, "")
        with zipfile.ZipFile(io.BytesIO(attachment[1])) as archive:
            self.assertEqual(archive.namelist(), ["材料.pdf", "3-材料.pdf", "2-材料.pdf"])
            self.assertEqual([archive.read(name) for name in archive.namelist()], [b"A", b"B", b"A"])

    async def test_same_application_merges_reasons_and_zips_several_proofs(self):
        self.use_proof_root()
        second = self.add_second_draft()
        self.attach_proof(self.draft, "a.webp")
        self.attach_proof(second, "b.pdf")
        drafts = [editor.get_draft(self.conn, 1, d["id"]) for d in (self.draft, second)]
        self.assertEqual(push.build_application_reason(drafts), ("调休；教学安排", ""))
        attachment, warning = push.build_application_attachment(1, drafts)
        self.assertEqual((attachment[0], warning), ("调课证明材料.zip", ""))
        with self.fake_client(save_response=lambda form: {"ttkxx_id": "D-" + form["xzcd"]}):
            result = await push.push_drafts_to_academic_system(1, year="2026-2027", term="1")
        update = [form for _m, path, form in self.calls if path.endswith("ttksq_cxUpdateTkyy.html")]
        self.assertEqual(len(update), 1, "one application = one header update")
        self.assertEqual((update[0]["tkyy"], update[0]["myFile"]), ("调休；教学安排", "调课证明材料.zip"))
        self.assertTrue(all(item["application"]["status"] == "synced" for item in result["results"]))

    async def test_unechoed_header_is_reported_unverified_not_synced(self):
        with self.fake_client(header_echo=False):
            result = await push.push_drafts_to_academic_system(1, year="2026-2027", term="1")
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["results"][0]["application"]["status"], "unverified")
        self.assertIn("核对", result["results"][0]["message"])

    async def test_resync_reasons_skips_applications_that_were_already_submitted(self):
        self.mark_pushed(ttk_id="TTK-OLD")
        with self.fake_client():
            result = await push.sync_application_reasons(1, year="2026-2027", term="1")
        self.assertEqual(result["results"][0]["status"], "skipped")
        self.assertFalse(any(path.endswith("ttksq_cxUpdateTkyy.html") for _m, path, _f in self.calls))
        self.calls.clear()
        self.mark_pushed(ttk_id="TTK-DRAFT")
        with self.fake_client():
            result = await push.sync_application_reasons(1, year="2026-2027", term="1")
        self.assertEqual((result["status"], result["results"][0]["status"]), ("success", "synced"))


if __name__ == "__main__":
    unittest.main()
