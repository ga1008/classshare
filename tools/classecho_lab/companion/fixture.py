"""Ephemeral CE lab sessions only. The caller owns and isolates the database."""
from uuid import uuid4


def web(c, actor=1, role="teacher"):
    from classroom_app import dependencies as dep
    from classroom_app.db.repair import _USER_SESSIONS_TABLE_SQL

    c.execute(_USER_SESSIONS_TABLE_SQL)
    key, sid = dep.build_session_user_key(actor, role), uuid4().hex
    c.execute("""INSERT INTO user_sessions(session_user_key,session_id,user_id,role,expires_at)
              VALUES (?,?,?,?,'2099-01-01T00:00:00+00:00')
              ON CONFLICT(session_user_key) DO UPDATE SET session_id=excluded.session_id""",
              (key, sid, str(actor), role))
    return dep.jwt.encode({"id": actor, "role": role, "session_id": sid, "session_user_key": key,
                           "exp": 4070908800}, dep.SECRET_KEY, algorithm=dep.ALGORITHM)
