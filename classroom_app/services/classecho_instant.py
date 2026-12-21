"""Private ad hoc lessons, backed by real LanShare teaching and ClassEcho rows.

The device never selects a teacher, course, class, offering or lesson. One
owner lock protects both first creation and reclamation of the last lesson.
All mutations use the caller's transaction, including membership and receipts.
"""

from datetime import datetime
from uuid import uuid4

from fastapi import HTTPException

from ..db.connection import execute_insert_returning_id
from ..schemas.classecho import Create
from ..time_utils import APP_TIMEZONE
from . import classecho_evidence as evidence
from . import classecho_identity as auth
from . import classecho_runs as runs
from . import teaching_lifecycle_service as teaching
from .offering_membership_service import replace_offering_class_links
from .organization_scope_service import apply_teacher_scope_to_org

SOURCE = "classecho_instant"
PAGE = 20


def available():
    return auth.enabled("EVIDENCE") and auth.permitted("INSTANT")


def _teacher(d):
    if (d["role"] != "teacher" or d.get("web_scope") or str(d.get("stamp", "")).startswith("web1:")
            or d["user"]["role"] != "teacher" or int(d["user"]["id"]) != d["actor"]):
        raise HTTPException(403, "请在课声使用教师账号登录")
    return d["actor"]


def _lock_owner(c, actor):
    # SQLite already has BEGIN IMMEDIATE. PostgreSQL must also serialize two
    # devices when the first lesson (and thus the row to lock) doesn't exist.
    if auth.lock(c):
        c.execute("SELECT pg_advisory_xact_lock(hashtext(?))", (f"ce-instant:{actor}",))


def _find(c, actor, rid, write=False):
    item = c.execute(
        """SELECT i.*,course_pk AS course_id,class_pk AS class_id FROM ce_instant_runs i
           WHERE owner_id=? AND run_id=?""" + (auth.lock(c) if write else ""), (actor, rid)
    ).fetchone()
    if not item:
        raise HTTPException(404, "临时课堂不存在")
    return dict(item)


def _check_device(d, rid):
    if d.get("bound_run") and d["bound_run"] != rid:
        raise HTTPException(403, "公共设备已绑定其他课堂")


def retire_host(c, d, r):
    """A host token can outlive a power failure. The joined owner explicitly
    recovers a private run under its version lock; revoke a displaced public PC.
    """
    if _teacher(d) != r["teacher"] or d["device_id"] == r["host"]:
        raise HTTPException(409, "请核对临时课堂主持设备")
    # Don't wait for the old device under the run lock. A concurrent command
    # from that device already holds the device lock and waits for this run.
    try:
        shared = c.execute(
            """SELECT device_id FROM ce_devices WHERE device_id=? AND public_device=1
               AND bound_run=? AND revoked IS NULL""" + (" FOR UPDATE NOWAIT" if auth.lock(c) else ""),
            (r["host"], r["run_id"]),
        ).fetchone()
    except Exception as exc:
        if getattr(exc, "sqlstate", "") == "55P03":
            raise HTTPException(409, "原设备正在操作，请稍后重试") from exc
        raise
    if shared:
        auth.revoke(c, d, r["host"])
    c.execute("UPDATE ce_participants SET departed=? WHERE run_id=? AND device_id=? AND departed IS NULL",
              (auth.now(), r["run_id"], r["host"]))


def owned(c, d, rid, write=False):
    """Validate the owner on a fresh device too. Lock before recording writes."""
    _check_device(d, rid)
    item = _find(c, _teacher(d), rid, write)
    if item["deleted_at"] is not None:
        raise HTTPException(410, "临时课堂已删除")
    if not c.execute(
        """SELECT 1 FROM ce_runs r JOIN class_offerings o ON o.id=r.offering
           JOIN class_offering_sessions s ON s.class_offering_id=o.id AND s.id=r.lesson
           WHERE r.run_id=? AND r.teacher=? AND o.teacher_id=r.teacher
           AND o.id=? AND s.id=? AND o.course_id=? AND o.class_id=?
           AND o.schedule_source=? AND s.schedule_source=?""",
        (rid, item["owner_id"], item["offering"], item["lesson"], item["course_id"],
         item["class_id"], SOURCE, SOURCE),
    ).fetchone():
        raise HTTPException(409, "临时课堂归属已变化，请刷新后重试")
    return item


