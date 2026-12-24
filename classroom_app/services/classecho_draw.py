"""Authoritative R2 manual draws. All commands serialize on the live CE run.

Commands keep only authenticated digests and references. Replays reconstruct
the current authorized view instead of resurrecting an expired invitation.
No activity, attendance, response, achievement or lesson event is written here.
"""

import hmac
import secrets
import time

from fastapi import HTTPException

from .. import config
from . import classecho_assistant as assistant
from . import classecho_companion as companion
from . import classecho_draw_delivery as delivery
from . import classecho_identity as auth
from . import classecho_learning as learning
from . import classecho_pilot as pilot
from .account_control_service import table_exists
from .classecho_draw_pool import Pool


def enabled():
    return assistant.available() and auth.enabled("DRAW")


def _now():
    return time.time_ns() // 1_000_000


def invalidate(c, rid, device_id=None):
    if enabled() or table_exists(c, "ce_draw_deliveries"):
        delivery.invalidate(c, rid, device_id)


# Shared by the closeout counter and the private teacher review queue.
ORAL_PENDING_SQL = """ FROM ce_draw_results r JOIN ce_draw_deliveries d ON d.result_id=r.result_id
    WHERE r.run_id=? AND r.confirmed=0 AND (d.state='oral' OR d.shown=1) AND d.state<>'skip'"""


def unconfirmed(c, rid):
    # Teacher-only closeout hint. Unseen offers and explicit skips need no
    # reconciliation. A handoff never confirms an oral answer.
    return c.execute(
        "SELECT COUNT(*) AS n" + ORAL_PENDING_SQL,
        (rid,),
    ).fetchone()["n"]


def cleanup(c, now):
    """Bounded sweeps across prior classes. Read access always expires by clock."""
    if not enabled() and not table_exists(c, "ce_draw_retention"):
        return
    lock = " FOR UPDATE SKIP LOCKED" if auth.lock(c) else ""
    c.execute(
        """UPDATE ce_draw_deliveries SET envelope=NULL WHERE result_id IN (
            SELECT result_id FROM ce_draw_deliveries WHERE envelope IS NOT NULL AND expires_ms<=?
            ORDER BY expires_ms LIMIT 32""" + lock + ")", (now,)
    )
    old = c.execute(
        """SELECT run_id,ledger_end_ms FROM ce_draw_retention WHERE sweep_ms<=?
           ORDER BY sweep_ms LIMIT 8""" + lock, (now,)
    ).fetchall()
    for row in old:
        rid = row["run_id"]
        for table in ("ce_draw_commands", "ce_draw_cancels", "ce_draw_presence", "ce_draw_deliveries"):
            c.execute(f"DELETE FROM {table} WHERE run_id=?", (rid,))
        c.execute("DELETE FROM ce_draw_candidates WHERE round_id IN "
                  "(SELECT round_id FROM ce_draw_rounds WHERE run_id=?)", (rid,))
        # A complete, approved semester ledger keeps just draw and answer facts.
        if row["ledger_end_ms"] > now:
            c.execute("DELETE FROM ce_draw_results WHERE run_id=? AND semester=''", (rid,))
            c.execute("UPDATE ce_draw_retention SET sweep_ms=ledger_end_ms WHERE run_id=?", (rid,))
        else:
            c.execute("DELETE FROM ce_draw_results WHERE run_id=?", (rid,))
            c.execute("DELETE FROM ce_draw_rounds WHERE run_id=?", (rid,))
            c.execute("DELETE FROM ce_draw_retention WHERE run_id=?", (rid,))


def _canceled(c, rid, target):
    return bool(c.execute("SELECT 1 FROM ce_draw_cancels WHERE run_id=? AND target=?", (rid, target)).fetchone())


def _next(c, rid):
    return c.execute("SELECT COALESCE(MAX(ordinal),0)+1 AS n FROM ce_draw_results WHERE run_id=?", (rid,)).fetchone()["n"]


def _round(c, rid, cmd, pool, now):
    active = pool.round["round_id"] if pool.round else None
    if cmd.get("round_id") != active:
        learning.stale()
    if cmd["op"] == "open":
        if delivery.active(c, rid):
            raise HTTPException(409, "请先处理本次邀请")
        mode = cmd["mode"]
        c.execute("UPDATE ce_draw_rounds SET active=0 WHERE run_id=? AND active=1", (rid,))
        active = secrets.token_hex(16)
        c.execute("INSERT INTO ce_draw_rounds(round_id,run_id,mode,active,started_ms) VALUES(?,?,?,1,?)",
                  (active, rid, mode, now))
    else:
        mode = pool.round["mode"]
    eligible = pool.eligible(mode)
    if eligible:
        c.executemany(
            """INSERT INTO ce_draw_candidates(round_id,actor) VALUES(?,?)
               ON CONFLICT(round_id,actor) DO NOTHING""", [(active, a) for a in sorted(eligible)]
        )


