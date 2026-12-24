"""ClassEcho device credentials are deliberately unusable as Web or miniapp tokens."""

import base64
import hashlib
import io
import json
import os
import secrets
import sqlite3
import time
from contextlib import contextmanager
from uuid import uuid4

from fastapi import HTTPException

from ..db.connection import get_db_connection
from . import wechat_mp_service as mp
from .account_credentials_service import lock_actor_authorization_transition
from .student_auth_service import get_student_auth_record_for_password_login
from .teacher_identity_service import teacher_login_candidates


def enabled(feature):
    return os.getenv("CLASSECHO_" + feature, "").strip().lower() in {"1", "true", "yes"}


def split_teacher():
    return enabled("ENABLED") and enabled("TEACHER_REMOTE") and permitted("MULTI_SURFACE")


def permitted(feature):
    # Sub-switches can only narrow an already enabled parent capability.
    return "CLASSECHO_" + feature not in os.environ or enabled(feature)


def in_cohort(role, offering=None):
    roles = os.getenv("CLASSECHO_COMPANION_ROLES")
    if roles is not None:
        selected = {item.strip() for item in roles.split(",")}
        if not selected <= {"teacher", "student"} or role not in selected:
            return False
    ids = os.getenv("CLASSECHO_COMPANION_OFFERINGS")
    if ids is not None and offering is not None:
        selected = {item.strip() for item in ids.split(",")}
        if str(offering) not in selected or not all(
            value.isascii() and value.isdigit() and not value.startswith("0") for value in selected
        ):
            return False
    return True


def now():
    return int(time.time())


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def mark_shared_web(conn, device, web_digest):
    # Only a verified handshake can identify a shared machine. No fingerprinting.
    if device["role"] == "teacher" and device["public_device"]:
        # Carry over an older installation's one-per-teacher marker before replacing it.
        conn.execute("""INSERT INTO ce_teacher_boundaries(actor,web_digest,expires)
                        SELECT actor,web_digest,? FROM ce_shared_teacher_web WHERE actor=?
                        ON CONFLICT(actor,web_digest) DO NOTHING""",(now()+30*86400,device["actor"]))
        # Retain each verified public browser independently, including parallel station logins.
        conn.execute("""INSERT INTO ce_teacher_boundaries(actor,web_digest,expires) VALUES(?,?,?)
                     ON CONFLICT(actor,web_digest) DO UPDATE SET expires=excluded.expires""",
                     (device["actor"],web_digest,now()+30*86400))
        conn.execute("DELETE FROM ce_review_proofs WHERE web_digest=?", (web_digest,))
        conn.execute(
            """INSERT INTO ce_shared_teacher_web(actor,web_digest) VALUES(?,?)
            ON CONFLICT(actor) DO UPDATE SET web_digest=excluded.web_digest""",
            (device["actor"], web_digest),
        )


def shared_teacher_web(conn, actor, web_digest):
    return bool(conn.execute("""SELECT 1 FROM ce_teacher_boundaries WHERE actor=? AND web_digest=?
        UNION ALL SELECT 1 FROM ce_station_links WHERE role='teacher' AND actor=? AND web_digest=?
        UNION ALL SELECT 1 FROM ce_shared_teacher_web WHERE actor=? AND web_digest=? LIMIT 1""",
        (actor,web_digest)*3).fetchone())


def require_personal_web(conn, actor, web_digest):
    if shared_teacher_web(conn,actor,web_digest):
        raise HTTPException(403, "已关联公共电脑，请在个人设备重新登录或确认查看")


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def lock(conn, shared=False):
    if isinstance(conn, sqlite3.Connection):
        return ""
    return " FOR SHARE" if shared else " FOR UPDATE"


@contextmanager
def transaction(write=True):
    with get_db_connection() as conn:
        if isinstance(conn, sqlite3.Connection) and not conn.in_transaction:
            conn.execute("BEGIN IMMEDIATE" if write else "BEGIN")
        yield conn


