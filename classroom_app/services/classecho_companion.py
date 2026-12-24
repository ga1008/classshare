"""One-document, one-lesson handoff. Neither credential crosses the local bridge."""
import os
import re
import secrets
from datetime import datetime, timezone

from fastapi import HTTPException

from .. import dependencies
from . import classecho_identity as auth
from . import classecho_runs as runs
from .account_credentials_service import lock_actor_authorization_transition
from .trusted_network_service import require_same_origin

ORIGIN = "https://guardianangel.net.cn"
CAPABILITIES = {"min": 1, "max": 1, "min_client": 1, "locate": True}


def browser_channel(request):
    """The local ID is for legacy M1–M6 pilots only. Never guess a second store ID."""
    edge = os.environ.get("CLASSECHO_EDGE_EXTENSION_ID")
    chrome = os.environ.get("CLASSECHO_CHROME_EXTENSION_ID")
    # Presentation hint only. All station and companion requests still require their usual credentials.
    if "ClassEchoStation/1." in request.headers.get("user-agent", "") or (edge is None and chrome is None):
        return {"id": "ccioefcgkmdfnmjnnldgfkbichmmpacd", "store": ""}
    ua = request.headers.get("user-agent", "")
    if "Edg/" in ua:
        key, store = edge, "https://microsoftedge.microsoft.com/addons/detail/"
    elif "Chrome/" in ua:
        key, store = chrome, "https://chromewebstore.google.com/detail/"
    else:
        return None
    if not re.fullmatch("[a-p]{32}", key or ""):
        return None
    return {"id": key, "store": store + key}


def available():
    return auth.enabled("ENABLED") and auth.enabled("COMPANION_READ")


def _check():
    if not available():
        raise HTTPException(404, "定位未开放")


def _reject():
    raise HTTPException(403, "请核对两端账号、身份及课次权限")


def _device(c, token):
    # Same lock order as password changes. Check again under the account lock.
    d = c.execute("SELECT role,actor FROM ce_devices WHERE digest=? AND revoked IS NULL AND expires>?",
                  (auth.digest(token), auth.now())).fetchone()
    if not d:
        raise HTTPException(401, "请重新登录课声")
    lock_actor_authorization_transition(c, role=d["role"], user_id=d["actor"])
    return auth.bearer(c, token, write=True)


def _session(c, d, expected=None):
    key = dependencies.build_session_user_key(d["actor"], d["role"])
    keys = [key]
    if d["role"] == "teacher" and auth.split_teacher():
        if "device_id" in d.keys():
            link = c.execute("SELECT web_digest FROM ce_station_links WHERE device_id=? AND actor=? AND role='teacher'",
                             (d["device_id"], d["actor"])).fetchone()
            if link:
                if expected and link["web_digest"] != expected:
                    _reject()
                expected = link["web_digest"]
        if expected:
            keys.append(dependencies.classroom_session_key(d["actor"]))
    for candidate in keys:
        row = c.execute(
            """SELECT session_id, expires_at FROM user_sessions
               WHERE session_user_key=? AND user_id=? AND role=?""" + auth.lock(c, True),
            (candidate, str(d["actor"]), d["role"]),
        ).fetchone()
        if row and row["session_id"] and str(row["expires_at"]) > datetime.now(timezone.utc).isoformat():
            digest = auth.digest(row["session_id"])
            if not expected or expected == digest:
                return digest
    _reject()


def _match(c, body, approved):
    # Conditional write is also the row lock. Failed identity/scope checks roll
    # the whole transaction back, including the transition or consumption.
    verb = "DELETE FROM ce_locators" if approved else "UPDATE ce_locators SET approved=1"
    row = c.execute(
        verb + """ WHERE ticket=? AND channel=? AND offering=?
           AND lesson=? AND expires>? AND approved=? RETURNING *""",
        (auth.digest(body.ticket), auth.digest(body.channel), body.offering,
         body.lesson, auth.now(), int(approved)),
    ).fetchone()
    if not row:
        raise HTTPException(410, "本次连接已失效，请重新定位")
    return row