def _draw(c, run, cmd, pool, now):
    rid, target = run["run_id"], cmd["command_id"]
    if _canceled(c, rid, target):
        return None
    if not pool.round or pool.round["round_id"] != cmd["round_id"]:
        learning.stale()
    # Replays by the originating device have already been handled. Another
    # host must never reuse its predecessor's unique command number.
    if c.execute("SELECT 1 FROM ce_draw_results WHERE run_id=? AND command_id=?", (rid, target)).fetchone():
        learning.stale()
    if delivery.active(c, rid):
        raise HTTPException(409, "请先处理本次邀请")
    actor = pool.pick()
    if actor is None:
        raise HTTPException(409, "本轮暂无可抽同学，请检查名单或刷新")
    result = secrets.token_hex(16)
    device = pool.device[actor] if pool.round["mode"] == "online" else None
    envelope = delivery.seal(cmd, result, device)
    # Check the intended recipient against the same lease that will gate fetch.
    stamp = _now()
    if run["expires"] * 1000 <= stamp or device and not delivery._leased(c, run, device, stamp):
        learning.stale()
    c.execute(
        """INSERT INTO ce_draw_results(result_id,run_id,round_id,command_id,actor,ordinal,
                                       offering,semester,created_ms)
           VALUES(?,?,?,?,?,?,?,?,?)""",
        (result, rid, cmd["round_id"], target, actor, _next(c, rid), run["offering"], pool.semester, stamp),
    )
    until = min(stamp + delivery.INVITE_MS, run["expires"] * 1000) if device else 0
    c.execute(
        """INSERT INTO ce_draw_deliveries(result_id,run_id,device_id,epoch,version,state,revision,expires_ms,envelope)
           VALUES(?,?,?,?,?,?,1,?,?)""",
        (result, rid, device, run["epoch"], run["version"], "pending" if device else "oral", until, envelope),
    )
    if pool.term_end_ms:
        c.execute(
            """UPDATE ce_draw_retention SET ledger_end_ms=?,
                   sweep_ms=CASE WHEN sweep_ms>? THEN ? ELSE sweep_ms END
               WHERE run_id=? AND (ledger_end_ms=0 OR ledger_end_ms>?)""",
            (pool.term_end_ms, pool.term_end_ms, pool.term_end_ms, rid, pool.term_end_ms),
        )
    return result


_SELECT = """SELECT r.*,d.device_id,d.state,d.revision,d.expires_ms,d.shown,d.extended,d.envelope
             FROM ce_draw_results r JOIN ce_draw_deliveries d ON d.result_id=r.result_id WHERE r.run_id=?"""


def _result(item, pool):
    actor = item["actor"]
    drawn, answers = pool.totals.get(actor, (0, 0))
    return {
        **{k: item[k] for k in ("result_id", "command_id", "state", "revision", "expires_ms", "ordinal")},
        "name": pool.names.get(actor, "暂不可用"), "drawn": drawn, "answers": answers,
        "shown": bool(item["shown"]), "extended": bool(item["extended"]), "confirmed": bool(item["confirmed"]),
    }


def _host_view(c, run, cmd, pool, now, result=None):
    rid = run["run_id"]
    current = pool.round
    mode = current["mode"] if current else "online"
    before = cmd.get("history_before")
    history_args = [rid]
    sql = _SELECT
    if before:
        sql += " AND r.ordinal < (SELECT ordinal FROM ce_draw_results WHERE run_id=? AND command_id=?)"
        history_args.extend([rid, before])
    recent = c.execute(sql + " ORDER BY r.ordinal DESC LIMIT 21", tuple(history_args)).fetchall()
    target = cmd.get("target") or (cmd["command_id"] if cmd["op"] == "draw" else None)
    if result:
        row = c.execute(_SELECT + " AND r.result_id=?", (rid, result)).fetchone()
    elif target:
        row = c.execute(_SELECT + " AND r.command_id=?", (rid, target)).fetchone()
    elif current:
        row = c.execute(_SELECT + f" AND r.round_id=? ORDER BY CASE WHEN d.state IN {delivery.ACTIVE_SQL}"
                        " THEN 0 ELSE 1 END, r.ordinal DESC LIMIT 1",
                        (rid, current["round_id"])).fetchone()
    else:
        row = None
    item = _result(row, pool) if row else None
    if not item and target and _canceled(c, rid, target):
        item = dict(result_id="", command_id=target, name="", state="cancelled", revision=0, expires_ms=0, ordinal=0,
                    shown=False, extended=False, confirmed=False, drawn=0, answers=0)
    return {
        "round_id": current["round_id"] if current else "", "mode": mode,
        "present": len(pool.present), "eligible": len(pool.eligible(mode)), "remaining": len(pool.remaining),
        "reachable": len(pool.device), "exhausted": pool.exhausted,
        "semester": bool(pool.semester), "result": item, "server_ms": now,
        "unconfirmed": unconfirmed(c, rid), "history": [_result(h, pool) for h in recent[:20]],
        "next_before": recent[19]["command_id"] if len(recent) > 20 else "",
    }


