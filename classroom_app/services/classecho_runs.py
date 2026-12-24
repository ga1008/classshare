"""One writer per lesson for creation, one writer per run for control. Reads never renew database rows."""

import json
from uuid import uuid4

from fastapi import HTTPException

from . import classecho_identity as auth
from .ai_workspace_policy import ensure_ai_workspace_access
from .offering_membership_service import offering_student_where
from .account_control_service import student_is_ai_controlled


def _scope(c, d, offering, lesson, *, historic=False, project=False):
    """Resolve scope and, when requested, the frozen handoff target in a single read."""
    if d.get("web_scope") and d["web_scope"] != (offering, lesson):
        raise HTTPException(403, "网页授权仅限已确认的课次")
    if d["user"]["role"] != d["role"] or int(d["user"]["id"]) != d["actor"]:
        raise HTTPException(403, "身份已变化")
    student = d["role"] == "student"
    if not student and d["role"] != "teacher":
        raise HTTPException(403, "身份不支持")
    # Same primary/linked-class predicate as ensure_classroom_access. A superadmin
    # who isn't the assigned teacher cannot host. Never return the student row.
    member = (f"JOIN students s ON {offering_student_where()} AND s.id=? "
              "AND COALESCE(s.enrollment_status,'active')='active'" if student else "")
    columns = "s.*," if student else ""
    live_fields = ("run_id", "epoch", "version", "status", "allow_join")
    extra = "".join(f", r.{k} AS ce_live_{k}" for k in live_fields) if project else ""
    live = ("LEFT JOIN ce_runs r ON r.offering=o.id AND r.lesson=l.id "
            "AND r.status<>'ended' AND r.expires>?" if project else "")
    args = ([d["actor"]] if student else []) + [lesson] + ([auth.now()] if project else []) + [offering]
    if not student:
        args.append(d["actor"])
    item = c.execute(f"""SELECT {columns} l.id AS ce_lesson,l.schedule_status AS ce_schedule,
                    l.session_date AS ce_date,l.order_index AS ce_order,cs.name AS ce_course,
                    cl.name AS ce_class, i.owner_id AS ce_instant_owner, i.title AS ce_instant_title {extra}
               FROM class_offerings o JOIN courses cs ON cs.id=o.course_id JOIN classes cl ON cl.id=o.class_id
               {member} LEFT JOIN class_offering_sessions l ON l.class_offering_id=o.id AND l.id=?
               LEFT JOIN ce_instant_runs i ON i.offering=o.id AND i.lesson=l.id AND i.deleted_at IS NULL
               {live} WHERE o.id=? {'' if student else 'AND o.teacher_id=?'}""", tuple(args)).fetchone()
    if not item or (student and student_is_ai_controlled(c, item)):
        raise HTTPException(403, "无权进入本课堂")
    if item["ce_instant_owner"] is not None and (student or item["ce_instant_owner"] != d["actor"]):
        raise HTTPException(403, "临时课堂仅创建教师可用")
    if item["ce_lesson"] is None:
        raise HTTPException(404, "该课次不属于此课堂或已不存在，请重新打开课表。")
    if not historic and item["ce_schedule"] in ("cancelled", "canceled", "suspended"):
        raise HTTPException(409, "该课次已停用")
    if student:
        try:
            ensure_ai_workspace_access(c, d["user"], None)
        except HTTPException as exc:
            raise HTTPException(403, "考试期间暂停入场和课堂功能") from exc
    if project:
        return {
            "session_date": item["ce_date"], "order_index": item["ce_order"],
            "course": item["ce_course"], "class_name": item["ce_class"],
            **{k: item["ce_live_" + k] for k in live_fields},
        }
    return item["ce_instant_title"]


