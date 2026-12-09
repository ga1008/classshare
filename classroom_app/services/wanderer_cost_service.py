"""Micro-CNY daily hard budget ledger, four-pool allocator, and 24h proactive pacing.

All monetary accounting uses integer micro-CNY (1 CNY = 1_000_000 micro_cny)
keyed by Asia/Shanghai calendar date. Global lock order across wanderer
transactions is strictly:
    wanderer_agents (id ASC)
 -> wanderer_reflection_sessions (advisory lock)
 -> wanderer_daily_cost_ledger (budget_date ASC)
 -> wanderer_runtime_settings (ai_calls:<day>)
"""
from __future__ import annotations

import json
import math
import os
from datetime import date, datetime, timedelta
from typing import Any, Mapping

from .. import time_utils
from ..db.connection import get_configured_db_engine
from ..db.schema_wanderer_world import ensure_wanderer_world_schema
from .ai_model_policy import (
    BUDGET_DISPOSITION_HEADER,
    DEEPSEEK_FLASH_MODEL,
    DEEPSEEK_PRO_MODEL,
    WANDERER_FAILOVER_LITE_OUTPUT_CAP,
    deepseek_makeup_workdays,
    is_deepseek_peak_interval,
)
from .wanderer_settings_service import (
    DEFAULT_DAILY_AI_CALL_CAP,
    DEFAULT_DAILY_COST_CAP_MICRO_CNY,
    SETTING_LAST_DAO_REVIEW_AT,
    counter_value,
    daily_ai_calls,
    daily_cap,
    daily_cost_cap_micro_cny,
    pool_ai_calls_key,
    reflection_dispatch_count,
    reflection_enabled,
    wanderer_runtime_setting_get,
)

MICRO_CNY = 1_000_000
SAFETY_CUSHION_MICRO_CNY = 150_000  # ¥0.15 hard safety cushion (non-dao soft cap = ¥2.85)
POOLS = ("dao", "reflection", "interactive", "proactive")
POOL_USED_COLUMN = {
    "dao": "dao_used_micro_cny",
    "reflection": "reflection_used_micro_cny",
    "interactive": "interactive_used_micro_cny",
    "proactive": "proactive_used_micro_cny",
}
DAO_ADJUDICATION_KINDS = frozenset({
    "promotion", "discipline", "appeal", "audit", "daily_audit", "revive",
    "bond", "bond_history", "bond_history_reduce", "lifespan_gift", "genesis",
})
PROACTIVE_SOURCES = frozenset({"timer", "memory_maintenance", "todo", "context", "friend_request"})
INTERACTIVE_SOURCES = frozenset({"inbox", "blog_reply"})
DEFAULT_WEB_SEARCH_UNIT_COST_CNY = 0.015


def _now_for_day(now: datetime | None = None, day: str | None = None) -> datetime:
    current = now if now is not None else time_utils.local_now()
    if day and current.date().isoformat() != day:
        parsed = date.fromisoformat(day)
        return datetime(parsed.year, parsed.month, parsed.day, current.hour, current.minute, current.second)
    return current


def web_search_unit_cost_micro_cny() -> int:
    raw = str(os.getenv("WANDERER_WEB_SEARCH_UNIT_COST_CNY") or "").strip()
    try:
        value = float(raw) if raw else DEFAULT_WEB_SEARCH_UNIT_COST_CNY
    except ValueError:
        value = DEFAULT_WEB_SEARCH_UNIT_COST_CNY
    return max(0, int(round(max(0.0, value) * MICRO_CNY)))


def is_deepseek_peak(
    now: datetime | None = None,
    *,
    lookahead_minutes: int = 0,
    environ: Mapping[str, str] | None = None,
) -> bool:
    start = now if now is not None else time_utils.local_now()
    end = start + timedelta(minutes=max(0, int(lookahead_minutes)))
    return is_deepseek_peak_interval(start, end, environ=environ)


def estimate_payload_reservation_micro_cny(
    payload: Any,
    *,
    model: str = DEEPSEEK_FLASH_MODEL,
    max_output_tokens: int = 6144,
    now: datetime | None = None,
    lookahead_minutes: int = 10,
    allow_doubao_lite_failover: bool = False,
    environ: Mapping[str, str] | None = None,
) -> int:
    """Conservative upper-bound micro-CNY reservation for one physical AI call.

    Prices are CNY per 1,000,000 tokens, so ``tokens * price_per_million`` is
    already in exact micro-CNY. Assumes 0% cache hit and full max output tokens.
    """
    try:
        serialized = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), default=str)
    except Exception:
        serialized = str(payload or "")
    prompt_upper = math.ceil(len(serialized) * 1.15) + 512
    output_upper = max(1, int(max_output_tokens or 1))
    peak = is_deepseek_peak(now, lookahead_minutes=lookahead_minutes, environ=environ)
    scale = 1.0 if peak else 0.5
    if model == DEEPSEEK_PRO_MODEL:
        ds_in, ds_out = 9.0 * scale, 27.0 * scale
    else:
        ds_in, ds_out = 2.0 * scale, 8.0 * scale
    ds_micro = prompt_upper * ds_in + output_upper * ds_out
    max_micro = ds_micro
    if allow_doubao_lite_failover:
        if prompt_upper <= 32_000:
            dl_in, dl_out = 0.6, 3.6
        elif prompt_upper <= 128_000:
            dl_in, dl_out = 0.9, 5.4
        else:
            dl_in, dl_out = 1.8, 10.8
        dl_micro = prompt_upper * dl_in + min(output_upper, WANDERER_FAILOVER_LITE_OUTPUT_CAP) * dl_out
        max_micro = max(max_micro, dl_micro)
    return max(1, int(math.ceil(max_micro)))


def estimate_synthetic_cost_micro_cny(
    payload: Any,
    response_text: str = "",
    *,
    now: datetime | None = None,
    environ: Mapping[str, str] | None = None,
) -> int:
    """Only for injected non-gateway test callers that omit execution_metadata."""
    try:
        serialized = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), default=str)
    except Exception:
        serialized = str(payload or "")
    prompt_tokens = max(1, math.ceil(len(serialized) / 2.5))
    completion_tokens = max(1, math.ceil(len(str(response_text or "")) / 2.5))
    peak = is_deepseek_peak(now, lookahead_minutes=0, environ=environ)
    scale = 1.0 if peak else 0.5
    return max(1, int(math.ceil(prompt_tokens * (2.0 * scale) + completion_tokens * (8.0 * scale))))