def _host(c, run, cmd, now, replay):
    rid, op = run["run_id"], cmd["op"]
    pool = Pool(c, run, now)
    live = delivery.active(c, rid)
    if live and live["device_id"] not in pool.live:
        delivery.invalidate(c, rid, live["device_id"])
    result_id = replay["result_id"] if replay else None
    if not replay and op != "status":
        if op in ("open", "refresh"):
            _round(c, rid, cmd, pool, now)
        elif op == "draw":
            if cmd.get("remote_pair"):
                from .classecho_remote import approve_draw
                approve_draw(c, run, cmd, pool)
            result_id = _draw(c, run, cmd, pool, now)
            if cmd.get("remote_pair"):
                from .classecho_remote import drawn
                drawn(c,cmd,result_id)
        elif op == "cancel":
            prior = c.execute("SELECT result_id FROM ce_draw_results WHERE run_id=? AND command_id=?",
                              (rid, cmd["target"])).fetchone()
            if prior:
                result_id = prior["result_id"]
            else:
                c.execute("INSERT INTO ce_draw_cancels(run_id,target) VALUES(?,?) ON CONFLICT DO NOTHING",
                          (rid, cmd["target"]))
        else:
            result_id = cmd["result_id"]
            row = c.execute(_SELECT + " AND r.result_id=?", (rid, result_id)).fetchone()
            if not row:
                learning.stale()
            delivery.modify(c, run, cmd, row, pool, now)
        pool = Pool(c, run, _now())
    return _host_view(c, run, cmd, pool, _now(), result_id), result_id


def _command(c, d, run, cmd):
    op, rid = cmd["op"], run["run_id"]
    key = (rid, d["device_id"], cmd["command_id"])
    signature = hmac.digest(config.SECRET_KEY.encode(), b"ce-draw-command-v1/" + auth.canonical(cmd).encode(),
                            "sha256").hex()
    replay = c.execute(
        "SELECT * FROM ce_draw_commands WHERE run_id=? AND device_id=? AND command_id=?", key
    ).fetchone()
    if replay and not hmac.compare_digest(signature, replay["signature"]):
        raise HTTPException(409, "同一命令内容不一致")
    if replay and replay["denied"]:
        learning.stale()
    auth.limit(c, "draw_replay" if replay else "draw", d["device_id"], 150)
    now = _now()
    delivery.expire(c, run, now)
    if not replay and op not in ("status", "fetch"):
        # Includes pre-commit cancellation and attempts without any round.
        c.execute(
            """INSERT INTO ce_draw_retention(run_id,sweep_ms) VALUES(?,?)
               ON CONFLICT(run_id) DO NOTHING""", (rid, run["expires"] * 1000 + 7 * 86_400_000)
        )
    denied = None
    if d["role"] == "student":
        effective = {"op": "fetch"} if replay else cmd
        invite = delivery.student(c, d, run, effective, now)
        result_id = cmd.get("result_id")
        if replay and invite and invite["result_id"] != result_id:
            invite = None
        response = {"invite": invite, "server_ms": _now()}
    else:
        try:
            response, result_id = _host(c, run, cmd, now, replay)
        except HTTPException as exc:
            # A rejected draw must not suddenly succeed on retry after the
            # roster changes. All draw preconditions precede the first insert.
            if op != "draw" or replay or exc.status_code != 409:
                raise
            denied, response, result_id = exc, None, None
    if not replay and op not in ("fetch", "status"):
        c.execute(
            """INSERT INTO ce_draw_commands(run_id,device_id,command_id,op,signature,result_id,target,denied)
               VALUES(?,?,?,?,?,?,?,?)""",
            (*key, op, signature, result_id, cmd.get("target"), int(denied is not None)),
        )
    return response, denied


def execute(token, rid, cmd):
    if not enabled():
        raise HTTPException(404, "课堂抽答未开放")
    with auth.transaction() as c:
        device = companion._device(c, token)
        student_op = cmd["op"] in delivery.RECEIPTS or cmd["op"] == "fetch"
        if (device["role"] == "student") != student_op or device["bound_run"] not in (None, rid):
            companion._reject()
        run = learning._live(c, device, rid, cmd["epoch"], cmd["version"], write=True)
        if not pilot.allowed(c, run, "draw"):
            raise HTTPException(404, "本场抽答未开放")
        if assistant.exam_running(c, run["offering"]):
            raise HTTPException(403, "考试期间暂停课堂抽答")
        response, denied = _command(c, device, run, cmd)
    if denied:
        raise denied
    return response
