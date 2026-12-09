"""Owned migrations for durable wanderer relationships, resources and sanctions.

PostgreSQL schema changes belong to startup. SQLite fixtures may initialize
transactionally; no helper commits its caller or caches uncommitted readiness.
"""
from __future__ import annotations

from typing import Any
from . import connection as _db_connection

VERSION = "7"
ACTOR_DAY_INDEX = ("CREATE INDEX IF NOT EXISTS idx_wanderer_reservation_actor_day "
                   "ON wanderer_resource_reservations(actor_id,budget_date,resource) "
                   "WHERE state IN ('consumed','reserved')")
AGENT_COLUMNS = {
    "life_epoch": "INTEGER NOT NULL DEFAULT 1",
    "authority_version": "INTEGER NOT NULL DEFAULT 1",
    "daily_wake_limit": "INTEGER NOT NULL DEFAULT 20",
    "life_bonus_seconds": "BIGINT NOT NULL DEFAULT 0",
}
# v5→v6: ``daily_wake_limit`` became the tier-0 base of a 20→200 curve, so rows
# still sitting on the old flat default of 100 would otherwise explode to 1000
# at tier 10. Only the untouched default is rewritten; custom values stay.
WAKE_LIMIT_LEGACY_DEFAULT = 100
WAKE_LIMIT_TIER0_BASE = 20

