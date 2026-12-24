"""Explicit, short-lived software handoffs. No local paths or classroom media."""

import hashlib
import hmac
import json
import os
import re
import secrets
import stat
import time

from fastapi import HTTPException
from fastapi.responses import Response, StreamingResponse

from .. import config
from ..schemas.software_tools import SUFFIXES
from . import classecho_companion as bridge
from . import classecho_identity as auth
from . import classecho_lan as lan
from . import classecho_runs as runs
from . import file_service, software_library
from .download_policy import ensure_download_allowed

BLOCK = 1024 * 1024
MAX_SIZE = 512 * BLOCK
LEASE = lan.LEASE


def available():
    return bridge.available() and auth.enabled("RESOURCES")


def check():
    if not available():
        raise HTTPException(404, "课声资源未开放")


def denied():
    raise HTTPException(403, "请核对两端账号、课堂授权与工具权限")


def expired():
    raise HTTPException(410, "资源或授权已变化，请重新选择")


def busy():
    raise HTTPException(
        429, "正在排队，请稍候", headers={"Retry-After": str(3 + secrets.randbelow(5))}
    )


def resource(c, user, identity, revision, known=None):
    item = software_library.get_tool(c, user, identity)
    size = item["file_size"]
    ensure_download_allowed(size, resource_label="安装包")
    if not 0 < size <= MAX_SIZE:
        raise HTTPException(413, "该文件请用网页下载")
    if (
        item["revision"] != revision
        or not item["filename"].lower().endswith(SUFFIXES)
        or not re.fullmatch("[a-f0-9]{64}", item["file_hash"])
    ):
        expired()
    if known and (known["digest"], known["size_bytes"]) != (item["file_hash"], size):
        expired()
    try:
        path = file_service.resolve_global_file_path(item["file_hash"])
        if (
            not path
            or path.is_symlink()
            or not path.is_file()
            or path.stat().st_size != size
        ):
            expired()
        roots = (file_service.GLOBAL_FILES_DIR, *file_service.GLOBAL_FILES_LEGACY_DIRS)
        if not any(
            path.resolve(strict=True).is_relative_to(root.resolve()) for root in roots
        ):
            expired()
    except (OSError, RuntimeError):
        expired()
    return item, path


def reserve(request, body):
    check()
    web = bridge.web_identity(request, "resource-v1")
    with auth.transaction() as c:
        d = {"role": web["role"], "actor": int(web["id"])}
        if not auth.in_cohort(d["role"]) or (body.purpose == "share" and not auth.permitted("LAN_RESOURCE")):
            denied()
        sid = bridge._session(c, d, auth.digest(web["session_id"]))
        if sid != auth.digest(web["session_id"]):
            denied()
        user, _ = auth.active_account(c, d["role"], d["actor"])
        item, _ = resource(c, user, body.resource_id, body.revision)
        if body.purpose == "share" and (
            d["role"] != "teacher" or item["scope_level"] == "private"
        ):
            denied()
        auth.limit(c, "resource_intent", [d["role"], d["actor"]], 20)
        now = auth.now()
        intent = secrets.token_hex(16)
        c.execute("DELETE FROM ce_resource_grants WHERE expires<?", (now - 86400,))
        c.execute("DELETE FROM ce_resource_slots WHERE expires<?", (now - 60,))
        c.execute(
            """INSERT INTO ce_resource_grants(grant_id,intent,role,actor,web_digest,tool_id,
                     revision,digest,size_bytes,purpose,state,issued,touched,expires)
                     VALUES (?,?,?,?,?,?,?,?,?,?,'pending',?,?,?)""",
            (
                secrets.token_hex(16),
                auth.digest(intent),
                d["role"],
                d["actor"],
                sid,
                body.resource_id,
                body.revision,
                item["file_hash"],
                item["file_size"],
                body.purpose,
                now,
                now,
                now + 60,
            ),
        )
        return {"intent": intent}


def scope(c, d, g, *, exclusive=False):
    r = runs.row(c, g["run_id"], write=True, shared=not exclusive)
    if not auth.in_cohort(d["role"], r["offering"]) or (
        (dict(g).get("purpose") == "share" or dict(g).get("offer")) and not auth.permitted("LAN_RESOURCE")
    ):
        denied()
    now = auth.now()
    if (
        (r["epoch"], r["version"]) != (g["epoch"], g["version"])
        or r["status"] != "live"
        or min(r["expires"], r["policy_until"]) <= now
    ):
        expired()
    if (
        "resource" not in json.loads(r["policy"])
        or not runs._member(c, d, r["run_id"])
        or not runs._host_valid(c, r)
    ):
        denied()
    runs._scope(c, d, r["offering"], r["lesson"])
    return r


