"""Trusted account control mode and human authentication channel eligibility.

The enrollment marker remains compatible with old rosters. Authentication must
also consult the persisted AI binding: a caller-provided flag never grants a
service identity or converts an AI-controlled account into a human account.
"""
from __future__ import annotations

import sqlite3
from typing import Any

from fastapi import HTTPException


def table_exists(conn: Any, name: str) -> bool:
    from ..db.connection import get_configured_db_engine
    from ..db.postgres import LanSharePostgresConnection
    # Ordinary business code can wrap connections (for transaction failure
    # handling, for example). A wrapper is not evidence of PostgreSQL.
    sqlite = isinstance(conn, sqlite3.Connection) or (
        not isinstance(conn, LanSharePostgresConnection) and get_configured_db_engine() == 'sqlite')
    if sqlite:
        row = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone()
    else:
        row = conn.execute(
            "SELECT 1 FROM information_schema.tables WHERE table_schema=current_schema() AND table_name=?",
            (name,),
        ).fetchone()
    return row is not None


def _value(row: Any, key: str, default=None):
    try:
        return row[key] if key in row.keys() else default
    except (AttributeError, TypeError):
        return default


def _read_student_control_row(conn: Any, student_id: int | str) -> tuple[Any, bool | None]:
    from ..db.postgres import LanSharePostgresConnection

    if isinstance(conn, LanSharePostgresConnection):
        # The registry can be absent in older or partial installations. Read
        # its visibility with the student, without caching it across checks.
        row = conn.execute(
            """SELECT s.*, EXISTS (
                   SELECT 1 FROM information_schema.tables
                   WHERE table_schema=current_schema() AND table_name='wanderer_agents'
               ) AS auth_registry_exists
               FROM students s WHERE s.id=? LIMIT 1""",
            (student_id,),
        ).fetchone()
        # Only reuse positive visibility. A legacy installation whose registry
        # appeared during this request still gets the canonical lookup.
        return row, True if row is not None and row["auth_registry_exists"] else None
    return conn.execute("SELECT * FROM students WHERE id=? LIMIT 1", (student_id,)).fetchone(), None


def _student_row_is_ai_controlled(conn: Any, row: Any, registry_exists: bool | None) -> bool:
    if row is None:
        return False
    if not row_allows_human_auth(row):
        return True
    student_id = _value(row, "id")
    if not student_id:
        return False
    if registry_exists is None:
        registry_exists = table_exists(conn, "wanderer_agents")
    return bool(registry_exists and conn.execute(
        "SELECT 1 FROM wanderer_agents WHERE student_id=? LIMIT 1", (int(student_id),),
    ).fetchone())


def student_is_ai_controlled(conn: Any, student: Any) -> bool:
    """Fail closed for either AI marker or binding, including legacy accounts."""
    if isinstance(student, (str, int)):
        row, registry_exists = _read_student_control_row(conn, int(student))
        return _student_row_is_ai_controlled(conn, row, registry_exists)
    return _student_row_is_ai_controlled(conn, student, None)


def _require_human_control(ai_controlled: bool) -> None:
    if ai_controlled:
        raise HTTPException(403, "此账号由 AI 专管，不允许人工登录、设密或绑定。",
                            headers={"X-Auth-Error": "ai_account_human_auth_forbidden"})


def ensure_student_human_auth(conn: Any, student: Any) -> None:
    _require_human_control(student_is_ai_controlled(conn, student))


def load_student_for_human_auth(conn: Any, student_id: int | str) -> Any:
    """Return the current student row after verifying human-account eligibility."""
    row, registry_exists = _read_student_control_row(conn, student_id)
    _require_human_control(_student_row_is_ai_controlled(conn, row, registry_exists))
    return row


def mark_student_ai_controlled(conn: Any, student_id: int) -> None:
    """Creation hook after the startup-owned account-control migration."""
    conn.execute("UPDATE students SET control_mode='ai',hashed_password=NULL,password_reset_required=0 WHERE id=?", (int(student_id),))
    from ..dependencies import invalidate_session_for_user
    invalidate_session_for_user(str(student_id), "student", conn=conn)
    for table, sql in (
        ("mp_sessions", "UPDATE mp_sessions SET revoked=1 WHERE user_role='student' AND user_pk=?"),
        ("wechat_bindings", "UPDATE wechat_bindings SET status='revoked' WHERE user_role='student' AND user_pk=?"),
    ):
        if table_exists(conn, table):
            conn.execute(sql, (int(student_id),))


def row_allows_human_auth(student: Any) -> bool:
    """Cheap precheck for a row already loaded by a trusted authentication query.

    Final credential issuance additionally verifies the live persisted binding.
    """
    return (str(_value(student, "control_mode", "human") or "human").lower() != "ai"
            and str(_value(student, "enrollment_status", "") or "").lower() != "wanderer")