def _private_workspace(c, item):
    """Never adopt a room by name or reuse a workspace converted to normal use."""
    actor, course, group, offering = (
        item["owner_id"], item["course_pk"], item["class_pk"], item["offering"]
    )
    room = teaching.lock_teaching_context(c, course_id=course, class_offering_id=offering)
    if (room["teacher_id"] != actor or room["class_id"] != group or room["schedule_source"] != SOURCE
            or room["semester_id"] or room["is_combined"] or room["weekly_schedule_json"] != "[]"):
        return False
    klass = teaching.lock_teaching_parent(c, "class", group)
    subject = c.execute("SELECT * FROM courses WHERE id=?", (course,)).fetchone()
    for root in (subject, klass):
        if (root["academic_source"] != SOURCE or root["created_by_teacher_id"] != actor
                or root["owner_role"] != "teacher" or root["owner_user_pk"] != actor
                or root["scope_level"] != "private" or root["deleted_at"] or root["archived_at"]):
            return False
    return not c.execute(
        """SELECT 1 FROM students WHERE class_id=?
           UNION ALL SELECT 1 FROM class_offering_class_links
           WHERE offering_id=? AND (class_id<>? OR teacher_id<>? OR is_primary<>1) LIMIT 1""",
        (group, offering, group, actor),
    ).fetchone()


def _workspace(c, actor):
    # A room retained solely by a behaviour audit is still a valid private
    # container. Reuse it so repeated visits and deletions don't leave shells.
    latest = c.execute(
        """SELECT i.* FROM ce_instant_runs i JOIN class_offerings o
           ON o.id=i.offering AND o.class_id=i.class_pk AND o.course_id=i.course_pk
           WHERE i.owner_id=? AND o.teacher_id=i.owner_id AND o.schedule_source=?
           ORDER BY i.created DESC,i.lesson DESC LIMIT 1""",
        (actor, SOURCE),
    ).fetchone()
    if latest and _private_workspace(c, latest):
        return latest["course_pk"], latest["class_pk"], latest["offering"]

    org = apply_teacher_scope_to_org(c, actor)
    values = (actor, actor, org["school_code"], org["school_name"], org["college"], org["department"], SOURCE)
    course = execute_insert_returning_id(c, """
        INSERT INTO courses(name,created_by_teacher_id,owner_user_pk,school_code,school_name,college,
                            department,academic_source,scope_level,updated_at)
        VALUES('临时课堂',?,?,?,?,?,?,?,'private',CURRENT_TIMESTAMP)""", values)
    group = execute_insert_returning_id(c, """
        INSERT INTO classes(name,created_by_teacher_id,owner_user_pk,school_code,school_name,college,
                            department,academic_source,scope_level,class_kind,updated_at)
        VALUES(?,?,?,?,?,?,?,?,'private','custom',CURRENT_TIMESTAMP)""",
        (f"临时课堂 · {uuid4().hex[:10]}", *values))
    offering = execute_insert_returning_id(c, """
        INSERT INTO class_offerings(course_id,class_id,teacher_id,semester,schedule_source)
        VALUES(?,?,?,'临时课堂',?)""", (course, group, actor, SOURCE))
    replace_offering_class_links(c, offering_id=offering, teacher_id=actor, class_ids=[group], source=SOURCE)
    return course, group, offering


_PROJECTION = """SELECT r.*,i.title,i.course_pk AS course_id,
    (SELECT COUNT(*) FROM ce_recordings a JOIN ce_revisions v
     ON v.recording_id=a.recording_id AND v.rev=a.current_rev
     WHERE a.run_id=r.run_id AND a.owner_id=i.owner_id AND a.withdrawn IS NULL
     AND (v.sealed IS NOT NULL OR v.base_rev>0)) AS recordings,
    (SELECT COUNT(*) FROM ce_recordings a JOIN ce_revisions v
     ON v.recording_id=a.recording_id AND v.rev=a.current_rev
     WHERE a.run_id=r.run_id AND a.owner_id=i.owner_id AND a.withdrawn IS NULL AND v.sealed IS NULL) AS drafts
    FROM ce_instant_runs i JOIN ce_runs r ON r.run_id=i.run_id
    WHERE i.owner_id=? AND i.deleted_at IS NULL"""


def _view(c, d, row, stamp):
    data = runs._receipt(row)
    if data["status"] != "ended" and data["expires"] <= stamp:
        # Reads don't mutate rooms. The existing expiry sweep finalizes them.
        data.update(status="ended", ended=data["expires"])
    active = data["status"] != "ended"
    return {**data, "instant": True, "title": row["title"], "course_id": row["course_id"],
            "created": row["created"], "server_time": stamp, "recordings": row["recordings"], "drafts": row["drafts"],
            "is_host": active and row["host"] == d["device_id"],
            "host_valid": active and runs._host_valid(c, row)}


