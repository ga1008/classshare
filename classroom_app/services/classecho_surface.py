"""Short, document-bound v2 classroom handoffs. Only references cross the local bridge."""
import hmac
import secrets

from fastapi import HTTPException

from . import classecho_assistant as assistant, classecho_companion as companion
from . import classecho_identity as auth, classecho_learning as learning, classecho_pilot as pilot
from .account_credentials_service import lock_actor_authorization_transition


def enabled():
    return companion.available() and auth.enabled("CLASSROOM_SURFACE")


def _check():
    if not enabled():
        raise HTTPException(404, "本次交接未开放")


def _stamp(web_digest, offering, nonce):
    data = f"ce.web.v2/{offering}/{nonce}".encode()
    return nonce + hmac.digest(web_digest.encode(), data, "sha256").hex()[:32]


def page_binding(user, offering):
    if (enabled() and user.get("role") == "teacher" and user.get("session_id")
            and auth.in_cohort("teacher", offering)):
        return _stamp(auth.digest(user["session_id"]), offering, secrets.token_hex(16))
    return None


def _page(body, digest):
    if not hmac.compare_digest(body.page, _stamp(digest, body.offering, body.page[:32])):
        companion._reject()
    return auth.digest(body.page)


def _stale():
    raise HTTPException(410, "连接已失效，请重新核对当前课次")


def _web(request, body, c):
    web = companion.web_identity(request, "surface-v2")
    if web["role"] != "teacher":
        companion._reject()
    actor = int(web["id"])
    lock_actor_authorization_transition(c, role="teacher", user_id=actor)
    digest = companion._session(c, {"role": "teacher", "actor": actor}, auth.digest(web["session_id"]))
    if digest != auth.digest(web["session_id"]):
        companion._reject()
    auth.limit(c, "surface-web", actor, 90)
    return actor, digest, _page(body, digest)


def _device(c, token):
    _check()
    d = companion._device(c, token)
    if d["role"] != "teacher":
        companion._reject()
    auth.limit(c, "surface-device", d["device_id"], 60)
    return d, companion._session(c, d)


def _live(c, device, body, scope, intent):
    if device["bound_run"] not in (None, scope["run_id"]):
        companion._reject()
    r = learning._live(c, device, scope["run_id"], scope["epoch"], scope["version"])
    if ((r["offering"], r["lesson"], r["teacher"]) != (body.offering, body.lesson, device["actor"])
            or assistant.exam_running(c, body.offering)):
        companion._reject()
    if intent in ("openAssistant", "return") and not pilot.allowed(c, r, "context"):
        companion._reject()
    return r


def _web_target(c, row, body, intent):
    d = c.execute(
        """SELECT * FROM ce_devices WHERE device_id=? AND actor=? AND role='teacher'
           AND revoked IS NULL AND expires>?""" + auth.lock(c, True),
        (row["device_id"], row["actor"], auth.now()),
    ).fetchone()
    if not d:
        companion._reject()
    device = dict(d)
    device["user"] = auth.validate(c, device)
    return _live(c, device, body, row, intent)


def _insert(c, device, digest, r, channel, page, intent):
    stamp = auth.now()
    c.execute("DELETE FROM ce_surface_tickets WHERE expires<=?", (stamp,))
    saved = c.execute(
        """INSERT INTO ce_surface_tickets
           (ticket,channel,page_digest,actor,web_digest,device_id,offering,lesson,run_id,
            epoch,version,intent,expires,state) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,'prepared')
           ON CONFLICT(channel) DO NOTHING RETURNING ticket""",
        (auth.digest(secrets.token_hex(16)), auth.digest(channel), page, device["actor"],
         digest, device["device_id"], r["offering"], r["lesson"], r["run_id"],
         r["epoch"], r["version"], intent, min(stamp + 60, device["expires"], r["expires"])),
    ).fetchone()
    if not saved:
        _stale()


def prepare(token, body):
    with auth.transaction() as c:
        device, digest = _device(c, token)
        page = _page(body, digest)
        target = companion._target(c, device, body)
        if not target["run_id"]:
            _stale()
        run = _live(c, device, body, target, "hello")
        _insert(c, device, digest, run, body.channel, page, "hello")
        return {"state": "ready", **_project(c, run, device["expires"])}