def current(c, d, g):
    if g["expires"] <= auth.now() or g["state"] in ("pending", "cancelled", "bad"):
        expired()
    if (g["device_id"], g["role"], g["actor"]) != (
        d["device_id"],
        d["role"],
        d["actor"],
    ):
        denied()
    if g["web_digest"] and g["web_digest"] != bridge._session(c, d):
        denied()
    item, path = resource(c, d["user"], g["tool_id"], g["revision"], g)
    if g["purpose"] == "share" and item["scope_level"] == "private":
        denied()
    return item, path


def publisher(c, r, nodes):
    row = c.execute(
        """SELECT * FROM ce_resource_grants WHERE run_id=? AND state='sharing'
        AND device_id=? AND epoch=? AND version=? AND expires>? AND touched>?""",
        (
            r["run_id"],
            r["host"],
            r["epoch"],
            r["version"],
            auth.now(),
            auth.now() - LEASE,
        ),
    ).fetchone()
    if (
        not row
        or row["node"] not in nodes
        or nodes[row["node"]]["device_id"] != r["host"]
    ):
        return None
    return dict(row)


def check_peer(c, g):
    row = c.execute(
        "SELECT * FROM ce_devices WHERE device_id=? AND revoked IS NULL AND expires>?",
        (g["device_id"], auth.now()),
    ).fetchone()
    if not row:
        denied()
    d = dict(row)
    d["user"] = auth.validate(c, d)
    return current(c, d, g)[0]


def endpoint(c, r, d, node):
    if not node:
        return {}, None
    if not lan.available():
        denied()
    nodes = lan._nodes(c, r)
    if node not in nodes or nodes[node]["device_id"] != d["device_id"]:
        denied()
    return nodes, publisher(c, r, nodes) if auth.permitted("LAN_RESOURCE") else None


def metadata(g, item, shared):
    return {
        "grant_id": g["grant_id"],
        "purpose": g["purpose"],
        "resource_id": g["tool_id"],
        "revision": g["revision"],
        "digest": g["digest"],
        "size": g["size_bytes"],
        "filename": item["filename"],
        "name": item["name"],
        "expires": g["expires"],
        "lan": bool(shared),
        "origin": auth.enabled("RESOURCE_ORIGIN"),
        "state": g["state"],
    }


def grant(token, body):
    check()
    if bool(body.intent) == bool(body.offer):
        denied()
    with auth.transaction() as c:
        d = auth.bearer(c, token, write=True)
        r = scope(c, d, body.model_dump())
        _nodes, offer = endpoint(c, r, d, body.node)
        auth.limit(c, "resources", d["device_id"], 40)
        now = auth.now()
        deadline = min(r["policy_until"], r["expires"], d["expires"], now + 1800)
        if body.intent:
            row = c.execute(
                "SELECT * FROM ce_resource_grants WHERE intent=?" + auth.lock(c),
                (auth.digest(body.intent),),
            ).fetchone()
            if not row or row["state"] != "pending" or row["expires"] <= now:
                expired()
            g = dict(row)
            if g["purpose"] == "share" and (
                not auth.permitted("LAN_RESOURCE") or d["device_id"] != r["host"] or not body.node
            ):
                denied()
            g.update(
                run_id=body.run_id,
                device_id=d["device_id"],
                epoch=r["epoch"],
                version=r["version"],
                node=body.node,
                state="granted",
                expires=deadline,
            )
            item, _ = current(c, d, g)
            c.execute(
                """UPDATE ce_resource_grants SET run_id=?,device_id=?,epoch=?,version=?,node=?,
                         expires=?,state='granted' WHERE grant_id=?""",
                (
                    body.run_id,
                    d["device_id"],
                    r["epoch"],
                    r["version"],
                    body.node,
                    deadline,
                    g["grant_id"],
                ),
            )
        else:
            if not offer or offer["grant_id"] != body.offer or d["role"] != "student":
                expired()
            check_peer(c, offer)
            item, _ = resource(c, d["user"], offer["tool_id"], offer["revision"], offer)
            g = dict(
                offer,
                grant_id=secrets.token_hex(16),
                purpose="save",
                expires=deadline,
                state="granted",
            )
            c.execute(
                """INSERT INTO ce_resource_grants(grant_id,role,actor,tool_id,revision,digest,size_bytes,
                purpose,device_id,run_id,epoch,version,node,offer,state,issued,touched,expires)
                VALUES (?,?,?,?,?,?,?,'save',?,?,?,?,?,?,'granted',?,?,?)""",
                (
                    g["grant_id"],
                    d["role"],
                    d["actor"],
                    g["tool_id"],
                    g["revision"],
                    g["digest"],
                    g["size_bytes"],
                    d["device_id"],
                    body.run_id,
                    r["epoch"],
                    r["version"],
                    body.node,
                    body.offer,
                    now,
                    now,
                    deadline,
                ),
            )
        shared = (
            d["role"] == "student"
            and offer
            and offer["tool_id"] == g["tool_id"]
            and offer["revision"] == g["revision"]
        )
        result = metadata(g, item, shared)
        if shared:
            result["offer"] = offer["grant_id"]
        # An interrupted receipt must survive a process restart without storing
        # the output path or letting a new user acknowledge the former user's file.
        if g["purpose"] == "save":
            last = c.execute(
                """SELECT state FROM ce_resource_grants WHERE role=? AND actor=?
                    AND tool_id=? AND revision=? AND digest=? AND state IN ('delivering','saved')
                    AND touched>? ORDER BY touched DESC, issued DESC LIMIT 1""",
                (
                    d["role"],
                    d["actor"],
                    g["tool_id"],
                    g["revision"],
                    g["digest"],
                    now - 86400,
                ),
            ).fetchone()
            if last:
                result["previous"] = last["state"]
        return result