def limit(conn, name, key, maximum, seconds=60):
    stamp = now()
    bucket = digest(canonical([name, key, stamp // seconds]))
    until_ts = (stamp // seconds + 1) * seconds
    row = conn.execute(
        """INSERT INTO ce_limits(bucket,attempts,until_ts) VALUES (?,1,?)
        ON CONFLICT(bucket) DO UPDATE SET attempts=ce_limits.attempts+1 RETURNING attempts""",
        (bucket, until_ts),
    ).fetchone()
    if row["attempts"] > maximum:
        raise HTTPException(
            429, "操作频繁，请稍后再试", headers={"Retry-After": str(until_ts - stamp)}
        )
    if secrets.randbelow(32) == 0:
        conn.execute("DELETE FROM ce_limits WHERE until_ts<?", (stamp - 60,))
        conn.execute("DELETE FROM ce_challenges WHERE expires<?", (stamp - 600,))


def active_account(conn, role, actor):
    # Read the credential and profile in the same snapshot. Do not cache either.
    from .account_control_service import student_is_ai_controlled
    from .student_lifecycle_service import is_active_student_status

    if role == "student":
        row = conn.execute("""SELECT s.*, c.name AS ce_class_name FROM students s
                              JOIN classes c ON c.id=s.class_id WHERE s.id=?""", (actor,)).fetchone()
        if not row or row["password_reset_required"]:
            raise HTTPException(403, "请先在平台核验账号")
        if not is_active_student_status(row["enrollment_status"]) or student_is_ai_controlled(conn, row):
            raise HTTPException(403, "账号暂不可用")
        user = {k: row[k] for k in ("id", "name", "student_id_number", "school_code", "department")}
        user["class_name"] = row["ce_class_name"]
    elif role == "teacher":
        row = conn.execute("""SELECT id,name,email,hashed_password FROM teachers
                            WHERE id=? AND COALESCE(is_active,1)=1""", (actor,)).fetchone()
        if not row:
            raise HTTPException(403, "账号暂不可用")
        user = {k: row[k] for k in ("id", "name", "email")}
    else:
        raise HTTPException(403, "账号类型不支持")
    if not row["hashed_password"]:
        raise HTTPException(403, "账号暂不可用，请先在平台设置密码")
    return {**user, "role": role}, digest(row["hashed_password"])


def validate(conn, d, *, checked=None):
    # An action may already hold the account lock and a fresh, verified Web session
    # in this transaction. Never carry the check across requests.
    if checked is None:
        user, stamp = active_account(conn, d["role"], d["actor"])
    else:
        if (d["role"], d["actor"]) != (checked["role"], checked["actor"]):
            raise HTTPException(403, "网页与课声身份不一致")
        user, stamp = checked["user"], checked["stamp"]
    if str(d["stamp"]).startswith("web1:"):
        # A pre-M2 server also rejects these grants through its password-stamp check.
        from .classecho_actions import validate_grant
        validate_grant(conn, d, user, checked=checked)
        stamp = "web1:" + stamp
    if stamp != d["stamp"]:
        raise HTTPException(401, "账号已变更，请重新登录")
    if (
        d["binding_id"] is not None
        and not conn.execute(
            """SELECT id FROM wechat_bindings WHERE id=? AND bound_at=? AND status='active'
           AND user_role=? AND user_pk=?"""
            + lock(conn, True),
            (d["binding_id"], d["bound_at"], d["role"], d["actor"]),
        ).fetchone()
    ):
        raise HTTPException(401, "微信绑定已改变")
    return user


def bearer(conn, token, *, write=False, end_receipt=None, checked=None):
    row = conn.execute(
        "SELECT * FROM ce_devices WHERE digest=?" + (lock(conn) if write else ""),
        (digest(token),),
    ).fetchone()
    if not row or row["revoked"] is not None or row["expires"] <= now():
        raise HTTPException(401, "设备已退出，请重新登录")
    device = dict(row)
    device["user"] = validate(conn, device, checked=checked)
    if (
        device["bound_run"]
        and device["bound_run"] != end_receipt
        and not conn.execute(
            "SELECT 1 FROM ce_runs WHERE run_id=? AND status<>'ended' AND expires>?",
            (device["bound_run"], now()),
        ).fetchone()
    ):
        raise HTTPException(401, "公共设备场次已结束")
    return device


def issue(conn, actor, label, public, *, handoff=None):
    user = validate(conn, actor, checked=handoff)
    token = "ce1_" + secrets.token_urlsafe(32)
    stamp = now()
    expires = device_expiry(stamp, public)
    device_id = uuid4().hex
    conn.execute(
        """INSERT INTO ce_devices
        (device_id,digest,label,role,actor,stamp,binding_id,bound_at,created,expires,public_device)
        VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
        (
            device_id,
            digest(token),
            label,
            user["role"],
            user["id"],
            "web1:" + actor["stamp"] if handoff else actor["stamp"],
            actor["binding_id"],
            actor["bound_at"],
            stamp,
            handoff["deadline"] if handoff else expires,
            int(public),
        ),
    )
    return {
        "device_id": device_id,
        "owner_key": digest(canonical(["classecho-v1", user["role"], user["id"]])),
        "token": token,
        "expires": expires,
        "name": user["name"],
        "role": user["role"],
        "public_device": public,
    }


def device_expiry(created, public):
    return created + (4 if public else 12) * 3600


def mobile(conn, token):
    session = mp.resolve_mp_session(conn, token) if token else None
    if not session or not session.get("openid"):
        raise HTTPException(401, "请用已绑定的小程序登录")
    b = mp.find_active_binding(conn, session["openid"])
    if not b or (b["user_role"], b["user_pk"]) != (
        session["user_role"],
        session["user_pk"],
    ):
        raise HTTPException(401, "绑定失效")
    if not mp.load_mp_user(conn, session):
        raise HTTPException(401, "账号已停用")
    return {
        "role": b["user_role"],
        "actor": b["user_pk"],
        "binding_id": b["id"],
        "bound_at": b["bound_at"],
    }


def candidate(conn, role, identifier):
    if role == "teacher":
        rows = teacher_login_candidates(conn, identifier)
        row = rows[0] if len(rows) == 1 else None
    else:
        try:
            row, _ = get_student_auth_record_for_password_login(conn, identifier)
        except ValueError:
            row = None
    if not row or not row["hashed_password"]:
        raise HTTPException(403, "账号或密码有误，请使用邮箱或学号")
    return {
        "role": role,
        "actor": row["id"],
        "binding_id": None,
        "bound_at": None,
        "stamp": digest(row["hashed_password"]),
    }, row["hashed_password"]


def start(label, ip):
    import qrcode

    ticket = secrets.token_urlsafe(24)
    proof = secrets.token_urlsafe(32)
    pin = f"{secrets.randbelow(1000000):06d}"
    stamp = now()
    with transaction() as conn:
        limit(conn, "challenge", ip, 350)
        conn.execute(
            """INSERT INTO ce_challenges(ticket,proof,pin,label,state,created,expires)
            VALUES (?,?,?,?,'waiting',?,?)""",
            (
                digest(ticket),
                digest(proof),
                digest(ticket + pin),
                label,
                stamp,
                stamp + 90,
            ),
        )
    buf = io.BytesIO()
    qrcode.make("classecho:v1:" + ticket, box_size=6).save(buf, format="PNG")
    return {
        "ticket": ticket,
        "proof": proof,
        "pin": pin,
        "qr_png": base64.b64encode(buf.getvalue()).decode(),
        "expires": stamp + 90,
        "interval": 3,
    }


def challenge(conn, ticket, *, writing):
    row = conn.execute(
        "SELECT * FROM ce_challenges WHERE ticket=?" + (lock(conn) if writing else ""),
        (digest(ticket),),
    ).fetchone()
    if not row or row["expires"] <= now() or row["state"] in {"used", "cancelled"}:
        raise HTTPException(410, "二维码已失效")
    return row


def inspect_mobile(conn, token, ticket):
    identity = mobile(conn, token)
    row = challenge(conn, ticket, writing=False)
    user, stamp = active_account(conn, identity["role"], identity["actor"])
    identity["stamp"] = stamp
    if row["state"] != "waiting":
        raise HTTPException(409, "已处理")
    return identity, {
        "label": row["label"],
        "role": identity["role"],
        "name": user["name"],
        "expires": row["expires"],
        "created": row["created"],
        "public_device": True,
    }


def confirm(token, request, identity):
    with transaction() as conn:
        lock_actor_authorization_transition(
            conn, role=identity["role"], user_id=identity["actor"]
        )
        fresh, _ = inspect_mobile(conn, token, request.ticket)
        if fresh != identity:
            raise HTTPException(409, "绑定已改变")
        validate(conn, identity)
        row = challenge(conn, request.ticket, writing=True)
        if row["state"] != "waiting":
            raise HTTPException(409, "已处理")
        if not request.allow:
            conn.execute(
                "UPDATE ce_challenges SET state='cancelled' WHERE ticket=?",
                (row["ticket"],),
            )
            return {"approved": False}
        if secrets.compare_digest(row["pin"], digest(request.ticket + request.pin)):
            conn.execute(
                """UPDATE ce_challenges SET state='approved',role=?,actor=?,stamp=?,binding_id=?,bound_at=?
                WHERE ticket=?""",
                (
                    identity["role"],
                    identity["actor"],
                    identity["stamp"],
                    identity["binding_id"],
                    identity["bound_at"],
                    row["ticket"],
                ),
            )
            return {"approved": True}
        conn.execute(
            """UPDATE ce_challenges SET attempts=attempts+1,
            state=CASE WHEN attempts>=2 THEN 'cancelled' ELSE state END WHERE ticket=?""",
            (row["ticket"],),
        )
    raise HTTPException(403, "核对码有误")


def redeem(conn, request, cancel=False):
    row = challenge(conn, request.ticket, writing=False)
    if not secrets.compare_digest(row["proof"], digest(request.proof)):
        raise HTTPException(403, "请在原设备操作")
    if row["state"] == "waiting" and not cancel:
        return {"state": "waiting"}
    if not cancel:
        lock_actor_authorization_transition(
            conn, role=row["role"], user_id=row["actor"]
        )
    row = challenge(conn, request.ticket, writing=True)
    if cancel:
        conn.execute(
            "UPDATE ce_challenges SET state='cancelled' WHERE ticket=?",
            (row["ticket"],),
        )
        return {"state": "cancelled"}
    changed = conn.execute(
        "UPDATE ce_challenges SET state='used' WHERE ticket=? AND state='approved' AND expires>?",
        (row["ticket"], now()),
    )
    if changed.rowcount != 1:
        raise HTTPException(410, "二维码已失效")
    return {"state": "issued", **issue(conn, row, row["label"], True)}


def devices(conn, owner):
    return [
        dict(row)
        for row in conn.execute(
            """SELECT d.device_id,d.label,d.created,d.expires,d.public_device
        FROM ce_devices d WHERE d.role=? AND d.actor=? AND d.expires>? AND d.revoked IS NULL
        AND (d.stamp NOT LIKE 'web1:%' OR EXISTS(SELECT 1 FROM ce_handoffs h
            WHERE h.issued_device=d.device_id AND h.state='done'))
        AND (d.binding_id IS NULL OR EXISTS(SELECT 1 FROM wechat_bindings b WHERE b.id=d.binding_id
        AND b.status='active' AND b.bound_at=d.bound_at AND b.user_role=d.role AND b.user_pk=d.actor))
        AND (d.bound_run IS NULL OR EXISTS(SELECT 1 FROM ce_runs r WHERE r.run_id=d.bound_run
        AND r.status<>'ended' AND r.expires>?)) ORDER BY d.created DESC LIMIT 100""",
            (owner["role"], owner["actor"], now(), now()),
        ).fetchall()
    ]


def revoke(conn, owner, device_id):
    conn.execute(
        "UPDATE ce_devices SET revoked=? WHERE role=? AND actor=? AND device_id=? AND revoked IS NULL",
        (now(), owner["role"], owner["actor"], device_id),
    )
    if owner["role"]=="teacher" and conn.execute(
        "SELECT 1 FROM ce_devices WHERE device_id=? AND actor=? AND role='teacher' AND revoked IS NOT NULL",
        (device_id,owner["actor"])).fetchone():
        from . import classecho_quiz_store
        classecho_quiz_store.invalidate(conn,device=device_id)
        from . import classecho_remote
        classecho_remote.invalidate(conn,device=device_id)
        if split_teacher():
            from . import classecho_station
            link=conn.execute("SELECT actor,role,web_digest FROM ce_station_links WHERE device_id=? AND actor=? AND role='teacher'",
                              (device_id,owner["actor"])).fetchone()
            if link:
                classecho_station.end_web(conn,link)
    return {"revoked": True}
