"""One writer per lesson for creation, one writer per run for control. Reads never renew database rows."""

import json
from uuid import uuid4

from fastapi import HTTPException

from . import classecho_identity as auth
from .ai_workspace_policy import ensure_ai_workspace_access
from .classroom_session_link_service import resolve_requested_classroom_session
from .offering_membership_service import offering_student_where
from .resource_access_service import ensure_classroom_access


def _scope(c, d, offering, lesson, *, historic=False):
    if (
        d["role"] == "teacher"
        and not c.execute(
            "SELECT 1 FROM class_offerings WHERE id=? AND teacher_id=?",
            (offering, d["actor"]),
        ).fetchone()
    ):
        raise HTTPException(403, "只允许任课教师主持")
    ensure_classroom_access(c, offering, d["user"])
    resolve_requested_classroom_session(c, offering, str(lesson))
    if (
        not historic
        and not c.execute(
            """SELECT 1 FROM class_offering_sessions WHERE id=?
            AND class_offering_id=? AND COALESCE(schedule_status,'scheduled') NOT IN ('cancelled','canceled','suspended')""",
            (lesson, offering),
        ).fetchone()
    ):
        raise HTTPException(409, "该课次已停用")
    if d["role"] == "student":
        try:
            ensure_ai_workspace_access(c, d["user"], None)
        except HTTPException as exc:
            raise HTTPException(403, "考试期间暂停入场和课堂功能") from exc


def catalog(c, d, day):
    if d["role"] == "student":
        ensure_ai_workspace_access(c, d["user"], None)
        where = f"EXISTS (SELECT 1 FROM students s WHERE s.id=? AND {offering_student_where()})"
    else:
        where = "o.teacher_id=?"
    rows = c.execute(
        f"""SELECT o.id AS offering,ses.id AS lesson,ses.session_date,ses.order_index,
        ses.title,cs.name AS course,cl.name AS class_name,o.semester,r.run_id,r.status,r.epoch,r.version
        FROM class_offering_sessions ses JOIN class_offerings o ON o.id=ses.class_offering_id
        JOIN courses cs ON cs.id=o.course_id JOIN classes cl ON cl.id=o.class_id
        LEFT JOIN ce_runs r ON r.offering=o.id AND r.lesson=ses.id AND r.status<>'ended' AND r.expires>?
        WHERE {where} AND (ses.session_date=? OR r.run_id IS NOT NULL)
        AND COALESCE(ses.schedule_status,'scheduled') NOT IN ('cancelled','canceled','suspended')
        ORDER BY CASE WHEN r.run_id IS NULL THEN 1 ELSE 0 END,ses.session_date,o.id,ses.order_index LIMIT 150""",
        (auth.now(), d["actor"], day),
    ).fetchall()
    return {
        "server_time": auth.now(),
        "items": [
            dict(row)
            for row in rows
            if (d["role"] == "teacher" or row["run_id"])
            and (not d["bound_run"] or row["run_id"] == d["bound_run"])
        ],
    }


def row(c, rid, *, write=False, shared=False):
    r = c.execute(
        "SELECT * FROM ce_runs WHERE run_id=?"
        + (auth.lock(c, shared) if write else ""),
        (rid,),
    ).fetchone()
    if not r:
        raise HTTPException(404, "场次不存在")
    return dict(r)


def _member(c, d, rid):
    return c.execute(
        "SELECT 1 FROM ce_participants WHERE run_id=? AND device_id=? AND departed IS NULL",
        (rid, d["device_id"]),
    ).fetchone()


def _add(c, r, d):
    rid = r["run_id"]
    if d["public_device"]:
        changed = c.execute(
            """UPDATE ce_devices SET bound_run=? WHERE device_id=? AND
                 (bound_run IS NULL OR bound_run=?) AND revoked IS NULL AND expires>?""",
            (rid, d["device_id"], rid, auth.now()),
        )
        if not changed.rowcount:
            raise HTTPException(409, "公共设备一次只能加入一个场次")
    stamp = auth.now()
    c.execute(
        """INSERT INTO ce_members(run_id,role,actor,joined) VALUES (?,?,?,?)
                 ON CONFLICT(run_id,role,actor) DO NOTHING""",
        (rid, d["role"], d["actor"], stamp),
    )
    c.execute(
        """INSERT INTO ce_participants(run_id,device_id,role,actor,joined) VALUES (?,?,?,?,?)
        ON CONFLICT(run_id,device_id) DO UPDATE SET departed=NULL,joined=excluded.joined""",
        (rid, d["device_id"], d["role"], d["actor"], stamp),
    )