def lookup(c, d, key, lock=False):
    row = c.execute(
        "SELECT * FROM ce_resource_grants WHERE grant_id=? AND device_id=?"
        + (auth.lock(c) if lock else ""),
        (key, d["device_id"]),
    ).fetchone()
    if not row:
        denied()
    return dict(row)


def slot(c, g, stream=None):
    now = auth.now()
    row = c.execute(
        """INSERT INTO ce_resource_slots(run_id,grant_id,expires,stream_id,stream_until)
        VALUES(?,?,?,?,?) ON CONFLICT(run_id) DO UPDATE SET grant_id=excluded.grant_id,
        expires=excluded.expires,stream_id=excluded.stream_id,stream_until=excluded.stream_until
        WHERE (ce_resource_slots.grant_id=excluded.grant_id OR ce_resource_slots.expires<=?)
        AND (ce_resource_slots.stream_until<=? OR ce_resource_slots.stream_id=excluded.stream_id)
        RETURNING grant_id""",
        (
            g["run_id"],
            g["grant_id"],
            now + LEASE,
            stream,
            now + LEASE if stream else 0,
            now,
            now,
        ),
    ).fetchone()
    if not row:
        busy()


def action(token, body):
    check()
    with auth.transaction() as c:
        d = auth.bearer(c, token, write=True)
        g = lookup(c, d, body.grant_id)
        op = body.action
        if op == "status" or (op == "saved" and g["state"] == "saved"):
            return {"state": g["state"], "saved_at": g["saved_at"]}
        if op == "cancel":
            c.execute(
                """UPDATE ce_resource_grants SET state='cancelled' WHERE grant_id=?
                         AND state NOT IN ('saved','bad')""",
                (g["grant_id"],),
            )
            c.execute(
                "DELETE FROM ce_resource_slots WHERE grant_id=?", (g["grant_id"],)
            )
            return {"state": "cancelled" if g["state"] != "saved" else "saved"}
        r = scope(c, d, g, exclusive=op in ("share", "bad"))
        g = lookup(c, d, body.grant_id, True)
        item, _ = current(c, d, g)
        if op == "check":
            return metadata(g, item, False)
        if g["state"] == "saved" or (g["state"] == "delivering" and op != "saved"):
            expired()
        now = auth.now()
        new, offer_id = g["state"], g["offer"]
        if op == "origin":
            if not auth.enabled("RESOURCE_ORIGIN") or g["state"] == "sharing":
                denied()
            slot(c, g)
            new = "origin"
        elif op == "share":
            if (
                g["purpose"] != "share"
                or g["device_id"] != r["host"]
                or body.digest != g["digest"]
                or body.source not in ("cache", "origin")
            ):
                denied()
            if body.source == "origin" and g["state"] != "origin":
                denied()
            endpoint(c, r, d, g["node"])
            c.execute(
                """UPDATE ce_resource_grants SET state='cancelled' WHERE run_id=? AND state='sharing'
                         AND grant_id<>?""",
                (r["run_id"], g["grant_id"]),
            )
            new = "sharing"
        elif op == "queue":
            _, offer = endpoint(c, r, d, g["node"])
            if (
                d["role"] != "student"
                or not offer
                or g["tool_id"] != offer["tool_id"]
                or g["revision"] != offer["revision"]
                or (offer_id and offer_id != offer["grant_id"])
            ):
                expired()
            check_peer(c, offer)
            c.execute(
                """UPDATE ce_resource_grants SET state='cancelled' WHERE device_id=?
                        AND state='waiting' AND grant_id<>? AND offer=?""",
                (d["device_id"], g["grant_id"], offer["grant_id"]),
            )
            new, offer_id = "waiting", offer["grant_id"]
        elif op == "release":
            if g["purpose"] != "save" or not body.source or body.digest != g["digest"]:
                denied()
            if (
                body.source != "cache"
                and g["state"] != {"origin": "origin", "lan": "waiting"}[body.source]
            ):
                denied()
            if body.source == "lan":
                _, active = endpoint(c, r, d, g["node"])
                if not active or active["grant_id"] != offer_id:
                    expired()
                check_peer(c, active)
            new = "delivering"
        elif op == "saved":
            if (
                g["state"] != "delivering"
                or body.digest != g["digest"]
                or body.source != g["source"]
            ):
                denied()
            new = "saved"
        elif op == "bad":
            if g["state"] == "waiting":
                c.execute(
                    "UPDATE ce_resource_grants SET state='bad' WHERE grant_id=? AND state='sharing'",
                    (offer_id,),
                )
            new = "bad"
        c.execute(
            """UPDATE ce_resource_grants SET state=?,offer=?,touched=?,source=?,saved_at=?
                     WHERE grant_id=?""",
            (
                new,
                offer_id,
                now,
                body.source,
                now if new == "saved" else None,
                g["grant_id"],
            ),
        )
        if new != "origin":
            c.execute(
                "DELETE FROM ce_resource_slots WHERE grant_id=?", (g["grant_id"],)
            )
        return {"state": new}