def _target(c, d, body):
    if not auth.in_cohort(d["role"], body.offering):
        _reject()
    row = runs._scope(c, d, body.offering, body.lesson, project=True)
    if not row or not row["session_date"] or int(row["order_index"] or 0) < 1:
        _reject()
    if d["bound_run"] and row["run_id"] != d["bound_run"]:
        _reject()
    return dict(row)


def prepare(token, body):
    _check()
    with auth.transaction() as c:
        # A pending reference grants nothing, even to the machine creating it.
        # Both disclosure and redemption perform full account, scope, binding
        # and device checks. Pin station devices to the issuing browser.
        d = c.execute(
            """SELECT device_id,actor,role FROM ce_devices
               WHERE digest=? AND revoked IS NULL AND expires>?""", (auth.digest(token), auth.now())
        ).fetchone()
        if not d or not auth.in_cohort(d["role"], body.offering):
            _reject()
        web_digest = _session(c, d)
        auth.limit(c, "locate", [d["role"], d["actor"]], 12)
        c.execute("DELETE FROM ce_locators WHERE expires<=?", (auth.now(),))
        ticket = secrets.token_hex(16)
        until = auth.now() + 60
        c.execute(
            """INSERT INTO ce_locators(ticket,device_id,web_digest,channel,proof,offering,lesson,expires)
               VALUES (?,?,?,?,?,?,?,?)""",
            (auth.digest(ticket), d["device_id"], web_digest, auth.digest(body.channel),
             body.proof_digest, body.offering, body.lesson, until),
        )
        return {"ticket": ticket, "expires": until}


def web_identity(request, purpose):
    require_same_origin(request)
    if (request.headers.get("origin") != ORIGIN or request.headers.get("authorization")
            or request.headers.get("x-classecho-intent") != purpose):
        _reject()
    # Deliberately avoid get_current_user and its access observation side effect.
    web = dependencies.verify_token(request.cookies.get("access_token"))
    if not web or web.get("role") not in ("student", "teacher") or not web.get("session_id"):
        raise HTTPException(401, "请重新登录网页")
    return web


def approve(request, body):
    _check()
    web = web_identity(request, "locate-v1")
    with auth.transaction() as c:
        lock_actor_authorization_transition(c, role=web["role"], user_id=int(web["id"]))
        row = _match(c, body, False)
        device = c.execute(
            """SELECT * FROM ce_devices WHERE device_id=? AND actor=? AND role=?
               AND revoked IS NULL AND expires>?""" + auth.lock(c, True),
            (row["device_id"], int(web["id"]), web["role"], auth.now()),
        ).fetchone()
        if (not device or row["web_digest"] != auth.digest(web["session_id"])
                or row["web_digest"] != _session(c, device)):
            _reject()
        d = dict(device)
        d["user"] = auth.validate(c, d)
        _target(c, d, body)
        if row["expires"] <= auth.now():
            raise HTTPException(410, "请重新定位")
        auth.mark_shared_web(c, d, row["web_digest"])
        grant = auth.digest("locate:" + row["proof"] + body.ticket)
        return {"grant": grant, "pin": grant[:6].upper(), "role": d["role"],
                "label": d["label"], "public_device": bool(d["public_device"]), "expires": row["expires"]}


def redeem(token, body):
    _check()
    with auth.transaction() as c:
        d = _device(c, token)
        row = _match(c, body, True)
        if (d["device_id"] != row["device_id"] or _session(c, d) != row["web_digest"]
                or not secrets.compare_digest(auth.digest(body.proof), row["proof"])):
            _reject()
        target = _target(c, d, body)
        if row["expires"] <= auth.now():
            raise HTTPException(410, "请重新定位")
        return {**{k: target[k] for k in ("session_date","order_index","course","class_name","run_id")},
                "lesson": body.lesson, "offering": body.offering, "server_time": auth.now()}