def _check_time(cmd):
    if not auth.now() < cmd.deadline <= auth.now() + 120:
        raise HTTPException(409, "命令已过期，请刷新场次")


def _event(c, r, kind):
    c.execute(
        """INSERT INTO ce_events(run_id,seq,kind,epoch,version,issued) VALUES(?,?,?,?,?,?)""",
        (r["run_id"], r["cursor_no"], kind, r["epoch"], r["version"], auth.now()),
    )


def _transition(c, r, kind, *, status=None, target=None, policy=None, until=0):
    from .classecho_lan import invalidate

    invalidate(c, r["run_id"])
    if kind not in {"policy", "admission"}:
        r["epoch"] += 1
    r.update(
        status=status or r["status"],
        version=r["version"] + 1,
        cursor_no=r["cursor_no"] + 1,
        policy=r["policy"] if kind == "admission" else auth.canonical(policy or []),
        policy_until=r["policy_until"] if kind == "admission" else until,
        host=target or r["host"],
    )
    if r["status"] == "ended":
        r["ended"] = auth.now()
        r["allow_join"] = 0
    c.execute(
        """UPDATE ce_runs SET status=?,epoch=?,version=?,cursor_no=?,policy=?,policy_until=?,
         host=?,ended=?,allow_join=? WHERE run_id=?""",
        tuple(
            r[key]
            for key in (
                "status",
                "epoch",
                "version",
                "cursor_no",
                "policy",
                "policy_until",
                "host",
                "ended",
                "allow_join",
                "run_id",
            )
        ),
    )
    if r["ended"]:
        c.execute(
            "UPDATE ce_participants SET departed=? WHERE run_id=? AND departed IS NULL",
            (r["ended"], r["run_id"]),
        )
    _event(c, r, kind)


def _receipt(r):
    return {
        k: r[k]
        for k in (
            "run_id",
            "offering",
            "lesson",
            "status",
            "epoch",
            "version",
            "cursor_no",
            "ended",
            "expires",
        )
    }


def reap_expired(c):
    """Finalize overdue sessions in small batches. Access always expires by clock, even without a sweep."""
    suffix = " FOR UPDATE SKIP LOCKED" if auth.lock(c) else ""
    due = c.execute(
        """SELECT * FROM ce_runs WHERE status<>'ended' AND expires<=?
                     ORDER BY expires,run_id LIMIT 16"""
        + suffix,
        (auth.now(),),
    ).fetchall()
    for expired in due:
        _transition(c, dict(expired), "expired", status="ended")
    return len(due)


def _host_valid(c, r):
    h = c.execute(
        """SELECT * FROM ce_devices WHERE device_id=? AND role='teacher'
        AND actor=? AND revoked IS NULL AND expires>?""",
        (r["host"], r["teacher"], auth.now()),
    ).fetchone()
    if (
        not h
        or not c.execute(
            "SELECT 1 FROM class_offerings WHERE id=? AND teacher_id=?",
            (r["offering"], r["teacher"]),
        ).fetchone()
    ):
        return False
    try:
        auth.validate(c, h)
    except HTTPException:
        return False
    return True


def create(c, d, cmd):
    if d["role"] != "teacher":
        raise HTTPException(403, "仅教师可开课")
    _scope(c, d, cmd.offering, cmd.lesson)
    if not c.execute(
        "SELECT id FROM class_offering_sessions WHERE id=? AND class_offering_id=?"
        + auth.lock(c),
        (cmd.lesson, cmd.offering),
    ).fetchone():
        raise HTTPException(409, "课次已变更")
    old = c.execute(
        "SELECT * FROM ce_runs WHERE starter=? AND create_key=?",
        (d["device_id"], cmd.command_id),
    ).fetchone()
    if old:
        if (old["offering"], old["lesson"]) != (cmd.offering, cmd.lesson):
            raise HTTPException(409, "请求标识已被其他课次使用")
        return _receipt(old)
    _check_time(cmd)
    stamp = auth.now()
    other = c.execute(
        "SELECT * FROM ce_runs WHERE offering=? AND lesson=? AND status<>'ended'"
        + auth.lock(c),
        (cmd.offering, cmd.lesson),
    ).fetchone()
    if other:
        if other["expires"] > stamp:
            raise HTTPException(409, "已有场次，请刷新后加入")
        _transition(c, dict(other), "expired", status="ended")
    rid = uuid4().hex
    c.execute(
        """INSERT INTO ce_runs(run_id,offering,lesson,teacher,host,created,expires,status,
        epoch,version,policy,policy_until,cursor_no,create_key,starter)
        VALUES (?,?,?,?,?,?,?,'live',1,1,'[]',0,1,?,?)""",
        (
            rid,
            cmd.offering,
            cmd.lesson,
            d["actor"],
            d["device_id"],
            stamp,
            stamp + 4 * 3600,
            cmd.command_id,
            d["device_id"],
        ),
    )
    r = row(c, rid)
    _add(c, r, d)
    _event(c, r, "created")
    return _receipt(r)


