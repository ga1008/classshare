"""Teacher-only remote. Database rendezvous across ASGI processes, no classroom broadcast or media."""

import asyncio
import base64
import hmac
import io
import json
import os
import re
import secrets
import time
from contextlib import suppress, contextmanager
from types import SimpleNamespace

from fastapi import HTTPException, Request, WebSocketDisconnect
from starlette.concurrency import run_in_threadpool

from . import classecho_assistant as assistant
from . import classecho_companion as companion
from . import classecho_identity as auth
from . import classecho_pilot as pilot
from . import classecho_quiz as quiz
from . import classecho_quiz_store as store
from .account_control_service import table_exists
from .classecho_draw_pool import Pool
from .trusted_network_service import require_same_origin

PAGE = "https://guardianangel.net.cn/api/classecho/v1/remote"
DAY = 86400
KEY = re.compile("[a-f0-9]{32}")
LEASE = 8


def enabled():
    return (
        auth.enabled("ENABLED") and auth.enabled("TEACHER_REMOTE") and assistant.available() and store.ready()
    )


def check(ok):
    if not ok:
        raise HTTPException(409, "连接或操作已失效，请回讲台核对")


def gate():
    if not enabled():
        raise HTTPException(404, "手机遥控未开放")


def invalidate(c, *, rid=None, device=None, pair=None, pending=False):
    if not table_exists(c, "ce_remote_pairs"):
        return
    field, value = ("pair_id", pair) if pair else ("run_id", rid) if rid else ("host", device)
    check(value)
    now = auth.now()
    c.execute(
        """UPDATE ce_remote_pairs SET state='revoked',revoked=?,purge=?,slot='',proof=NULL,
              phone_link=NULL,host_link=NULL,near_host='',revision=revision+1 WHERE state<>'revoked' AND """
        + field
        + "=?"
        + (" AND state<>'active'" if pending else ""),
        (now, now + DAY, value),
    )


def sweep(c, now):
    if not table_exists(c, "ce_remote_pairs"):
        return
    c.execute(
        """UPDATE ce_remote_pairs SET slot='',revision=revision+1 WHERE pair_id IN
          (SELECT pair_id FROM ce_remote_pairs WHERE slot<>'' AND deadline<=? ORDER BY deadline LIMIT 100)
          AND deadline<=?""",
        (now, now),
    )
    c.execute(
        """DELETE FROM ce_remote_commands WHERE (pair_id,command_id) IN
        (SELECT pair_id,command_id FROM ce_remote_commands WHERE expires<=? ORDER BY expires LIMIT 100)""",
        (now,),
    )
    c.execute(
        """DELETE FROM ce_remote_pairs WHERE pair_id IN (SELECT pair_id FROM ce_remote_pairs
          WHERE purge<=? ORDER BY purge LIMIT 100) AND purge<=?
          AND NOT EXISTS (SELECT 1 FROM ce_remote_commands cmd WHERE cmd.pair_id=ce_remote_pairs.pair_id)""",
        (now, now),
    )


def create(token, rid, body):
    import qrcode

    gate()
    pair = secrets.token_hex(16)
    code = f"{secrets.randbelow(10**10):010d}"
    with assistant.host_frame(token, rid, body.epoch, body.version, "remote-create") as (c, d, r, _):
        invalidate(c, rid=rid, pending=True)
        now = auth.now()
        c.execute(
            """INSERT INTO ce_remote_pairs(pair_id,run_id,epoch,version,offering,lesson,teacher,host,
                     ticket,state,expires,purge) VALUES (?,?,?,?,?,?,?,?,?,'open',?,?)""",
            (
                pair,
                rid,
                r["epoch"],
                r["version"],
                r["offering"],
                r["lesson"],
                r["teacher"],
                d["device_id"],
                auth.digest(code),
                now + 60,
                now + 60 + DAY,
            ),
        )
    buf = io.BytesIO()
    qrcode.make(PAGE + "#" + code, box_size=5).save(buf, format="PNG")
    return {"pair": pair, "code": code, "qr": base64.b64encode(buf.getvalue()).decode(), "expires": now + 60}