TABLES = (
    """CREATE TABLE IF NOT EXISTS wanderer_knowledge_growth (
        entry_id BIGINT PRIMARY KEY,wanderer_id BIGINT NOT NULL,
        rewarded_chars BIGINT NOT NULL CHECK(rewarded_chars>=0),updated_at TEXT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS wanderer_gain_debt_payments (
        gain_key TEXT NOT NULL,owner_id BIGINT NOT NULL,component TEXT NOT NULL,
        gain_units BIGINT NOT NULL,paid_units BIGINT NOT NULL,life_epoch INTEGER NOT NULL,
        allocations_json TEXT NOT NULL,created_at TEXT NOT NULL,
        PRIMARY KEY(gain_key,owner_id,component))""",
    """CREATE TABLE IF NOT EXISTS wanderer_talent_awards (
        event_id TEXT NOT NULL,owner_id BIGINT NOT NULL,component TEXT NOT NULL,
        gain_units BIGINT NOT NULL,result_json TEXT NOT NULL,life_epoch INTEGER NOT NULL,
        created_at TEXT NOT NULL,PRIMARY KEY(event_id,owner_id))""",
    """CREATE TABLE IF NOT EXISTS wanderer_penalty_reversals (
        root_id TEXT PRIMARY KEY,operation_id TEXT NOT NULL UNIQUE,reason TEXT NOT NULL,
        result_json TEXT NOT NULL,created_at TEXT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS wanderer_capacity_allocations (
        actor_id BIGINT NOT NULL,resource TEXT NOT NULL,object_key TEXT NOT NULL,
        amount_units BIGINT NOT NULL,lines_json TEXT NOT NULL,updated_at TEXT NOT NULL,
        PRIMARY KEY(actor_id,resource,object_key))""",
    """CREATE TABLE IF NOT EXISTS wanderer_world_schema (key TEXT PRIMARY KEY, value TEXT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS wanderer_bonds (
        id TEXT PRIMARY KEY, pair_key TEXT NOT NULL UNIQUE,
        first_id BIGINT NOT NULL, second_id BIGINT NOT NULL,
        state TEXT NOT NULL CHECK(state IN ('active','ended','dormant')),
        version INTEGER NOT NULL DEFAULT 1, reward_granted INTEGER NOT NULL DEFAULT 0,
        first_request_id TEXT NOT NULL, last_request_id TEXT NOT NULL,
        reason TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
        CHECK(first_id < second_id))""",
    """CREATE TABLE IF NOT EXISTS wanderer_bond_requests (
        id TEXT PRIMARY KEY, pair_key TEXT NOT NULL, kind TEXT NOT NULL CHECK(kind IN ('bond','equalize')),
        proposer_id BIGINT NOT NULL, first_id BIGINT NOT NULL, second_id BIGINT NOT NULL,
        state TEXT NOT NULL CHECK(state IN ('awaiting_consent','ready','reviewing','approved','rejected','withdrawn','stale')),
        version INTEGER NOT NULL DEFAULT 1, rule_version TEXT NOT NULL,
        first_epoch INTEGER NOT NULL, second_epoch INTEGER NOT NULL,
        first_consent INTEGER NOT NULL DEFAULT 0, second_consent INTEGER NOT NULL DEFAULT 0,
        reason TEXT NOT NULL DEFAULT '', decision_reason TEXT NOT NULL DEFAULT '',
        result_json TEXT NOT NULL DEFAULT '{}', review_token TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
        CHECK(first_id < second_id))""",
    """CREATE TABLE IF NOT EXISTS wanderer_resource_usage (
        owner_id BIGINT NOT NULL, resource TEXT NOT NULL, budget_date TEXT NOT NULL,
        used_units BIGINT NOT NULL DEFAULT 0, reserved_units BIGINT NOT NULL DEFAULT 0,
        updated_at TEXT NOT NULL, PRIMARY KEY(owner_id,resource,budget_date),
        CHECK(used_units>=0 AND reserved_units>=0))""",
    """CREATE TABLE IF NOT EXISTS wanderer_resource_reservations (
        operation_id TEXT PRIMARY KEY, actor_id BIGINT NOT NULL, resource TEXT NOT NULL,
        budget_date TEXT NOT NULL, amount_units BIGINT NOT NULL, request_hash TEXT NOT NULL,
        state TEXT NOT NULL CHECK(state IN ('reserved','consumed','released')),
        lines_json TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS wanderer_life_ledger (
        source_key TEXT NOT NULL, owner_id BIGINT NOT NULL, delta_seconds BIGINT NOT NULL,
        kind TEXT NOT NULL, life_epoch INTEGER NOT NULL, detail_json TEXT NOT NULL DEFAULT '{}',
        created_at TEXT NOT NULL, PRIMARY KEY(source_key,owner_id))""",
    """CREATE TABLE IF NOT EXISTS wanderer_penalty_roots (
        id TEXT PRIMARY KEY, offender_id BIGINT NOT NULL, request_hash TEXT NOT NULL,
        reason TEXT NOT NULL, components_json TEXT NOT NULL, partners_json TEXT NOT NULL,
        result_json TEXT NOT NULL DEFAULT '{}', created_at TEXT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS wanderer_penalty_allocations (
        root_id TEXT NOT NULL, beneficiary_id BIGINT NOT NULL, component TEXT NOT NULL,
        amount_units BIGINT NOT NULL, applied_units BIGINT NOT NULL DEFAULT 0,
        detail_json TEXT NOT NULL DEFAULT '{}', created_at TEXT NOT NULL,
        PRIMARY KEY(root_id,beneficiary_id,component))""",
    """CREATE TABLE IF NOT EXISTS wanderer_penalty_debts (
        wanderer_id BIGINT NOT NULL, component TEXT NOT NULL,
        balance_units BIGINT NOT NULL DEFAULT 0, updated_at TEXT NOT NULL,
        PRIMARY KEY(wanderer_id,component), CHECK(balance_units>=0))""",
    """CREATE TABLE IF NOT EXISTS wanderer_cultivation_awards (
        event_id TEXT NOT NULL, wanderer_id BIGINT NOT NULL, kind TEXT NOT NULL,
        base_units BIGINT NOT NULL, awarded_units BIGINT NOT NULL, debt_paid_units BIGINT NOT NULL DEFAULT 0, bond_multiplier TEXT NOT NULL,
        budget_date TEXT NOT NULL, created_at TEXT NOT NULL,
        PRIMARY KEY(event_id,wanderer_id))""",
    """CREATE TABLE IF NOT EXISTS wanderer_dao_history_blocks (
        request_id TEXT NOT NULL, block_id TEXT NOT NULL, content_hash TEXT NOT NULL,
        content_json TEXT NOT NULL, summary TEXT NOT NULL DEFAULT '',
        state TEXT NOT NULL DEFAULT 'pending' CHECK(state IN ('pending','reviewed')),
        created_at TEXT NOT NULL, reviewed_at TEXT,
        PRIMARY KEY(request_id,block_id))""",
    """CREATE TABLE IF NOT EXISTS wanderer_daily_cost_ledger (
        budget_date TEXT PRIMARY KEY,
        used_micro_cny BIGINT NOT NULL DEFAULT 0 CHECK (used_micro_cny >= 0),
        reserved_micro_cny BIGINT NOT NULL DEFAULT 0 CHECK (reserved_micro_cny >= 0),
        dao_used_micro_cny BIGINT NOT NULL DEFAULT 0 CHECK (dao_used_micro_cny >= 0),
        reflection_used_micro_cny BIGINT NOT NULL DEFAULT 0 CHECK (reflection_used_micro_cny >= 0),
        interactive_used_micro_cny BIGINT NOT NULL DEFAULT 0 CHECK (interactive_used_micro_cny >= 0),
        proactive_used_micro_cny BIGINT NOT NULL DEFAULT 0 CHECK (proactive_used_micro_cny >= 0),
        unknown_settlements INTEGER NOT NULL DEFAULT 0 CHECK (unknown_settlements >= 0),
        updated_at TEXT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS wanderer_cost_reservations (
        operation_id TEXT PRIMARY KEY,
        budget_date TEXT NOT NULL,
        pool TEXT NOT NULL CHECK (pool IN ('dao','reflection','interactive','proactive')),
        wanderer_id BIGINT,
        reserved_micro_cny BIGINT NOT NULL CHECK (reserved_micro_cny >= 0),
        settled_micro_cny BIGINT NOT NULL DEFAULT 0 CHECK (settled_micro_cny >= 0),
        state TEXT NOT NULL CHECK (state IN ('reserved','settled','settled_conservative','released')),
        expires_at TEXT NOT NULL,
        provider TEXT NOT NULL DEFAULT '',
        model TEXT NOT NULL DEFAULT '',
        prompt_tokens INTEGER NOT NULL DEFAULT 0,
        cached_tokens INTEGER NOT NULL DEFAULT 0,
        completion_tokens INTEGER NOT NULL DEFAULT 0,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL)""",
    "CREATE INDEX IF NOT EXISTS idx_wanderer_cost_res_state_day ON wanderer_cost_reservations(budget_date,state,expires_at)",
    "CREATE INDEX IF NOT EXISTS idx_wanderer_bond_first ON wanderer_bonds(first_id,state)",
    "CREATE INDEX IF NOT EXISTS idx_wanderer_bond_second ON wanderer_bonds(second_id,state)",
    "CREATE INDEX IF NOT EXISTS idx_wanderer_bond_request_state ON wanderer_bond_requests(state,created_at)",
    "CREATE UNIQUE INDEX IF NOT EXISTS idx_wanderer_pending_bond_pair ON wanderer_bond_requests(pair_key,kind) WHERE state IN ('awaiting_consent','ready','reviewing')",
    "CREATE INDEX IF NOT EXISTS idx_wanderer_penalty_owner ON wanderer_penalty_allocations(beneficiary_id,component)",
    "CREATE INDEX IF NOT EXISTS idx_wanderer_cultivation_day ON wanderer_cultivation_awards(wanderer_id,kind,budget_date)",
    ACTOR_DAY_INDEX,
)


