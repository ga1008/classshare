"""ClassEcho local sessions. This service never accepts a file, path, media frame or manifest."""

import hashlib
import hmac
import ipaddress
import json
import os
from uuid import uuid4

from fastapi import HTTPException

from .. import config
from . import classecho_identity as auth
from . import classecho_runs as runs
from .ai_workspace_policy import students_with_active_exam
from .offering_membership_service import offering_student_where

LEASE = 18
MAX_STUDENTS = 40
NETWORKS = tuple(
    map(
        ipaddress.ip_network,
        ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "127.0.0.0/8"),
    )
)
REQUIRES = {
    "present": "watch",
    "distribute": "submit",
    "collect": "submit",
    "group": "group_transfer",
    "direct": "group_transfer",
}


def networks():
    if (
        not auth.enabled("LAN")
        or not config.SECRET_KEY
        or config.SECRET_KEY.startswith("DEFAULT_WEAK_")
    ):
        return []
    result = []
    for raw in os.getenv("CLASSECHO_LAN_CIDRS", "").split(","):
        try:
            net = ipaddress.IPv4Network(raw.strip())
        except ValueError:
            return []
        if net.prefixlen < 16 or not any(
            net.subnet_of(allowed) for allowed in NETWORKS
        ):
            return []
        if any(net.overlaps(prior) for prior in result):
            return []
        result.append(net)
    return result


def available():
    return bool(networks())


def _zone(value, zones=None):
    try:
        ip = ipaddress.IPv4Address(value)
    except ValueError:
        return None
    return next(
        (
            net
            for net in (networks() if zones is None else zones)
            if ip in net and ip not in (net.network_address, net.broadcast_address)
        ),
        None,
    )


def _stop(c, job):
    c.execute(
        "UPDATE ce_lan_jobs SET phase='stopped' WHERE job=? AND phase NOT IN ('closed','stopped')",
        (job,),
    )
    c.execute(
        """UPDATE ce_lan_edges SET state='stopped',changed=? WHERE job=?
                 AND state NOT IN ('received','declined','stopped')""",
        (auth.now(), job),
    )


def invalidate(c, rid, device=None):
    """Run transitions and departure fence off the previous endpoint, even on immediate rejoin."""
    if not device:
        c.execute(
            """UPDATE ce_lan_edges SET state='stopped',changed=?
                     WHERE job IN (SELECT job FROM ce_lan_jobs WHERE run_id=? AND phase NOT IN ('closed','stopped'))
                     AND state NOT IN ('received','declined','stopped')""",
            (auth.now(), rid),
        )
        c.execute(
            """UPDATE ce_lan_jobs SET phase='stopped'
                     WHERE run_id=? AND phase NOT IN ('closed','stopped')""",
            (rid,),
        )
        c.execute("DELETE FROM ce_lan_nodes WHERE run_id=?", (rid,))
        return
    node = c.execute(
        "SELECT node FROM ce_lan_nodes WHERE run_id=? AND device_id=?", (rid, device)
    ).fetchone()
    if not node:
        return
    n = node["node"]
    for j in c.execute(
        """SELECT job FROM ce_lan_jobs WHERE run_id=? AND (host=? OR source=?)
                           AND phase NOT IN ('closed','stopped')""",
        (rid, n, n),
    ).fetchall():
        _stop(c, j["job"])
    c.execute(
        """UPDATE ce_lan_edges SET state='stopped',changed=? WHERE (sender=? OR receiver=?)
                 AND state NOT IN ('received','declined','stopped')""",
        (auth.now(), n, n),
    )
    c.execute("DELETE FROM ce_lan_nodes WHERE node=?", (n,))