def read(c, pair, *, lock=False):
    row = c.execute(
        "SELECT * FROM ce_remote_pairs WHERE pair_id=?" + (auth.lock(c) if lock else ""), (pair,)
    ).fetchone()
    check(row and row["state"] != "revoked" and row["expires"] > auth.now())
    return dict(row)


def match(row, r):
    check(
        all(row[k] == r[k] for k in ("teacher", "host", "lesson", "offering", "run_id", "epoch", "version"))
    )


def web_run(c, p):
    return quiz.surface._web_target(
        c, dict(p, device_id=p["host"], actor=p["teacher"]), SimpleNamespace(**p), "openAssistant"
    )


def digits(proof):
    return f"{int(proof[:12], 16) % 1000000:06d}"


def claim(request, body, *, detached=False):
    gate()
    with quiz.teacher(request, "remote-v1") as (c, user, web):
        uid = int(user["id"])
        auth.limit(c, "remote-claim", uid, 12)
    with quiz.teacher(request, "remote-v1") as (c, user, session):
        check(session == web and uid == int(user["id"]))
        if detached:
            check(auth.split_teacher())
            _, stamp = auth.active_account(c, "teacher", uid)
            return issue_phone(c, uid, stamp, body, web)
        return finish_claim(c, uid, web, body)


def verify_target(request, body, ip):
    gate()
    require_same_origin(request)
    if (
        not auth.split_teacher()
        or not request.headers.get("origin")
        or request.headers.get("authorization")
        or request.headers.get("x-classecho-intent") != "remote-v1"
        or request.headers.get("sec-fetch-site", "same-origin") != "same-origin"
        or quiz.dependencies.verify_token(request.cookies.get("access_token"))
    ):
        companion._reject()
    with auth.transaction() as c:
        auth.limit(c, "phone-ip", ip, 30)
        auth.limit(c, "phone-ticket", auth.digest(body.code), 6)
        r = c.execute(
            """SELECT p.teacher,t.hashed_password FROM ce_remote_pairs p JOIN teachers t ON t.id=p.teacher
                     WHERE p.ticket=? AND p.state='open' AND p.expires>? AND COALESCE(t.is_active,1)=1""",
            (auth.digest(body.code), auth.now()),
        ).fetchone()
        if r:
            auth.limit(c, "phone-auth", r["teacher"], 10)
    check(r and r["hashed_password"])
    return r["teacher"], r["hashed_password"]


def password_claim(body, uid, encoded):
    gate()
    check(auth.split_teacher())
    with auth.transaction() as c:
        quiz.lock_actor_authorization_transition(c, role="teacher", user_id=uid)
        _, stamp = auth.active_account(c, "teacher", uid)
        check(stamp == auth.digest(encoded))
        return issue_phone(c, uid, stamp, body, "")


def issue_phone(c, uid, stamp, body, parent):
    # A browser login can be replaced without disturbing this paired phone.
    # Explicit logout and account changes still revoke the delegated grant.
    cookie = secrets.token_hex(24)
    web = ":".join(("phone", auth.digest(stamp + auth.digest(body.code)), parent, auth.digest(cookie)))
    return finish_claim(c, uid, web, body), cookie


def finish_claim(c, uid, web, body):
    secret = secrets.token_hex(24)
    row = c.execute(
        "SELECT * FROM ce_remote_pairs WHERE teacher=? AND ticket=? AND state='open' AND expires>?",
        (uid, auth.digest(body.code), auth.now()),
    ).fetchone()
    check(row)
    p = dict(row)
    r = web_run(c, p)
    check(read(c, p["pair_id"], lock=True)["state"] == "open")
    c.execute(
        "UPDATE ce_remote_pairs SET state='claimed',proof=?,web_digest=?,revision=revision+1 WHERE pair_id=?",
        (auth.digest(secret), web, p["pair_id"]),
    )
    title = c.execute(
        """SELECT cl.name,cs.name AS course,s.order_index FROM class_offerings o
      JOIN classes cl ON cl.id=o.class_id JOIN courses cs ON cs.id=o.course_id
      JOIN class_offering_sessions s ON s.class_offering_id=o.id WHERE o.id=? AND s.id=?""",
        (r["offering"], r["lesson"]),
    ).fetchone()
    return {
        "pair": p["pair_id"],
        "run": r["run_id"],
        "proof": secret,
        "check": digits(auth.digest(secret)),
        "title": f"{title['course']} · {title['name']} · 第 {title['order_index']} 次",
    }


