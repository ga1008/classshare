from __future__ import annotations

import sqlite3
import unittest

from classroom_app.services import life_tip_service as service
from classroom_app.services.life_tip_generation_service import _validated_tips
from classroom_app.services.life_tip_seed_data import LIFE_TIP_SEED_PACK, TEACHER_TIP_SEED_PACK
from classroom_app.services.life_tip_weekly_seed_data import WEEKLY_LIFE_TIP_SEEDS


def _fresh_conn() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    return conn


class LifeTipRuntimeTests(unittest.TestCase):
    def setUp(self) -> None:
        # 服务模块用进程级守卫；测试之间彻底复位，确保每个用例独立播种。
        service._seeded = False
        service.invalidate_pool_cache()
        import classroom_app.db.schema_life_tips as schema

        schema._SCHEMA_READY = False
        self.conn = _fresh_conn()
        service.ensure_life_tip_runtime(self.conn)

    def tearDown(self) -> None:
        self.conn.close()
        service._seeded = False
        service.invalidate_pool_cache()

    def test_seed_pack_is_inserted_once_and_idempotent(self) -> None:
        expected = len(LIFE_TIP_SEED_PACK) + len(TEACHER_TIP_SEED_PACK)
        count = self.conn.execute("SELECT COUNT(*) AS c FROM life_tips").fetchone()["c"]
        self.assertEqual(count, expected)

        service._seeded = False
        service.ensure_life_tip_runtime(self.conn)
        recount = self.conn.execute("SELECT COUNT(*) AS c FROM life_tips").fetchone()["c"]
        self.assertEqual(recount, expected)

    def test_insert_life_tip_dedupes_by_normalised_content(self) -> None:
        created = service.insert_life_tip(
            self.conn,
            scope="school",
            school_code="gxufl",
            category="学业规则",
            tip_text="补考报名截止在开学第二周周五。",
        )
        self.assertTrue(created)
        # 同文案加空白差异 → 归一化后 hash 相同 → 不重复入库。
        duplicated = service.insert_life_tip(
            self.conn,
            scope="school",
            school_code="gxufl",
            category="学业规则",
            tip_text="补考报名截止在 开学第二周 周五。",
        )
        self.assertFalse(duplicated)

    def test_weekly_seed_sources_are_inserted_and_delivered(self) -> None:
        from datetime import date
        from urllib.parse import urlparse

        self.assertTrue(WEEKLY_LIFE_TIP_SEEDS)
        for tip in WEEKLY_LIFE_TIP_SEEDS:
            with self.subTest(role=tip["role"], text=tip["text"]):
                self.assertTrue(tip["source_title"])
                self.assertTrue(tip["source_label"])
                self.assertTrue(tip["fact_boundary"])
                self.assertIn(tip["content_kind"], {
                    "official_fact_and_advice", "editorial_practice", "source_informed_practice",
                })
                if tip["content_kind"] == "editorial_practice":
                    # 原创实践如实标注，不为满足来源校验而冒用外部页面。
                    self.assertFalse(tip["source_url"])
                    self.assertIsNone(tip["published_at"])
                else:
                    source_url = urlparse(tip["source_url"])
                    self.assertEqual(source_url.scheme, "https")
                    self.assertTrue(source_url.netloc)
                verified_date = date.fromisoformat(tip["verified_at"])
                self.assertLessEqual(date.fromisoformat(tip["batch_date"]), verified_date)
                if tip["published_at"]:
                    self.assertLessEqual(date.fromisoformat(tip["published_at"]), verified_date)
                self.assertTrue(tip["evergreen"])
                self.assertIsNone(tip["valid_until"])
                self.assertLessEqual(len(tip["text"]), 70)

                row = self.conn.execute(
                    "SELECT id, audience, category, source_ref FROM life_tips WHERE content_hash = ?",
                    (service.tip_content_hash(tip["text"]),),
                ).fetchone()
                self.assertIsNotNone(row)
                self.assertEqual(row["audience"], tip["role"])
                self.assertEqual(row["category"], tip["category"])
                self.assertIn(tip["source_label"], row["source_ref"])
                self.assertIn(tip["published_at"] or tip["verified_at"], row["source_ref"])
                self.assertNotIn("https://", row["source_ref"])
                self.assertLessEqual(len(row["source_ref"]), 36)
                pool = service._get_pool(
                    self.conn, school_code="gxufl", department="", audience_role=tip["role"],
                )
                delivered = next(item for item in pool if item["id"] == row["id"])
                self.assertEqual(delivered["source_ref"], row["source_ref"])

    def test_weekly_reseed_keeps_ids_sources_feedback_and_retired_status(self) -> None:
        ids = []
        for audience in ("student", "teacher"):
            tip = next(item for item in WEEKLY_LIFE_TIP_SEEDS if item["role"] == audience)
            row = self.conn.execute(
                "SELECT id FROM life_tips WHERE content_hash = ?",
                (service.tip_content_hash(tip["text"]),),
            ).fetchone()
            ids.append(row["id"])
            service.record_tip_feedback(
                self.conn, tip_id=row["id"], user_role=audience, user_pk=11, verdict=-1,
            )
        service.set_life_tip_status(self.conn, tip_id=ids[1], status="retired")
        before = [dict(row) for row in self.conn.execute(
            "SELECT id, source_ref, status, weight FROM life_tips WHERE id IN (?, ?) ORDER BY id",
            tuple(ids),
        ).fetchall()]

        service._seeded = False
        service.ensure_life_tip_runtime(self.conn)

        after = [dict(row) for row in self.conn.execute(
            "SELECT id, source_ref, status, weight FROM life_tips WHERE id IN (?, ?) ORDER BY id",
            tuple(ids),
        ).fetchall()]
        self.assertEqual(after, before)
        self.assertEqual(self.conn.execute(
            "SELECT COUNT(*) FROM life_tip_feedback WHERE tip_id IN (?, ?)", tuple(ids),
        ).fetchone()[0], 2)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM life_tips").fetchone()[0],
                         len(LIFE_TIP_SEED_PACK) + len(TEACHER_TIP_SEED_PACK))

    def test_scope_resolution_layers(self) -> None:
        service.insert_life_tip(
            self.conn, scope="school", school_code="gxufl",
            category="奖学金", tip_text="本校国奖申报每年 9 月 10 日前交材料到学工处。",
        )
        service.insert_life_tip(
            self.conn, scope="department", school_code="gxufl", department="信息工程学院",
            category="毕业条件", tip_text="本系毕业设计要求大四上学期完成开题答辩。",
        )

        base = len(LIFE_TIP_SEED_PACK)
        dept_pool = service._load_pool_from_db(
            self.conn, school_code="gxufl", department="信息工程学院", audience_role="student",
        )
        school_pool = service._load_pool_from_db(
            self.conn, school_code="gxufl", department="东语学院", audience_role="student",
        )
        other_school_pool = service._load_pool_from_db(
            self.conn, school_code="another", department="信息工程学院", audience_role="student",
        )
        self.assertEqual(len(dept_pool), base + 2)   # global + school + department
        self.assertEqual(len(school_pool), base + 1)  # global + school
        self.assertEqual(len(other_school_pool), base)  # global only

    def test_seed_sync_retires_stale_seed_rows(self) -> None:
        stale_ids = []
        for audience in ("student", "teacher"):
            text = f"旧版 {audience} 提示，不在新种子包内。"
            service.insert_life_tip(
                self.conn, scope="global", category="学业规则",
                audience=audience, tip_text=text, source_kind="seed",
            )
            tip_id = self.conn.execute(
                "SELECT id FROM life_tips WHERE content_hash = ?",
                (service.tip_content_hash(text),),
            ).fetchone()["id"]
            stale_ids.append(tip_id)
            service.record_tip_feedback(
                self.conn, tip_id=tip_id, user_role=audience, user_pk=7, verdict=1,
            )
        # 种子同步只治理 seed，不改动手工与公文生成的内容。
        for source_kind in ("manual", "ai_gongwen"):
            service.insert_life_tip(
                self.conn, scope="school", school_code="gxufl",
                category="学业规则", tip_text=f"{source_kind} 内容保留自身的治理状态。",
                source_kind=source_kind,
            )
        service._seeded = False
        service.ensure_life_tip_runtime(self.conn)
        for audience, tip_id in zip(("student", "teacher"), stale_ids):
            with self.subTest(audience=audience):
                row = self.conn.execute(
                    "SELECT status FROM life_tips WHERE id = ?", (tip_id,),
                ).fetchone()
                self.assertEqual(row["status"], "retired")
                pool = service._load_pool_from_db(
                    self.conn, school_code="gxufl", department="", audience_role=audience,
                )
                self.assertNotIn(tip_id, [tip["id"] for tip in pool])
                feedback = self.conn.execute(
                    "SELECT verdict FROM life_tip_feedback WHERE tip_id = ?", (tip_id,),
                ).fetchone()
                self.assertEqual(feedback["verdict"], 1)
        retained = self.conn.execute(
            "SELECT status FROM life_tips WHERE source_kind IN ('manual', 'ai_gongwen')"
        ).fetchall()
        self.assertEqual([row["status"] for row in retained], ["active", "active"])

    def test_seed_sync_preserves_existing_moderation_and_feedback(self) -> None:
        teacher_tip = self.conn.execute(
            "SELECT id FROM life_tips WHERE audience = 'teacher' LIMIT 1"
        ).fetchone()["id"]
        student_tip = self.conn.execute(
            "SELECT id FROM life_tips WHERE audience = 'student' LIMIT 1"
        ).fetchone()["id"]
        service.set_life_tip_status(self.conn, tip_id=teacher_tip, status="retired")
        service.record_tip_feedback(
            self.conn, tip_id=student_tip, user_role="student", user_pk=3, verdict=-1,
        )

        service._seeded = False
        service.ensure_life_tip_runtime(self.conn)

        teacher = self.conn.execute(
            "SELECT status FROM life_tips WHERE id = ?", (teacher_tip,),
        ).fetchone()
        self.assertEqual(teacher["status"], "retired")
        student = self.conn.execute(
            "SELECT weight FROM life_tips WHERE id = ?", (student_tip,),
        ).fetchone()
        self.assertEqual(student["weight"], 0)
        for audience in ("student", "teacher"):
            pool = service._load_pool_from_db(
                self.conn, school_code="gxufl", department="", audience_role=audience,
            )
            self.assertTrue({teacher_tip, student_tip}.isdisjoint(tip["id"] for tip in pool))

    def test_pick_image_prefers_tag_matches(self) -> None:
        from unittest.mock import patch

        fake_manifest = [
            {"file": "generic.webp", "categories": ["考研"]},
            {"file": "library.webp", "categories": ["考研"], "tags": ["图书馆", "书桌"]},
        ]
        with patch.object(service, "_load_image_manifest", return_value=fake_manifest):
            hits = sum(
                1 for _ in range(200)
                if service._pick_image_url("考研", "图书馆靠窗的书桌是最好的自习位") == "/static/img/life_tips/library.webp"
            )
        # 双标签命中权重 1+8*2=17 vs 1 → 理论命中率 ~94%，取宽松下界断言。
        self.assertGreater(hits, 150)

    def test_payload_contains_candidates_with_expected_keys(self) -> None:
        payload = service.build_login_tip_payload(
            self.conn, school_code="gxufl", department="信息工程学院",
        )
        self.assertIsNotNone(payload)
        tips = payload["tips"]
        self.assertEqual(len(tips), service.TIP_CANDIDATE_COUNT)
        for tip in tips:
            self.assertLessEqual(
                {"id", "category", "text", "source_ref", "image_url"},
                set(tip.keys()),
            )
            self.assertTrue(tip["text"])

    def test_teacher_audience_gets_teacher_pool(self) -> None:
        # 在同一学校交替获取，覆盖按角色缓存与全局 content_hash 去重的边界。
        for audience, pack in (
            ("teacher", TEACHER_TIP_SEED_PACK),
            ("student", LIFE_TIP_SEED_PACK),
            ("teacher", TEACHER_TIP_SEED_PACK),
        ):
            with self.subTest(audience=audience):
                pool = service._get_pool(
                    self.conn, school_code="gxufl", department="", audience_role=audience,
                )
                expected_texts = {text for _, text in pack}
                self.assertEqual({tip["text"] for tip in pool}, expected_texts)
                payload = service.build_login_tip_payload(
                    self.conn, school_code="gxufl", department="", role=audience,
                )
                self.assertIsNotNone(payload)
                self.assertTrue({tip["text"] for tip in payload["tips"]} <= expected_texts)

    def test_feedback_updates_weight_and_zero_weight_leaves_pool(self) -> None:
        tip_id = self.conn.execute("SELECT id FROM life_tips LIMIT 1").fetchone()["id"]
        result = service.record_tip_feedback(
            self.conn, tip_id=tip_id, user_role="student", user_pk=1, verdict=1,
        )
        self.assertEqual(result["weight"], 2)
        # 同一学生改票 → 覆盖而不是累计
        result = service.record_tip_feedback(
            self.conn, tip_id=tip_id, user_role="student", user_pk=1, verdict=-1,
        )
        self.assertEqual(result["weight"], 0)
        self.assertEqual(result["votes"], 1)
        pool = service._load_pool_from_db(
            self.conn, school_code="", department="", audience_role="student",
        )
        self.assertNotIn(tip_id, [tip["id"] for tip in pool])

    def test_feedback_rejects_unknown_tip(self) -> None:
        with self.assertRaises(ValueError):
            service.record_tip_feedback(
                self.conn, tip_id=999999, user_role="student", user_pk=1, verdict=1,
            )

    def test_manage_list_filters_and_status_toggle(self) -> None:
        listing = service.list_life_tips_for_manage(self.conn, audience="teacher")
        self.assertEqual(listing["total"], len(TEACHER_TIP_SEED_PACK))
        tip_id = listing["items"][0]["id"]

        self.assertTrue(service.set_life_tip_status(self.conn, tip_id=tip_id, status="retired"))
        retired = service.list_life_tips_for_manage(self.conn, status="retired")
        self.assertEqual(retired["total"], 1)

        keyword_hit = service.list_life_tips_for_manage(
            self.conn, keyword=listing["items"][0]["tip_text"][:8],
        )
        self.assertGreaterEqual(keyword_hit["total"], 1)

        with self.assertRaises(ValueError):
            service.set_life_tip_status(self.conn, tip_id=tip_id, status="bogus")


