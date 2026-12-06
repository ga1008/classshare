"""Durable, bounded attendance comparisons. Each scheduler turn handles one semester lesson."""
import asyncio
from datetime import datetime, timedelta
import json

import httpx
from fastapi import HTTPException

from ..database import get_db_connection
from ..db.connection import get_configured_db_engine
from ..db.schema_scheduler import ensure_scheduler_schema
from . import attendance_comparison_school as school
from . import login_attendance_calendar_service as calendar
from . import login_attendance_service as local
from . import smart_classroom_attendance_adapter as adapter
from . import smart_classroom_calendar_sync_service as sync
from . import smart_classroom_workflow_service as flow
from . import smart_classroom_write_service as ledger
from .scheduled_task_service import schedule_task
from .smart_classroom_session_service import SmartClassroomSessionError

KIND = "attendance_comparison"
WORKING = {"queued", "pending", "running", "reading", "comparing"}
TERMINAL = {"completed", "partial", "failed"}


def _view(row, data=None):
    data = data or json.loads(row["payload_json"])
    state = data.get("state", "queued")
    problems = list(data.get("problems", []))
    total, done = len(data["sessions"]), data["done"]
    if row["status"] in {"failed", "cancelled"} and state not in TERMINAL:
        state = "partial" if done else "failed"
        message = "后台任务中断，请重新操作。"
    elif state in TERMINAL:
        message = problems[0]["message"] if problems else "已完成。"
    else:
        state = "running" if done or row["status"] == "running" or data.get("waiting") else "queued"
        message = "正在逐人更新智慧课堂并回读。" if data.get("waiting") else "正在处理课次。"
    return {"id": row["id"], "job_id": row["id"], "state": state, "action": data["action"],
            "session_id": data["session_id"], "student_id": data["student_id"], "total": total, "done": done,
            "current_session_id": data["sessions"][done] if done < total else None,
            "people_done": data.get("people_done", 0), "people_total": data.get("people_total", 0),
            "problems": problems, "message": message}


def status(conn, user, offering_id, job_id):
    local.require_teacher(conn, offering_id, user)
    row = conn.execute("SELECT * FROM scheduled_tasks WHERE id=? AND task_kind=? AND owner_user_pk=?",
                       (job_id, KIND, user["id"])).fetchone()
    if not row or json.loads(row["payload_json"])["offering_id"] != offering_id:
        raise HTTPException(404, "未找到本课程的该任务。")
    return _view(row)


def active(conn, user, offering_id):
    local.require_teacher(conn, offering_id, user)
    for row in conn.execute("""SELECT * FROM scheduled_tasks WHERE task_kind=? AND owner_role='teacher'
            AND owner_user_pk=? AND status IN ('pending','running') ORDER BY id DESC""", (KIND, user["id"])):
        data = json.loads(row["payload_json"])
        if data["offering_id"] == offering_id and data.get("state") not in TERMINAL:
            return _view(row, data)
    return None


