"""A single, short-lived Web intent. Only a confirmed native device executes it."""
import json
import secrets
from datetime import datetime, timezone

from fastapi import HTTPException

from ..dependencies import build_session_user_key
from ..schemas import classecho as models
from . import classecho_activity as activity
from . import classecho_companion as bridge
from . import classecho_identity as auth
from . import classecho_runs as runs
from .account_credentials_service import lock_actor_authorization_transition
from .login_attendance_access_service import record_login_observation

PURPOSE = "classroom-v1"
HOST_ACTIONS = {"create", "pause", "resume", "end"}


def available():
    return bridge.available() and auth.enabled("COMPANION_ACTIONS")


def check():
    if not available():
        raise HTTPException(404, "网页操作未开放")


def allowed(action):
    if action == "logout":
        return True
    return auth.permitted("COMPANION_ENROLL" if action == "login" else "COMPANION_COMMANDS")


def deny():
    raise HTTPException(403, "授权失效，请重新核对身份和课次")


def changed():
    raise HTTPException(409, "课堂状态或授权已变化，请重新核对")


def check_web(c, web):
    actor = int(web["id"])
    role = web["role"]
    lock_actor_authorization_transition(c, role=role, user_id=actor)
    subject = {"role": role, "actor": actor}
    if bridge._session(c, subject) != auth.digest(web["session_id"]):
        deny()
    return subject


def password_hash(request):
    check()
    web = bridge.web_identity(request, PURPOSE)
    with auth.transaction() as c:
        subject = check_web(c, web)
        auth.limit(c, "web_ce_password", [subject["role"], subject["actor"]], 6, 300)
        table = "teachers" if subject["role"] == "teacher" else "students"
        row = c.execute("SELECT hashed_password FROM " + table + " WHERE id=?", (subject["actor"],)).fetchone()
        if not row or not row["hashed_password"]:
            deny()
        return web["session_id"], row["hashed_password"]


def _target(c, d, body):
    target = bridge._target(c, {**d, "bound_run": d.get("bound_run")}, body)
    action = body.action
    if not allowed(action):
        deny()
    if action in HOST_ACTIONS and d["role"] != "teacher":
        deny()
    result = {"date": str(target["session_date"]), "order": target["order_index"],
              "course": target["course"], "group": target["class_name"]}
    if action in ("login", "logout"):
        return result
    rid = target["run_id"]
    if action == "create":
        if rid:
            raise HTTPException(409, "本课已经开课，请选择加入")
        return result
    if not rid:
        raise HTTPException(409, "还没有可用场次")
    if action == "join" and d["role"] == "student" and (not target["allow_join"] or target["status"] != "live"):
        changed()
    if action in ("pause", "resume") and target["status"] != ("live" if action == "pause" else "paused"):
        changed()
    return {**result, "run_id": rid, "epoch": target["epoch"], "version": target["version"]}


def reserve(request, body, verified=None):
    check()
    web = bridge.web_identity(request, PURPOSE)
    with auth.transaction() as c:
        d = check_web(c, web)
        d["user"], stamp = auth.active_account(c, d["role"], d["actor"])
        if body.action == "login":
            if not verified or web["session_id"] != verified[0] or stamp != auth.digest(verified[1]):
                deny()
        auth.limit(c, "web_ce_action", [d["role"], d["actor"]], 30)
        target = _target(c, d, body)
        now = auth.now()
        intent = secrets.token_hex(16)
        deadline = now + 60
        if secrets.randbelow(32) == 0:
            c.execute("DELETE FROM ce_handoffs WHERE issued<?", (now - 86400,))
        c.execute("""INSERT INTO ce_handoffs(intent,action,offering,lesson,role,actor,stamp,web_digest,
                     issued,deadline,state,target) VALUES (?,?,?,?,?,?,?,?,?,?,'requested',?)""",
                  (intent, body.action, body.offering, body.lesson, d["role"], d["actor"], stamp,
                   auth.digest(web["session_id"]), now, deadline, auth.canonical(target)))
        return {"intent": intent, "deadline": deadline, "state": "requested"}


