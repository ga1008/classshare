import sqlite3
from contextlib import nullcontext

from .connection import get_db_connection
from .repair import (
    _is_user_sessions_storage_issue,
    _normalize_session_row,
    _run_user_session_operation,
    _utcnow_iso,
    repair_user_sessions_storage,
)


def _end_classroom_grants(conn, user_id, role, new_session=None):
    """Only the public devices issued from the superseded browser session."""
    from ..services import classecho_identity as auth
    from ..services.account_control_service import table_exists

    if str(user_id).isdecimal() and role and table_exists(conn, "ce_station_links"):
        conn.execute("UPDATE ce_devices SET revoked=? WHERE revoked IS NULL AND device_id IN "
                     "(SELECT device_id FROM ce_station_links WHERE role=? AND actor=? AND expires>? AND web_digest<>?)",
                     (auth.now(), role, int(user_id), auth.now(), auth.digest(str(new_session)) if new_session else ""))
    if not auth.enabled("COMPANION_ACTIONS") or not str(user_id).isdecimal() or not table_exists(conn, "ce_handoffs"):
        return
    clauses = ["actor=?", "issued_device IS NOT NULL", "issued>=?"]
    args = [int(user_id), auth.now()-14400]
    if role:
        clauses.append("role=?")
        args.append(role)
    if new_session:
        clauses.append("web_digest<>?")
        args.append(auth.digest(str(new_session)))
    conn.execute("UPDATE ce_devices SET revoked=? WHERE revoked IS NULL AND device_id IN "
                 "(SELECT issued_device FROM ce_handoffs WHERE " + " AND ".join(clauses) + ")",
                 (auth.now(), *args))


def _end_teacher_grants(c, actor, sid):
    from ..services import classecho_identity as auth
    from ..services.account_control_service import table_exists
    for table, column in (("ce_station_links", "device_id"), ("ce_handoffs", "issued_device")):
        if table_exists(c, table):
            c.execute(f"""UPDATE ce_devices SET revoked=? WHERE revoked IS NULL AND device_id IN
                      (SELECT {column} FROM {table} WHERE role='teacher' AND actor=? AND web_digest=?)""",
                      (auth.now(), int(actor), auth.digest(sid)))
    if table_exists(c, "ce_review_proofs"):
        c.execute("DELETE FROM ce_review_proofs WHERE web_digest=?", (auth.digest(sid),))
    if table_exists(c, "ce_remote_pairs"):
        c.execute("""UPDATE ce_remote_pairs SET state='revoked',proof=NULL,slot='',near_host='',
                    revision=revision+1,revoked=? WHERE teacher=? AND state<>'revoked' AND
                    (web_digest=? OR EXISTS (SELECT 1 FROM ce_devices d WHERE d.device_id=ce_remote_pairs.host
                    AND d.revoked IS NOT NULL))""", (auth.now(), int(actor), auth.digest(sid)))


def end_teacher_browser(c, key, actor, sid):
    changed = c.execute("""DELETE FROM user_sessions WHERE session_user_key=? AND role='teacher'
                       AND user_id=? AND session_id=?""", (key, str(actor), sid))
    if changed.rowcount:
        _end_teacher_grants(c, actor, sid)
        from ..services import classecho_identity as auth
        from ..services.account_control_service import table_exists
        if table_exists(c, "ce_remote_pairs"):
            c.execute("""UPDATE ce_remote_pairs SET state='revoked',proof=NULL,slot='',near_host='',
                         revision=revision+1,revoked=? WHERE teacher=? AND state<>'revoked' AND web_digest LIKE ?""",
                      (auth.now(), int(actor), "phone:%:" + auth.digest(sid) + ":%"))


def save_user_session(
    *,
    session_user_key: str,
    session_id: str,
    user_id: str,
    role: str | None = None,
    name: str | None = None,
    ip: str | None = None,
    last_login: str | None = None,
    expires_at: str,
    conn=None,
) -> dict:
    normalized_user_key = str(session_user_key or "").strip()
    if not normalized_user_key:
        raise ValueError("session_user_key is required")

    def _save() -> dict:
        timestamp = _utcnow_iso()
        with (nullcontext(conn) if conn is not None else get_db_connection()) as active_conn:
            from ..services import classecho_identity as auth
            if role == "teacher" and str(user_id).isdecimal() and auth.split_teacher():
                old = active_conn.execute("SELECT session_id FROM user_sessions WHERE session_user_key=?",
                                          (normalized_user_key,)).fetchone()
                if old and old["session_id"] != session_id:
                    _end_teacher_grants(active_conn, user_id, old["session_id"])
            else:
                _end_classroom_grants(active_conn, user_id, role, session_id)
            active_conn.execute(
                """
                INSERT INTO user_sessions (
                    session_user_key,
                    session_id,
                    user_id,
                    role,
                    name,
                    ip,
                    last_login,
                    expires_at,
                    updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(session_user_key) DO UPDATE SET
                    session_id = excluded.session_id,
                    user_id = excluded.user_id,
                    role = excluded.role,
                    name = excluded.name,
                    ip = excluded.ip,
                    last_login = excluded.last_login,
                    expires_at = excluded.expires_at,
                    updated_at = excluded.updated_at
                """,
                (
                    normalized_user_key,
                    str(session_id or "").strip(),
                    str(user_id or "").strip(),
                    str(role or "").strip(),
                    str(name or "").strip(),
                    str(ip or "").strip(),
                    str(last_login or "").strip(),
                    str(expires_at or "").strip(),
                    timestamp,
                ),
            )
            row = active_conn.execute(
                """
                SELECT session_user_key, session_id, user_id, role, name, ip, last_login, expires_at, updated_at
                FROM user_sessions
                WHERE session_user_key = ?
                LIMIT 1
                """,
                (normalized_user_key,),
            ).fetchone()
            if conn is None:
                active_conn.commit()
        return _normalize_session_row(row) or {}

    return _run_user_session_operation(_save)