def ensure_wanderer_world_schema(conn: Any, *, allow_schema_changes: bool = False, engine: str | None = None) -> None:
    if engine is None:
        engine = "postgres" if hasattr(conn, "_raw_connection") else _db_connection.get_configured_db_engine()
    if engine == "postgres":
        present = conn.execute("SELECT to_regclass('wanderer_world_schema') AS name").fetchone()
        exists = bool(present and present["name"])
    else:
        exists = conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='wanderer_world_schema'").fetchone() is not None
    if exists:
        row = conn.execute("SELECT value FROM wanderer_world_schema WHERE key='version'").fetchone()
        if row and str(row["value"]) == VERSION:
            if allow_schema_changes:
                conn.execute(ACTOR_DAY_INDEX)
            return
    if engine == "postgres" and not allow_schema_changes:
        raise RuntimeError("wanderer world schema requires a startup migration")
    if engine == "postgres":
        conn.execute("SELECT pg_advisory_xact_lock(?)", (742819036121,))
        columns = {r["column_name"] for r in conn.execute("SELECT column_name FROM information_schema.columns WHERE table_schema=current_schema() AND table_name='wanderer_agents'").fetchall()}
    else:
        if not conn.in_transaction:
            conn.execute("BEGIN IMMEDIATE")
        columns = {r["name"] for r in conn.execute("PRAGMA table_info(wanderer_agents)").fetchall()}
    if not columns:
        raise RuntimeError("wanderer schema must be initialized before world schema")
    for name, definition in AGENT_COLUMNS.items():
        if name not in columns:
            conn.execute(f"ALTER TABLE wanderer_agents ADD COLUMN {name} {definition}")
    for statement in TABLES:
        conn.execute(statement)
    if engine == 'postgres':
        award_columns={r['column_name'] for r in conn.execute("SELECT column_name FROM information_schema.columns WHERE table_schema=current_schema() AND table_name='wanderer_cultivation_awards'").fetchall()}
    else:
        award_columns={r['name'] for r in conn.execute('PRAGMA table_info(wanderer_cultivation_awards)').fetchall()}
    if 'debt_paid_units' not in award_columns:
        conn.execute('ALTER TABLE wanderer_cultivation_awards ADD COLUMN debt_paid_units BIGINT NOT NULL DEFAULT 0')
    conn.execute("UPDATE wanderer_agents SET daily_wake_limit=? WHERE daily_wake_limit=?",
                 (WAKE_LIMIT_TIER0_BASE, WAKE_LIMIT_LEGACY_DEFAULT))
    if engine == "postgres":
        # SQLite has no ALTER COLUMN; there the seeding insert writes the base
        # explicitly instead.
        conn.execute(f"ALTER TABLE wanderer_agents ALTER COLUMN daily_wake_limit SET DEFAULT {WAKE_LIMIT_TIER0_BASE}")
    conn.execute("INSERT INTO wanderer_world_schema(key,value) VALUES('version',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (VERSION,))