def independent(p):
    return (p["web_digest"] or "").startswith("phone:")


def session_check(c, p):
    if independent(p):
        check(auth.split_teacher())
        _, stamp = auth.active_account(c, "teacher", p["teacher"])
        check(p["web_digest"].startswith("phone:" + auth.digest(stamp + p["ticket"]) + ":"))
    else:
        companion._session(c, {"role": "teacher", "actor": p["teacher"]}, p["web_digest"])


@contextmanager
def phone_session(request, p):
    if not independent(p):
        with quiz.teacher(request, "remote-v1") as values:
            yield values
        return
    cookie = request.cookies.get("ce_phone", "")
    check(cookie and hmac.compare_digest(auth.digest(cookie), p["web_digest"].split(":")[-1]))
    with auth.transaction() as c:
        quiz.lock_actor_authorization_transition(c, role="teacher", user_id=p["teacher"])
        yield c, {"id": p["teacher"]}, p["web_digest"]


def change(token, rid, pair, body, confirm):
    if confirm:
        gate()
    with assistant.host_frame(token, rid, body.epoch, body.version, "remote-change") as (c, d, r, _):
        p = read(c, pair, lock=True)
        match(p, r)
        if not confirm:
            invalidate(c, pair=pair)
            return {"state": "revoked"}
        check(p["state"] == "claimed" and digits(p["proof"]) == body.check and p["phone_until"] > auth.now())
        session_check(c, p)
        c.execute(
            """UPDATE ce_remote_pairs SET state='revoked',revoked=?,purge=?,slot='',proof=NULL,
                   host_link=NULL,phone_link=NULL,revision=revision+1 WHERE run_id=? AND state='active'""",
            (auth.now(), auth.now() + DAY, rid),
        )
        until = min(d["expires"], r["expires"], auth.now() + 4 * 3600)
        c.execute(
            "UPDATE ce_remote_pairs SET state='active',expires=?,purge=?,revision=revision+1 WHERE pair_id=?",
            (until, until + DAY, pair),
        )
        return {"state": "active"}


def near(host):
    allowed = os.environ.get("CLASSECHO_NEAR_HOSTS", "").lower().split(",")
    if (
        auth.enabled("TEACHER_NEAR_MIC")
        and isinstance(host, str)
        and host in {name.strip() for name in allowed}
        and re.fullmatch(r"(?=.{4,180}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,}", host)
    ):
        return host
    return ""


def audience(pool):
    check(pool.round and pool.remaining)
    return auth.digest(
        auth.canonical(
            [
                pool.round["round_id"],
                pool.round["mode"],
                sorted(pool.remaining),
                sorted(pool.device.items()) if pool.round["mode"] == "online" else [],
            ]
        )
    )


def slot(p):
    if p["deadline"] <= auth.now():
        return {}
    return store.read({"draft_id": "phone/" + p["pair_id"], "teacher": p["teacher"], "content": p["slot"]})


def update(c, p, cmd, state, data=None, ttl=12, receipt=None):
    value = store.seal("phone/" + p["pair_id"], p["teacher"], data)
    c.execute(
        """UPDATE ce_remote_pairs SET revision=revision+1,seq=?,slot=?,deadline=? WHERE pair_id=?""",
        (cmd["sequence"], value, auth.now() + ttl, p["pair_id"]),
    )
    c.execute(
        """UPDATE ce_remote_commands SET state=?,receipt=? WHERE pair_id=? AND command_id=?""",
        (state, receipt, p["pair_id"], cmd["command_id"]),
    )


def current(c, p):
    if not p["seq"]:
        return None
    row = c.execute(
        "SELECT * FROM ce_remote_commands WHERE pair_id=? AND sequence=?", (p["pair_id"], p["seq"])
    ).fetchone()
    return dict(row) if row else None