def history(c, d, page):
    actor = _teacher(d)
    stamp = auth.now()
    bound = d.get("bound_run")
    sql = _PROJECTION + (" AND i.run_id=?" if bound else "")
    rows = c.execute(sql + " ORDER BY i.created DESC,i.lesson DESC LIMIT ? OFFSET ?",
                     (actor, *((bound,) if bound else ()), PAGE + 1, page * PAGE)).fetchall()
    return {"server_time": stamp, "has_more": len(rows) > PAGE,
            "items": [_view(c, d, row, stamp) for row in rows[:PAGE]]}


def _title(title, stamp):
    return title or datetime.fromtimestamp(stamp, APP_TIMEZONE).strftime("临时课堂 · %m月%d日 %H:%M")


def create(c, d, cmd):
    actor = _teacher(d)
    if not available():
        raise HTTPException(403, "临时课堂或实录同步未开放")
    _lock_owner(c, actor)
    prior = c.execute("SELECT * FROM ce_instant_runs WHERE owner_id=? AND create_key=?",
                      (actor, cmd.command_id)).fetchone()
    if prior:
        _check_device(d, prior["run_id"])
        if prior["deleted_at"] is not None:
            raise HTTPException(410, "临时课堂已删除，请重新发起")
        if prior["title"] != _title(cmd.title, prior["created"]):
            raise HTTPException(409, "同一请求的课堂名称不一致")
        rid = prior["run_id"]
    else:
        runs._check_time(cmd)
        stamp = auth.now()
        if c.execute(
            """SELECT 1 FROM ce_runs r JOIN ce_instant_runs i ON i.run_id=r.run_id
               WHERE r.teacher=? AND r.status<>'ended' AND r.expires>? AND i.deleted_at IS NULL LIMIT 1""",
            (actor, stamp),
        ).fetchone():
            raise HTTPException(409, "已有临时课堂进行中，请从列表进入")
        if d.get("bound_run"):
            raise HTTPException(409, "请先退出当前公共设备场次")
        auth.limit(c, "instant-create", str(actor), 10)
        course, group, offering = _workspace(c, actor)
        day = datetime.fromtimestamp(stamp, APP_TIMEZONE).date()
        title = _title(cmd.title, stamp)
        lesson = execute_insert_returning_id(c, """
            INSERT INTO class_offering_sessions(class_offering_id,order_index,title,session_date,weekday,
                                                 schedule_source,is_non_periodic)
            VALUES(?,(SELECT COALESCE(MAX(order_index),0)+1 FROM class_offering_sessions
                       WHERE class_offering_id=?),?,?,?,?,1)""",
            (offering, offering, title, day.isoformat(), day.weekday(), SOURCE))
        receipt = runs.create(c, d, Create(command_id=cmd.command_id, deadline=cmd.deadline,
                                          offering=offering, lesson=lesson))
        rid = receipt["run_id"]
        c.execute("""INSERT INTO ce_instant_runs(run_id,owner_id,course_pk,class_pk,offering,lesson,
                     title,create_key,created) VALUES(?,?,?,?,?,?,?,?,?)""",
                  (rid, actor, course, group, offering, lesson, title, cmd.command_id, stamp))
    row = c.execute(_PROJECTION + " AND i.run_id=?", (actor, rid)).fetchone()
    return _view(c, d, row, auth.now())


def _referenced(c, columns, ids, *, session=False):
    """Stop reclamation if a teaching feature has since adopted the generated rows.

    Several teaching references are logical (no FK). Limit this check to deletion,
    and probe using one EXISTS per registered column, in one DB round trip.
    """
    probes, args = [], []
    for table, names in columns.items():
        quoted = '"' + table.replace('"', '""') + '"'
        for key in names.intersection(ids):
            if session:
                if not ({"class_offering_id", "offering_id"} & names or table in {
                    "academic_schedule_session_bindings", "attendance_report_sessions",
                    "attendance_comparison_schedule", "attendance_leaves", "blog_posts",
                }):
                    continue
            extra = ""
            if table == "class_offerings":
                extra = " AND id<>?"
            if table == "class_offering_class_links":
                extra = " AND offering_id<>?"
            probes.append(f'EXISTS(SELECT 1 FROM {quoted} WHERE "{key}"=?{extra})')
            args.append(ids[key])
            if extra:
                args.append(ids["offering_id"])
    return bool(probes and c.execute("SELECT 1 WHERE " + " OR ".join(probes), tuple(args)).fetchone())