def snapshot(c, d, rid, after):
    from .classecho_lan import available

    r = row(c, rid, write=True, shared=True)
    if r["status"] == "ended" or r["expires"] <= auth.now():
        raise HTTPException(410, "场次已结束")
    if not _member(c, d, rid):
        raise HTTPException(403, "设备未加入")
    _scope(c, d, r["offering"], r["lesson"])
    live_host = _host_valid(c, r)
    stamp = auth.now()
    live = r["status"] == "live" and live_host
    deadline = min(stamp + 60, d["expires"], r["expires"])
    caps = json.loads(r["policy"]) if live and r["policy_until"] > stamp else []
    if caps:
        deadline = min(deadline, r["policy_until"])
    # Only public state transitions enter this stream. Neither member identity nor commands are replayed.
    events = c.execute(
        """SELECT seq AS event_id,kind AS type,epoch,version AS policy_version,issued AS issued_at
        FROM ce_events WHERE run_id=? AND seq>? AND seq<=? ORDER BY seq LIMIT 51""",
        (rid, after, r["cursor_no"]),
    ).fetchall()
    reset = len(events) > 50 or after > r["cursor_no"]
    result = {
        **_receipt(r),
        "server_time": stamp,
        "is_host": d["device_id"] == r["host"],
        "host_valid": live_host,
        "allow_join": bool(r["allow_join"]),
        "lease_until": deadline if live else stamp,
        "capabilities": caps,
        "refresh_seconds": 30,
        "lan": available() and live,
        "policy_until": r["policy_until"] if caps else stamp,
        "reset": reset,
        "events": []
        if reset
        else [
            {**dict(e), "scope": "run", "run_id": rid, "expires_at": r["expires"]}
            for e in events
        ],
    }
    if d["role"] == "teacher":
        candidates = c.execute(
            """SELECT d.device_id,d.label FROM ce_devices d JOIN ce_participants p ON p.device_id=d.device_id
           WHERE p.run_id=? AND p.departed IS NULL AND d.role='teacher' AND d.actor=? AND d.revoked IS NULL
           AND d.expires>? AND d.device_id<>?""",
            (rid, d["actor"], stamp, r["host"]),
        ).fetchall()
        result["targets"] = [dict(x) for x in candidates]
        result["members"] = c.execute(
            f"""SELECT COUNT(DISTINCT p.actor) AS n FROM ce_participants p
            JOIN ce_devices d ON p.device_id=d.device_id JOIN students s ON s.id=p.actor
            JOIN class_offerings o ON o.id=? AND {offering_student_where()}
            WHERE p.run_id=? AND p.role='student' AND COALESCE(s.enrollment_status,'active')='active'
            AND p.departed IS NULL AND d.revoked IS NULL AND d.expires>?""",
            (r["offering"], rid, stamp),
        ).fetchone()["n"]
    return result