def live(p):
    return p["state"] == "active" and min(p["phone_until"], p["host_until"]) > auth.now()


def approve_draw(c, run, body, pool):
    """Called by the original draw service inside its run writer lock, only before the first draw."""
    gate()
    p = read(c, body["remote_pair"], lock=True)
    match(p, run)
    session_check(c, p)
    ctrl = controls(c, p)
    check(not ctrl or ctrl["private_mode"])
    cmd = current(c, p)
    data = slot(p)
    check(
        live(p)
        and cmd
        and cmd["command_id"] == body["command_id"]
        and cmd["action"] == "draw"
        and cmd["state"] == "received"
        and data.get("scope") == audience(pool)
        and data["round"] == body["round_id"]
        and data["question"] == body.get("question", "")
    )


def drawn(c, body, receipt):
    # approve_draw already holds the pair lock. Do not introduce another validation
    # failure after the original draw service has written its business result.
    c.execute(
        "UPDATE ce_remote_commands SET state=?,receipt=? WHERE pair_id=? AND command_id=?",
        ("done" if receipt else "failed", receipt, body["remote_pair"], body["command_id"]),
    )
    c.execute(
        "UPDATE ce_remote_pairs SET slot='',revision=revision+1 WHERE pair_id=?", (body["remote_pair"],)
    )


SAFE_ACTIONS = {"stop", "timer"}
MOBILE_ACTIONS = {"ask", "prepare", "suggest", "dictate"}


def controls(c, p):
    return c.execute("SELECT * FROM ce_remote_controls WHERE pair_id=?", (p["pair_id"],)).fetchone()


def sync_controls(c, p, m):
    # Serialize privacy changes, command dispatch and draw approvals under the same pair lock.
    ctrl = controls(c, p)
    if "private" not in m:
        check(not ctrl)
        return
    private = m["private"]
    check(type(private) is bool)
    if not ctrl or bool(ctrl["private_mode"]) != private:
        check(private or p["state"] == "active")
        c.execute(
            """INSERT INTO ce_remote_controls(pair_id,private_mode) VALUES(?,?)
                 ON CONFLICT(pair_id) DO UPDATE SET private_mode=excluded.private_mode""",
            (p["pair_id"], int(private)),
        )
        cmd = current(c, p)
        if cmd and cmd["action"] not in SAFE_ACTIONS:
            abandon(c, p)
        else:
            c.execute("UPDATE ce_remote_pairs SET revision=revision+1 WHERE pair_id=?", (p["pair_id"],))
    if ctrl and m.get("stopped") and ctrl["interrupt"] == m["stopped"]:
        c.execute(
            "UPDATE ce_remote_controls SET stopped=interrupt,interrupt='' WHERE pair_id=?", (p["pair_id"],)
        )
        c.execute("UPDATE ce_remote_pairs SET revision=revision+1 WHERE pair_id=?", (p["pair_id"],))


def interrupt(c, p, m, ctrl):
    key = m.get("id")
    check(ctrl and set(m) == {"op", "id"} and isinstance(key, str) and KEY.fullmatch(key))
    if key in (ctrl["interrupt"], ctrl["stopped"]):
        return
    check(not ctrl["interrupt"])
    auth.limit(c, "phone-stop", p["teacher"], 90)
    c.execute("UPDATE ce_remote_controls SET interrupt=? WHERE pair_id=?", (key, p["pair_id"]))
    c.execute("UPDATE ce_remote_pairs SET revision=revision+1 WHERE pair_id=?", (p["pair_id"],))


