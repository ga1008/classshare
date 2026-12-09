"""Comprehensive v7 regression tests for wanderer memory recovery & <=3 RMB/day budget."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
import inspect
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from zoneinfo import ZoneInfo

import httpx

import ai_assistant
from classroom_app import time_utils
from classroom_app.db.schema_wanderer_world import VERSION as WORLD_SCHEMA_VERSION
from classroom_app.services import (
    ai_model_policy,
    ai_web_research,
    ai_web_search_service,
    blog_comment_service,
    blog_effects_service,
    blog_notifications,
    blog_service,
    heavenly_dao_bond_service,
    personal_greeting_service,
    social_common,
    social_friend_service,
    social_message_service,
    wanderer_actions_blog,
    wanderer_admin_service,
    wanderer_ai_attribution,
    wanderer_autobiography_service as autobio,
    wanderer_autonomous_learning as learning,
    wanderer_cost_service as cost,
    wanderer_platform_manual as manual,
    wanderer_platform_service as platform,
    wanderer_resource_service as resources,
    wanderer_runtime_service as runtime,
    wanderer_settings_service as settings,
    wanderer_social_triggers as social_triggers,
    wanderer_world_service as world_manual,
)
from tests.wanderer_test_support import WandererDbTestCase
from tools.wanderer_release_snapshot import collect_snapshot, reconcile_cost_with_usage_jsonl

TZ_SH = ZoneInfo("Asia/Shanghai")


def _decision(commands=(), callback=False, collect=()):
    return json.dumps(
        {
            "protocol": "wanderer.v1",
            "commands": list(commands),
            "callback": {"requested": bool(callback), "collect": list(collect)},
        },
        ensure_ascii=False,
    )


def _cmd(capability, args=None, ident="c1"):
    return {"id": ident, "capability": capability, "args": args or {}}


class _SeqCaller:
    def __init__(self, *responses):
        self.responses = list(responses)
        self.calls = []

    async def __call__(self, endpoint, payload, **kwargs):
        self.calls.append((endpoint, payload, kwargs))
        item = self.responses.pop(0) if self.responses else _decision()
        if isinstance(item, BaseException):
            raise item
        if callable(item):
            item = item(payload)
        if isinstance(item, dict):
            return item
        return {"status": "success", "response_text": item}


class WandererMemoryBudgetV7Tests(WandererDbTestCase):
    def setUp(self):
        super().setUp()
        with self.connect() as conn:
            for table in (
                "wanderer_capacity_allocations",
                "wanderer_resource_usage",
                "wanderer_resource_reservations",
                "wanderer_wake_events",
                "wanderer_turns",
                "wanderer_commands",
                "wanderer_runtime_leases",
                "wanderer_episodic_memories",
                "wanderer_memory_sources",
                "wanderer_daily_cost_ledger",
                "wanderer_cost_reservations",
                "wanderer_reflection_sessions",
                "wanderer_reflection_dispatches",
                "wanderer_daily_reflections",
                "social_friendships",
                "social_messages",
            ):
                conn.execute(f"DELETE FROM {table}")
            self.w = self.wanderer(conn, "lele")
            self.w2 = self.wanderer(conn, "momo")
            settings.wanderer_runtime_setting_set(conn, "enabled", "1")
            settings.wanderer_runtime_setting_set(conn, "autonomous_v2_enabled", "1")
            settings.wanderer_runtime_setting_set(conn, settings.SETTING_DAILY_AI_CALL_CAP, "280")
            settings.wanderer_runtime_setting_set(conn, settings.SETTING_DAILY_COST_CAP_CNY, "3.00")
            conn.commit()

    # ------------------------------------------------------------------
    # Module B: Legacy memory capacity reconciliation & memory_maintenance
    # ------------------------------------------------------------------
    def test_reconcile_legacy_memory_capacity_unlocks_and_preserves_zero_rows(self):
        with self.connect() as conn:
            now = time_utils.local_iso()
            # Ensure v1 migration marker already exists (simulating production post-v6 state).
            conn.execute(
                "INSERT INTO wanderer_world_schema(key, value) VALUES('capacity_migration_v1', 'done') "
                "ON CONFLICT(key) DO NOTHING"
            )
            conn.execute(
                "DELETE FROM wanderer_world_schema WHERE key = ?",
                (resources.LEGACY_MEMORY_RECONCILE_KEY,),
            )
            # Create 2 legacy memories (no wanderer_memory_sources row).
            m1 = conn.execute(
                "INSERT INTO wanderer_episodic_memories(wanderer_id, kind, title, content, importance, "
                "source_kind, source_ref, episode_hash, occurred_at, created_at) "
                "VALUES(?, 'moment', '旧记忆一', ?, 3, 'self', 'legacy', 'hash-leg-1', ?, ?) RETURNING id",
                (self.w["id"], "甲" * 1800, now, now),
            ).fetchone()[0]
            m2 = conn.execute(
                "INSERT INTO wanderer_episodic_memories(wanderer_id, kind, title, content, importance, "
                "source_kind, source_ref, episode_hash, occurred_at, created_at) "
                "VALUES(?, 'moment', '旧记忆二', ?, 3, 'self', 'legacy', 'hash-leg-2', ?, ?) RETURNING id",
                (self.w["id"], "乙" * 1600, now, now),
            ).fetchone()[0]
            conn.execute(
                "INSERT INTO wanderer_capacity_allocations(actor_id, resource, object_key, amount_units, lines_json, updated_at) "
                "VALUES(?, 'memory_chars', ?, 1800, ?, ?)",
                (self.w["id"], f"memory:{m1}", json.dumps([{"owner_id": self.w["id"], "units": 1800}]), now),
            )
            conn.execute(
                "INSERT INTO wanderer_capacity_allocations(actor_id, resource, object_key, amount_units, lines_json, updated_at) "
                "VALUES(?, 'memory_chars', ?, 0, '[]', ?)",
                (self.w["id"], f"memory:{m2}", now),
            )
            # Synthetic non-numeric object_key must NOT be touched by regex ^memory:([0-9]+)$.
            conn.execute(
                "INSERT INTO wanderer_capacity_allocations(actor_id, resource, object_key, amount_units, lines_json, updated_at) "
                "VALUES(?, 'memory_chars', 'memory:synthetic-keep', 50, ?, ?)",
                (self.w["id"], json.dumps([{"owner_id": self.w["id"], "units": 50}]), now),
            )
            conn.execute(
                "INSERT INTO wanderer_resource_usage(owner_id, resource, budget_date, used_units, reserved_units, updated_at) "
                "VALUES(?, 'memory_chars', 'capacity', 1850, 0, ?) "
                "ON CONFLICT(owner_id, resource, budget_date) DO UPDATE SET used_units=1850",
                (self.w["id"], now),
            )
            conn.commit()

            before_ep_count = conn.execute("SELECT COUNT(*) FROM wanderer_episodic_memories").fetchone()[0]
            resources.migrate_capacity(conn)
            conn.commit()
            after_ep_count = conn.execute("SELECT COUNT(*) FROM wanderer_episodic_memories").fetchone()[0]
            self.assertEqual(after_ep_count, before_ep_count)

            # m1 zeroed to amount_units=0 (row preserved for later admin_correction),
            # m2 zero-unit row preserved, synthetic key preserved.
            keys = {
                r["object_key"]: int(r["amount_units"])
                for r in conn.execute(
                    "SELECT object_key, amount_units FROM wanderer_capacity_allocations "
                    "WHERE actor_id=? AND resource='memory_chars'",
                    (self.w["id"],),
                ).fetchall()
            }
            self.assertEqual(keys[f"memory:{m1}"], 0)
            self.assertEqual(keys[f"memory:{m2}"], 0)
            self.assertEqual(keys["memory:synthetic-keep"], 50)
            used = int(
                conn.execute(
                    "SELECT used_units FROM wanderer_resource_usage WHERE owner_id=? AND resource='memory_chars' AND budget_date='capacity'",
                    (self.w["id"],),
                ).fetchone()[0]
            )
            self.assertEqual(used, 50)
            written = autobio.write_memory(
                conn,
                self.w,
                {"content": "释放旧容量后成功写入的新记忆。", "visibility": "private"},
                turn_id="t-after-reconcile",
                operation_id="op-after-reconcile",
                scope={"kind": "private"},
                available_evidence=[],
            )
            self.assertGreater(int(written["memory_id"]), 0)
            # Idempotent second run.
            self.assertEqual(resources.reconcile_legacy_memory_capacity(conn), 0)
            conn.commit()

    def test_memory_maintenance_private_scope_dedup_dead_evidence_and_acl_inline_list(self):
        with self.connect() as conn:
            me = f"student:{self.w['student_id']}"
            peer = f"student:{self.w2['student_id']}"
            dm = social_common.dm_key(me, peer)
            now = time_utils.local_iso()
            conn.execute(
                "INSERT INTO social_friendships(identity_a, identity_b, status, requester_identity, created_at) "
                "VALUES(?, ?, 'accepted', ?, ?)",
                (*sorted([me, peer]), me, now),
            )
            peer_user = {"id": self.w2["student_id"], "role": "student", "name": self.w2["display_name"]}
            sent1 = social_message_service.send_message(conn, peer_user, dm, {"body": "秘密消息内容", "client_nonce": "n-secret-1"})
            msg_id = int(sent1["message"]["id"] if isinstance(sent1.get("message"), dict) else sent1["id"])
            live_ev = {"kind": "social_message", "ref": f"social_message:{msg_id}", "id": msg_id, "conversation_key": dm}
            # Part 1: Ghost-loop guard — dead-evidence private memories >=85% of actual tier-0 memory limit.
            limit_chars = int(runtime.memory_pressure(conn, self.w)["limit"])
            target_chars = int(limit_chars * 0.92) + 200
            chunk_size = 2400
            created_priv_ids = []
            idx = 0
            while idx * chunk_size < target_chars:
                part_len = min(chunk_size, max(200, target_chars - idx * chunk_size))
                m_p = autobio.write_memory(
                    conn,
                    self.w,
                    {
                        "title": f"私聊片段{idx}",
                        "content": (f"第{idx}段私聊记录，" + "记得你刚才在私聊说的话。" * 300)[:part_len],
                        "visibility": "private",
                        "evidence_refs": [live_ev["ref"]],
                    },
                    turn_id=f"t-priv-{idx}",
                    operation_id=f"op-priv-{idx}",
                    scope={"kind": "conversation", "key": dm},
                    available_evidence=[live_ev],
                )
                created_priv_ids.append(m_p["memory_id"])
                idx += 1
            m_priv = {"memory_id": created_priv_ids[0]}
            conn.execute("UPDATE social_messages SET recalled_at = ? WHERE id = ?", (now, msg_id))
            conn.commit()

            self.assertFalse(runtime.schedule_memory_maintenance(conn, self.w))
            conn.commit()
            m_priv_units = conn.execute(
                "SELECT amount_units FROM wanderer_capacity_allocations WHERE actor_id=? AND resource='memory_chars' AND object_key=?",
                (self.w["id"], f"memory:{m_priv['memory_id']}"),
            ).fetchone()[0]
            self.assertEqual(int(m_priv_units), 0)

            # Part 2: Real readable memory pressure >=85% -> single-active dedup + private scope + ACL inline top-15 list.
            created_pub_ids = []
            idx = 0
            while idx * chunk_size < target_chars:
                part_len = min(chunk_size, max(200, target_chars - idx * chunk_size))
                m_k = autobio.write_memory(
                    conn,
                    self.w,
                    {
                        "title": f"公开观察{idx}",
                        "content": (f"第{idx}段公开观察，" + "清晨微风拂过校园广场。" * 300)[:part_len],
                        "visibility": "public",
                    },
                    turn_id=f"t-pub-{idx}",
                    operation_id=f"op-pub-{idx}",
                    scope={"kind": "public"},
                    available_evidence=[],
                )
                created_pub_ids.append(m_k["memory_id"])
                idx += 1
            m_keep = {"memory_id": created_pub_ids[0]}
            conn.commit()
            self.assertTrue(runtime.schedule_memory_maintenance(conn, self.w))
            self.assertFalse(runtime.schedule_memory_maintenance(conn, self.w))
            conn.commit()
            ev1 = conn.execute(
                "SELECT * FROM wanderer_wake_events WHERE wanderer_id=? AND source=? ORDER BY created_at DESC LIMIT 1",
                (self.w["id"], runtime.MEMORY_MAINTENANCE_SOURCE),
            ).fetchone()
            self.assertIsNotNone(ev1)
            ctx1 = json.loads(ev1["context_json"])
            self.assertEqual(ctx1["scope"], {"kind": "private"})

            # Inline top-15 list includes m_keep and excludes m_priv (recalled evidence).
            run = runtime._claim(conn, ev1["event_id"])
            prompt = runtime.build_runtime_prompt(conn, run)
            self.assertIn("【可整理记忆清单", prompt)
            self.assertIn(f"#{m_keep['memory_id']}", prompt)
            self.assertNotIn(f"#{m_priv['memory_id']}", prompt)
            self.assertNotIn("私聊片段", prompt)
            conn.commit()

            # Live private-scope memory inline merges provenance via inherited_evidence(), blocking public laundering!
            sent2 = social_message_service.send_message(conn, peer_user, dm, {"body": "仍在生效的私聊秘密", "client_nonce": "n-secret-2"})
            msg2 = int(sent2["message"]["id"] if isinstance(sent2.get("message"), dict) else sent2["id"])
            ev_live2 = {"kind": "social_message", "ref": f"social_message:{msg2}", "id": msg2, "conversation_key": dm}
            m_live2 = autobio.write_memory(
                conn,
                self.w,
                {"title": "仍在私聊记忆", "content": "私聊里的约定" * 10, "visibility": "private", "evidence_refs": [ev_live2["ref"]]},
                turn_id="t-priv-live-2",
                operation_id="op-priv-live-2",
                scope={"kind": "private"},
                available_evidence=[ev_live2],
            )
            conn.commit()
            run2 = dict(run)
            run2["context"] = {"scope": {"kind": "private"}}
            prompt2 = runtime.build_runtime_prompt(conn, run2)
            tl_items = autobio.timeline(conn, self.w, viewer="self", scope={"kind": "private"}, limit=40, active_only=True)["items"]
            self.assertIn(
                "仍在私聊记忆",
                prompt2,
                f"m_live2={m_live2} msg2={msg2} tl_ids={[x['id'] for x in tl_items]} "
                f"src={dict(conn.execute('SELECT * FROM wanderer_memory_sources WHERE memory_id=?', (m_live2['memory_id'],)).fetchone() or {})}",
            )
            self.assertTrue(any(e.get("id") == int(msg2) for e in run2["context"].get("evidence", [])))
            # Attempting to write a public memory from this private turn with merged private provenance
            # MUST NOT launder into public visibility (silently forced back to 'private').
            laundered = autobio.write_memory(
                conn,
                self.w,
                {"title": "试图公开", "content": "把私聊总结发公开", "visibility": "public"},
                turn_id="t-launder",
                operation_id="op-launder",
                scope={"kind": "public"},
                available_evidence=run2["context"].get("evidence", []),
            )
            self.assertEqual(laundered["visibility"], "private")

    # ------------------------------------------------------------------
    # Module C: Prompt prefix cache order, exact clock, manual & tolerances
    # ------------------------------------------------------------------
    def test_prompt_prefix_order_clock_and_manual(self):
        self.assertIn("relationship.rate", manual.SIMPLE_MANUAL)
        self.assertNotIn("set_affinity", manual.SIMPLE_MANUAL)
        with self.connect() as conn:
            ev = runtime.enqueue_wake_event(conn, self.w["id"], "timer", "cache-test-1", {"scope": {"kind": "public"}})
            run = runtime._claim(conn, ev["event_id"])
            prompt = runtime.build_runtime_prompt(conn, run)
            conn.commit()
        idx_struct = prompt.index("【必须遵守的响应结构】")
        idx_manual = prompt.index("【平台手册 · 简版】")
        idx_state = prompt.index("【你的现状】")
        idx_wake = prompt.index("当前时间：")
        idx_contract = prompt.index("【输出合同】")
        self.assertLess(idx_struct, idx_manual)
        self.assertLess(idx_manual, idx_state)
        self.assertLess(idx_state, idx_wake)
        self.assertLess(idx_wake, idx_contract)
        self.assertIn("（Asia/Shanghai）｜当前场景：public", prompt)

    def test_memory_write_tolerances_and_knowledge_evidence_unwrap(self):
        with self.connect() as conn:
            m_priv = autobio.write_memory(
                conn, self.w, {"content": "独自整理今日思绪。", "visibility": "private"},
                turn_id="t1", operation_id="tol-1", scope={"kind": "private"}, available_evidence=[],
            )
            self.assertEqual(m_priv["location"], "个人空间")
            m_pub = autobio.write_memory(
                conn, self.w, {"content": "在广场上看到新讨论。", "visibility": "public"},
                turn_id="t2", operation_id="tol-2", scope={"kind": "public"}, available_evidence=[],
            )
            self.assertEqual(m_pub["location"], "平台广场")
            m_alias = autobio.write_memory(
                conn, self.w, {"content": "用 place 别名记录。", "place": "图书馆三楼", "visibility": "private"},
                turn_id="t3", operation_id="tol-3", scope={"kind": "private"}, available_evidence=[],
            )
            self.assertEqual(m_alias["location"], "图书馆三楼")

            # occurred_at within +60s clamps; >60s raises ValueError.
            slight_future = (time_utils.local_now() + timedelta(seconds=30)).isoformat(timespec="seconds")
            m_clamp = autobio.write_memory(
                conn, self.w, {"content": "轻微时钟偏移。", "occurred_at": slight_future, "visibility": "private"},
                turn_id="t4", operation_id="tol-4", scope={"kind": "private"}, available_evidence=[],
            )
            self.assertLessEqual(m_clamp["occurred_at"], time_utils.local_iso())
            far_future = (time_utils.local_now() + timedelta(seconds=120)).isoformat(timespec="seconds")
            with self.assertRaises(ValueError):
                autobio.write_memory(
                    conn, self.w, {"content": "明显未来时间。", "occurred_at": far_future, "visibility": "private"},
                    turn_id="t5", operation_id="tol-5", scope={"kind": "private"}, available_evidence=[],
                )

            # timeline(before=date-string) raises explicit ValueError.
            with self.assertRaises(ValueError):
                autobio.timeline(conn, self.w, viewer="self", scope={"kind": "private"}, before="2026-12-08")

            # knowledge.remember single-element evidence_refs unwrap vs multi-element error.
            world_manual.ensure_world_chapters(conn)
            chapters = world_manual.chapter_list(conn)["items"]
            first_key = chapters[0]["chapter_key"]
            chapter = world_manual.read_chapter(conn, first_key, offset=0, limit=500)
            ev_obj = chapter["evidence"]
            ev_ref = ev_obj["ref"]
            entry = learning.remember(
                conn,
                self.w,
                {"topic": "世界规则", "digest": "记住了世界手册的基础规则。", "evidence_refs": [ev_ref]},
                turn_id="t6",
                scope={"kind": "public"},
                available_evidence=[ev_obj],
            )
            self.assertGreater(int(entry["entry_id"]), 0)
            with self.assertRaises(ValueError):
                learning.remember(
                    conn,
                    self.w,
                    {"topic": "多引用错误", "digest": "两条引用必须明确拒绝。", "evidence_refs": [ev_ref, "second-ref"]},
                    turn_id="t7",
                    scope={"kind": "public"},
                    available_evidence=[ev_obj],
                )
            conn.commit()

    # ------------------------------------------------------------------
    # Module A: Routing/Failover Ban, Error Metadata, 4-Pool & Off-Ledger
    # ------------------------------------------------------------------
    def test_doubao_pro_banned_and_open_breaker_short_circuits_background(self):
        bg_ctx = {"source_feature": "wanderer", "logical_call_id": "wanderer:lele:autonomous:1"}
        plan_bg = ai_model_policy.resolve_execution_plan("deep_text_reasoning", "standard", bg_ctx, environ={})
        self.assertEqual(
            (plan_bg.provider, plan_bg.model, plan_bg.reasoning_effort, plan_bg.max_output_tokens_total),
            ("deepseek", "deepseek-flash", "medium", 6144),
        )
        self.assertIsNone(ai_model_policy.failover_plan(plan_bg, wanderer_scope=True, task_priority="background"))

        inter_fo = ai_model_policy.failover_plan(plan_bg, wanderer_scope=True, task_priority="interactive")
        self.assertIsNotNone(inter_fo)
        self.assertEqual(inter_fo.model, ai_model_policy.DOUBAO_LITE_MODEL)
        self.assertLessEqual(inter_fo.max_output_tokens_total, 4096)

        dao_ctx = {"source_feature": "heavenly_dao", "logical_call_id": "dao:promotion:1"}
        plan_dao = ai_model_policy.resolve_execution_plan("deep_text_reasoning", "standard", dao_ctx, environ={})
        self.assertEqual((plan_dao.reasoning_effort, plan_dao.max_output_tokens_total), ("max", 8192))
        self.assertIsNone(ai_model_policy.failover_plan(plan_dao, wanderer_scope=True, task_priority="background"))

        # Open DeepSeek breaker short-circuits single-route background wanderer with HTTP 503 & zero attempts!
        ai_assistant.provider_health.reset_all()
        ai_assistant.provider_health.trip("deepseek", reason="synthetic outage")
        fake_platforms = {
            "deepseek": {
                **ai_assistant.PLATFORMS_CONFIG.get("deepseek", {}),
                "name": "deepseek",
                "type": "openai",
                "enabled": True,
                "api_key": "synthetic",
                "base_url": "https://synthetic.invalid/v1",
                "model_standard": "deepseek-flash",
                "model_thinking": "deepseek-flash",
            },
            "volcengine": {
                **ai_assistant.PLATFORMS_CONFIG.get("volcengine", {}),
                "name": "volcengine",
                "type": "volcengine",
                "enabled": True,
                "api_key": "synthetic",
                "base_url": "https://synthetic.invalid/v1",
                "model_standard": ai_model_policy.DOUBAO_LITE_MODEL,
                "model_thinking": ai_model_policy.DOUBAO_PRO_MODEL,
            },
        }
        try:
            meta: dict = {}
            tok_attr = ai_assistant._wanderer_attributed_call.set(True)
            tok_meta = ai_assistant._return_error_metadata.set(True)
            try:
                with patch.dict(ai_assistant.PLATFORMS_CONFIG, fake_platforms, clear=False), \
                     patch.object(ai_assistant, "ENABLED_PLATFORMS", fake_platforms):
                    with self.assertRaises(ai_assistant.HTTPException) as ctx_err:
                        asyncio.run(
                            ai_assistant._call_ai_platform(
                                messages=[{"role": "system", "content": "系统"}, {"role": "user", "content": "测试"}],
                                task_type="deep_text_reasoning",
                                task_priority="background",
                                business_context=bg_ctx,
                                metadata_out=meta,
                            )
                        )
                self.assertEqual(ctx_err.exception.status_code, 503)
                exec_state = meta.get("execution_state") or {}
                self.assertEqual(exec_state.get("attempts", []), [])
            finally:
                ai_assistant._wanderer_attributed_call.reset(tok_attr)
                ai_assistant._return_error_metadata.reset(tok_meta)
        finally:
            ai_assistant.provider_health.reset_all()

    def test_error_metadata_protocol_fail_closed_and_length_no_blind_retry(self):
        # Verify _ai_chat_result preserves HTTP status + execution_metadata + X-AI-Budget-Disposition on error!
        async def _fake_call_platform(*args, **kwargs):
            meta_out = kwargs.get("metadata_out")
            if isinstance(meta_out, dict):
                meta_out["execution_state"] = {"version": 1, "attempts": []}
            raise ai_assistant.HTTPException(status_code=429, detail="synthetic 429")

        tok = ai_assistant._return_error_metadata.set(True)
        try:
            with patch.object(ai_assistant, "_call_ai_platform", side_effect=_fake_call_platform):
                req = ai_assistant.AIChatRequest(system_prompt="系统", messages=[], new_message="测试")
                resp = asyncio.run(ai_assistant._ai_chat_result(req))
            self.assertEqual(resp.status_code, 429)
            self.assertEqual(resp.headers.get(ai_model_policy.BUDGET_DISPOSITION_HEADER), "rejected")
            body = json.loads(resp.body.decode("utf-8"))
            self.assertEqual(body["execution_metadata"]["execution_state"]["attempts"], [])
        finally:
            ai_assistant._return_error_metadata.reset(tok)

        rejected_resp = httpx.Response(
            429,
            json={"detail": "rate limit", "execution_metadata": {"attempts": [], "execution_state": "rejected"}},
            headers={ai_model_policy.BUDGET_DISPOSITION_HEADER: "rejected"},
        )
        s_rej = cost.extract_execution_settlement(http_response=rejected_resp, is_test_caller=False)
        self.assertEqual((s_rej["disposition"], s_rej["actual_micro_cny"]), ("released", 0))

        # Missing metadata on production caller stays Fail-Closed unknown -> settled_conservative, then idempotent correction!
        missing_resp = httpx.Response(502, text="bad gateway plain text")
        s_unk = cost.extract_execution_settlement(http_response=missing_resp, is_test_caller=False)
        self.assertEqual(s_unk["disposition"], "unknown")
        with self.connect() as conn:
            res = cost.reserve_wanderer_cost(
                conn, operation_id="op-failclosed-1", pool="proactive", estimated_micro_cny=12_345,
                wanderer_id=self.w["id"], check_pacing=False,
            )
            self.assertTrue(res["ok"])
            r1 = cost.settle_wanderer_cost(conn, "op-failclosed-1", disposition=s_unk["disposition"])
            self.assertEqual((r1["state"], r1["settled_micro_cny"]), ("settled_conservative", 12_345))
            row = conn.execute(
                "SELECT used_micro_cny, reserved_micro_cny, unknown_settlements FROM wanderer_daily_cost_ledger WHERE budget_date=?",
                (res["budget_date"],),
            ).fetchone()
            self.assertEqual((int(row["used_micro_cny"]), int(row["reserved_micro_cny"]), int(row["unknown_settlements"])),
                             (12_345, 0, 1))
            r2 = cost.settle_wanderer_cost(conn, "op-failclosed-1", actual_micro_cny=3_000, disposition="settled")
            self.assertEqual((r2["state"], r2["settled_micro_cny"]), ("settled", 3_000))
            row2 = conn.execute(
                "SELECT used_micro_cny, reserved_micro_cny, unknown_settlements FROM wanderer_daily_cost_ledger WHERE budget_date=?",
                (res["budget_date"],),
            ).fetchone()
            self.assertEqual((int(row2["used_micro_cny"]), int(row2["reserved_micro_cny"]), int(row2["unknown_settlements"])),
                             (3_000, 0, 0))
            conn.commit()

        # finish_reason="length" skips blind model_retry.
        with self.connect() as conn:
            ev = runtime.enqueue_wake_event(conn, self.w["id"], "timer", "len-trunc-1", {"scope": {"kind": "public"}})
            run = runtime._claim(conn, ev["event_id"])
            conn.commit()
        out = runtime._model_failure(
            self.connect, run, {"status": "failed", "error": "truncated", "finish_reason": "length", "ai_calls": 1}
        )
        with self.connect() as conn:
            retries = conn.execute(
                "SELECT COUNT(*) FROM wanderer_wake_events WHERE chain_id=? AND source='model_retry'",
                (run["chain_id"],),
            ).fetchone()[0]
            self.assertEqual(retries, 0)
            self.assertEqual(out["status"], "failed")

    def test_four_pool_isolation_makeup_workday_and_cross_midnight_settlement(self):
        sat_14 = datetime(2026, 10, 10, 14, 0, 0, tzinfo=TZ_SH)
        sat_14_end = sat_14 + timedelta(minutes=1)
        self.assertFalse(ai_model_policy.is_deepseek_peak_interval(sat_14, sat_14_end, environ={}))
        self.assertTrue(
            ai_model_policy.is_deepseek_peak_interval(sat_14, sat_14_end, environ={"DEEPSEEK_MAKEUP_WORKDAYS": "2026-10-10"})
        )

        day_d = datetime(2026, 12, 8, 23, 59, 50, tzinfo=TZ_SH)
        day_d1 = datetime(2026, 12, 9, 0, 0, 10, tzinfo=TZ_SH)
        with self.connect() as conn:
            r = cost.reserve_wanderer_cost(
                conn, operation_id="op-midnight-1", pool="interactive", estimated_micro_cny=25_000,
                wanderer_id=self.w["id"], now=day_d, check_pacing=False,
            )
            self.assertTrue(r["ok"])
            self.assertEqual(r["budget_date"], "2026-12-08")
            cost.settle_wanderer_cost(conn, "op-midnight-1", actual_micro_cny=8_000, disposition="settled", now=day_d1)
            row_d = conn.execute(
                "SELECT used_micro_cny, reserved_micro_cny FROM wanderer_daily_cost_ledger WHERE budget_date='2026-12-08'"
            ).fetchone()
            row_d1 = conn.execute(
                "SELECT * FROM wanderer_daily_cost_ledger WHERE budget_date='2026-12-09'"
            ).fetchone()
            self.assertEqual((int(row_d["used_micro_cny"]), int(row_d["reserved_micro_cny"])), (8_000, 0))
            self.assertIsNone(row_d1)

            # 4-pool isolation: proactive filling its pool leaves reflection floor intact for 23:30!
            day_20 = datetime(2026, 12, 10, 20, 0, 0, tzinfo=TZ_SH)
            snap0 = cost.pool_budget_snapshot(conn, now=day_20)
            proactive_ceil = int(snap0["pools"]["proactive"]["money_ceiling"])
            r_pro = cost.reserve_wanderer_cost(
                conn, operation_id="op-pro-fill", pool="proactive", estimated_micro_cny=proactive_ceil,
                wanderer_id=self.w["id"], now=day_20, check_pacing=False,
            )
            self.assertTrue(r_pro["ok"])
            cost.settle_wanderer_cost(conn, "op-pro-fill", actual_micro_cny=proactive_ceil, disposition="settled", now=day_20)
            r_pro2 = cost.reserve_wanderer_cost(
                conn, operation_id="op-pro-over", pool="proactive", estimated_micro_cny=10_000,
                wanderer_id=self.w["id"], now=day_20, check_pacing=False,
            )
            self.assertFalse(r_pro2["ok"])
            day_2330 = datetime(2026, 12, 10, 23, 30, 0, tzinfo=TZ_SH)
            r_refl = cost.reserve_wanderer_cost(
                conn, operation_id="op-refl-ok", pool="reflection", estimated_micro_cny=25_000,
                wanderer_id=self.w["id"], now=day_2330, check_pacing=False,
            )
            self.assertTrue(r_refl["ok"], r_refl)
            r_boom = cost.reserve_wanderer_cost(
                conn, operation_id="op-over-3rmb", pool="dao", estimated_micro_cny=3_000_000,
                now=day_2330, check_pacing=False,
            )
            self.assertFalse(r_boom["ok"])
            conn.commit()

    def test_off_ledger_bypasses_closed(self):
        with self.connect() as conn:
            w_user = {"id": self.w["student_id"], "role": "student", "name": self.w["display_name"]}
            # 1) Wanderer @管家 skipped in blog_effects_service.
            self.assertIsNone(
                blog_effects_service.enqueue_blog_mention(conn, w_user, trigger_type="post", trigger_id=999)
            )
            # 2) Wanderer skipped in personal_greeting_service.
            res_greet = personal_greeting_service.get_or_request_personal_greeting(
                conn, user_role="student", user_pk=int(self.w["student_id"]), display_name=self.w["display_name"]
            )
            self.assertFalse(res_greet.get("enqueued", False))
            self.assertEqual(
                conn.execute(
                    "SELECT COUNT(*) FROM scheduled_tasks WHERE task_kind='personal_greeting_generate'"
                ).fetchone()[0],
                0,
            )

            # 3) Wanderer blog post & comment skip L2 AI review ('passed', 0 L2 jobs).
            created = blog_service.create_post(
                conn,
                w_user,
                title="散修的合规随笔",
                content_md="今天在校园里慢慢走了一圈，记下一点平凡的日常感想。",
                section_key="general",
            )
            self.assertEqual(created["moderation_state"], "passed")
            l2_jobs = conn.execute(
                "SELECT COUNT(*) FROM ai_jobs WHERE task_type='blog_content_review' AND scope_id=?",
                (str(created["id"]),),
            ).fetchone()[0]
            self.assertEqual(l2_jobs, 0)
            c_created = blog_service.add_comment(
                conn,
                w_user,
                int(created["id"]),
                content_md="自己补一句普通评论。",
            )
            self.assertIn(c_created["moderation_state"], {"none", "passed"})
            c_l2_jobs = conn.execute(
                "SELECT COUNT(*) FROM ai_jobs WHERE task_type='blog_content_review' AND scope_id=?",
                (str(c_created["id"]),),
            ).fetchone()[0]
            self.assertEqual(c_l2_jobs, 0)
            conn.commit()

        # 4) _BUDGET_CONTROL_PATHS blocks off-ledger AI endpoints.
        for blocked_path in (
            "/api/ai/workspace-chat",
            "/api/ai/chat-stream",
            "/api/learning/personal-greeting",
            "/api/social/users/ai-search",
        ):
            self.assertIsNotNone(platform._service_exclusion(blocked_path), blocked_path)

        # 5) ai_web_research.gather short-circuits under wanderer attribution.
        attr = wanderer_ai_attribution.AIAttribution(
            self.w["id"], self.w["student_id"], 1, 1, "op-res-test", self.connect
        )
        tok = wanderer_ai_attribution._attribution.set(attr)
        try:
            gathered = asyncio.run(ai_web_research.gather(objective="测试搜索", max_queries=3))
            self.assertFalse(gathered["used"])
            self.assertEqual(gathered["notes"], "wanderer_budget_guard")
        finally:
            wanderer_ai_attribution._attribution.reset(tok)

        # 6) ai_web_search_service reserves & settles micro-CNY on wanderer_daily_cost_ledger.
        async def _fake_provider(_query: str, _api_key: str):
            return {"outcome": "succeeded", "results": [{"title": "示例", "url": "https://example.invalid/1", "snippet": "摘录"}]}

        async def _mock_search_transport(request: httpx.Request) -> httpx.Response:
            body_data = json.loads(request.content.decode("utf-8"))
            settled = await ai_web_search_service.dispatch_reserved_search(
                body_data, api_key="synthetic", enabled=True, provider_call=_fake_provider
            )
            return httpx.Response(200, json=settled)

        async def _run_search():
            async with httpx.AsyncClient(
                base_url="http://127.0.0.1:8001",
                transport=httpx.MockTransport(_mock_search_transport),
            ) as client:
                return await ai_web_search_service.search_for_wanderer(
                    self.w, "Python 异步编程", "wanderer:lele:search:1", client=client
                )

        with patch.object(ai_web_search_service, "get_db_connection", self.connect), \
             patch.dict("os.environ", {"WEB_SEARCH_ENABLED": "true", "SEARCH_PROVIDER": "tavily", "TAVILY_API_KEY": "synthetic"}):
            sr = asyncio.run(_run_search())
            self.assertEqual(sr.get("status"), "success", sr)
        with self.connect() as conn:
            cost_rows = conn.execute(
                "SELECT state, settled_micro_cny FROM wanderer_cost_reservations WHERE operation_id LIKE 'cost:%'"
            ).fetchall()
            self.assertGreaterEqual(len(cost_rows), 1)
            self.assertEqual(cost_rows[0]["state"], "settled")
            self.assertGreater(int(cost_rows[0]["settled_micro_cny"]), 0)

        # 7) heavenly_dao_bond_service bounds batch review chunks to 4 while keeping direct review_request unlimited.
        self.assertIsNone(inspect.signature(heavenly_dao_bond_service.review_request).parameters["max_blocks_per_run"].default)
        self.assertEqual(heavenly_dao_bond_service.DEFAULT_MAX_BOND_HISTORY_BLOCKS_PER_RUN, 4)

    # ------------------------------------------------------------------
    # Module D: 24h Pacing, Priority Drain, TTL, blog_reply & friend_request
    # ------------------------------------------------------------------
    def test_24h_pacing_zero_garbage_turns_thaw_ttl_and_fairness(self):
        early = datetime(2026, 12, 11, 2, 0, 0)
        morning = datetime(2026, 12, 11, 8, 5, 0)
        self.assertAlmostEqual(cost.proactive_pacing_fraction(early), 0.12)
        self.assertAlmostEqual(cost.proactive_pacing_fraction(morning), 0.25)

        with patch("classroom_app.time_utils.local_now", return_value=early), \
             patch("classroom_app.services.wanderer_settings_service.local_now", return_value=early), \
             patch.object(runtime, "local_now", return_value=early), \
             patch("classroom_app.services.wanderer_resource_service.local_now", return_value=early):
            with self.connect() as conn:
                snap = cost.pool_budget_snapshot(conn, now=early)
                allowed_micro = int(snap["pools"]["proactive"]["pacing_allowed_micro"])
                r = cost.reserve_wanderer_cost(
                    conn, operation_id="op-early-fill", pool="proactive", estimated_micro_cny=allowed_micro,
                    wanderer_id=self.w["id"], now=early, check_pacing=True,
                )
                self.assertTrue(r["ok"])
                cost.settle_wanderer_cost(conn, "op-early-fill", actual_micro_cny=allowed_micro, disposition="settled", now=early)

                ev_pro = runtime.enqueue_wake_event(
                    conn, self.w["id"], "timer", "pacing-pro-1", {"scope": {"kind": "public"}}, run_at=early.isoformat(timespec="seconds")
                )
                ev_int = runtime.enqueue_wake_event(
                    conn, self.w2["id"], "blog_reply", "pacing-int-1", {"scope": {"kind": "public"}}, run_at=early.isoformat(timespec="seconds")
                )
                conn.commit()

        caller = _SeqCaller(_decision())
        with patch.dict("os.environ", {"WANDERER_ENABLED": "true"}), \
             patch("classroom_app.time_utils.local_now", return_value=early), \
             patch("classroom_app.services.wanderer_settings_service.local_now", return_value=early), \
             patch.object(runtime, "local_now", return_value=early), \
             patch("classroom_app.services.wanderer_resource_service.local_now", return_value=early):
            drained = asyncio.run(runtime.drain_wake_events(self.connect, ai_caller=caller, limit=10))
        self.assertEqual(drained["processed"], 1)
        with self.connect() as conn:
            turns_pro = conn.execute("SELECT COUNT(*) FROM wanderer_turns WHERE event_id=?", (ev_pro["event_id"],)).fetchone()[0]
            self.assertEqual(turns_pro, 0)
            st_int = conn.execute("SELECT state FROM wanderer_wake_events WHERE event_id=?", (ev_int["event_id"],)).fetchone()[0]
            self.assertEqual(st_int, "completed")

        with patch("classroom_app.time_utils.local_now", return_value=early), \
             patch("classroom_app.services.wanderer_settings_service.local_now", return_value=early), \
             patch.object(runtime, "local_now", return_value=early), \
             patch("classroom_app.services.wanderer_resource_service.local_now", return_value=early):
            with self.connect() as conn:
                # pacing_deferred thaws at 08:05 while capped stays asleep until tomorrow 00:00:00!
                conn.execute(
                    "UPDATE wanderer_wake_events SET state='deferred', run_at=?, updated_at=? WHERE event_id=?",
                    (datetime(2026, 12, 11, 8, 0, 0).isoformat(timespec="seconds"),
                     early.isoformat(timespec="seconds"), ev_pro["event_id"]),
                )
                ev_cap = runtime.enqueue_wake_event(
                    conn, self.w2["id"], "timer", "capped-wait-1", {"scope": {"kind": "public"}},
                    run_at=datetime(2026, 12, 12, 0, 0, 0).isoformat(timespec="seconds"),
                )
                conn.execute(
                    "UPDATE wanderer_wake_events SET state='deferred', updated_at=? WHERE event_id=?",
                    (early.isoformat(timespec="seconds"), ev_cap["event_id"]),
                )
                conn.commit()

        caller2 = _SeqCaller(_decision())
        with patch.dict("os.environ", {"WANDERER_ENABLED": "true"}), \
             patch("classroom_app.time_utils.local_now", return_value=morning), \
             patch("classroom_app.services.wanderer_settings_service.local_now", return_value=morning), \
             patch.object(runtime, "local_now", return_value=morning), \
             patch("classroom_app.services.wanderer_resource_service.local_now", return_value=morning):
            d_morn = asyncio.run(runtime.drain_wake_events(self.connect, ai_caller=caller2, limit=10))
        self.assertEqual(d_morn["processed"], 1, d_morn)
        with self.connect() as conn:
            row_pro = dict(conn.execute("SELECT state, run_at, updated_at FROM wanderer_wake_events WHERE event_id=?", (ev_pro["event_id"],)).fetchone())
            row_cap = dict(conn.execute("SELECT state, run_at, updated_at FROM wanderer_wake_events WHERE event_id=?", (ev_cap["event_id"],)).fetchone())
            self.assertEqual(row_pro["state"], "completed", row_pro)
            self.assertEqual(row_cap["state"], "deferred", f"row_cap={row_cap} d_morn={d_morn}")

            # TTL expiry on reflection callback syncs wanderer_reflection_sessions out of 'running'!
            day_str = morning.date().isoformat()
            ev_r = runtime.enqueue_wake_event(conn, self.w["id"], "reflection", day_str, {"scope": {"kind": "private"}})
            conn.execute(
                "INSERT INTO wanderer_reflection_sessions(wanderer_id, reflection_date, root_event_id, chain_id, "
                "life_epoch, authority_version, ai_calls, status, roster_json, created_at, updated_at) "
                "VALUES(?, ?, ?, ?, 1, 1, 1, 'running', '[]', ?, ?)",
                (self.w["id"], day_str, ev_r["event_id"], ev_r["event_id"], morning.isoformat(timespec="seconds"), morning.isoformat(timespec="seconds")),
            )
            ev_cb = runtime.enqueue_wake_event(
                conn, self.w["id"], "callback", "stale-cb-1", {"scope": {"kind": "private"}},
                chain_id=ev_r["event_id"], depth=1,
            )
            old_ts = (morning - timedelta(hours=60)).isoformat(timespec="seconds")
            conn.execute("UPDATE wanderer_wake_events SET state='completed' WHERE event_id=?", (ev_r["event_id"],))
            conn.execute(
                "UPDATE wanderer_wake_events SET state='deferred', created_at=?, updated_at=? WHERE event_id=?",
                (old_ts, old_ts, ev_cb["event_id"]),
            )
            expired_n = runtime.expire_stale_wake_events(conn, now=morning)
            self.assertGreaterEqual(expired_n, 1)
            sess_st = conn.execute(
                "SELECT status FROM wanderer_reflection_sessions WHERE wanderer_id=? AND reflection_date=?",
                (self.w["id"], day_str),
            ).fetchone()[0]
            self.assertNotEqual(sess_st, "running")
            conn.commit()

    def test_blog_reply_deterministic_cleanup_and_atomic_read(self):
        with self.connect() as conn:
            w_user = {"id": self.w["student_id"], "role": "student", "name": self.w["display_name"]}
            class_id = conn.execute("SELECT id FROM classes LIMIT 1").fetchone()[0]
            real_sid = conn.execute(
                "INSERT INTO students(student_id_number, name, class_id, enrollment_status, created_at) "
                "VALUES('S-V7-REAL-BLOG', '真实博客同学', ?, 'active', ?) RETURNING id",
                (class_id, time_utils.local_iso()),
            ).fetchone()[0]
            real_user = {"id": int(real_sid), "role": "student", "name": "真实博客同学"}
            post = blog_service.create_post(
                conn, w_user, title="测试帖子", content_md="今天写一篇短文聊聊学习方法。", section_key="general"
            )
            # 1) Like notification -> marked read deterministically with 0 LLM calls.
            blog_notifications.notify_like(
                conn, target_type="post", target_id=int(post["id"]), liker_identity=f"student:{real_sid}"
            )
            conn.commit()
            like_row = conn.execute(
                "SELECT id, read_at FROM message_center_notifications WHERE recipient_identity=? ORDER BY id DESC LIMIT 1",
                (f"student:{self.w['student_id']}",),
            ).fetchone()
            self.assertIsNotNone(like_row)
            self.assertIsNone(like_row["read_at"])

            prep_like = wanderer_actions_blog.prepare_autonomous_blog_reply(conn, self.w)
            conn.commit()
            self.assertIsNone(prep_like)
            self.assertIsNotNone(
                conn.execute("SELECT read_at FROM message_center_notifications WHERE id=?", (like_row["id"],)).fetchone()[0]
            )

            # 2) Real student comment notification -> returns event payload & leaves unread until wake finishes.
            blog_service.add_comment(
                conn, real_user, int(post["id"]), content_md="这个学习方法很实用！",
                notify_callback=blog_notifications.notify_new_comment,
            )
            conn.commit()
            comm_notif = conn.execute(
                "SELECT id, read_at FROM message_center_notifications WHERE recipient_identity=? AND read_at IS NULL ORDER BY id DESC LIMIT 1",
                (f"student:{self.w['student_id']}",),
            ).fetchone()
            self.assertIsNotNone(comm_notif)
            prep = wanderer_actions_blog.prepare_autonomous_blog_reply(conn, self.w)
            self.assertIsNotNone(prep)
            self.assertEqual(prep["event_key"], f"blog-notif:{comm_notif['id']}")
            self.assertIn(int(comm_notif["id"]), prep["context"]["notification_ids"])
            self.assertIsNone(
                conn.execute("SELECT read_at FROM message_center_notifications WHERE id=?", (comm_notif["id"],)).fetchone()[0]
            )
            conn.commit()

        # Running wake turn marks notification_ids read atomically in _finish_in_connection.
        with patch.dict("os.environ", {"WANDERER_ENABLED": "true"}):
            res = asyncio.run(
                runtime.wake_wanderer(
                    self.connect, self.w["id"], source="blog_reply",
                    event_key=prep["event_key"], context=prep["context"], ai_caller=_SeqCaller(_decision()),
                )
            )
        self.assertEqual(res["status"], "ok")
        with self.connect() as conn:
            self.assertIsNotNone(
                conn.execute("SELECT read_at FROM message_center_notifications WHERE id=?", (comm_notif["id"],)).fetchone()[0]
            )

    def test_friend_request_autonomous_handoff_and_narrow_allowlist(self):
        with self.connect() as conn:
            me = f"student:{self.w['student_id']}"
            peer = f"student:{self.w2['student_id']}"
            peer_user = {"id": self.w2["student_id"], "role": "student", "name": self.w2["display_name"]}
            sent = social_friend_service.send_request(conn, peer_user, me, "你好，想交个朋友")
            req_id = int(sent["request_id"])
            conn.commit()

            with patch.dict("os.environ", {"WANDERER_ENABLED": "true"}):
                social_triggers.on_friend_request(conn, req_id, peer, me)
            conn.commit()
            ev = conn.execute(
                "SELECT * FROM wanderer_wake_events WHERE wanderer_id=? AND source='friend_request' AND event_key=?",
                (self.w["id"], f"friend-req:{req_id}"),
            ).fetchone()
            self.assertIsNotNone(ev)
            self.assertEqual(json.loads(ev["context_json"])["scope"], {"kind": "private"})

            run = runtime._claim(conn, ev["event_id"])
            conn.commit()
            # (a) Mismatched request_id denied!
            bad_id = asyncio.run(
                runtime.execute_command(
                    self.connect, run,
                    _cmd("social.accept_friend", {"path_params": {"request_id": int(req_id) + 999}}, ident="bad-id"),
                )
            )
            self.assertEqual(bad_id["status"], "denied")
            # (b) Non-empty body denied (blocks text leakage from private scene)!
            bad_body = asyncio.run(
                runtime.execute_command(
                    self.connect, run,
                    _cmd("social.accept_friend", {"path_params": {"request_id": int(req_id)}, "body": {"note": "秘密"}}, ident="bad-body"),
                )
            )
            self.assertEqual(bad_body["status"], "denied")
            # (c) Matching request_id with empty body allowed!
            ok_accept = asyncio.run(
                runtime.execute_command(
                    self.connect, run,
                    _cmd("social.accept_friend", {"path_params": {"request_id": int(req_id)}}, ident="ok-accept"),
                )
            )
            self.assertEqual(ok_accept["status"], "succeeded", ok_accept)

    # ------------------------------------------------------------------
    # Module E: Admin overview/settings & v7 release snapshot
    # ------------------------------------------------------------------
    def test_admin_overview_and_settings_validation(self):
        with self.connect() as conn:
            ov = wanderer_admin_service.build_wanderer_overview(conn)
            for key in (
                "cost_today_cny", "cost_reserved_cny", "daily_cost_cap_cny",
                "cost_pools", "unknown_settlements", "memory_write_24h", "reflection_today_summary",
            ):
                self.assertIn(key, ov, key)
            self.assertEqual(ov["daily_cost_cap_cny"], 3.0)

            updated = wanderer_admin_service.update_settings(conn, {"daily_cost_cap_cny": 2.5})
            self.assertEqual(updated["daily_cost_cap_cny"], 2.5)
            with self.assertRaises(ValueError):
                wanderer_admin_service.update_settings(conn, {"daily_cost_cap_cny": 3.5})
            with self.assertRaises(ValueError):
                wanderer_admin_service.update_settings(conn, {"daily_cost_cap_cny": -0.5})
            with self.assertRaises(ValueError):
                wanderer_admin_service.update_settings(conn, {"unknown_budget_key": 1})
            conn.commit()

    def test_release_snapshot_v7_invariants_and_usage_log_reconciliation(self):
        self.assertEqual(WORLD_SCHEMA_VERSION, "7")
        with self.connect() as conn:
            present = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}

            class _Adapter:
                def execute(self, sql, params=None):
                    if params is not None and "%" in sql and "%s" not in sql:
                        raise AssertionError(f"psycopg3 rejects empty params with literal %: {sql}")
                    if params:
                        return conn.execute(sql.replace("%s", "?"), params)
                    return conn.execute(sql)

            snap = collect_snapshot(
                _Adapter(),
                since_local="2098-01-01 00:00:00",
                since_utc="2097-12-31 16:00:00.000000+00:00",
                present_tables=present,
            )
            self.assertTrue(snap["ok"], snap)
            for inv in (
                "negative_cost_ledger",
                "daily_cost_exceeds_cap",
                "legacy_memory_allocations_remaining",
                "public_scope_maintenance_events",
            ):
                self.assertEqual(snap["invariants"][inv], 0, inv)

            tmp = Path(self.enterContext(TemporaryDirectory(prefix="wanderer-v7-usage-")))
            log_path = tmp / "ai_usage.jsonl"
            today = time_utils.local_now().date().isoformat()
            cost.reserve_wanderer_cost(
                conn, operation_id="op-rec-1", pool="proactive", estimated_micro_cny=10_000,
                wanderer_id=self.w["id"], check_pacing=False,
            )
            cost.settle_wanderer_cost(conn, "op-rec-1", actual_micro_cny=5_000, disposition="settled")
            conn.commit()
            log_path.write_text(
                "\n".join([
                    json.dumps({"timestamp": f"{today}T10:00:00+08:00", "task_label": "wanderer:lele:autonomous", "cost_estimate_cny": 0.005}),
                    json.dumps({"timestamp": f"{today}T10:05:00+08:00", "task_label": "classroom:grading", "cost_estimate_cny": 0.999}),
                ]) + "\n",
                encoding="utf-8",
            )
            rec = reconcile_cost_with_usage_jsonl(_Adapter(), str(log_path), days=3)
            self.assertIn(today, rec)
            self.assertAlmostEqual(rec[today]["ledger_cny"], 0.005, places=4)
            self.assertAlmostEqual(rec[today]["jsonl_cny"], 0.005, places=4)
            self.assertAlmostEqual(rec[today]["diff_cny"], 0.0, places=4)

    def test_stale_pending_backlog_expires_by_created_at_and_sql_round_robin_prevents_starvation(self):
        now_dt = time_utils.local_now()
        old_iso = (now_dt - timedelta(days=5)).isoformat(timespec="seconds")
        fresh_iso = now_dt.isoformat(timespec="seconds")
        with self.connect() as conn:
            # 1. Midnight-thawed pending blog_reply (old created_at, fresh updated_at) MUST expire.
            ev_old_blog = runtime.enqueue_wake_event(conn, self.w["id"], "blog_reply", "stale-blog-1", {"scope": {"kind": "public"}})
            conn.execute(
                "UPDATE wanderer_wake_events SET state='pending',created_at=?,updated_at=?,run_at=? WHERE event_id=?",
                (old_iso, fresh_iso, old_iso, ev_old_blog["event_id"]),
            )
            # Human group_message / inbox MUST NOT auto-expire even if old.
            ev_old_gm = runtime.enqueue_wake_event(conn, self.w["id"], "group_message", "old-gm-1", {"scope": {"kind": "group", "group_id": 1}})
            conn.execute(
                "UPDATE wanderer_wake_events SET state='pending',created_at=?,updated_at=?,run_at=? WHERE event_id=?",
                (old_iso, fresh_iso, old_iso, ev_old_gm["event_id"]),
            )
            expired_n = runtime.expire_stale_wake_events(conn, now=now_dt)
            self.assertEqual(expired_n, 1)
            self.assertEqual(
                conn.execute("SELECT state FROM wanderer_wake_events WHERE event_id=?", (ev_old_blog["event_id"],)).fetchone()["state"],
                "expired",
            )
            self.assertEqual(
                conn.execute("SELECT state FROM wanderer_wake_events WHERE event_id=?", (ev_old_gm["event_id"],)).fetchone()["state"],
                "pending",
            )
            conn.execute("UPDATE wanderer_wake_events SET state='completed' WHERE event_id=?", (ev_old_gm["event_id"],))

            # 2. SQL ROW_NUMBER() round-robin: 75 blog_reply events on self.w cannot starve self.w2.
            for idx in range(75):
                runtime.enqueue_wake_event(
                    conn, self.w["id"], "blog_reply", f"flood-{idx:03d}", {"scope": {"kind": "public"}},
                )
            runtime.enqueue_wake_event(
                conn, self.w2["id"], "blog_reply", "fair-w2", {"scope": {"kind": "public"}},
            )
            conn.commit()

        seen_wids: list[int] = []

        async def _fake_wake(conn_factory, wid, **kwargs):
            seen_wids.append(int(wid))
            return {"status": "completed", "ai_calls": 0}

        with patch.object(runtime, "wake_wanderer", side_effect=_fake_wake):
            asyncio.run(runtime.drain_wake_events(self.connect, limit=4))
        self.assertIn(int(self.w["id"]), seen_wids)
        self.assertIn(int(self.w2["id"]), seen_wids)
        self.assertEqual(len(seen_wids[:2]), 2)
        self.assertEqual(set(seen_wids[:2]), {int(self.w["id"]), int(self.w2["id"])})


if __name__ == "__main__":
    unittest.main()