def get_user_session(session_user_key: str, *, conn=None) -> dict | None:
    normalized_user_key = str(session_user_key or "").strip()
    if not normalized_user_key:
        return None

    def _get() -> dict | None:
        now_iso = _utcnow_iso()
        with (nullcontext(conn) if conn is not None else get_db_connection()) as active_conn:
            row = active_conn.execute(
                """
                SELECT session_user_key, session_id, user_id, role, name, ip, last_login, expires_at, updated_at
                FROM user_sessions
                WHERE session_user_key = ?
                LIMIT 1
                """,
                (normalized_user_key,),
            ).fetchone()
            if row is None:
                return None

            expires_at = str(row["expires_at"] or "")
            if expires_at and expires_at <= now_iso:
                active_conn.execute(
                    "DELETE FROM user_sessions WHERE session_user_key = ? AND session_id = ? AND expires_at = ?",
                    (normalized_user_key, row["session_id"], expires_at),
                )
                if conn is None:
                    active_conn.commit()
                return None

        return _normalize_session_row(row)

    return _run_user_session_operation(_get)

def list_user_sessions() -> dict[str, dict]:
    def _list() -> dict[str, dict]:
        now_iso = _utcnow_iso()
        sessions: dict[str, dict] = {}
        with get_db_connection() as conn:
            conn.execute(
                "DELETE FROM user_sessions WHERE expires_at <= ?",
                (now_iso,),
            )
            rows = conn.execute(
                """
                SELECT session_user_key, session_id, user_id, role, name, ip, last_login, expires_at, updated_at
                FROM user_sessions
                ORDER BY updated_at DESC, session_user_key ASC
                """
            ).fetchall()
            conn.commit()

        for row in rows:
            normalized_row = _normalize_session_row(row)
            if not normalized_row:
                continue
            sessions[normalized_row["session_user_key"]] = {
                "session_id": normalized_row["session_id"],
                "ip": normalized_row["ip"],
                "last_login": normalized_row["last_login"],
                "user_id": normalized_row["user_id"],
                "role": normalized_row["role"],
                "name": normalized_row["name"],
                "expires_at": normalized_row["expires_at"],
                "updated_at": normalized_row["updated_at"],
            }
        return sessions

    return _run_user_session_operation(_list)

def list_user_session_roles(user_id: str) -> list[str]:
    normalized_user_id = str(user_id or "").strip()
    if not normalized_user_id:
        return []

    def _list_roles() -> list[str]:
        now_iso = _utcnow_iso()
        with get_db_connection() as conn:
            rows = conn.execute(
                """
                SELECT DISTINCT role
                FROM user_sessions
                WHERE user_id = ?
                  AND expires_at > ?
                ORDER BY role ASC
                """,
                (normalized_user_id, now_iso),
            ).fetchall()
        return [
            str(row["role"] or "").strip().lower()
            for row in rows
            if str(row["role"] or "").strip()
        ]

    return _run_user_session_operation(_list_roles)

def delete_user_sessions(
    user_id: str,
    role: str | None = None,
    *,
    conn: sqlite3.Connection | None = None,
) -> int:
    normalized_user_id = str(user_id or "").strip()
    normalized_role = str(role or "").strip().lower()
    if not normalized_user_id:
        return 0

    owns_connection = conn is None
    active_conn = conn or get_db_connection()

    def _delete(active_connection: sqlite3.Connection) -> int:
        _end_classroom_grants(active_connection, normalized_user_id, normalized_role)
        if normalized_user_id.isdecimal() and normalized_role in (None, "", "teacher"):
            from ..services.account_control_service import table_exists
            if table_exists(active_connection, "ce_remote_pairs"):
                active_connection.execute("""UPDATE ce_remote_pairs SET state='revoked',proof=NULL,slot='',
                       near_host='',revision=revision+1 WHERE teacher=? AND state<>'revoked'""", (int(normalized_user_id),))
        if normalized_role:
            cursor = active_connection.execute(
                "DELETE FROM user_sessions WHERE user_id = ? AND role = ?",
                (normalized_user_id, normalized_role),
            )
        else:
            cursor = active_connection.execute(
                "DELETE FROM user_sessions WHERE user_id = ?",
                (normalized_user_id,),
            )
        return int(cursor.rowcount or 0)

    try:
        try:
            removed_count = _delete(active_conn)
        except sqlite3.DatabaseError as exc:
            if not _is_user_sessions_storage_issue(exc):
                raise
            print(f"[SESSION] Failed to delete user_sessions; repairing and retrying once: {exc}")
            repair_user_sessions_storage(active_conn, force=True)
            removed_count = _delete(active_conn)
        if owns_connection:
            active_conn.commit()
        return removed_count
    except Exception:
        if owns_connection:
            try:
                active_conn.rollback()
            except Exception:
                pass
        raise
    finally:
        if owns_connection:
            active_conn.close()