def _load(c, body, *, web=None, allow_terminal=False):
    subject = ({"role":web["role"], "actor":int(web["id"])} if web else
               c.execute("SELECT role,actor FROM ce_handoffs WHERE intent=?", (body.intent,)).fetchone())
    if not subject:
        deny()
    lock_actor_authorization_transition(c, role=subject["role"], user_id=subject["actor"])
    locks = " FOR UPDATE OF h FOR SHARE OF s" if auth.lock(c) else ""
    row = c.execute("""SELECT h.*,s.session_id AS verified_session FROM ce_handoffs h
            JOIN user_sessions s ON s.session_user_key=? AND s.user_id=CAST(h.actor AS TEXT) AND s.role=h.role
            WHERE h.intent=? AND h.role=? AND h.actor=? AND s.expires_at>?""" + locks,
            (build_session_user_key(subject["actor"], subject["role"]), body.intent,
             subject["role"],subject["actor"],datetime.now(timezone.utc).isoformat())).fetchone()
    if not row:
        deny()
    r = dict(row)
    if web and auth.digest(web["session_id"]) != r["web_digest"]:
        deny()
    if hasattr(body, "action") and (r["action"], r["offering"], r["lesson"]) != (body.action, body.offering, body.lesson):
        changed()
    if r["issued"] + 86400 <= auth.now() or (not allow_terminal and r["deadline"] <= auth.now()):
        raise HTTPException(410, "授权已过期")
    sid = r.pop("verified_session")
    if not sid or auth.digest(sid) != r["web_digest"]:
        deny()
    user, stamp = auth.active_account(c, r["role"], r["actor"])
    if stamp != r["stamp"]:
        deny()
    r["user"] = user
    return r


def _verify_device(c, token, r):
    if r["action"] == "login":
        if token:
            changed()
        return None
    d = auth.bearer(c, token, write=True, checked=r)
    if (d["actor"], d["role"]) != (r["actor"], r["role"]) or (r["device_id"] and r["device_id"] != d["device_id"]):
        deny()
    if d.get("web_scope") and d["web_scope"] != (r["offering"], r["lesson"]):
        deny()
    if r["action"] != "logout" and d["bound_run"] and d["bound_run"] != json.loads(r["target"]).get("run_id"):
        changed()
    return d


def _frozen(c, r, body, d=None):
    if r["target"] != auth.canonical(_target(c, d or r, body)):
        changed()
    return json.loads(r["target"])


def stage(token, body, network):
    check()
    with auth.transaction() as c:
        r = _load(c, body)
        if r["state"] != "requested":
            changed()
        device = _verify_device(c, token, r)
        if device:
            auth.limit(c, "web_ce_device", device["device_id"], 30)
        target = _frozen(c, r, body, device)
        if device and r["action"] in {"pause","resume","end","leave"}:
            host = runs.row(c, target["run_id"])["host"] == device["device_id"]
            if host == (r["action"] == "leave") or not runs._member(c, device, target["run_id"]):
                deny()
        ticket = secrets.token_hex(16)
        c.execute("""UPDATE ce_handoffs SET state='staged',device_id=?,proof=?,channel=?,ticket=?
                     WHERE intent=?""",
                  (device["device_id"] if device else None, body.proof_digest, auth.digest(body.channel),
                   auth.digest(ticket), r["intent"]))
        if not device:
            # All classroom PCs may share one NAT. Hold that row only at commit.
            auth.limit(c, "web_ce_nat", network["ip"], 600)
        return {"ticket": ticket, "role": r["role"], "name": r["user"]["name"],
                "target": target, "deadline": r["deadline"]}


def _pair(r, body):
    if r["channel"] != auth.digest(body.channel) or r["ticket"] != auth.digest(body.ticket):
        deny()