def enqueue(conn, user, offering_id, request):
    offering = local.require_teacher(conn, offering_id, user, lock=True)
    ensure_scheduler_schema(conn)
    scope = {k: request.get(k) for k in ("action", "session_id", "student_id")}
    dedupe = f"attendance-comparison:{offering_id}:{user['id']}:{request['idempotency_key']}"
    previous = conn.execute("SELECT * FROM scheduled_tasks WHERE dedupe_key=?", (dedupe,)).fetchone()
    if previous:
        old = _view(previous)
        if any(old[k] != v for k, v in scope.items()):
            raise HTTPException(409, "操作标识已用于其他操作。")
        return old
    occupied = active(conn, user, offering_id)
    if occupied:
        if all(occupied[k] == v for k, v in scope.items()):
            return occupied
        raise HTTPException(409, {"message": "本课程已有处理中的任务。", "job_id": occupied["job_id"]})
    _, lessons = calendar.semester_sessions(conn, offering, request.get("session_id"))
    sid = request.get("student_id")
    if sid is not None and not any(p["id"] == sid for p in local._roster(conn, offering_id)):
        history = conn.execute("""SELECT 1 FROM login_attendance_records t JOIN login_attendance_rounds r ON r.id=t.round_id
            WHERE r.class_offering_id=? AND r.is_current=1 AND r.state<>'void' AND t.student_id=?
            UNION ALL SELECT 1 FROM smart_classroom_checkin_students WHERE teacher_id=? AND class_offering_id=?
            AND student_id=? AND local_match_status='matched' LIMIT 1""",
            (offering_id, sid, user["id"], offering_id, sid)).fetchone()
        if not history:
            raise HTTPException(404, "学生不属于本课程名单或历史记录。")
    if not request.get("session_id"):
        today = local.rules.display_time(local.now_ms())[:10]
        lessons = [s for s in lessons if s["schedule_status"] not in {"cancelled", "canceled", "suspended"}
                   and (scope["action"] == "refresh" or s["session_date"] <= today)]
    data = {**scope, "offering_id": offering_id, "sessions": [s["id"] for s in lessons],
            "location": request.get("location") if scope["action"] == "push" else None,
            "done": 0, "problems": [], "state": "queued" if lessons else "completed"}
    job_id = schedule_task(conn, task_kind=KIND, run_at=datetime.now(), payload=data, dedupe_key=dedupe,
                           owner_role="teacher", owner_user_pk=user["id"], title="课堂考勤对照", priority=92,
                           replace=False)
    return status(conn, user, offering_id, job_id)


class _LostTurn(Exception):
    pass


def _lock_turn(conn, task):
    # Scope lock, then scheduler lock, consistently with submission and local edits.
    local._begin(conn)
    suffix = " FOR UPDATE" if get_configured_db_engine() == "postgres" else ""
    row = conn.execute("""SELECT id FROM scheduled_tasks WHERE id=? AND task_kind=? AND status='running'
        AND locked_by=? AND locked_at=?""" + suffix, (task["id"], KIND, task["locked_by"], task["locked_at"])).fetchone()
    if not row:
        raise _LostTurn()


def _advance(conn, task, outcome):
    """Commit progress with the local write or school dispatch in the same transaction."""
    data = dict(task["payload"])
    lessons, index = data["sessions"], data["done"]
    state = outcome["state"]
    if state in WORKING:
        data["waiting"] = True
        counts = outcome.get("counts", {})
        data["people_total"] = sum(counts.values())
        data["people_done"] = data["people_total"] - counts.get("pending", 0) - counts.get("outcome_unknown", 0)
    else:
        if state not in {"completed", "confirmed"}:
            data["problems"] = [*data["problems"], {"session_id": lessons[index], "state": state,
                                                    "message": str(outcome.get("message") or "请核对本课。")[:320]}]
        data.pop("waiting", None)
        data.pop("people_total", None)
        data.pop("people_done", None)
        data["done"] += 1
    done = data["done"] >= len(lessons)
    if done:
        issues = len(data["problems"])
        data["state"] = ("completed" if not issues else "failed" if issues == len(lessons) and
                         all(p["state"] != "partial" for p in data["problems"]) else "partial")
        data["location"] = None
    else:
        data["state"] = "running"
    now = datetime.now()
    when = now + timedelta(seconds=4 if state in WORKING else 0)
    # A nonterminal turn gives the slot back to the scheduler, including to
    # the independent school write worker. Its old completion is lease-fenced.
    conn.execute("""UPDATE scheduled_tasks SET payload_json=?,status=?,locked_by='',locked_at=NULL,
        attempt_count=0,run_at=?,finished_at=?,updated_at=? WHERE id=?""",
        (ledger._json(data), "done" if done else "pending", when.isoformat(timespec="seconds"),
         now.isoformat(timespec="seconds") if done else None, now.isoformat(timespec="seconds"), task["id"]))