def _identity(body, actor, digest, page):
    return (auth.digest(body.channel), actor, digest, page, body.offering, body.lesson)


_MATCH = "channel=? AND actor=? AND web_digest=? AND page_digest=? AND offering=? AND lesson=?"


def _project(c, run, expiry):
    # Capability discovery is read-only. Every write checks the host and frame again.
    from .classecho_reasoning import flags
    can_open = pilot.allowed(c, run, "context")
    lesson = flags(run["offering"]) if can_open else {}
    if can_open:
        from .classecho_quiz import flags as quiz_flags
        lesson.update(quiz_flags())
    if lesson and c.execute("SELECT 1 FROM ce_instant_runs WHERE run_id=?", (run["run_id"],)).fetchone():
        lesson.clear()
    if "suggest" in lesson and assistant.table_exists(c, "classroom_live_activities") and c.execute(
            "SELECT 1 FROM classroom_live_activities WHERE class_offering_id=? AND status='active' LIMIT 1",
            (run["offering"],)).fetchone():
        lesson.pop("suggest")
    return {
        "schema": 1, "run_id": run["run_id"], "epoch": run["epoch"], "version": run["version"],
        "expires_at": min(auth.now() + 60, expiry, run["expires"]),
        "features": {"focusInteraction": True, "openAssistant": can_open, **lesson},
        "reason_codes": [] if can_open else ["assistant_unavailable"],
    }


def device_features(token, rid, epoch, version):
    import os
    if os.getenv("CLASSECHO_ASSISTANT_LESSON_OFFERINGS") or auth.enabled("QUIZ_DRAFTS") or auth.enabled("LESSON_REVIEW"):
        with assistant.host_frame(token, rid, epoch, version, "lesson_features") as (c, device, run, _):
            if not enabled() and not (pilot.lesson_enabled(run["offering"]) or auth.enabled("QUIZ_DRAFTS") or auth.enabled("LESSON_REVIEW")):
                _check()
            frame = _project(c, run, device["expires"])
            frame["features"]["focusInteraction"] = enabled()
            return frame
    with auth.transaction() as c:
        device, _ = _device(c, token)
        run = learning._live(c, device, rid, epoch, version)
        if (device["bound_run"] not in (None, rid) or device["actor"] != run["teacher"]
                or assistant.exam_running(c, run["offering"])):
            companion._reject()
        return _project(c, run, device["expires"])


def _prepared(c, request, body):
    scope = _identity(body, *_web(request, body, c))
    row = c.execute(
        "SELECT * FROM ce_surface_tickets WHERE " + _MATCH +
        " AND intent='hello' AND state='prepared' AND expires>?", (*scope, auth.now())
    ).fetchone()
    if not row:
        _stale()
    return row


def web_features(request, body):
    _check()
    with auth.transaction() as c:
        row = _prepared(c, request, body)
        return _project(c, _web_target(c, row, body, "hello"), row["expires"])


def _primary(c, run):
    row = c.execute("SELECT learning_material_id FROM class_offering_sessions WHERE id=? AND class_offering_id=?",
                    (run["lesson"], run["offering"])).fetchone()
    if not row:
        _stale()
    return row["learning_material_id"]


def search(request, body):
    from . import classecho_lesson_sources as sources
    _check()
    with auth.transaction() as c:
        actor, _, _ = _web(request, body, c)
        auth.limit(c, "surface-search", actor, 18)
        row = c.execute("""SELECT host AS device_id, teacher AS actor, run_id, epoch, version FROM ce_runs
                           WHERE teacher=? AND offering=? AND lesson=? AND status='live' AND expires>?""",
                        (actor, body.offering, body.lesson, auth.now())).fetchone()
        if not row:
            _stale()
        run = _web_target(c, row, body, "openAssistant")
        return {"quotes": sources.locate(c, run, _primary(c, run), body.query)}