def _check(c, d, rid, body, shared):
    if not available():
        raise HTTPException(403, "本教室未开放局域网功能")
    r = runs.row(c, rid, write=True, shared=shared)
    if (r["epoch"], r["version"]) != (body.epoch, body.version):
        raise HTTPException(409, "场次权限已变化")
    stamp = auth.now()
    if r["status"] != "live" or min(r["expires"], r["policy_until"]) <= stamp:
        raise HTTPException(409, "课堂已暂停或许可已过期")
    if (d["role"] == "teacher" and d["device_id"] != r["host"]) or not runs._member(
        c, d, rid
    ):
        raise HTTPException(403, "需要主持设备或在场学生")
    runs._scope(c, d, r["offering"], r["lesson"])
    if not runs._host_valid(c, r) or not set(json.loads(r["policy"])).intersection(
        REQUIRES.values()
    ):
        raise HTTPException(403, "未授权局域网操作")
    return r


def _nodes(c, r):
    stamp = auth.now()
    rows = c.execute(
        f"""SELECT n.*,d.role,d.actor,d.label,s.name FROM ce_lan_nodes n
        JOIN ce_devices d ON n.device_id=d.device_id
        JOIN ce_participants p ON p.run_id=n.run_id AND p.device_id=d.device_id
        LEFT JOIN students s ON d.role='student' AND s.id=d.actor
        WHERE n.run_id=? AND n.expires>? AND d.revoked IS NULL AND d.expires>? AND p.departed IS NULL
        AND (d.device_id=? OR (s.id IS NOT NULL AND COALESCE(s.password_reset_required,0)=0 AND COALESCE(s.enrollment_status,'active')='active'
             AND EXISTS (SELECT 1 FROM class_offerings o WHERE o.id=? AND {offering_student_where()})))
        ORDER BY n.node""",
        (r["run_id"], stamp, stamp, r["host"], r["offering"]),
    ).fetchall()
    zones = networks()
    zone = next(
        (_zone(x["address"], zones) for x in rows if x["device_id"] == r["host"]), None
    )
    blocked = students_with_active_exam(
        c, [x["actor"] for x in rows if x["role"] == "student"]
    )
    return {
        x["node"]: dict(x)
        for x in rows
        if zone
        and _zone(x["address"], zones) == zone
        and (x["role"] == "teacher" or x["actor"] not in blocked)
    }


def _group(c, r, a, b):
    from .collaboration_service import _scheme_is_expired

    rows = c.execute(
        """SELECT g.id,g.scheme_id,x.joined_at AS first_at,y.joined_at AS second_at,
            gs.expires_at FROM study_groups g
            JOIN study_group_members x ON x.group_id=g.id AND x.status='active' AND x.student_id=?
            JOIN study_group_members y ON y.group_id=g.id AND y.status='active' AND y.student_id=?
            LEFT JOIN group_schemes gs ON gs.id=g.scheme_id
            WHERE g.class_offering_id=? AND g.status='active' AND
            (g.scheme_id IS NULL OR (gs.status='active' AND gs.class_offering_id=?))
            ORDER BY g.id""",
        (a["actor"], b["actor"], r["offering"], r["offering"]),
    ).fetchall()
    for row in rows:
        if not _scheme_is_expired(row["expires_at"]):
            return auth.digest(
                auth.canonical(
                    [str(row[k]) for k in ("id", "scheme_id", "first_at", "second_at")]
                )
            )
    return None


def _name(n):
    return (
        "教师机"
        if n["role"] == "teacher"
        else f"{n['name']} · {n['label']} · {n['node'][-4:]}"
    )


def _pair(c, r, j, edge, nodes):
    a, b = nodes.get(edge["sender"]), nodes.get(edge["receiver"])
    if not a or not b:
        return False
    return not (j["kind"] == "group" and _group(c, r, a, b) != j["binding"])


def edge_visible(edge, me, host):
    return (edge["kind"] != "present" or me == host or edge["source"] == me or edge["phase"] == "live")