class PersonalGreetingTests(unittest.TestCase):
    def setUp(self) -> None:
        from classroom_app.db.schema_foundation import ensure_foundation_schema
        from classroom_app.services import life_tip_service as tip_service
        from classroom_app.services.wanderer_identity_service import invalidate_wanderer_cache
        import classroom_app.db.schema_life_tips as schema
        import classroom_app.db.schema_scheduler as scheduler_schema

        tip_service._seeded = False
        tip_service.invalidate_pool_cache()
        schema._SCHEMA_READY = False
        # scheduler 表的进程级守卫也要复位，否则套件内前序用例
        # 已置 True 时，本类的新内存库不会建 scheduled_tasks 表。
        scheduler_schema._SCHEMA_READY = False
        self.conn = _fresh_conn()
        self.addCleanup(self.conn.close)
        # 问候语会先联查学生身份，隔离内存库和进程级身份缓存。
        invalidate_wanderer_cache()
        self.addCleanup(invalidate_wanderer_cache)
        ensure_foundation_schema(self.conn)

    def test_first_request_registers_pending_and_schedules_task(self) -> None:
        from classroom_app.services.personal_greeting_service import (
            get_or_request_personal_greeting,
        )

        result = get_or_request_personal_greeting(
            self.conn, user_role="student", user_pk=42, display_name="测试生",
        )
        self.assertEqual(result["status"], "pending")

        rows = self.conn.execute(
            "SELECT status FROM personal_greetings WHERE user_pk = 42"
        ).fetchall()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["status"], "pending")

        task = self.conn.execute(
            "SELECT task_kind, dedupe_key FROM scheduled_tasks "
            "WHERE task_kind = 'personal_greeting_generate'"
        ).fetchone()
        self.assertIsNotNone(task)
        self.assertIn("personal-greeting:student:42:", task["dedupe_key"])

        # 同日重复请求不新增行、不重复排队。
        again = get_or_request_personal_greeting(
            self.conn, user_role="student", user_pk=42,
        )
        self.assertEqual(again["status"], "pending")
        count = self.conn.execute(
            "SELECT COUNT(*) AS c FROM personal_greetings WHERE user_pk = 42"
        ).fetchone()["c"]
        self.assertEqual(count, 1)

    def test_ready_row_returns_text(self) -> None:
        from classroom_app.services.personal_greeting_service import (
            get_or_request_personal_greeting,
            GREETING_CONTEXT_VERSION,
        )

        get_or_request_personal_greeting(self.conn, user_role="student", user_pk=7)
        self.conn.execute(
            "UPDATE personal_greetings SET status = 'ready', "
            "greeting_text = '测试生，本座已把今天的三件事排好了。', persona = ? "
            "WHERE user_pk = 7", (GREETING_CONTEXT_VERSION + '霸道总裁',)
        )
        result = get_or_request_personal_greeting(self.conn, user_role="student", user_pk=7)
        self.assertEqual(result["status"], "ready")
        self.assertIn("三件事", result["text"])
        self.assertEqual(result["persona"], "霸道总裁")

    def test_greeting_validation_bounds(self) -> None:
        from classroom_app.services.personal_greeting_service import is_valid_greeting

        self.assertFalse(is_valid_greeting("太短"))
        self.assertTrue(is_valid_greeting("今天的任务已经替你排好了，先把最难的那件事做掉。"))
        self.assertFalse(is_valid_greeting("超" * 80))
        self.assertTrue(is_valid_greeting('  "带引号和  多余空白的句子也能通过归一化校验。"  '))