def submit(c, p, message):
    action = message["op"]
    ctrl = controls(c, p)
    if ctrl and not ctrl["private_mode"] and action not in SAFE_ACTIONS:
        return False
    check(
        set(message) == {"op", "id", "seq", "value"}
        and (
            action in ("timer", "stop", "candidate", "hint", "text", "preview", "draw", "mic", "listen")
            or ctrl
            and action in MOBILE_ACTIONS
        )
    )
    key, seq, val = message["id"], message["seq"], message["value"]
    check(
        isinstance(key, str)
        and KEY.fullmatch(key)
        and type(seq) is int
        and isinstance(val, str)
        and len(val) <= 180
    )
    digest = hmac.digest(store.config.SECRET_KEY.encode(), auth.canonical(message).encode(), "sha256").hex()
    old = c.execute(
        "SELECT digest FROM ce_remote_commands WHERE pair_id=? AND command_id=?", (p["pair_id"], key)
    ).fetchone()
    if old:
        check(old["digest"] == digest and seq == p["seq"])
        return
    check(seq == p["seq"] + 1 and live(p))
    prior = current(c, p)
    check(
        not prior or prior["state"] not in ("sent", "received", "recognizing") or p["deadline"] <= auth.now()
    )
    auth.limit(c, "remote-action", p["teacher"], 60)
    data = {}
    if action in ("draw", "listen", "dictate"):
        data = slot(p)
        check(
            val
            and data.get("nonce") == val
            and prior
            and prior["state"] == ("review" if action == "draw" else "ready")
        )
    elif action in ("text", "ask", "prepare") or action == "suggest" and val:
        check(action != "prepare" or len(val) <= 120)
        check(val.strip() and val.isprintable())
        data = {"text": val.strip()}
    else:
        check(not val)
    mic_closed = action in ("mic", "listen", "dictate") and not near(p["near_host"])
    if action in ("draw", "preview", "prepare"):
        check(pilot.allowed(c, p, "draw"))
    c.execute(
        """INSERT INTO ce_remote_commands(pair_id,command_id,sequence,action,digest,state,expires)
                VALUES(?,?,?,?,?,'sent',?)""",
        (p["pair_id"], key, seq, action, digest, auth.now() + DAY),
    )
    update(
        c,
        p,
        {"command_id": key, "sequence": seq},
        "failed" if mic_closed else "sent",
        None if mic_closed else data,
        5,
    )