def reserve(request, body):
    _check()
    with auth.transaction() as c:
        row = _prepared(c, request, body)
        run = _web_target(c, row, body, body.intent)
        citation = getattr(body, "citation", None)
        if citation:
            from . import classecho_lesson_sources as sources
            sources.resolve(c, run, _primary(c, run), [citation])
        ticket = secrets.token_hex(16)
        updated = c.execute(
            "UPDATE ce_surface_tickets SET intent=?,ticket=?,state='reserved' WHERE ticket=? "
            "AND expires>? AND state='prepared' RETURNING expires",
            (body.intent, auth.digest(ticket), row["ticket"], auth.now()),
        ).fetchone()
        if not updated:
            _stale()
        if citation:
            c.execute("INSERT INTO ce_assistant_quotes(ticket,material,ordinal,revision,expires) VALUES (?,?,?,?,?)",
                      (auth.digest(ticket), citation.material, citation.ordinal, citation.revision, updated["expires"]))
        return {"ticket": ticket}


def redeem(token, body):
    with auth.transaction() as c:
        device, digest = _device(c, token)
        scope = _identity(body, device["actor"], digest, _page(body, digest))
        row = c.execute(
            "UPDATE ce_surface_tickets SET consumed=?,state='redeemed' WHERE " + _MATCH +
            " AND ticket=? AND device_id=? AND intent=? AND state='reserved' AND consumed IS NULL "
            "AND expires>? RETURNING *",
            (auth.now(), *scope, auth.digest(body.ticket), device["device_id"], body.intent, auth.now()),
        ).fetchone()
        if not row:
            _stale()
        run = _live(c, device, body, row, body.intent)
        if row["expires"] <= auth.now():
            _stale()
        extra = {}
        if body.intent == "openAssistant":
            from ..schemas.classecho import LessonCitation
            from . import classecho_lesson_sources as sources
            ref = c.execute("SELECT material,ordinal,revision FROM ce_assistant_quotes WHERE ticket=?",
                            (row["ticket"],)).fetchone()
            if ref:
                citation = LessonCitation(**dict(ref))
                extra["quote"] = sources.resolve(c, run, _primary(c, run), [citation])[0]
        return {**extra, "state": "redeemed", "run_id": run["run_id"], "epoch": run["epoch"], "version": run["version"]}


def receipt(request, body, *, cancel):
    # Read/cancel must keep working during a rollout rollback. Never dispatch from here.
    with auth.transaction() as c:
        scope = _identity(body, *_web(request, body, c))
        args = (*scope, auth.digest(body.ticket), auth.now())
        where = _MATCH + " AND ticket=? AND expires>?"
        if cancel:
            c.execute("UPDATE ce_surface_tickets SET state='cancelled' WHERE " + where +
                      " AND state='reserved' AND consumed IS NULL", args)
        row = c.execute("SELECT state FROM ce_surface_tickets WHERE " + where, args).fetchone()
        if not row:
            _stale()
        return {"state": row["state"]}


def request_return(token, body):
    with auth.transaction() as c:
        device, digest = _device(c, token)
        run = _live(c, device, body, body.model_dump(), "return")
        c.execute("""DELETE FROM ce_surface_tickets WHERE actor=? AND web_digest=? AND offering=?
                     AND lesson=? AND intent='return' AND consumed IS NULL""",
                  (device["actor"], digest, body.offering, body.lesson))
        _insert(c, device, digest, run, secrets.token_hex(16), None, "return")
        return {"state": "prepared"}


def pending(request, body):
    _check()
    with auth.transaction() as c:
        actor, digest, page = _web(request, body, c)
        row = c.execute(
            """SELECT * FROM ce_surface_tickets WHERE actor=? AND web_digest=? AND offering=?
               AND lesson=? AND intent='return' AND state='prepared' AND expires>?""",
            (actor, digest, body.offering, body.lesson, auth.now()),
        ).fetchone()
        if not row:
            return {"state": "empty"}
        _web_target(c, row, body, "return")
        hit = c.execute(
            """UPDATE ce_surface_tickets SET consumed=?,page_digest=?,state='located'
               WHERE ticket=? AND consumed IS NULL AND expires>? RETURNING ticket""",
            (auth.now(), page, row["ticket"], auth.now()),
        ).fetchone()
        return {"state": "located" if hit else "empty"}