class LifeTipGenerationValidationTests(unittest.TestCase):
    def test_validated_tips_filters_and_normalises(self) -> None:
        payload = {
            "tips": [
                {"tip_text": "本校奖学金申报每年 9 月截止，材料交学工处，逾期不补。", "category": "奖学金", "scope": "school"},
                # department scope 但缺 department → 降级为 school
                {"tip_text": "毕业设计开题需在大四上学期第 8 周前完成，逾期延毕。", "category": "毕业条件", "scope": "department", "department": ""},
                # 未知 category → 归入学业规则
                {"tip_text": "教务系统每学期第 1-2 周开放退改选，错过不受理。", "category": "不存在的分类", "scope": "school"},
                # 过短 → 剔除
                {"tip_text": "太短", "category": "奖学金", "scope": "school"},
                # 非法结构 → 剔除
                "not-a-dict",
            ],
        }
        cleaned = _validated_tips(payload)
        self.assertEqual(len(cleaned), 3)
        self.assertEqual(cleaned[0]["scope"], "school")
        self.assertEqual(cleaned[1]["scope"], "school")
        self.assertEqual(cleaned[1]["department"], "")
        self.assertEqual(cleaned[2]["category"], "学业规则")

    def test_validated_tips_rejects_non_dict_payload(self) -> None:
        self.assertEqual(_validated_tips(None), [])
        self.assertEqual(_validated_tips({"tips": "oops"}), [])


if __name__ == "__main__":
    unittest.main()