def _visible(c, r, me, host, nodes, stamp):
    own = me == host
    rows = c.execute(
        """SELECT j.job,j.kind,j.source,j.phase,j.binding,j.expires,e.edge,e.sender,e.receiver,e.state
        FROM ce_lan_jobs j JOIN ce_lan_edges e ON j.job=e.job WHERE j.run_id=? AND j.host=?
        AND j.phase NOT IN ('stopped','closed') AND j.expires>?
        AND (j.host=? OR e.sender=? OR e.receiver=?) ORDER BY j.issued,j.job,e.edge""",
        (r["run_id"], host, stamp, me, me, me),
    ).fetchall()
    items = []
    for x in rows:
        if (
            x["state"] == "stopped"
            or x["source"] not in nodes
            or not _pair(c, r, x, x, nodes)
        ):
            continue
        kind = x["kind"]
        # Nothing about an invitation (including the existence of the job)
        # is visible to an audience until both decisions have been made.
        if not edge_visible(x, me, host):
            continue
        side = (
            "send"
            if x["sender"] == me
            else "receive"
            if x["receiver"] == me
            else "control"
        )
        peer = nodes[x["receiver"] if side == "send" else x["sender"]]
        item = {k: x[k] for k in ("job", "kind", "edge", "state", "phase", "expires")}
        item.update(side=side, presenter=kind == "present" and x["source"] == me)
        if own:
            item["label"] = (
                _name(nodes[x["source"]])
                if kind == "present"
                else (_name(nodes[x["sender"]]) + " → " + _name(nodes[x["receiver"]]))
            )
        elif kind != "present":
            item["label"] = _name(peer)
        else:
            item["label"] = "全班演示"
        if side != "control" and x["state"] == "active" and x["phase"] == "live":
            # Independent opaque secrets. Never give classmates a platform device token.
            msg = auth.canonical(
                [
                    "ce-lan-1",
                    r["run_id"],
                    r["epoch"],
                    r["version"],
                    x["job"],
                    x["edge"],
                    x["sender"],
                    x["receiver"],
                    nodes[x["sender"]]["pin"],
                    nodes[x["receiver"]]["pin"],
                ]
            )
            item.update(
                address=peer["address"],
                port=peer["port"],
                pin=peer["pin"],
                secret=hmac.new(
                    config.SECRET_KEY.encode(), msg.encode(), hashlib.sha256
                ).hexdigest(),
                expires=min(x["expires"], peer["expires"]),
            )
        items.append(item)
    receipts = []
    if own:
        receipts = [
            dict(x)
            for x in c.execute(
                """SELECT j.job,j.kind,j.phase,COUNT(*) AS total,
                SUM(CASE WHEN e.state='received' THEN 1 ELSE 0 END) AS received,
                SUM(CASE WHEN e.state='declined' THEN 1 ELSE 0 END) AS declined
                FROM ce_lan_jobs j JOIN ce_lan_edges e ON e.job=j.job
                WHERE j.run_id=? AND j.kind<>'present' GROUP BY j.job,j.kind,j.phase,j.issued
                ORDER BY j.issued DESC,j.job LIMIT 10""",
                (r["run_id"],),
            ).fetchall()
        ]
        if receipts:
            by_job = {x["job"]: x for x in receipts}
            keys = ",".join("?" for _ in by_job)
            details = c.execute(
                f"""SELECT e.job,e.edge,e.state,a.label AS a_label,b.label AS b_label,
                       a.role AS a_role,b.role AS b_role,s.name AS a_name,t.name AS b_name
                       FROM ce_lan_edges e JOIN ce_devices a ON e.sent_by=a.device_id
                       JOIN ce_devices b ON e.sent_to=b.device_id
                       LEFT JOIN students s ON a.role='student' AND s.id=a.actor
                       LEFT JOIN students t ON b.role='student' AND t.id=b.actor
                       WHERE e.job IN ({keys}) ORDER BY e.job,e.edge""",
                tuple(by_job),
            ).fetchall()
            for detail in details:
                names = [
                    "教师机"
                    if detail[k + "_role"] == "teacher"
                    else f"{detail[k + '_name'] or '学生'} · {detail[k + '_label']}"
                    for k in ("a", "b")
                ]
                result = {
                    "received": "已收到",
                    "declined": "已拒绝",
                    "stopped": "已停止",
                    "active": "传输中",
                    "pending": "待发送",
                    "offered": "待接收",
                }[detail["state"]]
                by_job[detail["job"]].setdefault("details", []).append(
                    {
                        "label": " → ".join(names) + " · " + detail["edge"][:8],
                        "result": result,
                    }
                )
    return items, receipts