def _error(exc):
    if isinstance(exc, HTTPException):
        detail = exc.detail
        if isinstance(detail, dict):
            return {"state": detail.get("code", "failed"), "message": detail.get("message") or "操作未完成。"}
        return {"state": "conflict" if exc.status_code == 409 else "failed", "message": str(detail)}
    if isinstance(exc, (adapter.AttendanceSourceError, SmartClassroomSessionError)):
        return {"state": str(exc.code), "message": str(exc)}
    return {"state": "failed", "message": "智慧课堂连接失败，未取得可核实的结果。"}


def _prepare(task, user, offering, lesson, key):
    data = task["payload"]
    with get_db_connection() as conn:
        local.require_teacher(conn, offering, user, lock=True)
        _lock_turn(conn, task)
        if data.get("waiting"):
            result = sync._workflow_status(conn, user, offering, lesson, key)
        elif data["action"] == "restore":
            from .attendance_comparison_local import refresh_local
            saved = refresh_local(conn, offering, lesson, user, student_id=data["student_id"], force=True)
            result = {"state": "completed" if saved.get("round_id") else "blocked",
                      "message": "本课尚无可恢复的统计时段。"}
        else:
            previous = None
            if data["action"] == "push":
                previous = conn.execute("""SELECT a.request_key FROM smart_attendance_auto_sync a
                    JOIN login_attendance_rounds r ON a.local_round_id=CAST(r.id AS TEXT)
                    WHERE r.is_current=1 AND r.state<>'void' AND a.owner_teacher_id=?
                    AND r.class_offering_id=? AND r.session_id=? AND a.state='outcome_unknown'
                    AND a.request_key LIKE 'auto:calendar:%'""", (user["id"], offering, lesson)).fetchone()
            return False, (school.version(conn, offering, lesson),
                           previous["request_key"].removeprefix("auto:calendar:") if previous else None)
        _advance(conn, task, result)
        return True, result["state"]


async def process(task):
    data = task["payload"]
    if data["state"] in TERMINAL:
        return data["state"]
    user = {"id": task["owner_user_pk"], "role": "teacher"}
    offering, lesson = data["offering_id"], data["sessions"][data["done"]]
    key = f"comparison.{task['id']}.{lesson}"
    try:
        finished, prepared = await asyncio.to_thread(_prepare, task, user, offering, lesson, key)
        if finished:
            return prepared
        before, previous = prepared
        if previous:
            recovered = await sync.readback(user, offering, lesson, previous)
            if recovered["state"] == "outcome_unknown" or recovered["state"] in WORKING:
                # The earlier authority owns any remaining writes. Never turn a
                # lost acknowledgment into a second mutation under the new key.
                with get_db_connection() as conn:
                    _lock_turn(conn, task)
                    _advance(conn, task, {"state": "outcome_unknown", "message": recovered["message"]})
                return recovered["state"]

        def consume(*snapshot):
            with get_db_connection() as conn:
                local.require_teacher(conn, offering, user, lock=True)
                _lock_turn(conn, task)
                result = school.consume(conn, user, offering, lesson, data["student_id"], data["action"], key,
                                        data.get("location"), before, *snapshot)
                # A changed school roster is a terminal alignment diagnostic,
                # not permission to reapply this same scheduler turn.
                _advance(conn, task, result)
                return {"state": "processed"}

        latest = data["action"] in {"refresh", "pull"}
        result = await sync.read_lesson_snapshot(user, offering, lesson, consume, latest=latest)
        if result["state"] == "alignment_required":
            matched = await flow.match_lesson(user, offering, lesson)
            if (matched.get("binding") or {}).get("state") == "matched":
                result = await sync.read_lesson_snapshot(user, offering, lesson, consume, latest=latest)
            else:
                result["message"] = (matched.get("binding") or {}).get("message") or result["message"]
        if result["state"] == "processed":
            return "processed"
    except _LostTurn:
        return "superseded"
    except (HTTPException, adapter.AttendanceSourceError, SmartClassroomSessionError,
            httpx.HTTPError, TimeoutError, ValueError) as exc:
        result = _error(exc)
    with get_db_connection() as conn:
        try:
            _lock_turn(conn, task)
        except _LostTurn:
            return "superseded"
        _advance(conn, task, result)
    return result["state"]