def execute(c, d, rid, kind, cmd, *, join_network=None):
    # Distinct devices may enter concurrently. A control transition still waits for all in-flight joins.
    r = row(c, rid, write=True, shared=kind in {"join", "leave"})
    key = (rid, d["device_id"], cmd.command_id)
    signature = auth.digest(auth.canonical([kind, cmd.model_dump()]))
    old = c.execute(
        "SELECT digest,receipt FROM ce_commands WHERE run_id=? AND device_id=? AND command_id=?",
        key,
    ).fetchone()
    if old:
        if old["digest"] != signature:
            raise HTTPException(409, "同一命令内容不一致")
        return json.loads(old["receipt"])
    if kind == "end" and r["status"] == "ended" and d["device_id"] == r["host"]:
        prior = c.execute(
            "SELECT receipt FROM ce_commands WHERE run_id=? AND device_id=? AND action='end'",
            (rid, d["device_id"]),
        ).fetchone()
        if prior:
            return json.loads(prior["receipt"])
    if r["status"] == "ended" or r["expires"] <= auth.now():
        raise HTTPException(410, "场次已结束")
    member = _member(c, d, rid)
    host = d["device_id"] == r["host"]
    if kind != "join" and not member:
        raise HTTPException(403, "请先入场")
    if kind not in {"join", "leave", "recover"} and not host:
        raise HTTPException(403, "需要当前主持设备")
    if kind not in {"leave", "end"}:
        _scope(c, d, r["offering"], r["lesson"])
    elif (
        kind == "end"
        and not c.execute(
            "SELECT 1 FROM class_offerings WHERE id=? AND teacher_id=?",
            (r["offering"], d["actor"]),
        ).fetchone()
    ):
        raise HTTPException(403, "任课教师已变更")
    _check_time(cmd)
    if (cmd.epoch, cmd.version) != (r["epoch"], r["version"]):
        raise HTTPException(409, "场次已改变，请刷新")
    if kind == "join":
        if (
            d["role"] == "student"
            and not member
            and (not r["allow_join"] or r["status"] != "live" or not _host_valid(c, r))
        ):
            raise HTTPException(409, "暂不可加入")
        if not member:
            _add(c, r, d)
            # Only an explicit, successful transition into the room is a business
            # operation. Command replay and automatic snapshots never get this IP.
            if d["role"] == "student" and join_network:
                from .login_attendance_access_service import record_access
                record_access(c, student_id=d["actor"], ip_address=join_network["ip"],
                              network_source=join_network["source"], source="authenticated_request",
                              auth_channel="classecho", session_hash=auth.digest(d["device_id"])[:24],
                              class_offering_hint=r["offering"], action_kind="operation")
    elif kind == "leave":
        from .classecho_lan import invalidate

        if host:
            raise HTTPException(409, "请先转交主持或下课")
        c.execute(
            "UPDATE ce_participants SET departed=? WHERE run_id=? AND device_id=?",
            (auth.now(), rid, d["device_id"]),
        )
        invalidate(c, rid, d["device_id"])
        if d["public_device"]:
            auth.revoke(c, d, d["device_id"])
    elif kind == "end":
        _transition(c, r, "ended", status="ended")
    elif kind == "recover":
        if d["role"] != "teacher" or _host_valid(c, r):
            raise HTTPException(409, "主持设备仍有效")
        c.execute("UPDATE ce_runs SET teacher=? WHERE run_id=?", (d["actor"], rid))
        _transition(c, r, "recovered", status="paused", target=d["device_id"])
    elif kind == "transfer":
        target = c.execute(
            """SELECT d.* FROM ce_devices d JOIN ce_participants p ON p.device_id=d.device_id
            WHERE p.run_id=? AND p.departed IS NULL AND d.role='teacher' AND d.actor=? AND d.device_id=?
            AND d.revoked IS NULL AND d.expires>?""",
            (rid, d["actor"], cmd.target, auth.now()),
        ).fetchone()
        if not target or target["device_id"] == r["host"]:
            raise HTTPException(409, "请选择已加入的其他教师设备")
        auth.validate(c, target)
        _transition(c, r, "transferred", status="paused", target=cmd.target)
    elif kind == "admission" and r["status"] == "live":
        r["allow_join"] = int(cmd.allow_join)
        _transition(c, r, "admission")
    elif kind == "policy" and r["status"] == "live":
        _transition(
            c,
            r,
            kind,
            policy=sorted(set(cmd.capabilities)),
            until=min(auth.now() + cmd.seconds, r["expires"]),
        )
    elif kind == "pause" and r["status"] == "live":
        _transition(c, r, "paused", status="paused")
    elif kind == "resume" and r["status"] == "paused":
        _transition(c, r, "resumed", status="live")
    else:
        raise HTTPException(409, "当前状态不支持此操作")
    receipt = _receipt(r)
    if kind == "end":
        receipt["handoff"] = {
            "check_local_media": True,
            "unsealed": c.execute(
                """SELECT COUNT(*) AS n
            FROM ce_recordings a JOIN ce_revisions b ON a.recording_id=b.recording_id AND a.current_rev=b.rev
            WHERE a.run_id=? AND a.owner_id=? AND a.withdrawn IS NULL AND b.sealed IS NULL""",
                (rid, d["actor"]),
            ).fetchone()["n"],
        }
    c.execute(
        "INSERT INTO ce_commands(run_id,device_id,command_id,digest,receipt,action) VALUES (?,?,?,?,?,?)",
        (*key, signature, auth.canonical(receipt), kind),
    )
    return receipt
