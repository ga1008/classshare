"""Durable, bounded attendance comparisons. Each scheduler turn handles one semester lesson."""
import asyncio
from collections import Counter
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
from . import smart_classroom_alignment_service as alignment
from . import smart_classroom_auto_sync_service as auto
from . import smart_classroom_attendance_adapter as adapter
from . import smart_classroom_calendar_sync_service as sync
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
        message = (data.get("waiting_message") or "正在更新智慧课堂。") if data.get("waiting") else "正在处理课次。"
    counts = Counter(data.get("counts", {}))
    current_counts = Counter(data.get("current_counts", {}))
    if state not in TERMINAL and current_counts["outcome_unknown"]:
        current_counts["waiting_readback"] += current_counts.pop("outcome_unknown")
    counts.update(current_counts)
    people_total = sum(counts.values())
    return {"id": row["id"], "job_id": row["id"], "state": state, "action": data["action"],
            "session_id": data["session_id"], "student_id": data["student_id"],
            "session_ids": data.get("session_ids"), "student_ids": data.get("student_ids"),
            "total": total, "done": done,
            "current_session_id": data["sessions"][done] if done < total else None,
            "counts": dict(counts), "lesson_counts": data.get("lesson_counts", {}),
            "people_done": people_total - counts["pending"] - counts["waiting_readback"] - counts["outcome_unknown"],
            "people_total": people_total,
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
    if request.get("session_id") is not None and request.get("session_ids"):
        raise HTTPException(422, "不能同时指定单个课次和课次列表。")
    if request.get("student_id") is not None and request.get("student_ids"):
        raise HTTPException(422, "不能同时指定单个学生和学生列表。")
    raw_session_ids = request.get("session_ids")
    raw_student_ids = request.get("student_ids")
    scope = {
        "action": request.get("action"),
        "session_id": request.get("session_id"),
        "student_id": request.get("student_id"),
        "session_ids": sorted(set(raw_session_ids)) if raw_session_ids else None,
        "student_ids": sorted(set(raw_student_ids)) if raw_student_ids else None,
    }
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
    if scope["session_ids"] is not None:
        known_sessions = {s["id"] for s in lessons}
        if any(sid not in known_sessions for sid in scope["session_ids"]):
            raise HTTPException(404, "指定课次不属于本学期课程。")
        selected_sessions = set(scope["session_ids"])
        lessons = [s for s in lessons if s["id"] in selected_sessions]
    requested_students = ([scope["student_id"]] if scope["student_id"] is not None
                          else (scope["student_ids"] or []))
    if requested_students:
        roster_ids = {p["id"] for p in local._roster(conn, offering_id)}
        missing = [uid for uid in requested_students if uid not in roster_ids]
        if missing:
            found = set()
            for start in range(0, len(missing), 200):
                batch = missing[start:start + 200]
                placeholders = ",".join("?" for _ in batch)
                found.update(row["student_id"] for row in conn.execute(f"""SELECT DISTINCT t.student_id FROM login_attendance_records t
                    JOIN login_attendance_rounds r ON r.id=t.round_id
                    WHERE r.class_offering_id=? AND r.is_current=1 AND r.state<>'void' AND t.student_id IN ({placeholders})
                    UNION SELECT DISTINCT student_id FROM smart_classroom_checkin_students
                    WHERE teacher_id=? AND class_offering_id=? AND local_match_status='matched' AND student_id IN ({placeholders})""",
                    (offering_id, *batch, user["id"], offering_id, *batch)))
            if any(uid not in found for uid in missing):
                raise HTTPException(404, "学生不属于本课程名单或历史记录。")
    if not request.get("session_id"):
        today = local.rules.display_time(local.now_ms())[:10]
        lessons = [s for s in lessons if s["schedule_status"] not in {"cancelled", "canceled", "suspended"}
                   and (scope["action"] == "refresh" or s["session_date"] <= today)]
    data = {**scope, "offering_id": offering_id, "sessions": [s["id"] for s in lessons],
            "lesson_labels": {str(s["id"]): {"session_title": local.session_display_title(s), "session_date": s["session_date"]}
                              for s in lessons},
            "location": request.get("location") if scope["action"] == "push" else None,
            "done": 0, "problems": [], "state": "queued" if lessons else "completed"}
    if scope["action"] == "push":
        data["reviewed_registers"] = school.push_register_windows(conn, offering_id, scope["session_id"])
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
    counts = Counter(outcome.get("counts") or data.get("current_counts", {}))
    if state in WORKING:
        data["waiting"] = True
        data["current_counts"] = dict(counts)
        data["waiting_message"] = outcome.get("message") or ""
    else:
        unsuccessful = state not in {"completed", "confirmed"}
        notice = outcome.get("notice")
        if unsuccessful or notice:
            subject = data.get("lesson_labels", {}).get(str(lessons[index]), {})
            details = {k: outcome[k] for k in ("requires_full_roster", "can_create") if k in outcome}
            data["problems"] = [*data["problems"], {**subject, **details, "session_id": lessons[index], "state": notice or state,
                                                    "notice": bool(notice and not unsuccessful),
                                                    "message": str(outcome.get("message") or "请核对本课。")[:320]}]
        if unsuccessful:
            if not counts:
                if data.get("student_id") is not None:
                    counts[state] = 1
                elif data.get("student_ids"):
                    counts[state] = len(data["student_ids"])
            if counts["pending"]:
                counts["blocked"] += counts.pop("pending")
        total = Counter(data.get("counts", {}))
        total.update(counts)
        data["counts"] = dict(total)
        lessons_by_state = Counter(data.get("lesson_counts", {}))
        lessons_by_state[state] += 1
        data["lesson_counts"] = dict(lessons_by_state)
        for name in ("waiting", "waiting_message", "current_counts", "worker_rearmed"):
            data.pop(name, None)
        data["done"] += 1
    done = data["done"] >= len(lessons)
    if done:
        issues = [p for p in data["problems"] if not p.get("notice")]
        data["state"] = ("completed" if not issues else "failed" if len(issues) == len(lessons) and
                         all(p["state"] != "partial" for p in issues) else "partial")
        data["location"] = None
    else:
        data["state"] = "running"
    now = datetime.now()
    when = now + timedelta(seconds=3 if state in WORKING else 0)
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


async def _recover_receipt(user, offering, lesson, key):
    """Read only the original pinned write; a missing response never grants a new write."""
    for attempt in range(2):
        try:
            result = await asyncio.wait_for(sync.readback(user, offering, lesson, key), timeout=40)
        except (httpx.HTTPError, TimeoutError):
            result = {"state": "outcome_unknown", "message": "学校回读超时，先前提交的结果尚未证实。"}
        except HTTPException as exc:
            if exc.status_code != 429 and exc.status_code < 500:
                raise
            result = {"state": "outcome_unknown", "message": "暂时无法回读先前的学校请求，请稍后核实。"}
        if result["state"] != "outcome_unknown" or result.get("historical") or attempt:
            return result
        await asyncio.sleep(1)


def _prepare(task, user, offering, lesson, key):
    data = task["payload"]
    with get_db_connection() as conn:
        local.require_teacher(conn, offering, user, lock=True)
        _lock_turn(conn, task)
        if data.get("waiting"):
            result = sync._workflow_status(conn, user, offering, lesson, key)
            if not result.get("historical") and (result["state"] in WORKING or result["state"] == "outcome_unknown"):
                plan = conn.execute("SELECT local_round_id,enabled,revision FROM smart_attendance_auto_sync "
                                    "WHERE owner_teacher_id=? AND request_key=?", (user["id"], sync._key(key))).fetchone()
                active_worker = plan and conn.execute(
                    "SELECT 1 FROM scheduled_tasks WHERE task_kind=? AND dedupe_key LIKE ? AND status IN ('pending','running') LIMIT 1",
                    (auto.TASK_KIND, f"smart-auto:{plan['local_round_id']}:%")).fetchone()
                if result["state"] == "outcome_unknown":
                    if not active_worker:
                        return False, (None, key)
                    result.update(state="reading", message="学校请求已提交，正在回读结果。")
                elif not active_worker:
                    if plan and plan["enabled"] and not data.get("worker_rearmed"):
                        # Recover a lost scheduler turn only for the exact authorized plan.
                        auto.schedule_due_auto_sync(conn, plan["local_round_id"], force=True)
                        data["worker_rearmed"] = True
                    else:
                        result.update(state="interrupted", message="本次学校任务已停止，请重新核对后再同步。")
                        if plan and plan["enabled"]:
                            conn.execute("""UPDATE smart_attendance_auto_sync SET enabled=0,state='failed',message=?,
                                revision=revision+1,updated_at=? WHERE owner_teacher_id=? AND request_key=? AND revision=?
                                AND state IN ('pending','running','reading','comparing')""",
                                (result["message"], ledger._now(), user["id"], sync._key(key), plan["revision"]))
        elif data["action"] == "restore":
            from .attendance_comparison_local import refresh_local
            saved = refresh_local(conn, offering, lesson, user, student_id=data["student_id"],
                                  student_ids=data.get("student_ids"), force=True)
            result = {"state": "completed" if saved.get("round_id") else "blocked",
                      "message": "本课尚无可恢复的统计时段。", "counts": {"restored": saved.get("processed", 0)}}
        else:
            previous = None
            if data["action"] == "push":
                previous = conn.execute("""SELECT a.request_key FROM smart_attendance_auto_sync a
                    JOIN login_attendance_rounds r ON a.local_round_id=CAST(r.id AS TEXT)
                    WHERE r.is_current=1 AND r.state<>'void' AND a.owner_teacher_id=?
                    AND r.class_offering_id=? AND r.session_id=? AND a.state='outcome_unknown'
                    AND a.request_key LIKE 'auto:calendar:%'""", (user["id"], offering, lesson)).fetchone()
                if not previous:
                    moved = school.refresh_moved_register(conn, user, offering, lesson, data["student_id"],
                                                        student_ids=data.get("student_ids"),
                                                        reviewed=data.get("reviewed_registers", {}).get(str(lesson)))
                    if moved:
                        _advance(conn, task, moved)
                        return True, moved["state"]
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
            recovered = await _recover_receipt(user, offering, lesson, previous)
            if data.get("waiting"):
                with get_db_connection() as conn:
                    _lock_turn(conn, task)
                    if not recovered.get("counts"):
                        observed = sync._workflow_status(conn, user, offering, lesson, key)
                        recovered["counts"] = observed["counts"]
                    _advance(conn, task, recovered)
                return recovered["state"]
            if recovered["state"] == "outcome_unknown" or recovered["state"] in WORKING:
                # The earlier authority owns any remaining writes. Never turn a
                # lost acknowledgment into a second mutation under the new key.
                with get_db_connection() as conn:
                    _lock_turn(conn, task)
                    ongoing = recovered["state"] in WORKING
                    blocked_count = 1 if data["student_id"] is not None else len(data["student_ids"]) if data.get("student_ids") else 0
                    _advance(conn, task, {"state": "sync_busy" if ongoing else "outcome_unknown",
                                          "message": "本课之前的学校同步仍在执行，本次操作未另行提交。" if ongoing else recovered["message"],
                                          "counts": {"blocked": blocked_count} if blocked_count else {}})
                return recovered["state"]

        def consume(*snapshot, replacement=None):
            with get_db_connection() as conn:
                local.require_teacher(conn, offering, user, lock=True)
                _lock_turn(conn, task)
                result = school.consume(conn, user, offering, lesson, data["student_id"], data["action"], key,
                                        data.get("location"), before, *snapshot,
                                        replacement=replacement,
                                        student_ids=data.get("student_ids"),
                                        allow_create=data["session_id"] is not None and data["student_id"] is None and not data.get("student_ids"),
                                        reviewed=data.get("reviewed_registers", {}).get(str(lesson)))
                # A changed school roster is a terminal alignment diagnostic,
                # not permission to reapply this same scheduler turn.
                _advance(conn, task, result)
                return {"state": "processed"}

        # This is a new teacher operation. Discover the current exact round
        # before queuing; a previously dispatched worker keeps its pinned id.
        latest = data["action"] in {"refresh", "pull", "push"}
        result = await sync.read_lesson_snapshot(user, offering, lesson, consume, latest=latest)
        if result["state"] == "alignment_required":
            whole_term_refresh = (data["action"] == "refresh" and data["session_id"] is None
                                  and not data.get("session_ids") and data["student_id"] is None
                                  and not data.get("student_ids"))
            matched = await alignment.align_offering(user, offering, session_id=lesson,
                preserve_course=not whole_term_refresh, resume_authorized=False)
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
