"""R5 classroom pilot. Never widen account, offering, exam or device grants."""

import json
import os
import re
from functools import lru_cache

from fastapi import HTTPException

from . import classecho_identity as auth


@lru_cache(maxsize=4)
def _profiles(raw):
    # Duplicate IDs, invalid tiers and partial input disable the entire map.
    if not raw or len(raw) > 4096:
        return {}
    result = {}
    for pair in raw.split(","):
        item = re.fullmatch(r"([1-9][0-9]{0,17})=(context|core|enhanced)", pair.strip())
        if not item or item[1] in result:
            return {}
        result[item[1]] = item[2]
    return result


def profile(offering):
    """No rollout variables means legacy behavior. Either variable opts into strict selection."""
    if not auth.enabled("ENABLED") or not auth.enabled("ASSISTANT") or not auth.in_cohort("teacher", offering):
        return None
    raw = os.getenv("CLASSECHO_ASSISTANT_PROFILES")
    if raw is None and "CLASSECHO_ASSISTANT_PILOT" not in os.environ:
        return "legacy"
    if auth.enabled("ASSISTANT_PILOT"):
        return _profiles(raw).get(str(offering))
    return None


def lesson_enabled(offering):
    """Explicit R4 cohorts intersect the existing device and pilot grants."""
    raw = os.getenv("CLASSECHO_ASSISTANT_LESSON_OFFERINGS", "")
    if len(raw) > 4096 or not re.fullmatch(r"[1-9][0-9]{0,17}(?:,[1-9][0-9]{0,17})*", raw):
        return False
    values = raw.split(",")
    return len(set(values)) == len(values) and str(offering) in values and bool(profile(offering))


def sweep_lessons(c, now):
    """Do not remove idempotency fences for a still valid run, even after a restore."""
    from .git_learning_bindings_service import table_exists
    lock = " FOR UPDATE SKIP LOCKED" if auth.lock(c) else ""
    if table_exists(c, "ce_assistant_quotes"):
        c.execute("""DELETE FROM ce_assistant_quotes WHERE ticket IN (
                     SELECT ticket FROM ce_assistant_quotes WHERE expires<=?
                     ORDER BY expires LIMIT 100""" + lock + ")", (now,))
    if table_exists(c, "ce_assistant_requests"):
        c.execute("""DELETE FROM ce_assistant_requests WHERE (run_id, request_id) IN (
                     SELECT q.run_id,q.request_id FROM ce_assistant_requests q
                     WHERE q.deadline_s<=? AND NOT EXISTS (
                       SELECT 1 FROM ce_runs r WHERE r.run_id=q.run_id AND r.status<>'ended' AND r.expires>?)
                     ORDER BY q.deadline_s LIMIT 100""" + lock + ")", (now-86400, now))


def stopped(c, rid):
    # The original authenticated receipt is the durable fence. Classroom holds
    # its row lock for stop, draw, context reads and private lease renewal.
    item = c.execute(
        "SELECT receipt FROM ce_commands WHERE run_id=? AND action='assistant-stop' LIMIT 1", (rid,)
    ).fetchone()
    return json.loads(item["receipt"]) if item else None


def allowed(c, run, feature):
    tier = profile(run["offering"])
    if not tier:
        return False
    if feature == "draw":
        if tier == "context" or not auth.enabled("DRAW"):
            return False
    elif feature == "insights":
        if tier not in ("enhanced", "legacy") or not auth.permitted("INSIGHTS"):
            return False
    elif feature != "context":
        return False
    return stopped(c, run["run_id"]) is None


def project(c, device, run, result):
    """Compute stable compact-snapshot fields without disclosing a roster."""
    from .classecho_assistant import exam_running

    offering = run["offering"]
    tier = profile(offering)
    host = device["role"] == "teacher" and result["is_host"]
    if not tier or not auth.in_cohort(device["role"], offering):
        return
    draw = tier != "context" and auth.enabled("DRAW")
    if not host and not (device["role"] == "student" and draw):
        return
    previous = stopped(c, run["run_id"])
    if previous:
        if host:
            result["assistant_closed"] = previous["assistant_closed"]
        return
    if host:
        result["assistant_allowed"] = not exam_running(c, offering)
        if not result["assistant_allowed"]:
            return
        result["assistant_profile"] = tier
        from . import classecho_remote
        if classecho_remote.enabled():
            result["remote_allowed"] = True
        result["insights_allowed"] = tier in ("legacy", "enhanced") and auth.permitted("INSIGHTS")
    if draw:
        result["draw_allowed"] = True


def stop(token, rid, body):
    """One-way until next class. Never bump the LAN, recording or classroom epoch."""
    from . import classecho_companion as companion, classecho_draw as draw, classecho_learning as learning
    from . import classecho_runs as runs

    with auth.transaction() as c:
        teacher = companion._device(c, token)
        if teacher["role"] != "teacher" or teacher["bound_run"] not in (None, rid):
            companion._reject()
        run = learning._live(c, teacher, rid, body.epoch, body.version, write=True)
        if not profile(run["offering"]):
            raise HTTPException(404, "本场助教未开放")
        signature = auth.digest(auth.canonical(["assistant-stop", body.model_dump()]))
        key = (rid, teacher["device_id"], body.command_id)
        old = c.execute("SELECT digest,receipt FROM ce_commands WHERE run_id=? AND device_id=? AND command_id=?",
                        key).fetchone()
        if old:
            if old["digest"] != signature:
                raise HTTPException(409, "同一命令内容不一致")
            return json.loads(old["receipt"])
        runs._check_time(body)
        prior = stopped(c, rid)
        if prior is not None:
            return prior
        draw.invalidate(c, rid)
        from . import classecho_quiz_store
        classecho_quiz_store.invalidate(c, rid=rid)
        from . import classecho_remote
        classecho_remote.invalidate(c, rid=rid)
        if draw.table_exists(c, "ce_assistant_requests"):
            c.execute("""UPDATE ce_assistant_requests SET state='cancelled',cancelled_at_s=?
                         WHERE run_id=? AND state='pending'""", (auth.now(), rid))
        ledger = c.execute(
            """SELECT COUNT(*) AS total, COALESCE(SUM(r.confirmed),0) AS confirmed,
                      COUNT(CASE WHEN d.state='skip' THEN 1 END) AS skipped,
                      COUNT(CASE WHEN d.state='revoked' THEN 1 END) AS revoked
               FROM ce_draw_results r JOIN ce_draw_deliveries d ON d.result_id=r.result_id
               WHERE r.run_id=?""", (rid,)
        ).fetchone()
        closed = {k: int(ledger[k]) for k in ("total", "confirmed", "skipped", "revoked")}
        closed["unconfirmed"] = draw.unconfirmed(c, rid)
        receipt = {"run_id": rid, "epoch": run["epoch"], "version": run["version"], "assistant_closed": closed}
        c.execute(
            """INSERT INTO ce_commands(run_id,device_id,command_id,digest,receipt,action)
               VALUES(?,?,?,?,?,'assistant-stop')""", (*key, signature, auth.canonical(receipt))
        )
        return receipt