def projection(c, d, r, me, host, nodes, body, stamp):
    """Additional grants never enter the temporary transfer list or its fingerprint."""
    if (
        not available()
        or not auth.permitted("LAN_RESOURCE")
        or not auth.in_cohort(d["role"], r["offering"])
        or not body.resource_client
        or "resource" not in json.loads(r["policy"])
    ):
        return None
    g = publisher(c, r, nodes)
    if not g:
        return None
    try:
        if me == host:
            if body.resource_grant != g["grant_id"]:
                return None
            item, _ = current(c, d, g)
        else:
            check_peer(c, g)
            item, _ = resource(c, d["user"], g["tool_id"], g["revision"], g)
    except HTTPException:
        return None
    data = {
        "offer": g["grant_id"],
        "name": item["name"],
        "size": g["size_bytes"],
        "filename": item["filename"],
        "edges": [],
    }
    if me == host:
        c.execute(
            "UPDATE ce_resource_grants SET touched=? WHERE grant_id=? AND state='sharing'",
            (stamp, g["grant_id"]),
        )
        data["received"] = c.execute(
            "SELECT COUNT(*) AS n FROM ce_resource_grants WHERE offer=? AND state='saved'",
            (g["grant_id"],),
        ).fetchone()["n"]
    elif body.resource_grant:
        try:
            queued = lookup(c, d, body.resource_grant)
            if queued["state"] != "waiting" or queued["offer"] != g["grant_id"]:
                return data
            current(c, d, queued)
        except HTTPException:
            return None
        ok = c.execute(
            """UPDATE ce_resource_grants SET touched=? WHERE grant_id=? AND offer=? AND node=?
               AND device_id=? AND state='waiting' AND expires>?""",
            (stamp, body.resource_grant, g["grant_id"], me, d["device_id"], stamp),
        )
        if not ok.rowcount:
            return data
    else:
        return data
    # Admission order is independent of heartbeat order. At most three links
    # can be issued at once and the client shares the existing three file slots.
    rows = c.execute(
        """SELECT * FROM ce_resource_grants WHERE offer=? AND state='waiting'
               AND touched>? AND expires>? ORDER BY issued,grant_id LIMIT 3""",
        (g["grant_id"], stamp - LEASE, stamp),
    ).fetchall()
    for row in rows:
        receiver = row["node"]
        if receiver not in nodes or nodes[receiver]["device_id"] != row["device_id"]:
            continue
        if me != host and (receiver != me or row["grant_id"] != body.resource_grant):
            continue
        try:
            if me == host:
                check_peer(c, row)
        except HTTPException:
            continue
        remote = nodes[receiver if me == host else host]
        key = auth.canonical(
            [
                "ce-resource-1",
                r["run_id"],
                r["epoch"],
                r["version"],
                g["grant_id"],
                row["grant_id"],
                g["digest"],
                nodes[host]["pin"],
                nodes[receiver]["pin"],
            ]
        )
        data["edges"].append(
            {
                "kind": "resource",
                "job": g["grant_id"],
                "edge": row["grant_id"],
                "side": "send" if me == host else "receive",
                "address": remote["address"],
                "port": remote["port"],
                "secret": hmac.new(
                    config.SECRET_KEY.encode(), key.encode(), hashlib.sha256
                ).hexdigest(),
                "expires": min(
                    stamp + LEASE,
                    nodes[host]["expires"],
                    nodes[receiver]["expires"],
                    row["expires"],
                    g["expires"],
                ),
            }
        )
    return data