def _remove_generated(c, item):
    actor, course, group, offering, lesson = (
        item["owner_id"], item["course_pk"], item["class_pk"], item["offering"], item["lesson"]
    )
    if not _private_workspace(c, item):
        raise HTTPException(409, "此课堂已用于其他教学业务，请先核对关联")
    session = c.execute(
        "SELECT * FROM class_offering_sessions WHERE id=? AND class_offering_id=?" + auth.lock(c),
        (lesson, offering),
    ).fetchone()
    columns = teaching._columns(c)
    if (not session or session["schedule_source"] != SOURCE or session["course_lesson_id"]
            or session["title"] != item["title"] or session["content"] or session["schedule_note"]
            or session["learning_material_id"] or session["academic_occurrence_id"]
            or _referenced(c, columns, {"session_id": lesson, "local_session_id": lesson,
                                        "scope_session_id": lesson}, session=True)):
        raise HTTPException(409, "课次关联已发生变化，请先处理其他教学资料")
    c.execute("DELETE FROM class_offering_sessions WHERE id=? AND class_offering_id=?", (lesson, offering))
    if c.execute("SELECT 1 FROM class_offering_sessions WHERE class_offering_id=? LIMIT 1", (offering,)).fetchone():
        return
    # Independently authored root metadata must survive removal of the last
    # recording even when it has not produced any referencing table rows yet.
    if not c.execute(
        """SELECT 1 FROM class_offerings o JOIN courses t ON t.id=o.course_id
           JOIN classes g ON g.id=o.class_id WHERE o.id=? AND t.name='临时课堂'
           AND g.name LIKE '临时课堂 · %' AND o.semester='临时课堂'
           AND COALESCE(t.description,'')='' AND COALESCE(g.description,'')=''
           AND COALESCE(t.total_hours,0)=0 AND t.credits IS NULL AND COALESCE(o.schedule_info,'')=''
           AND o.textbook_id IS NULL AND o.home_learning_material_id IS NULL
           AND COALESCE(o.group_qr_file_hash,'')=''""", (offering,),
    ).fetchone():
        return
    if _referenced(c, columns, {
        "course_id": course, "class_id": group, "admin_class_id": group, "visible_class_id": group,
        "class_offering_id": offering, "offering_id": offering, "visible_class_offering_id": offering,
        "origin_class_offering_id": offering,
    }):
        return
    c.execute("DELETE FROM class_offering_class_links WHERE offering_id=? AND class_id=?", (offering, group))
    c.execute("DELETE FROM class_offerings WHERE id=? AND teacher_id=?", (offering, actor))
    c.execute("DELETE FROM classes WHERE id=? AND academic_source=?", (group, SOURCE))
    c.execute("DELETE FROM courses WHERE id=? AND academic_source=?", (course, SOURCE))


def delete(c, d, rid, cmd):
    actor = _teacher(d)
    _check_device(d, rid)
    if not cmd.confirmed:
        raise HTTPException(400, "请确认删除临时课堂及其实录")
    _lock_owner(c, actor)
    item = _find(c, actor, rid, write=True)
    if item["deleted_at"] is not None:
        if item["delete_key"] != cmd.command_id:
            raise HTTPException(410, "临时课堂已删除")
        return {"run_id": rid, "deleted": True, "server_time": auth.now()}
    r = runs.row(c, rid, write=True)
    if d.get("bound_run") and (r["status"] == "ended" or r["expires"] <= auth.now()):
        # The end_receipt exception is limited to replaying the same successful
        # delete, never to performing a fresh operation with an expired device.
        raise HTTPException(401, "公共设备场次已结束，请重新登录")
    if (r["teacher"], r["offering"], r["lesson"]) != (actor, item["offering"], item["lesson"]):
        raise HTTPException(409, "临时课堂归属已变化")
    runs._check_time(cmd)
    if (cmd.epoch, cmd.version) != (r["epoch"], r["version"]):
        raise HTTPException(409, "课堂状态已变化，请刷新后确认")
    if r["status"] != "ended":
        runs._transition(c, r, "ended", status="ended")
    recordings = c.execute("SELECT * FROM ce_recordings WHERE run_id=? ORDER BY recording_id" + auth.lock(c),
                           (rid,)).fetchall()
    for recording in recordings:
        if recording["owner_id"] != actor:
            raise HTTPException(409, "存在其他教师的实录，请核对课堂归属")
        evidence._withdraw(c, recording)
    _remove_generated(c, item)
    c.execute("UPDATE ce_instant_runs SET deleted_at=?,delete_key=?,title='' WHERE run_id=?",
              (auth.now(), cmd.command_id, rid))
    return {"run_id": rid, "deleted": True, "server_time": auth.now()}