def approve(request, body):
    check()
    web = bridge.web_identity(request, PURPOSE)
    with auth.transaction() as c:
        r = _load(c, body, web=web)
        _pair(r, body)
        if r["state"] != "staged":
            changed()
        _frozen(c, r, body)
        d = None
        if r["device_id"]:
            d = c.execute("SELECT * FROM ce_devices WHERE device_id=? AND revoked IS NULL AND expires>?",
                          (r["device_id"], auth.now())).fetchone()
            if not d:
                deny()
            auth.validate(c, d, checked=r)
        grant = auth.digest("action:" + r["proof"] + body.ticket)
        c.execute("UPDATE ce_handoffs SET state='approved' WHERE intent=?", (r["intent"],))
        return {"grant": grant, "pin": grant[:6].upper(), "role": r["role"],
                "label": d["label"] if d else "课堂电脑", "public_device": bool(d["public_device"]) if d else True}


def _proof(r, body):
    _pair(r, body)
    if not r["proof"] or not secrets.compare_digest(auth.digest(body.proof), r["proof"]):
        deny()


def _receipt(c, r, state, result, signature=None):
    c.execute("UPDATE ce_handoffs SET state=?,receipt=?,payload_digest=COALESCE(?,payload_digest) WHERE intent=?",
              (state, auth.canonical(result), signature, r["intent"]))
    return {"state": state, **result}


def _revoke(c, r):
    if r["issued_device"]:
        c.execute("UPDATE ce_devices SET revoked=? WHERE device_id=? AND revoked IS NULL",
                  (auth.now(), r["issued_device"]))
    return _receipt(c, r, "cancelled", {"action": r["action"]})


def _result(c, r):
    if r["state"] in ("cancelled", "failed"):
        return {"state": r["state"], "action": r["action"]}
    if r["state"] != "done":
        return {"state": "pending" if r["deadline"] > auth.now() else "expired", "action": r["action"]}
    action = r["action"]
    result = json.loads(r["receipt"])
    device = c.execute("SELECT * FROM ce_devices WHERE device_id=?", (r["issued_device"] or r["device_id"],)).fetchone()
    if not device:
        deny()
    if action not in ("end", "leave", "logout"):
        if device["revoked"] is not None or device["expires"] <= auth.now():
            deny()
        auth.validate(c, device, checked=r)
        if action == "login" and device["bound_run"]:
            bound = runs.row(c, device["bound_run"])
            if bound["status"] == "ended" or bound["expires"] <= auth.now():
                deny()
    runs._scope(c, r, r["offering"], r["lesson"])
    if result.get("run_id"):
        live = runs.row(c, result["run_id"])
        if live["status"] == "ended" or live["expires"] <= auth.now() or action in ("end","leave"):
            return {"state": "done", "action": action, "terminal": True}
        if not runs._member(c, device, live["run_id"]):
            deny()
        result["current"] = {k: live[k] for k in ("status", "epoch", "version")}
    return {"state": "done", **result}


def status(request, body, *, cancel=False):
    check()
    web = bridge.web_identity(request, PURPOSE)
    with auth.transaction() as c:
        r = _load(c, body, web=web, allow_terminal=True)
        if cancel and r["state"] in ("requested","staged","approved","issued"):
            return _revoke(c, r)
        return _result(c, r)