def hints_available():
    return auth.enabled("COMPACT") and auth.enabled("LAN_HINTS") and available()


def hint_key(r, node, stamp):
    # Only useful for a short, device-specific challenge. Never a LAN permit.
    msg = auth.canonical(["hint-1", r["run_id"], r["epoch"], r["version"], node, stamp])
    return hmac.new(config.SECRET_KEY.encode(), msg.encode(), hashlib.sha256).hexdigest()


def pulse(c, d, rid, body):
    r = _check(c, d, rid, body, shared=bool(body.node))
    zone = _zone(body.address)
    if not zone:
        raise HTTPException(403, "此地址未获准")
    stamp = auth.now()
    expiry = min(stamp + LEASE, r["policy_until"], r["expires"], d["expires"])
    auth.limit(c, "lan_pulse", d["device_id"], 120)
    if not body.node:
        if d["role"] == "teacher":
            # Sweep abandoned rooms when a host connects, including after a power failure.
            c.execute("DELETE FROM ce_lan_nodes WHERE expires<=?", (stamp,))
        # A lost initial response must not kill an ongoing presentation on retry.
        prior = c.execute(
            """SELECT node FROM ce_lan_nodes WHERE run_id=? AND device_id=? AND address=?
                             AND port=? AND pin=? AND expires>?""",
            (rid, d["device_id"], body.address, body.port, body.pin, stamp),
        ).fetchone()
        if prior:
            body = body.model_copy(update={"node": prior["node"]})
    if not body.node:
        invalidate(c, rid, None if d["role"] == "teacher" else d["device_id"])
        live = _nodes(c, r)
        if d["role"] == "student":
            if not any(
                n["device_id"] == r["host"] and _zone(n["address"]) == zone
                for n in live.values()
            ):
                raise HTTPException(409, "教师机尚未接入本教室")
            if len(live) > MAX_STUDENTS:
                raise HTTPException(409, "试点已满")
        me = uuid4().hex
        c.execute(
            """INSERT INTO ce_lan_nodes(node,run_id,device_id,address,port,pin,expires)
                     VALUES(?,?,?,?,?,?,?)""",
            (me, rid, d["device_id"], body.address, body.port, body.pin, expiry),
        )
    else:
        me = body.node
        result = c.execute(
            """UPDATE ce_lan_nodes SET expires=? WHERE node=? AND run_id=? AND device_id=?
                    AND address=? AND port=? AND pin=? AND expires>?""",
            (expiry, me, rid, d["device_id"], body.address, body.port, body.pin, stamp),
        )
        if not result.rowcount:
            raise HTTPException(409, "连接已变化，需重新确认")
    nodes = _nodes(c, r)
    host = next((k for k, n in nodes.items() if n["device_id"] == r["host"]), None)
    if not host or me not in nodes or _zone(nodes[host]["address"]) != zone:
        raise HTTPException(409, "主持已离线")
    if me == host:
        c.execute(
            "DELETE FROM ce_lan_nodes WHERE run_id=? AND expires<=?", (rid, stamp)
        )
        for j in c.execute(
            """SELECT job,source,kind,binding,expires FROM ce_lan_jobs WHERE run_id=? AND host=?
                              AND phase NOT IN ('stopped','closed')""",
            (rid, host),
        ).fetchall():
            if j["expires"] <= stamp or j["source"] not in nodes:
                _stop(c, j["job"])
                continue
            active = False
            for edge in c.execute(
                """SELECT edge,sender,receiver FROM ce_lan_edges
                                     WHERE job=? AND state IN ('pending','offered','active')""",
                (j["job"],),
            ).fetchall():
                if _pair(c, r, j, edge, nodes):
                    active = True
                else:
                    c.execute(
                        "UPDATE ce_lan_edges SET state='stopped',changed=? WHERE edge=?",
                        (stamp, edge["edge"]),
                    )
            if not active:
                _stop(c, j["job"])
    items, receipts = _visible(c, r, me, host, nodes, stamp)
    result = {
        "node": me,
        "server_time": stamp,
        "expires": min(expiry, nodes[host]["expires"]),
        "peers": [{"node": k, "label": _name(n)} for k, n in nodes.items() if k != me]
        if me == host
        else [],
        "items": items,
        "receipts": receipts,
    }
    if body.resource_client:
        from .classecho_resources import projection
        result["resource"] = projection(c,d,r,me,host,nodes,body,stamp)
    if not body.compact or not auth.enabled("COMPACT"):
        return result
    # Rebuild the authorized projection on every pulse. Changing even one secret,
    # address, invitation, recipient or receipt requires a fresh full response.
    stable = [{k: v for k, v in item.items() if k != "expires"} for item in items]
    hints = hints_available()
    tag = auth.digest(auth.canonical([
        rid, r["epoch"], r["version"], r["policy"], me, nodes[me]["pin"],
        result["peers"], stable, receipts, hints,
    ]))[:32]
    result.update(projection=tag, hints=hints)
    if hints and body.want_hint:
        result["hint_key"] = hint_key(r, me, stamp)
    if body.node and body.projection == tag:
        result.update(same=True, deadlines={item["edge"]: item["expires"] for item in items})
        for key in ("items", "peers", "receipts"):
            del result[key]
    return result


