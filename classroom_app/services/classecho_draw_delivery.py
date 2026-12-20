"""Private draw delivery. Only a live, authenticated target may read an envelope."""

import base64
import hmac
import unicodedata

from cryptography.fernet import Fernet, InvalidToken
from fastapi import HTTPException

from .. import config
from . import classecho_assistant as assistant
from . import classecho_draw_pool as pool
from .classecho_companion import _reject
from .classecho_learning import stale

INVITE_MS = 20_000
EXTEND_MS = 10_000
ACTIVE = ("pending", "received", "shown", "more")
ACTIVE_SQL = "('pending','received','shown','more')"
RECEIPTS = {
    "received": ("pending",),
    "shown": ("received",),
    "ready": ("shown", "more"),
    "more": ("shown",),
    "skip": ("shown", "more"),
}


def _key(result_id, device):
    secret = config.SECRET_KEY.encode()
    if len(secret) < 16 or secret == b"DEFAULT_WEAK_SECRET_KEY_REPLACE_ME":
        raise HTTPException(503, "本校未启用题干中转，请改为仅提醒")
    context = f"ce-draw-envelope-v1/{result_id}/{device}".encode()
    return Fernet(base64.urlsafe_b64encode(hmac.digest(secret, context, "sha256")))


def seal(cmd, result_id, device):
    text = cmd.get("question", "")
    if not text and not cmd.get("relay"):
        return None
    if not device or cmd.get("relay") is not True:
        raise HTTPException(422, "发送题干需要单独确认")
    if (not text.strip() or len(text) > 120 or any(unicodedata.category(x).startswith("C") for x in text)
            or assistant._PRIVATE.search(unicodedata.normalize("NFKC", text))):
        raise HTTPException(422, "请检查题干，仅保留不含敏感资料的简短提问")
    return _key(result_id, device).encrypt(text.strip().encode()).decode("ascii")


def expire(c, run, now):
    c.execute(
        f"""UPDATE ce_draw_deliveries SET state='expired',envelope=NULL
            WHERE run_id=? AND state IN {ACTIVE_SQL} AND expires_ms<=?""", (run["run_id"], now)
    )


def invalidate(c, rid, device_id=None):
    """Caller already has the run lock. Locks, handoffs and exits revoke access."""
    args = (rid,) if device_id is None else (rid, device_id)
    where = "run_id=?" if device_id is None else "run_id=? AND device_id=?"
    c.execute("DELETE FROM ce_draw_presence WHERE " + where, args)
    c.execute(
        f"""UPDATE ce_draw_deliveries SET state=?,revision=revision+1,envelope=NULL
            WHERE {where} AND state IN {ACTIVE_SQL}""",
        ("revoked" if device_id is None else "offline", *args),
    )


def active(c, rid):
    return c.execute(
        f"SELECT * FROM ce_draw_deliveries WHERE run_id=? AND state IN {ACTIVE_SQL}", (rid,)
    ).fetchone()


def _leased(c, run, device, now):
    return c.execute(
        """SELECT 1 FROM ce_draw_presence WHERE run_id=? AND device_id=? AND epoch=? AND version=?
           AND seen_ms>? AND seen_ms<=?""",
        (run["run_id"], device, run["epoch"], run["version"], now - pool.LEASE_MS, now),
    ).fetchone()


def student(c, d, run, cmd, now):
    rid, device, op = run["run_id"], d["device_id"], cmd["op"]
    current = c.execute(
        f"""SELECT i.* FROM ce_draw_deliveries i JOIN ce_draw_results r ON r.result_id=i.result_id
            WHERE i.run_id=? AND i.device_id=? AND r.actor=? AND i.epoch=? AND i.version=?
            AND i.expires_ms>? AND i.state IN {ACTIVE_SQL}""",
        (rid, device, d["actor"], run["epoch"], run["version"], now),
    ).fetchone()
    if not current:
        if op != "fetch":
            stale()
        return None
    if not _leased(c, run, device, now) or d["actor"] in pool.presenting(c, run, now):
        _reject()
    item = {k: current[k] for k in ("result_id", "revision", "state", "expires_ms")}
    if op != "fetch":
        if (item["result_id"] != cmd["result_id"] or item["revision"] != cmd["revision"]
                or item["state"] not in RECEIPTS[op]):
            stale()
        c.execute(
            """UPDATE ce_draw_deliveries SET state=?,
                    shown=CASE WHEN ?='shown' THEN 1 ELSE shown END,
                    envelope=CASE WHEN ? IN ('ready','skip') THEN NULL ELSE envelope END
               WHERE result_id=?""",
            (op, op, op, item["result_id"]),
        )
        if op in ("ready", "skip"):
            return None
        item["state"] = op
    try:
        item["question"] = (_key(item["result_id"], device).decrypt(current["envelope"].encode()).decode()
                            if current["envelope"] else "")
    except InvalidToken as exc:
        raise HTTPException(409, "题目暂不可用，请联系教师") from exc
    return item


def modify(c, run, cmd, row, candidates, now):
    rid, op, result = run["run_id"], cmd["op"], row["result_id"]
    if row["revision"] != cmd["revision"]:
        stale()
    old, actor = row["state"], row["actor"]
    state, until = old, row["expires_ms"]
    extended, device, envelope = row["extended"], row["device_id"], row["envelope"]
    if op == "extend":
        if old not in ACTIVE or extended or device not in candidates.live:
            stale()
        extended = 1
        until = min(until + EXTEND_MS, run["expires"] * 1000)
        if until <= row["expires_ms"]:
            stale()
        if old == "more":
            state = "shown"
    elif op == "resend":
        if (old not in ("expired", "offline") or until > now or row["confirmed"] or active(c, rid)
                or not candidates.round or row["round_id"] != candidates.round["round_id"]):
            stale()
        device = candidates.device.get(actor)
        if not device:
            raise HTTPException(409, "原同学暂不可达")
        state = "pending"
        until = min(now + INVITE_MS, run["expires"] * 1000)
        envelope = seal(cmd, result, device)
    elif op == "revoke":
        if old not in ACTIVE or row["confirmed"]:
            stale()
        state, envelope = "revoked", None
    elif op in ("confirm", "correct"):
        if bool(row["confirmed"]) == (op == "confirm") or old == "revoked":
            stale()
        c.execute("UPDATE ce_draw_results SET confirmed=?,confirmed_at_ms=? WHERE result_id=?",
                  (int(op == "confirm"), now, result))
        if old in ACTIVE:
            state = "oral"
        until, envelope = 0, None
    else:
        stale()
    c.execute(
        """UPDATE ce_draw_deliveries SET device_id=?,epoch=?,version=?,state=?,expires_ms=?,
                revision=revision+1,extended=?,envelope=? WHERE result_id=?""",
        (device, run["epoch"], run["version"], state, until, extended, envelope, result),
    )