def ack(c, p, m, cmd):
    check(cmd and cmd["command_id"] == m.get("id") and cmd["state"] in ("received", "recognizing"))
    state = m.get("state")
    action = cmd["action"]
    value = m.get("value", "")
    check(isinstance(value, str) and len(value) <= 320)
    if (
        p["deadline"] <= auth.now()
        or state == "failed"
        or (action in ("mic", "listen", "dictate") and not near(p["near_host"]))
    ):
        update(c, p, cmd, "failed")
    elif state == "review" and action in ("preview", "prepare"):
        pool = Pool(c, p, time.time_ns() // 1000000)
        if (
            not pool.round
            or not pool.remaining
            or m.get("round") != pool.round["round_id"]
            or len(value) > 120
            or (
                action == "prepare"
                and value != (slot(p).get("text") if pool.round["mode"] == "online" else "")
            )
        ):
            update(c, p, cmd, "failed")
            return
        update(
            c,
            p,
            cmd,
            state,
            {
                "nonce": secrets.token_hex(16),
                "scope": audience(pool),
                "round": m["round"],
                "question": value,
                "mode": pool.round["mode"],
                "count": len(pool.remaining),
            },
            25,
        )
    elif state == "ready" and action == "mic" and near(p["near_host"]) and KEY.fullmatch(value):
        update(c, p, cmd, state, {"nonce": value}, 45)
    elif state == "recognizing" and action in ("listen", "dictate") and cmd["state"] == "received":
        update(c, p, cmd, state, ttl=14)
    elif state == "done" and action == "draw":
        row = draw_result(c, p, cmd)
        check(row)
        update(c, p, cmd, state, receipt=row["result_id"])
    else:
        check(state == "done" and action not in ("mic", "preview", "prepare"))
        update(
            c, p, cmd, state, {"text": value} if action in ("hint", "ask", "suggest", "dictate") else None, 20
        )


def draw_result(c, p, cmd):
    return c.execute(
        """SELECT r.result_id,d.shown FROM ce_draw_results r JOIN ce_draw_deliveries d
        ON d.result_id=r.result_id WHERE r.run_id=? AND r.command_id=?""",
        (p["run_id"], cmd["command_id"]),
    ).fetchone()


class Link:
    """One outstanding action per pair. UI drives a bounded exchange; no autonomous lease renewal."""

    def __init__(self, rid, hello, request=None):
        self.pair = hello["pair"]
        self.rid = rid
        check(isinstance(self.pair, str) and KEY.fullmatch(self.pair))
        self.role = "phone" if request else "host"
        self.request = request
        self.credential = hello["proof" if request else "token"]
        check(isinstance(self.credential, str) and 0 < len(self.credential) <= 512)
        self.generation = secrets.token_hex(16)
        self.revision = -1
        self.until = 0
        self.last = 0
        self.near = ""
        self.private = None
        self.first = True

    def exchange(self, m):
        gate()
        op = m["op"]
        host = self.role == "host"
        col = self.role + "_link"
        lease = self.role + "_until"
        now = auth.now()
        if not self.first:
            check(now - self.last < LEASE)
            if (
                op == "sync"
                and self.until > now
                and (
                    not host
                    or (
                        near(m.get("near")) == self.near
                        and m.get("private") is self.private
                        and not m.get("stopped")
                    )
                )
            ):
                with auth.transaction(False) as c:
                    row = c.execute(
                        "SELECT revision FROM ce_remote_pairs WHERE pair_id=?", (self.pair,)
                    ).fetchone()
                    if row and row["revision"] == self.revision:
                        return {"state": "same"}
        with auth.transaction(False) as c:
            head = read(c, self.pair)
            check(head["run_id"] == self.rid)
        if host:
            ctx = assistant.host_frame(self.credential, self.rid, head["epoch"], head["version"], None)
        else:
            ctx = phone_session(self.request, head)
        with ctx as values:
            c = values[0]
            if host:
                match(head, values[2])
            else:
                check(
                    values[1]["id"] == head["teacher"]
                    and values[2] == head["web_digest"]
                    and hmac.compare_digest(auth.digest(self.credential), head["proof"] or "")
                )
                web_run(c, head)
            p = read(c, self.pair, lock=True)
            if p["state"] != "open":
                session_check(c, p)
            if self.first:
                check(op == "sync")
                auth.limit(c, "remote-connect", p["teacher"], 36)
                # Never replay pending actions or reveal an old private result on a new connection.
                if p[col] or p["state"] == "active":
                    abandon(c, p)
                    c.execute("UPDATE ce_remote_controls SET interrupt='' WHERE pair_id=?", (p["pair_id"],))
                c.execute(
                    "UPDATE ce_remote_pairs SET " + col + "=?,revision=revision+1 WHERE pair_id=?",
                    (self.generation, self.pair),
                )
            else:
                check(p[col] == self.generation and p[lease] > now)
            self.last = now
            if host:
                sync_controls(c, p, m)
                self.private = m.get("private")
                self.near = near(m.get("near")) if self.private is not False else ""
                if self.near != p["near_host"]:
                    c.execute(
                        "UPDATE ce_remote_pairs SET near_host=?,revision=revision+1 WHERE pair_id=?",
                        (self.near, self.pair),
                    )
            if p[lease] <= now:
                c.execute("UPDATE ce_remote_pairs SET revision=revision+1 WHERE pair_id=?", (self.pair,))
            c.execute("UPDATE ce_remote_pairs SET " + lease + "=? WHERE pair_id=?", (now + LEASE, self.pair))
            p = read(c, self.pair)
            cmd = current(c, p)
            dispatch = False
            ctrl = controls(c, p)
            private = not ctrl or bool(ctrl["private_mode"])
            denied = False
            if op == "bye" and not host:
                invalidate(c, pair=self.pair)
                return {"state": "revoked"}
            if op != "sync":
                check(live(p))
                if host:
                    check(op == "ack")
                    if not ctrl or (
                        cmd
                        and cmd["state"] in ("received", "recognizing")
                        and (private or cmd["action"] in SAFE_ACTIONS)
                    ):
                        ack(c, p, m, cmd)
                elif op == "interrupt":
                    interrupt(c, p, m, ctrl)
                else:
                    denied = submit(c, p, m) is False
            elif cmd and cmd["state"] in ("sent", "received", "recognizing"):
                if (
                    not live(p)
                    or p["deadline"] <= now
                    or (cmd["action"] in ("mic", "listen", "dictate") and not near(p["near_host"]))
                ):
                    update(c, p, cmd, "unknown")
                elif host and cmd["state"] == "sent":
                    dispatch = True
                    update(c, p, cmd, "received", slot(p), 10)
            p = read(c, self.pair)
            self.revision = p["revision"]
            self.until = min(now + 3, p["expires"], p["deadline"] if p["deadline"] > now else now + 3)
            self.first = False
            out = {
                "state": p["state"],
                "online": live(p),
                "seq": p["seq"],
                "near": near(p["near_host"]),
                "draw": private and pilot.allowed(c, p, "draw"),
            }
            if ctrl:
                ctrl = controls(c, p)
                out.update(private=private, interrupt=ctrl["interrupt"], stopped=ctrl["stopped"])
                if denied:
                    out["denied"] = True
            if host and p["state"] == "claimed" and p["phone_until"] > now:
                out["check"] = digits(p["proof"])
            cmd = current(c, p)
            if cmd and p["state"] == "active":
                action = cmd["action"]
                if not private and action not in SAFE_ACTIONS:
                    return out
                out.update(id=cmd["command_id"], action=action, progress=cmd["state"])
                data = slot(p)
                if action == "draw":
                    result = draw_result(c, p, cmd)
                    if result:
                        out.update(
                            receipt=result["result_id"], progress="shown" if result["shown"] else "done"
                        )
                if not host and live(p) and cmd["state"] in ("review", "ready", "done"):
                    if action == "mic" and not out["near"]:
                        data = {}
                    out.update(
                        {k: v for k, v in data.items() if k in ("text", "nonce", "question", "count", "mode")}
                    )
                if dispatch and live(p) and cmd["state"] == "received" and not out.get("receipt"):
                    out["dispatch"] = True
                    out["value"] = data.get("text", data.get("nonce", ""))
            return out

    def leave(self):
        col = self.role + "_link"
        with auth.transaction() as c:
            row = c.execute(
                "SELECT * FROM ce_remote_pairs WHERE pair_id=? AND " + col + "=?" + auth.lock(c),
                (self.pair, self.generation),
            ).fetchone()
            if not row:
                return
            abandon(c, dict(row))
            c.execute(
                "UPDATE ce_remote_pairs SET " + col + "=NULL," + self.role + "_until=0 WHERE pair_id=?",
                (self.pair,),
            )


def abandon(c, p):
    c.execute(
        """UPDATE ce_remote_commands SET state='unknown' WHERE pair_id=? AND sequence=?
              AND state IN ('sent','received','recognizing','review','ready')""",
        (p["pair_id"], p["seq"]),
    )
    c.execute("UPDATE ce_remote_pairs SET slot='',revision=revision+1 WHERE pair_id=?", (p["pair_id"],))


async def serve(ws, rid):
    link = None
    try:
        gate()
        check(not ws.url.query)
        request = None
        if ws.headers.get("origin"):
            headers = list(ws.scope["headers"]) + [(b"x-classecho-intent", b"remote-v1")]
            request = Request(
                dict(
                    ws.scope,
                    type="http",
                    method="POST",
                    headers=headers,
                    scheme="https" if ws.url.scheme == "wss" else "http",
                )
            )
            require_same_origin(request)
        await ws.accept()
        while True:
            raw = await asyncio.wait_for(ws.receive_text(), 5)
            check(len(raw) <= 2048)
            m = json.loads(raw)
            check(isinstance(m, dict))
            if not link:
                link = Link(rid, m, request)
            reply = await run_in_threadpool(link.exchange, m)
            await asyncio.wait_for(ws.send_json(reply), 3)
            if reply["state"] == "revoked":
                return
            if m["op"] == "sync":
                await asyncio.sleep(0.24)
    except (HTTPException, WebSocketDisconnect, ValueError, TypeError, KeyError, TimeoutError, RuntimeError):
        pass
    finally:
        if link and not link.first:
            await run_in_threadpool(link.leave)
        with suppress(RuntimeError, WebSocketDisconnect):
            await ws.close(code=1008)