def _create(c, r, host, cmd, nodes):
    kind = cmd.action
    caps = json.loads(r["policy"])
    if REQUIRES[kind] not in caps or (
        kind == "present" and cmd.source and "share_request" not in caps
    ):
        raise HTTPException(403, "课堂未开放此功能")
    if cmd.edge or cmd.job:
        raise HTTPException(422, "无效任务参数")
    students = [k for k in nodes if k != host]
    if not students or any(x and x not in students for x in (cmd.target, cmd.source)):
        raise HTTPException(409, "请核对在线设备")
    if not (
        (kind == "present" and not cmd.target)
        or (kind in ("distribute", "collect") and not cmd.source)
        or (
            kind in ("direct", "group")
            and cmd.source
            and cmd.target
            and nodes[cmd.source]["actor"] != nodes[cmd.target]["actor"]
        )
    ):
        raise HTTPException(422, "源与目标不匹配")
    stamp, rid = auth.now(), r["run_id"]
    active = c.execute(
        """SELECT job,kind FROM ce_lan_jobs WHERE run_id=? AND host=?
                          AND phase NOT IN ('closed','stopped') AND expires>?""",
        (rid, host, stamp),
    ).fetchall()
    if len(active) >= 8 or (
        kind == "present" and any(x["kind"] == kind for x in active)
    ):
        raise HTTPException(409, "请先结束当前任务")
    source, job = cmd.source or host, uuid4().hex
    phase = "invited" if kind == "present" and source != host else "live"
    expiry = min(stamp + (30 if phase == "invited" else 1800), r["policy_until"])
    binding = _group(c, r, nodes[source], nodes[cmd.target]) if kind == "group" else ""
    if binding is None:
        raise HTTPException(403, "两位同学当前不在同一组")
    c.execute(
        """INSERT INTO ce_lan_jobs(job,run_id,host,source,kind,phase,binding,issued,expires,epoch,version)
                 VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
        (
            job,
            rid,
            host,
            source,
            kind,
            phase,
            binding,
            stamp,
            expiry,
            r["epoch"],
            r["version"],
        ),
    )
    targets = [cmd.target] if cmd.target else students
    if kind == "present":
        # A student has one upstream to the teacher; only the host forwards it.
        pairs = [(host, n, "active") for n in targets if n != source]
        if source != host:
            pairs.append((source, host, "active"))
    elif kind == "collect":
        pairs = [(n, host, "pending") for n in targets]
    else:
        pairs = [
            (source, n, "offered" if source == host else "pending") for n in targets
        ]
    for sender, receiver, state in pairs:
        c.execute(
            """INSERT INTO ce_lan_edges(edge,job,sender,receiver,state,sent_by,sent_to,changed)
                     VALUES(?,?,?,?,?,?,?,?)""",
            (
                uuid4().hex,
                job,
                sender,
                receiver,
                state,
                nodes[sender]["device_id"],
                nodes[receiver]["device_id"],
                stamp,
            ),
        )
    return {"job": job}


def _update(c, r, me, host, cmd, nodes):
    if cmd.action == "close":
        invalidate(c, r["run_id"], None if me == host else nodes[me]["device_id"])
        return {}
    j = c.execute(
        "SELECT * FROM ce_lan_jobs WHERE job=? AND run_id=? AND host=?",
        (cmd.job, r["run_id"], host),
    ).fetchone()
    stamp = auth.now()
    if not j or j["phase"] in ("closed", "stopped") or j["expires"] <= stamp:
        raise HTTPException(409, "任务已结束")
    if cmd.action == "stop" and (
        me == host or (me == j["source"] and j["kind"] == "present")
    ):
        _stop(c, j["job"])
    elif j["kind"] == "present":
        if cmd.action == "ready" and j["phase"] == "invited" and me == j["source"]:
            phase, seconds = "ready", 30
        elif (
            cmd.action == "show"
            and j["phase"] == "ready"
            and me == host
            and j["source"] in nodes
        ):
            phase, seconds = "live", 1800
        else:
            raise HTTPException(403, "演示需要双方确认")
        c.execute(
            "UPDATE ce_lan_jobs SET phase=?,expires=? WHERE job=?",
            (phase, min(stamp + seconds, r["policy_until"]), j["job"]),
        )
    else:
        edge = c.execute(
            "SELECT * FROM ce_lan_edges WHERE job=? AND edge=?", (cmd.job, cmd.edge)
        ).fetchone()
        if (
            not edge
            or me not in (edge["sender"], edge["receiver"])
            or not _pair(c, r, j, edge, nodes)
        ):
            raise HTTPException(403, "传输范围已变化")
        state, sender = edge["state"], edge["sender"] == me
        if cmd.action == "offer" and sender and state == "pending":
            next_state = "offered"
        elif cmd.action == "accept" and not sender and state == "offered":
            next_state = "active"
        elif cmd.action == "received" and not sender and state == "active":
            next_state = "received"
        elif cmd.action == "decline" and state not in (
            "received",
            "declined",
            "stopped",
        ):
            next_state = "declined"
        else:
            raise HTTPException(409, "请核对接收状态")
        c.execute(
            "UPDATE ce_lan_edges SET state=?,changed=? WHERE edge=?",
            (next_state, stamp, edge["edge"]),
        )
        if not c.execute(
            """SELECT 1 FROM ce_lan_edges WHERE job=? AND state IN ('pending','offered','active')
                          LIMIT 1""",
            (cmd.job,),
        ).fetchone():
            c.execute("UPDATE ce_lan_jobs SET phase='closed' WHERE job=?", (cmd.job,))
    return {"job": cmd.job}


def command(c, d, rid, cmd):
    r = _check(c, d, rid, cmd, shared=False)
    key = rid, d["device_id"], cmd.command_id
    signature = auth.digest(auth.canonical(["lan", cmd.model_dump()]))
    previous = c.execute(
        "SELECT digest,receipt FROM ce_commands WHERE run_id=? AND device_id=? AND command_id=?",
        key,
    ).fetchone()
    if previous:
        if previous["digest"] != signature:
            raise HTTPException(409, "请求标识冲突")
        return json.loads(previous["receipt"])
    runs._check_time(cmd)
    auth.limit(c, "lan_commands", d["device_id"], 240)
    nodes = _nodes(c, r)
    me = cmd.node
    host = next((k for k, n in nodes.items() if n["device_id"] == r["host"]), None)
    if not host or me not in nodes or nodes[me]["device_id"] != d["device_id"]:
        raise HTTPException(403, "设备授权无效")
    if cmd.action in REQUIRES:
        if me != host:
            raise HTTPException(403, "仅限主持设备创建任务")
        result = _create(c, r, host, cmd, nodes)
    else:
        result = _update(c, r, me, host, cmd, nodes)
    c.execute(
        """INSERT INTO ce_commands(run_id,device_id,command_id,digest,receipt,action)
                 VALUES (?,?,?,?,?,'lan')""",
        (*key, signature, auth.canonical(result)),
    )
    return result