def proactive_pacing_fraction(now: datetime | None = None, *, environ: Mapping[str, str] | None = None) -> float:
    """Cumulative share of daily proactive budget unlocked by ``now`` (Asia/Shanghai)."""
    dt = now if now is not None else time_utils.local_now()
    workdays = deepseek_makeup_workdays(environ)
    is_workday = dt.weekday() < 5 or dt.date().isoformat() in workdays
    minutes = dt.hour * 60 + dt.minute + dt.second / 60.0
    if not is_workday:
        if minutes < 8 * 60:
            return 0.12
        if minutes < 23 * 60:
            return 0.12 + 0.88 * ((minutes - 8 * 60) / (15 * 60))
        return 1.0
    if minutes < 8 * 60:
        return 0.12
    if minutes < 9 * 60:
        return 0.25
    if minutes < 12 * 60:
        return 0.25 + 0.15 * ((minutes - 9 * 60) / (3 * 60))
    if minutes < 14 * 60:
        return 0.45 + 0.13 * ((minutes - 12 * 60) / (2 * 60))
    if minutes < 18 * 60:
        return 0.58 + 0.14 * ((minutes - 14 * 60) / (4 * 60))
    if minutes < 23 * 60 + 30:
        return 0.72 + 0.28 * ((minutes - 18 * 60) / (5.5 * 60))
    return 1.0


def next_pacing_unlock_at(
    conn: Any,
    now: datetime | None = None,
    *,
    needed_micro_cny: int = 10_000,
    environ: Mapping[str, str] | None = None,
) -> datetime:
    """Compute the earliest timestamp when proactive pacing unlocks another turn (or next midnight)."""
    dt = now if now is not None else time_utils.local_now()
    snap = pool_budget_snapshot(conn, now=dt, environ=environ)
    proactive = snap["pools"]["proactive"]
    base_calls = int(proactive["pacing_pool_calls"])
    base_micro = int(proactive["pacing_pool_micro"])
    used_calls = int(proactive["pacing_used_calls"])
    used_micro = int(proactive["pacing_used_micro"])
    day_start = dt.replace(hour=0, minute=0, second=0, microsecond=0)
    tomorrow = day_start + timedelta(days=1)
    if base_calls <= used_calls or base_micro < used_micro + max(1, int(needed_micro_cny)):
        return tomorrow
    cur_min = dt.hour * 60 + dt.minute + 1
    for minute in range(cur_min, 24 * 60):
        cand = day_start + timedelta(minutes=minute)
        frac = proactive_pacing_fraction(cand, environ=environ)
        calls_allowed = max(1, int(math.floor(base_calls * frac))) if base_calls > 0 else 0
        micro_allowed = int(math.floor(base_micro * frac))
        if used_calls + 1 <= calls_allowed and used_micro + max(1, int(needed_micro_cny)) <= micro_allowed:
            return cand
    return tomorrow


def _ensure_ledger_row(conn: Any, budget_date: str, *, lock: bool = False) -> dict[str, Any]:
    ensure_wanderer_world_schema(conn)
    now_iso = time_utils.local_iso()
    conn.execute(
        """
        INSERT INTO wanderer_daily_cost_ledger (
            budget_date, used_micro_cny, reserved_micro_cny,
            dao_used_micro_cny, reflection_used_micro_cny,
            interactive_used_micro_cny, proactive_used_micro_cny,
            unknown_settlements, updated_at
        ) VALUES (?, 0, 0, 0, 0, 0, 0, 0, ?)
        ON CONFLICT(budget_date) DO NOTHING
        """,
        (budget_date, now_iso),
    )
    suffix = " FOR UPDATE" if lock and get_configured_db_engine() == "postgres" else ""
    row = conn.execute(
        f"SELECT * FROM wanderer_daily_cost_ledger WHERE budget_date = ?{suffix}",
        (budget_date,),
    ).fetchone()
    return dict(row)


def _reserved_by_pool(conn: Any, budget_date: str) -> dict[str, int]:
    totals = {pool: 0 for pool in POOLS}
    rows = conn.execute(
        """
        SELECT pool, COALESCE(SUM(reserved_micro_cny), 0) AS total
        FROM wanderer_cost_reservations
        WHERE budget_date = ? AND state = 'reserved'
        GROUP BY pool
        """,
        (budget_date,),
    ).fetchall()
    for row in rows:
        pool = str(row["pool"])
        if pool in totals:
            totals[pool] = int(row["total"] or 0)
    return totals


def _pending_dao_work(conn: Any, day: str) -> bool:
    last_review = str(wanderer_runtime_setting_get(conn, SETTING_LAST_DAO_REVIEW_AT, "") or "")
    if not last_review.startswith(day):
        return True
    if conn.execute(
        "SELECT 1 FROM wanderer_agents WHERE status='active' AND (promotion_requested=1 OR appeal_requested=1) LIMIT 1"
    ).fetchone():
        return True
    if conn.execute(
        "SELECT 1 FROM wanderer_bond_requests WHERE state IN ('ready', 'reviewing') LIMIT 1"
    ).fetchone():
        return True
    return False


def _reflection_state(conn: Any, day: str) -> tuple[int, int, int, bool]:
    """Return (active_count, served_distinct, reflection_calls_today, has_pending_sessions)."""
    end = (date.fromisoformat(day) + timedelta(days=1)).isoformat()
    row = conn.execute(
        """
        SELECT
            (SELECT COUNT(*) FROM wanderer_agents WHERE status='active') AS active_count,
            (SELECT COUNT(DISTINCT wanderer_id) FROM wanderer_reflection_dispatches
             WHERE dispatched_at>=? AND dispatched_at<?) AS served,
            (SELECT COUNT(*) FROM wanderer_reflection_dispatches
             WHERE dispatched_at>=? AND dispatched_at<?) AS calls
        """,
        (day, end, day, end),
    ).fetchone()
    active_count = int(row["active_count"] or 0)
    served = int(row["served"] or 0)
    calls = int(row["calls"] or 0)
    running = conn.execute(
        "SELECT 1 FROM wanderer_reflection_sessions WHERE reflection_date=? AND status IN ('pending','running') LIMIT 1",
        (day,),
    ).fetchone() is not None
    return active_count, served, calls, running