def apply(token, body, network):
    check()
    with auth.transaction() as c:
        r = _load(c, body, allow_terminal=True)
        _proof(r, body)
        kind = r["action"]
        signature = auth.digest(auth.canonical([body.model_dump(), r["target"], r["deadline"], auth.digest(token)]))
        if r["payload_digest"] and r["payload_digest"] != signature:
            changed()
        if r["state"] == "done" and kind != "login":
            return _result(c, r)
        if r["state"] != "approved":
            changed()
        if r["deadline"] <= auth.now():
            raise HTTPException(410, "授权已过期")
        device = _verify_device(c, token, r)
        target = _frozen(c, r, body, device)
        if kind == "login":
            # Token travels only in the first native response. It cannot be used before ack.
            actor = {**r, "binding_id": None, "bound_at": None}
            issued = auth.issue(c, actor, "课堂电脑", True, handoff=r)
            c.execute("UPDATE ce_handoffs SET state='issued',issued_device=?,payload_digest=? WHERE intent=?",
                      (issued["device_id"], signature, r["intent"]))
            return {"state": "issued", "device": issued}
        auth.mark_shared_web(c, device, r["web_digest"])
        if kind == "logout":
            auth.revoke(c, device, device["device_id"])
            if device["role"] == "student":
                record_login_observation(c, student_id=device["actor"], client_ip=network["ip"],
                                         login_method="classecho", logout=True)
            return _receipt(c, r, "done", {"action": kind}, signature)
        frozen = dict(command_id=r["intent"], deadline=r["deadline"])
        if kind == "create":
            reply = runs.create(c, device, models.Create(**frozen,offering=r["offering"],lesson=r["lesson"]))
        else:
            cmd = models.Command(**frozen, epoch=target["epoch"], version=target["version"])
            reply = runs.execute(c, device, target["run_id"], kind, cmd,
                                 join_network=network if kind == "join" else None)
        result = {k:reply[k] for k in ("run_id","status","epoch","version")}
        return _receipt(c, r, "done", {"action": kind, **result}, signature)


def acknowledge(token, body, network):
    check()
    with auth.transaction() as c:
        r = _load(c, body)
        _proof(r, body)
        if not token or r["action"] != "login" or r["state"] not in ("issued","done"):
            changed()
        d = c.execute("SELECT * FROM ce_devices WHERE device_id=? AND digest=? AND revoked IS NULL AND expires>?"
                      + auth.lock(c), (r["issued_device"], auth.digest(token), auth.now())).fetchone()
        if not d:
            deny()
        if r["state"] == "done":
            return _result(c, r)
        _frozen(c, r, body)
        c.execute("UPDATE ce_devices SET expires=? WHERE device_id=?",
                  (auth.device_expiry(d["created"], True), d["device_id"]))
        result = _receipt(c, r, "done", {"action":"login"})
        auth.mark_shared_web(c, d, r["web_digest"])
        activity.login(c, dict(d), network, web=True)
        return result


def reconcile(body):
    # Close unknown writes under the same lock. A late apply can no longer race this answer.
    check()
    with auth.transaction() as c:
        r = _load(c, body, allow_terminal=True)
        _proof(r, body)
        if r["state"] in ("staged","approved","issued"):
            return _revoke(c, r)
        return _result(c, r)


def validate_grant(c, device, user, *, checked=None):
    if not available() or not allowed("login"):
        raise HTTPException(401, "网页授权已关闭")
    row = c.execute("""SELECT offering,lesson,web_digest,role,actor FROM ce_handoffs
                    WHERE issued_device=? AND state='done' AND action='login'""",
                    (device["device_id"],)).fetchone()
    if not row or (row["role"],row["actor"]) != (device["role"],device["actor"]):
        raise HTTPException(401, "网页授权已失效")
    if not auth.in_cohort(row["role"], row["offering"]):
        raise HTTPException(401, "网页授权范围已变更")
    if checked is not None and (checked["offering"], checked["lesson"]) != (row["offering"], row["lesson"]):
        # An unrelated tab must not log the original device out of its current lesson.
        deny()
    try:
        if checked is None:
            if bridge._session(c, row) != row["web_digest"]:
                deny()
            runs._scope(c, {**dict(device), "user":user}, row["offering"], row["lesson"])
        elif checked["web_digest"] != row["web_digest"]:
            # Every _load caller also checks current lesson access in _frozen or _result.
            deny()
    except HTTPException as exc:
        raise HTTPException(401, "请重新核对网页身份和课次") from exc
    if isinstance(device, dict):
        device["web_scope"] = (row["offering"], row["lesson"])