def catalog(c, d, day):
    if d["role"] == "student":
        ensure_ai_workspace_access(c, d["user"], None)
        where = f"EXISTS (SELECT 1 FROM students s WHERE s.id=? AND {offering_student_where()}) AND i.run_id IS NULL"
    else:
        where = "o.teacher_id=? AND (i.run_id IS NULL OR (i.owner_id=o.teacher_id AND i.run_id=r.run_id))"
    scope = d.get("web_scope") or ()
    if scope:
        where += " AND o.id=? AND ses.id=?"
    rows = c.execute(
        f"""SELECT o.id AS offering,ses.id AS lesson,ses.session_date,ses.order_index,
        ses.title,cs.name AS course,cl.name AS class_name,o.semester,r.run_id,r.status,r.epoch,r.version,
        i.title AS instant_title
        FROM class_offering_sessions ses JOIN class_offerings o ON o.id=ses.class_offering_id
        JOIN courses cs ON cs.id=o.course_id JOIN classes cl ON cl.id=o.class_id
        LEFT JOIN ce_runs r ON r.offering=o.id AND r.lesson=ses.id AND r.status<>'ended' AND r.expires>?
        LEFT JOIN ce_instant_runs i ON i.offering=o.id AND i.lesson=ses.id AND i.deleted_at IS NULL
        WHERE {where} AND (ses.session_date=? OR r.run_id IS NOT NULL)
        AND COALESCE(ses.schedule_status,'scheduled') NOT IN ('cancelled','canceled','suspended')
        ORDER BY CASE WHEN i.run_id IS NOT NULL THEN 0 WHEN r.run_id IS NOT NULL THEN 1 ELSE 2 END,
        ses.session_date,o.id,ses.order_index LIMIT 151""",
        (auth.now(), d["actor"], *scope, day),
    ).fetchall()
    # Reserve the original 150 slots for scheduled lessons. Completed instant
    # sessions remain accessible via history, never as a new lesson to start.
    items = []
    ordinary = 0
    for entry in rows:
        item = dict(entry)
        title = item.pop("instant_title")
        if title is not None:
            item.update(instant=True, title=title)
        else:
            ordinary += 1
            if ordinary > 150:
                break
        if (d["role"] == "teacher" or item["run_id"]) and (
            not d["bound_run"] or item["run_id"] == d["bound_run"]
        ):
            items.append(item)
    return {"server_time": auth.now(), "items": items}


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

    from . import classecho_draw

    invalidate(c, r["run_id"])
    classecho_draw.invalidate(c, r["run_id"])
    from . import classecho_remote
    classecho_remote.invalidate(c, rid=r["run_id"])
    if status == "ended" or target:
        from . import classecho_quiz_store
        classecho_quiz_store.invalidate(c, rid=r["run_id"])
    if target and auth.split_teacher() and target!=r["host"]:
        previous=c.execute("""SELECT actor,role FROM ce_devices WHERE device_id=?
                            AND public_device=1 AND role='teacher'""",(r["host"],)).fetchone()
        if previous:
            auth.revoke(c,previous,r["host"])
            c.execute("UPDATE ce_participants SET departed=? WHERE run_id=? AND device_id=? AND departed IS NULL",
                      (auth.now(),r["run_id"],r["host"]))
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
        AND actor=? AND revoked IS NULL AND expires>?
        AND EXISTS(SELECT 1 FROM class_offerings WHERE id=? AND teacher_id=ce_devices.actor)""",
        (r["host"], r["teacher"], auth.now(), r["offering"]),
    ).fetchone()
    if not h:
        return False
    try:
        auth.validate(c, h)
    except HTTPException:
        return False
    return True


def create(c, d, cmd):
    if d["role"] != "teacher":
        raise HTTPException(403, "仅教师可开课")
    if _scope(c, d, cmd.offering, cmd.lesson) is not None:
        raise HTTPException(409, "请从临时课堂进入或新建场次")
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


def snapshot(c, d, rid, after, *, compact=False, projection=None, invitation_reader=None, invite_delta=False):
    from .classecho_lan import available, hints_available

    r = row(c, rid, write=True, shared=True)
    if r["status"] == "ended" or r["expires"] <= auth.now():
        raise HTTPException(410, "场次已结束")
    if not _member(c, d, rid):
        raise HTTPException(403, "设备未加入")
    instant_title = _scope(c, d, r["offering"], r["lesson"])
    live_host = _host_valid(c, r)
    stamp = auth.now()
    live = r["status"] == "live" and live_host
    deadline = min(stamp + 60, d["expires"], r["expires"])
    caps = json.loads(r["policy"]) if live and r["policy_until"] > stamp else []
    if caps:
        deadline = min(deadline, r["policy_until"])
    # Only public state transitions enter this stream. Neither member identity nor commands are replayed.
    events = [] if after >= r["cursor_no"] else c.execute(
        """SELECT seq AS event_id,kind AS type,epoch,version AS policy_version,issued AS issued_at
        FROM ce_events WHERE run_id=? AND seq>? AND seq<=? ORDER BY seq LIMIT 51""",
        (rid, after, r["cursor_no"]),
    ).fetchall()
    reset = len(events) > 50 or after > r["cursor_no"]
    result = {
        **_receipt(r),
        **({"instant": True, "title": instant_title} if instant_title is not None else {}),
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
    if live:
        from . import classecho_pilot

        classecho_pilot.project(c, d, r, result)
    if d["role"] == "teacher":
        candidates = c.execute(
            """SELECT d.device_id,d.label FROM ce_devices d JOIN ce_participants p ON p.device_id=d.device_id
           WHERE p.run_id=? AND p.departed IS NULL AND d.role='teacher' AND d.actor=? AND d.revoked IS NULL
           AND d.expires>? AND d.device_id<>? ORDER BY d.device_id""",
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
    # Private reminders can change independently from the public event cursor.
    private = None
    if invitation_reader is not None and d["role"] == "student":
        private = invitation_reader(c, d, r) if live else []
    if compact and auth.enabled("COMPACT"):
        # The event cursor is public. A member, transfer candidate or the host's
        # eligibility may change without advancing it. No cross-request cache.
        stable = {k: v for k, v in result.items() if k not in (
            "server_time", "lease_until", "reset", "events", "cursor_no", "policy_until"
        )}
        stable["policy_deadline"] = r["policy_until"]
        stable["hints"] = hints_available()
        if invite_delta and private is not None:
            stable["invitations"] = private
        tag = auth.digest(auth.canonical([d["device_id"], stable]))[:32]
        if projection == tag and not reset:
            result = {**{k: result[k] for k in (
                "run_id", "epoch", "version", "status", "server_time", "lease_until", "policy_until",
                "cursor_no", "host_valid", "allow_join", "events", "members"
            ) if k in result}, "projection": tag, "same": True, "reset": False}
        else:
            result.update(projection=tag, reset=True, events=[], lan_compact=True, hints=stable["hints"])
    if private is not None and not (invite_delta and result.get("same")):
        result["invitations"] = private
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
    instant_title = None
    if kind not in {"leave", "end"}:
        instant_title = _scope(c, d, r["offering"], r["lesson"])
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
        from . import classecho_draw

        invalidate(c, rid, d["device_id"])
        classecho_draw.invalidate(c, rid, d["device_id"])
        if d["public_device"]:
            auth.revoke(c, d, d["device_id"])
    elif kind == "end":
        _transition(c, r, "ended", status="ended")
    elif kind == "recover":
        if instant_title is not None:
            from .classecho_instant import retire_host

            retire_host(c, d, r)
        elif d["role"] != "teacher" or _host_valid(c, r):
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
        from . import classecho_draw

        if classecho_draw.enabled():
            receipt["handoff"]["oral_unconfirmed"] = classecho_draw.unconfirmed(c, rid)
    c.execute(
        "INSERT INTO ce_commands(run_id,device_id,command_id,digest,receipt,action) VALUES (?,?,?,?,?,?)",
        (*key, signature, auth.canonical(receipt), kind),
    )
    return receipt