def _range(request, size, etag):
    ranges = request.headers.getlist("range")
    if not ranges:
        return 0, size - 1, 200
    if request.headers.get("if-range", etag) != etag:
        raise HTTPException(412, "资源已变更，请重新核验")
    invalid = HTTPException(
        416, "请使用有效的单段下载", headers={"Content-Range": f"bytes */{size}"}
    )
    match = re.fullmatch(r"bytes=([0-9]{0,18})-([0-9]{0,18})", ranges[0])
    if len(ranges) != 1 or not match or not any(match.groups()):
        raise invalid
    left, right = match.groups()
    start = int(left) if left else max(0, size - int(right))
    end = min(int(right), size - 1) if left and right else size - 1
    if start > end:
        raise invalid
    return start, end, 206


def _source(c, token, key):
    check()
    if not auth.enabled("RESOURCE_ORIGIN"):
        denied()
    d = auth.bearer(c, token)
    g = lookup(c, d, key)
    scope(c, d, g)
    if g["state"] != "origin":
        denied()
    _item, path = current(c, d, g)
    return g, path


def stream(request, token, key):
    # Never keep a database connection while waiting for a client or the disk.
    stream_id = secrets.token_hex(16)
    head = request.method == "HEAD"
    with auth.transaction(not head) as c:
        g, path = _source(c, token, key)
        size = g["size_bytes"]
        etag = '"' + g["digest"] + '"'
        start, end, code = _range(request, size, etag)
        if not head:
            slot(c, g, stream_id)
    headers = {
        "Content-Length": str(end - start + 1),
        "Accept-Ranges": "bytes",
        "ETag": etag,
        "Cache-Control": "private, no-store",
        "Content-Encoding": "identity",
        "Content-Disposition": "attachment",
        "X-Content-Type-Options": "nosniff",
    }
    if code == 206:
        headers["Content-Range"] = f"bytes {start}-{end}/{size}"
    if head:
        return Response(
            status_code=code, headers=headers, media_type="application/octet-stream"
        )

    def blocks():
        try:
            left = end - start + 1
            with path.open("rb") as f:
                st = os.fstat(f.fileno())
                if (
                    not stat.S_ISREG(st.st_mode)
                    or st.st_size != size
                    or not os.path.samestat(st, path.stat())
                ):
                    raise OSError("resource changed")
                f.seek(start)
                # One active source per class. Pace individual responses below
                # the classroom egress budget, leaving room for control traffic.
                rate = 512 * 1024
                next_send = time.monotonic()
                recheck = next_send + 5
                while left:
                    delay = next_send - time.monotonic()
                    if delay > 0:
                        time.sleep(delay)
                    if time.monotonic() >= recheck:
                        with auth.transaction() as c:
                            live, fresh = _source(c, token, key)
                            if fresh != path:
                                expired()
                            slot(c, live, stream_id)
                        recheck = time.monotonic() + 5
                    part = f.read(min(65536, left))
                    if not part:
                        raise OSError("resource truncated")
                    next_send = time.monotonic() + len(part) / rate
                    left -= len(part)
                    yield part
        finally:
            with auth.transaction() as c:
                c.execute(
                    "UPDATE ce_resource_slots SET stream_id=NULL,stream_until=0 WHERE stream_id=?",
                    (stream_id,),
                )

    return StreamingResponse(
        blocks(),
        status_code=code,
        headers=headers,
        media_type="application/octet-stream",
    )