def pool_budget_snapshot(
    conn: Any,
    *,
    now: datetime | None = None,
    day: str | None = None,
    call_cap: int | None = None,
    environ: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Single source of truth for four-pool micro-CNY and call ceilings."""
    from ..db.schema_wanderer_reflection import ensure_wanderer_reflection_schema
    ensure_wanderer_world_schema(conn)
    ensure_wanderer_reflection_schema(conn)
    dt = _now_for_day(now, day)
    budget_date = day or dt.date().isoformat()
    cap_micro = daily_cost_cap_micro_cny(conn)
    effective_call_cap = daily_cap(conn) if call_cap is None else max(0, int(call_cap))
    cushion = min(SAFETY_CUSHION_MICRO_CNY, cap_micro // 20)
    soft_cap = max(0, cap_micro - cushion)

    ledger_row = conn.execute(
        "SELECT * FROM wanderer_daily_cost_ledger WHERE budget_date = ?",
        (budget_date,),
    ).fetchone()
    ledger = dict(ledger_row) if ledger_row else {
        "budget_date": budget_date,
        "used_micro_cny": 0,
        "reserved_micro_cny": 0,
        "dao_used_micro_cny": 0,
        "reflection_used_micro_cny": 0,
        "interactive_used_micro_cny": 0,
        "proactive_used_micro_cny": 0,
        "unknown_settlements": 0,
    }
    reserved_by_pool = _reserved_by_pool(conn, budget_date)
    used_micro = int(ledger["used_micro_cny"] or 0)
    reserved_micro = int(ledger["reserved_micro_cny"] or 0)
    occupied_micro = used_micro + reserved_micro

    total_calls = daily_ai_calls(conn, budget_date)
    dao_calls = counter_value(conn, pool_ai_calls_key("dao", budget_date))
    interactive_calls = counter_value(conn, pool_ai_calls_key("interactive", budget_date))
    proactive_calls = counter_value(conn, pool_ai_calls_key("proactive", budget_date))
    refl_calls = reflection_dispatch_count(conn, budget_date)
    # Fall back if legacy callers incremented ai_calls without pool counters.
    unattributed_ordinary_calls = max(0, (total_calls - refl_calls) - (dao_calls + interactive_calls + proactive_calls))
    effective_proactive_calls = proactive_calls + unattributed_ordinary_calls

    small_cap = effective_call_cap < 20
    if small_cap:
        judgement_calls = min(6, effective_call_cap // 20)
        if effective_call_cap > 0 and conn.execute(
            "SELECT 1 FROM wanderer_agents WHERE status='active' AND promotion_requested=1 LIMIT 1"
        ).fetchone():
            judgement_calls = max(judgement_calls, min(2, effective_call_cap))
        ordinary_call_cap = max(0, effective_call_cap - judgement_calls)
        dao_rem_micro = refl_rem_micro = inter_rem_micro = inter_tail_micro = 0
        dao_rem_calls = refl_rem_calls = inter_rem_calls = inter_tail_calls = 0
        pacing_enabled = False
        pacing_frac = 1.0
        proactive_pool_micro = soft_cap
        proactive_pool_calls = ordinary_call_cap
        pools = {
            "dao": {
                "money_ceiling": cap_micro,
                "call_ceiling": effective_call_cap,
                "floor_remaining_micro": 0,
                "floor_remaining_calls": 0,
                "used_micro": int(ledger["dao_used_micro_cny"] or 0),
                "reserved_micro": reserved_by_pool["dao"],
                "used_calls": dao_calls,
            },
            "reflection": {
                "money_ceiling": soft_cap,
                "call_ceiling": effective_call_cap,
                "floor_remaining_micro": 0,
                "floor_remaining_calls": 0,
                "used_micro": int(ledger["reflection_used_micro_cny"] or 0),
                "reserved_micro": reserved_by_pool["reflection"],
                "used_calls": refl_calls,
                "unserved_active": 0,
            },
            "interactive": {
                "money_ceiling": soft_cap,
                "call_ceiling": ordinary_call_cap,
                "floor_remaining_micro": 0,
                "floor_remaining_calls": 0,
                "used_micro": int(ledger["interactive_used_micro_cny"] or 0),
                "reserved_micro": reserved_by_pool["interactive"],
                "used_calls": interactive_calls,
            },
            "proactive": {
                "money_ceiling": soft_cap,
                "call_ceiling": ordinary_call_cap,
                "floor_remaining_micro": 0,
                "floor_remaining_calls": 0,
                "used_micro": int(ledger["proactive_used_micro_cny"] or 0),
                "reserved_micro": reserved_by_pool["proactive"],
                "used_calls": effective_proactive_calls,
                "pacing_enabled": False,
                "pacing_fraction": 1.0,
                "pacing_pool_micro": proactive_pool_micro,
                "pacing_pool_calls": proactive_pool_calls,
                "pacing_used_micro": int(ledger["proactive_used_micro_cny"] or 0) + reserved_by_pool["proactive"],
                "pacing_used_calls": effective_proactive_calls,
                "pacing_allowed_micro": proactive_pool_micro,
                "pacing_allowed_calls": proactive_pool_calls,
            },
        }
        return {
            "budget_date": budget_date,
            "cap_micro_cny": cap_micro,
            "soft_cap_micro_cny": soft_cap,
            "used_micro_cny": used_micro,
            "reserved_micro_cny": reserved_micro,
            "occupied_micro_cny": occupied_micro,
            "unknown_settlements": int(ledger.get("unknown_settlements") or 0),
            "call_cap": effective_call_cap,
            "total_calls": total_calls,
            "small_cap_mode": True,
            "pools": pools,
        }

    money_scale = cap_micro / float(DEFAULT_DAILY_COST_CAP_MICRO_CNY)
    call_scale = effective_call_cap / float(DEFAULT_DAILY_AI_CALL_CAP)

    # 1. Dao pool floor (decays after 03:30 daily audit + no pending work)
    dao_pending = _pending_dao_work(conn, budget_date)
    dao_floor_micro = int(round((250_000 if dao_pending else 100_000) * money_scale))
    dao_floor_calls = min(6, max(1, int(round(6 * call_scale)))) if dao_pending else min(2, max(0, effective_call_cap // 20))
    dao_occ_micro = int(ledger["dao_used_micro_cny"] or 0) + reserved_by_pool["dao"]
    dao_rem_micro = max(0, dao_floor_micro - dao_occ_micro)
    dao_rem_calls = max(0, dao_floor_calls - dao_calls)

    # 2. Reflection pool floor (active only when reflection + autonomous runtime enabled)
    from .wanderer_runtime_service import runtime_enabled
    refl_on = reflection_enabled(conn) and runtime_enabled(conn)
    if refl_on:
        active_count, served_distinct, _rc, refl_running = _reflection_state(conn, budget_date)
        unserved_active = max(0, active_count - served_distinct)
        if unserved_active == 0 and not refl_running:
            refl_floor_micro = 0
            refl_floor_calls = 0
        else:
            refl_floor_micro = min(
                int(round(650_000 * money_scale)),
                int(round(active_count * 15_000 * money_scale)),
            )
            refl_floor_calls = min(
                int(round(80 * call_scale)),
                int(math.ceil(active_count * 1.5)),
            )
    else:
        unserved_active = 0
        refl_floor_micro = 0
        refl_floor_calls = 0
    refl_occ_micro = int(ledger["reflection_used_micro_cny"] or 0) + reserved_by_pool["reflection"]
    refl_rem_micro = max(0, refl_floor_micro - refl_occ_micro)
    refl_rem_calls = max(0, refl_floor_calls - refl_calls)

    # 3. Interactive pool floor (linearly decays 22:00->23:30, keeps tail after 23:30)
    minutes = dt.hour * 60 + dt.minute
    inter_tail_micro = int(round(50_000 * money_scale))
    inter_tail_calls = min(3, max(1, int(round(3 * call_scale)))) if effective_call_cap >= 20 else 0
    if minutes < 22 * 60:
        inter_floor_micro = int(round(450_000 * money_scale))
        inter_floor_calls = int(round(35 * call_scale))
    elif minutes < 23 * 60 + 30:
        progress = (minutes - 22 * 60) / 90.0
        inter_floor_micro = int(round((450_000 - (450_000 - 120_000) * progress) * money_scale))
        inter_floor_calls = int(round((35 - (35 - 8) * progress) * call_scale))
    else:
        inter_floor_micro = inter_tail_micro
        inter_floor_calls = inter_tail_calls
    inter_occ_micro = int(ledger["interactive_used_micro_cny"] or 0) + reserved_by_pool["interactive"]
    inter_rem_micro = max(0, inter_floor_micro - inter_occ_micro)
    inter_rem_calls = max(0, inter_floor_calls - interactive_calls)

    # Pool ceilings (each pool protects the unspent floors of higher-priority pools)
    dao_money_ceiling = cap_micro
    dao_call_ceiling = effective_call_cap

    refl_money_ceiling = max(0, soft_cap - dao_rem_micro - inter_tail_micro)
    refl_call_ceiling = max(0, effective_call_cap - dao_rem_calls - inter_tail_calls)

    inter_money_ceiling = max(0, soft_cap - dao_rem_micro - refl_rem_micro)
    inter_call_ceiling = max(0, effective_call_cap - dao_rem_calls - refl_rem_calls)

    proactive_money_ceiling = max(0, soft_cap - dao_rem_micro - refl_rem_micro - inter_rem_micro)
    proactive_call_ceiling = max(0, effective_call_cap - dao_rem_calls - refl_rem_calls - inter_rem_calls)

    # 4. 24h proactive pacing envelope
    pacing_frac = proactive_pacing_fraction(dt, environ=environ)
    proactive_occ_micro = int(ledger["proactive_used_micro_cny"] or 0) + reserved_by_pool["proactive"]
    non_proactive_occ_micro = dao_occ_micro + refl_occ_micro + inter_occ_micro
    proactive_pool_micro = max(0, proactive_money_ceiling - non_proactive_occ_micro)
    non_proactive_calls = dao_calls + refl_calls + interactive_calls
    proactive_pool_calls = max(0, proactive_call_ceiling - non_proactive_calls)
    pacing_allowed_micro = int(math.floor(proactive_pool_micro * pacing_frac))
    pacing_allowed_calls = max(1, int(math.floor(proactive_pool_calls * pacing_frac))) if proactive_pool_calls > 0 else 0

    pools = {
        "dao": {
            "money_ceiling": dao_money_ceiling,
            "call_ceiling": dao_call_ceiling,
            "floor_remaining_micro": dao_rem_micro,
            "floor_remaining_calls": dao_rem_calls,
            "used_micro": int(ledger["dao_used_micro_cny"] or 0),
            "reserved_micro": reserved_by_pool["dao"],
            "used_calls": dao_calls,
        },
        "reflection": {
            "money_ceiling": refl_money_ceiling,
            "call_ceiling": refl_call_ceiling,
            "floor_remaining_micro": refl_rem_micro,
            "floor_remaining_calls": refl_rem_calls,
            "used_micro": int(ledger["reflection_used_micro_cny"] or 0),
            "reserved_micro": reserved_by_pool["reflection"],
            "used_calls": refl_calls,
            "unserved_active": unserved_active,
        },
        "interactive": {
            "money_ceiling": inter_money_ceiling,
            "call_ceiling": inter_call_ceiling,
            "floor_remaining_micro": inter_rem_micro,
            "floor_remaining_calls": inter_rem_calls,
            "used_micro": int(ledger["interactive_used_micro_cny"] or 0),
            "reserved_micro": reserved_by_pool["interactive"],
            "used_calls": interactive_calls,
        },
        "proactive": {
            "money_ceiling": proactive_money_ceiling,
            "call_ceiling": proactive_call_ceiling,
            "floor_remaining_micro": 0,
            "floor_remaining_calls": 0,
            "used_micro": int(ledger["proactive_used_micro_cny"] or 0),
            "reserved_micro": reserved_by_pool["proactive"],
            "used_calls": effective_proactive_calls,
            "pacing_enabled": True,
            "pacing_fraction": round(pacing_frac, 4),
            "pacing_pool_micro": proactive_pool_micro,
            "pacing_pool_calls": proactive_pool_calls,
            "pacing_used_micro": proactive_occ_micro,
            "pacing_used_calls": effective_proactive_calls,
            "pacing_allowed_micro": pacing_allowed_micro,
            "pacing_allowed_calls": pacing_allowed_calls,
        },
    }
    return {
        "budget_date": budget_date,
        "cap_micro_cny": cap_micro,
        "soft_cap_micro_cny": soft_cap,
        "used_micro_cny": used_micro,
        "reserved_micro_cny": reserved_micro,
        "occupied_micro_cny": occupied_micro,
        "unknown_settlements": int(ledger.get("unknown_settlements") or 0),
        "call_cap": effective_call_cap,
        "total_calls": total_calls,
        "small_cap_mode": False,
        "pools": pools,
    }


def proactive_budget_available(
    conn: Any,
    *,
    now: datetime | None = None,
    min_micro_cny: int = 10_000,
    environ: Mapping[str, str] | None = None,
) -> tuple[bool, str]:
    """Fast pre-claim read: returns (allowed, reason) where reason is ''|'pacing_deferred'|'capped'."""
    dt = now if now is not None else time_utils.local_now()
    snap = pool_budget_snapshot(conn, now=dt, environ=environ)
    pro = snap["pools"]["proactive"]
    if snap["total_calls"] >= pro["call_ceiling"]:
        return False, "capped"
    if snap["occupied_micro_cny"] + max(1, int(min_micro_cny)) > pro["money_ceiling"]:
        return False, "capped"
    if pro.get("pacing_enabled"):
        if pro["pacing_used_calls"] >= pro["pacing_allowed_calls"]:
            return False, "pacing_deferred"
        if pro["pacing_used_micro"] + max(1, int(min_micro_cny)) > pro["pacing_allowed_micro"]:
            return False, "pacing_deferred"
    return True, ""


def interactive_budget_available(
    conn: Any,
    *,
    now: datetime | None = None,
    min_micro_cny: int = 10_000,
    environ: Mapping[str, str] | None = None,
) -> bool:
    dt = now if now is not None else time_utils.local_now()
    snap = pool_budget_snapshot(conn, now=dt, environ=environ)
    inter = snap["pools"]["interactive"]
    if snap["total_calls"] >= inter["call_ceiling"]:
        return False
    if snap["occupied_micro_cny"] + max(1, int(min_micro_cny)) > inter["money_ceiling"]:
        return False
    return True


def reclaim_expired_cost_reservations(
    conn: Any,
    *,
    budget_date: str | None = None,
    now: datetime | None = None,
) -> int:
    """Conservatively settle orphaned reservations past expires_at.

    When ``budget_date`` is given (called inside ``reserve_wanderer_cost``), only
    that date's ledger row is locked and updated so no multi-date lock cycle can
    occur. Without ``budget_date`` (background sweep), dates are processed in
    ascending order.
    """
    ensure_wanderer_world_schema(conn)
    now_dt = now if now is not None else time_utils.local_now()
    now_iso = now_dt.isoformat(timespec="seconds")
    if budget_date is not None:
        dates = [budget_date]
    else:
        rows = conn.execute(
            """
            SELECT DISTINCT budget_date
            FROM wanderer_cost_reservations
            WHERE state = 'reserved' AND expires_at <= ?
            ORDER BY budget_date ASC
            """,
            (now_iso,),
        ).fetchall()
        dates = [str(r["budget_date"]) for r in rows]
    reclaimed = 0
    for day in dates:
        _ensure_ledger_row(conn, day, lock=True)
        expired_rows = conn.execute(
            """
            SELECT operation_id, pool, reserved_micro_cny
            FROM wanderer_cost_reservations
            WHERE budget_date = ? AND state = 'reserved' AND expires_at <= ?
            ORDER BY operation_id ASC
            """,
            (day, now_iso),
        ).fetchall()
        for row in expired_rows:
            amount = int(row["reserved_micro_cny"] or 0)
            pool_col = POOL_USED_COLUMN[str(row["pool"])]
            cursor = conn.execute(
                """
                UPDATE wanderer_cost_reservations
                SET state = 'settled_conservative', settled_micro_cny = reserved_micro_cny, updated_at = ?
                WHERE operation_id = ? AND state = 'reserved'
                """,
                (now_iso, str(row["operation_id"])),
            )
            if int(cursor.rowcount or 0) != 1:
                continue
            conn.execute(
                f"""
                UPDATE wanderer_daily_cost_ledger
                SET reserved_micro_cny = CASE WHEN reserved_micro_cny >= ? THEN reserved_micro_cny - ? ELSE 0 END,
                    used_micro_cny = used_micro_cny + ?,
                    {pool_col} = {pool_col} + ?,
                    unknown_settlements = unknown_settlements + 1,
                    updated_at = ?
                WHERE budget_date = ?
                """,
                (amount, amount, amount, amount, now_iso, day),
            )
            reclaimed += 1
    return reclaimed


def reserve_wanderer_cost(
    conn: Any,
    *,
    operation_id: str,
    pool: str,
    estimated_micro_cny: int,
    wanderer_id: int | None = None,
    timeout_seconds: float = 60.0,
    now: datetime | None = None,
    check_pacing: bool = True,
    require_call_slot: bool = True,
    call_slot_already_counted: bool = False,
    reflection_is_callback: bool = False,
    environ: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Atomically reserve micro-CNY (and verify pool ceilings) on the ledger row.

    Caller owns commit/rollback. Follows global lock order: caller must already
    have locked any ``wanderer_agents`` / reflection rows before calling this,
    and update ``wanderer_runtime_settings(ai_calls:<day>)`` AFTER this returns.
    """
    if pool not in POOLS:
        raise ValueError(f"Unsupported wanderer budget pool: {pool}")
    ensure_wanderer_world_schema(conn)
    dt = now if now is not None else time_utils.local_now()
    budget_date = dt.date().isoformat()
    now_iso = dt.isoformat(timespec="seconds")
    est = max(0, int(estimated_micro_cny))

    existing = conn.execute(
        "SELECT * FROM wanderer_cost_reservations WHERE operation_id = ?",
        (str(operation_id),),
    ).fetchone()
    if existing is not None:
        return {
            "ok": True,
            "replayed": True,
            "operation_id": str(operation_id),
            "budget_date": str(existing["budget_date"]),
            "reserved_micro_cny": int(existing["reserved_micro_cny"] or 0),
            "state": str(existing["state"]),
            "reason": "",
        }

    # Acquire single-day ledger row lock first (before reading snapshot/updating ai_calls).
    _ensure_ledger_row(conn, budget_date, lock=True)
    reclaim_expired_cost_reservations(conn, budget_date=budget_date, now=dt)

    snap = pool_budget_snapshot(conn, now=dt, day=budget_date, environ=environ)
    pool_info = snap["pools"][pool]
    cap_micro = int(snap["cap_micro_cny"])
    occupied = int(snap["occupied_micro_cny"])

    # Reflection callback fairness: when tight, give unserved wanderers round 1 first.
    if pool == "reflection" and reflection_is_callback and not snap["small_cap_mode"]:
        unserved = int(pool_info.get("unserved_active") or 0)
        rem_calls = max(0, int(pool_info["call_ceiling"]) - int(snap["total_calls"]) + (1 if call_slot_already_counted else 0))
        rem_money = max(0, int(pool_info["money_ceiling"]) - occupied)
        if unserved > 0 and (rem_calls <= unserved or rem_money < est + unserved * 15_000):
            return {
                "ok": False,
                "status": "reflection_capped",
                "reason": "优先保障未完成今日首轮自省的散修",
                "budget_date": budget_date,
                "snapshot": snap,
            }

    calls_exceeded = (
        int(snap["total_calls"]) > int(pool_info["call_ceiling"])
        if call_slot_already_counted
        else int(snap["total_calls"]) >= int(pool_info["call_ceiling"])
    )
    if require_call_slot and calls_exceeded:
        return {
            "ok": False,
            "status": "reflection_capped" if pool == "reflection" else "capped",
            "reason": "平台今日模型调用次数已达池上限",
            "budget_date": budget_date,
            "snapshot": snap,
        }

    # Absolute hard ceiling invariant: used + reserved + est <= cap_micro (and pool ceiling)
    if occupied + est > cap_micro or occupied + est > int(pool_info["money_ceiling"]):
        return {
            "ok": False,
            "status": "reflection_capped" if pool == "reflection" else "capped",
            "reason": "平台今日散修费用预算已达上限",
            "budget_date": budget_date,
            "snapshot": snap,
        }

    if pool == "proactive" and check_pacing and pool_info.get("pacing_enabled"):
        pacing_calls_full = require_call_slot and int(pool_info["pacing_used_calls"]) >= int(pool_info["pacing_allowed_calls"])
        pacing_money_full = int(pool_info["pacing_used_micro"]) + est > int(pool_info["pacing_allowed_micro"])
        if pacing_calls_full or pacing_money_full:
            unlock_at = next_pacing_unlock_at(conn, dt, needed_micro_cny=max(1, est), environ=environ)
            return {
                "ok": False,
                "status": "pacing_deferred",
                "reason": "当前时段主动探索配额已用完，等待下一时段解锁",
                "unlock_at": unlock_at.isoformat(timespec="seconds"),
                "budget_date": budget_date,
                "snapshot": snap,
            }

    ttl_seconds = max(300.0, float(timeout_seconds or 60.0) + 180.0)
    expires_at = (dt + timedelta(seconds=ttl_seconds)).isoformat(timespec="seconds")
    conn.execute(
        """
        INSERT INTO wanderer_cost_reservations (
            operation_id, budget_date, pool, wanderer_id,
            reserved_micro_cny, settled_micro_cny, state, expires_at,
            provider, model, prompt_tokens, cached_tokens, completion_tokens,
            created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, 0, 'reserved', ?, '', '', 0, 0, 0, ?, ?)
        """,
        (
            str(operation_id),
            budget_date,
            pool,
            int(wanderer_id) if wanderer_id is not None else None,
            est,
            expires_at,
            now_iso,
            now_iso,
        ),
    )
    conn.execute(
        """
        UPDATE wanderer_daily_cost_ledger
        SET reserved_micro_cny = reserved_micro_cny + ?, updated_at = ?
        WHERE budget_date = ?
        """,
        (est, now_iso, budget_date),
    )
    return {
        "ok": True,
        "replayed": False,
        "operation_id": str(operation_id),
        "budget_date": budget_date,
        "reserved_micro_cny": est,
        "state": "reserved",
        "reason": "",
        "snapshot": snap,
    }


def settle_wanderer_cost(
    conn: Any,
    operation_id: str,
    *,
    disposition: str,
    actual_micro_cny: int | None = None,
    provider: str = "",
    model: str = "",
    prompt_tokens: int = 0,
    cached_tokens: int = 0,
    completion_tokens: int = 0,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Idempotently settle a reservation back into its ORIGINAL ``budget_date`` ledger row.

    ``disposition`` must be one of ``'settled'``, ``'released'``, ``'unknown'``.
    Supports late correction from ``settled_conservative`` -> ``settled`` or ``released``
    using exact delta adjustment without double-charging.
    """
    ensure_wanderer_world_schema(conn)
    row = conn.execute(
        "SELECT * FROM wanderer_cost_reservations WHERE operation_id = ?",
        (str(operation_id),),
    ).fetchone()
    if row is None:
        return {"ok": False, "state": "missing", "settled_micro_cny": 0}
    res = dict(row)
    budget_date = str(res["budget_date"])
    _ensure_ledger_row(conn, budget_date, lock=True)
    # Re-read under ledger lock for concurrency safety.
    row = conn.execute(
        "SELECT * FROM wanderer_cost_reservations WHERE operation_id = ?",
        (str(operation_id),),
    ).fetchone()
    res = dict(row)
    current_state = str(res["state"])
    pool = str(res["pool"])
    pool_col = POOL_USED_COLUMN[pool]
    reserved = int(res["reserved_micro_cny"] or 0)
    now_iso = (now if now is not None else time_utils.local_now()).isoformat(timespec="seconds")

    if disposition == "released":
        target_state = "released"
        actual = 0
    elif disposition == "settled" and actual_micro_cny is not None:
        target_state = "settled"
        actual = max(0, int(actual_micro_cny))
    else:
        target_state = "settled_conservative"
        actual = reserved

    if current_state == "reserved":
        conn.execute(
            """
            UPDATE wanderer_cost_reservations
            SET state = ?, settled_micro_cny = ?, provider = ?, model = ?,
                prompt_tokens = ?, cached_tokens = ?, completion_tokens = ?, updated_at = ?
            WHERE operation_id = ?
            """,
            (
                target_state,
                actual,
                str(provider or "")[:64],
                str(model or "")[:120],
                max(0, int(prompt_tokens or 0)),
                max(0, int(cached_tokens or 0)),
                max(0, int(completion_tokens or 0)),
                now_iso,
                str(operation_id),
            ),
        )
        unknown_inc = 1 if target_state == "settled_conservative" else 0
        conn.execute(
            f"""
            UPDATE wanderer_daily_cost_ledger
            SET reserved_micro_cny = CASE WHEN reserved_micro_cny >= ? THEN reserved_micro_cny - ? ELSE 0 END,
                used_micro_cny = used_micro_cny + ?,
                {pool_col} = {pool_col} + ?,
                unknown_settlements = unknown_settlements + ?,
                updated_at = ?
            WHERE budget_date = ?
            """,
            (reserved, reserved, actual, actual, unknown_inc, now_iso, budget_date),
        )
        return {"ok": True, "state": target_state, "settled_micro_cny": actual, "budget_date": budget_date}

    # Allow idempotent late correction: settled_conservative -> settled | released
    if current_state == "settled_conservative" and target_state in {"settled", "released"}:
        old_settled = int(res["settled_micro_cny"] or 0)
        delta = actual - old_settled
        conn.execute(
            """
            UPDATE wanderer_cost_reservations
            SET state = ?, settled_micro_cny = ?, provider = ?, model = ?,
                prompt_tokens = ?, cached_tokens = ?, completion_tokens = ?, updated_at = ?
            WHERE operation_id = ?
            """,
            (
                target_state,
                actual,
                str(provider or "")[:64],
                str(model or "")[:120],
                max(0, int(prompt_tokens or 0)),
                max(0, int(cached_tokens or 0)),
                max(0, int(completion_tokens or 0)),
                now_iso,
                str(operation_id),
            ),
        )
        if delta >= 0:
            conn.execute(
                f"""
                UPDATE wanderer_daily_cost_ledger
                SET used_micro_cny = used_micro_cny + ?,
                    {pool_col} = {pool_col} + ?,
                    unknown_settlements = CASE WHEN unknown_settlements > 0 THEN unknown_settlements - 1 ELSE 0 END,
                    updated_at = ?
                WHERE budget_date = ?
                """,
                (delta, delta, now_iso, budget_date),
            )
        else:
            refund = -delta
            conn.execute(
                f"""
                UPDATE wanderer_daily_cost_ledger
                SET used_micro_cny = CASE WHEN used_micro_cny >= ? THEN used_micro_cny - ? ELSE 0 END,
                    {pool_col} = CASE WHEN {pool_col} >= ? THEN {pool_col} - ? ELSE 0 END,
                    unknown_settlements = CASE WHEN unknown_settlements > 0 THEN unknown_settlements - 1 ELSE 0 END,
                    updated_at = ?
                WHERE budget_date = ?
                """,
                (refund, refund, refund, refund, now_iso, budget_date),
            )
        return {"ok": True, "state": target_state, "settled_micro_cny": actual, "budget_date": budget_date, "corrected": True}

    return {"ok": True, "state": current_state, "settled_micro_cny": int(res["settled_micro_cny"] or 0), "budget_date": budget_date}


def _parse_attempts_settlement(execution_metadata: Any) -> dict[str, Any] | None:
    """Parse ``execution_metadata.execution_state.attempts`` into exact settlement."""
    if not isinstance(execution_metadata, Mapping):
        return None
    state = execution_metadata.get("execution_state")
    if not isinstance(state, Mapping):
        return None
    attempts = state.get("attempts")
    if not isinstance(attempts, list):
        return None
    if len(attempts) == 0:
        return {
            "disposition": "released",
            "actual_micro_cny": 0,
            "provider": str(execution_metadata.get("provider") or ""),
            "model": str(execution_metadata.get("model") or ""),
            "prompt_tokens": 0,
            "cached_tokens": 0,
            "completion_tokens": 0,
        }
    non_rejected = [a for a in attempts if isinstance(a, Mapping) and a.get("status") != "rejected"]
    if not non_rejected:
        last = attempts[-1] if isinstance(attempts[-1], Mapping) else {}
        return {
            "disposition": "released",
            "actual_micro_cny": 0,
            "provider": str(last.get("provider") or execution_metadata.get("provider") or ""),
            "model": str(last.get("model") or execution_metadata.get("model") or ""),
            "prompt_tokens": 0,
            "cached_tokens": 0,
            "completion_tokens": 0,
        }
    total_cny = 0.0
    prompt_total = 0
    cached_total = 0
    completion_total = 0
    last_provider = str(execution_metadata.get("provider") or "")
    last_model = str(execution_metadata.get("model") or "")
    for attempt in non_rejected:
        if attempt.get("provider"):
            last_provider = str(attempt.get("provider"))
        if attempt.get("model"):
            last_model = str(attempt.get("model"))
        if attempt.get("cost_known") is not True or attempt.get("cost_estimate_cny") is None:
            return {
                "disposition": "unknown",
                "actual_micro_cny": None,
                "provider": last_provider,
                "model": last_model,
                "prompt_tokens": prompt_total,
                "cached_tokens": cached_total,
                "completion_tokens": completion_total,
            }
        try:
            total_cny += max(0.0, float(attempt["cost_estimate_cny"]))
        except (TypeError, ValueError):
            return {
                "disposition": "unknown",
                "actual_micro_cny": None,
                "provider": last_provider,
                "model": last_model,
                "prompt_tokens": prompt_total,
                "cached_tokens": cached_total,
                "completion_tokens": completion_total,
            }
        usage = attempt.get("usage") if isinstance(attempt.get("usage"), Mapping) else {}
        cost_basis = attempt.get("cost_basis") if isinstance(attempt.get("cost_basis"), Mapping) else {}
        prompt_total += int(cost_basis.get("prompt_tokens") or usage.get("prompt_tokens") or usage.get("input_tokens") or 0)
        cached_total += int(cost_basis.get("assumed_cached_input_tokens") or cost_basis.get("cached_input_tokens") or 0)
        completion_total += int(cost_basis.get("completion_tokens") or usage.get("completion_tokens") or usage.get("output_tokens") or 0)
    return {
        "disposition": "settled",
        "actual_micro_cny": max(0, int(round(total_cny * MICRO_CNY))),
        "provider": last_provider,
        "model": last_model,
        "prompt_tokens": prompt_total,
        "cached_tokens": cached_total,
        "completion_tokens": completion_total,
    }


def extract_execution_settlement(
    *,
    response_data: Any = None,
    http_response: Any = None,
    error: BaseException | None = None,
    is_test_caller: bool = False,
    payload: Any = None,
    response_text: str = "",
    now: datetime | None = None,
) -> dict[str, Any]:
    """Determine settlement disposition following the Fail-Closed three-case protocol.

    Production gateway calls NEVER fall back to character estimation when
    ``execution_metadata`` is absent; only explicitly injected test callers may.
    """
    resp = http_response
    if resp is None and error is not None:
        resp = getattr(error, "response", None)

    header_disposition = ""
    if resp is not None and getattr(resp, "headers", None) is not None:
        header_disposition = str(resp.headers.get(BUDGET_DISPOSITION_HEADER) or "").strip().lower()

    body = response_data
    if body is None and resp is not None:
        try:
            parsed = resp.json()
            if isinstance(parsed, Mapping):
                body = parsed
        except Exception:
            body = None

    metadata = body.get("execution_metadata") if isinstance(body, Mapping) else None
    if isinstance(metadata, Mapping):
        if "execution_state" not in metadata and isinstance(body, Mapping) and isinstance(body.get("execution_state"), Mapping):
            metadata = {**metadata, "execution_state": body["execution_state"]}
        parsed_attempts = _parse_attempts_settlement(metadata)
        if parsed_attempts is not None:
            return parsed_attempts

    if header_disposition == "rejected":
        return {
            "disposition": "released",
            "actual_micro_cny": 0,
            "provider": "",
            "model": "",
            "prompt_tokens": 0,
            "cached_tokens": 0,
            "completion_tokens": 0,
        }

    # Explicit non-gateway test callers (e.g. StubCaller in unit tests)
    if is_test_caller:
        if error is not None:
            status_code = getattr(error, "status_code", None)
            if status_code is None and resp is not None:
                status_code = getattr(resp, "status_code", None)
            if status_code in {400, 401, 403, 404, 422, 429, 503}:
                return {
                    "disposition": "released",
                    "actual_micro_cny": 0,
                    "provider": "synthetic",
                    "model": "synthetic",
                    "prompt_tokens": 0,
                    "cached_tokens": 0,
                    "completion_tokens": 0,
                }
            return {
                "disposition": "unknown",
                "actual_micro_cny": None,
                "provider": "synthetic",
                "model": "synthetic",
                "prompt_tokens": 0,
                "cached_tokens": 0,
                "completion_tokens": 0,
            }
        est_micro = estimate_synthetic_cost_micro_cny(payload, response_text, now=now)
        return {
            "disposition": "settled",
            "actual_micro_cny": est_micro,
            "provider": "synthetic",
            "model": "synthetic",
            "prompt_tokens": 0,
            "cached_tokens": 0,
            "completion_tokens": 0,
        }

    # Production Fail-Closed: missing metadata / timeout / disconnect keeps full reservation.
    return {
        "disposition": "unknown",
        "actual_micro_cny": None,
        "provider": "",
        "model": "",
        "prompt_tokens": 0,
        "cached_tokens": 0,
        "completion_tokens": 0,
    }


def cost_overview_today(conn: Any, *, now: datetime | None = None) -> dict[str, Any]:
    """Structured cost summary for admin overview & diagnostics."""
    snap = pool_budget_snapshot(conn, now=now)
    pools = snap["pools"]
    return {
        "budget_date": snap["budget_date"],
        "cost_today_cny": round(snap["used_micro_cny"] / MICRO_CNY, 4),
        "cost_reserved_cny": round(snap["reserved_micro_cny"] / MICRO_CNY, 4),
        "cost_occupied_cny": round(snap["occupied_micro_cny"] / MICRO_CNY, 4),
        "daily_cost_cap_cny": round(snap["cap_micro_cny"] / MICRO_CNY, 4),
        "soft_cost_cap_cny": round(snap["soft_cap_micro_cny"] / MICRO_CNY, 4),
        "unknown_settlements": snap["unknown_settlements"],
        "pools": {
            name: {
                "used_cny": round(info["used_micro"] / MICRO_CNY, 4),
                "reserved_cny": round(info["reserved_micro"] / MICRO_CNY, 4),
                "used_calls": int(info["used_calls"]),
                "call_ceiling": int(info["call_ceiling"]),
                "money_ceiling_cny": round(info["money_ceiling"] / MICRO_CNY, 4),
                **(
                    {
                        "pacing_fraction": info["pacing_fraction"],
                        "pacing_allowed_calls": info["pacing_allowed_calls"],
                        "pacing_allowed_cny": round(info["pacing_allowed_micro"] / MICRO_CNY, 4),
                    }
                    if name == "proactive" and info.get("pacing_enabled")
                    else {}
                ),
            }
            for name, info in pools.items()
        },
    }
