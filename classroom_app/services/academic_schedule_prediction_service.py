"""Complete, scoped JWXT snapshots with stable classroom-session identities.

No network, template generation, schema writes, or commits happen here. Callers
commit lease claims before fetching remotely, then commit publication (or roll
back on error). Approved changes retain physical session identities. A separate
chronological pass numbers active lessons and rebinds teaching-material bundles
by ordinal in the same transaction; assignments and attendance never migrate.
"""
from __future__ import annotations

import copy
import hashlib
import json
import re
import sqlite3
import uuid
from datetime import date, datetime, timedelta, timezone
from typing import Any

from .semester_identity_service import parse_semester_identity


class ScheduleSnapshotError(ValueError):
    """The supplied snapshot cannot be published safely."""


class ScheduleSyncLeaseError(ScheduleSnapshotError):
    """Another worker owns the lease, or this worker's lease expired."""


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _clock(now=None) -> datetime:
    value = now or datetime.now(timezone.utc)
    if isinstance(value, str):
        value = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def _stamp(now=None) -> str:
    return _clock(now).isoformat(timespec="microseconds")


def _sqlite(conn) -> bool:
    return isinstance(conn, sqlite3.Connection)


def _table_exists(conn, name: str) -> bool:
    if _sqlite(conn):
        return bool(conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone())
    return bool(conn.execute(
        "SELECT 1 FROM information_schema.tables WHERE table_schema=current_schema() AND table_name=?", (name,),
    ).fetchone())


def claim_schedule_sync(conn, teacher_id: int, *, lease_seconds: int = 600, now=None) -> dict:
    """Acquire a teacher-wide CAS lease. Caller MUST commit before remote I/O."""
    teacher_id = int(teacher_id)
    if not conn.execute("SELECT id FROM teachers WHERE id=?", (teacher_id,)).fetchone():
        raise ScheduleSnapshotError("教师不存在")
    duration = max(30, min(1800, int(lease_seconds)))
    clock = _clock(now)
    stamp, expires = _stamp(clock), _stamp(clock + timedelta(seconds=duration))
    token = uuid.uuid4().hex
    conn.execute("INSERT INTO teacher_academic_schedule_sync_state(teacher_id) VALUES(?) ON CONFLICT(teacher_id) DO NOTHING", (teacher_id,))
    cursor = conn.execute(
        """UPDATE teacher_academic_schedule_sync_state
           SET lease_token=?,lease_expires_at=?,status='syncing',last_attempt_at=?,error=''
           WHERE teacher_id=? AND (lease_token='' OR lease_expires_at<=?)""",
        (token, expires, stamp, teacher_id, stamp),
    )
    if cursor.rowcount != 1:
        row = conn.execute("SELECT lease_expires_at FROM teacher_academic_schedule_sync_state WHERE teacher_id=?", (teacher_id,)).fetchone()
        return {"status": "busy", "token": None, "expires_at": row["lease_expires_at"]}
    return {"status": "claimed", "token": token, "expires_at": expires}


def release_schedule_sync(conn, teacher_id: int, lease_token: str, *, error: str = "", now=None) -> bool:
    """Release only the caller's token, preserving the last successful snapshot."""
    cursor = conn.execute(
        """UPDATE teacher_academic_schedule_sync_state SET lease_token='',lease_expires_at='',
           status=CASE WHEN ?<>'' THEN 'failed' WHEN last_success_at<>'' THEN 'ready' ELSE 'idle' END,error=?
           WHERE teacher_id=? AND lease_token=?""",
        (str(error)[:500], str(error)[:500], int(teacher_id), str(lease_token)),
    )
    return cursor.rowcount == 1


def fail_schedule_sync(conn, teacher_id: int, lease_token: str, error: str = "同步未完成，请重试", *, now=None) -> bool:
    return release_schedule_sync(conn, teacher_id, lease_token, error=error, now=now)


def _identity(row: dict) -> dict:
    return {key: str(row.get(key) or "").strip() for key in (
        "teaching_class_id", "course_code", "course_name", "teaching_class_name", "class_label",
    )}


def _identity_key(row: dict) -> str:
    value = _identity(row)
    return _json([value["teaching_class_id"] or value["teaching_class_name"], value["course_code"] or value["course_name"]])


def _same_identity(left: dict, right: dict) -> bool:
    a, b = _identity(left), _identity(right)
    if a["course_code"] and b["course_code"] and a["course_code"] != b["course_code"]:
        return False
    if a["teaching_class_id"] and b["teaching_class_id"]:
        return a["teaching_class_id"] == b["teaching_class_id"]
    return bool(a["teaching_class_name"] and a["teaching_class_name"] == b["teaching_class_name"]
                and (a["course_code"] == b["course_code"] if a["course_code"] and b["course_code"] else a["course_name"] == b["course_name"]))


def _sections(text: Any) -> list[int]:
    from .offering_session_resequence_service import _sections as parse_sections
    return parse_sections(text)


def _room(value: Any) -> str:
    return re.sub(r"[\s()（）]", "", str(value or ""))


def _slot_key(slot: dict) -> tuple:
    return str(slot.get("date") or ""), tuple(slot.get("sections") or [])


def _school_slot_identity(session):
    active = session["schedule_status"] not in {"cancelled", "canceled", "suspended"}
    return (_slot_key(session["slot"]), session["week_index"], session["weekday"], active)


def _slot(raw: dict, semester: dict) -> dict:
    if not isinstance(raw, dict):
        raise ScheduleSnapshotError("课次日期信息不完整")
    try:
        day = date.fromisoformat(str(raw.get("date") or raw.get("actual_date") or ""))
        start, end = date.fromisoformat(semester["start_date"]), date.fromisoformat(semester["end_date"])
        monday = start - timedelta(days=start.weekday())
        week = (day - monday).days // 7 + 1
        sections = _sections(raw.get("sections"))
        if not start <= day <= end or not sections or sections != list(range(min(sections), max(sections) + 1)) or min(sections) < 1 or max(sections) > 30:
            raise ValueError()
        if raw.get("weekday") is not None and int(raw["weekday"]) != day.isoweekday():
            raise ValueError()
        if raw.get("week") is not None and int(raw["week"]) != week:
            raise ValueError()
    except (ValueError, TypeError, KeyError) as exc:
        raise ScheduleSnapshotError("课次日期、周次、星期或节次与所选学期不一致") from exc
    return {"date": day.isoformat(), "week": week, "weekday": day.isoweekday(), "sections": sections,
            **{key: str(raw.get(key) or "").strip() for key in ("room", "room_id", "teacher_code")}}


def _load_semester(conn, teacher_id: int, semester: dict | int) -> dict:
    sid = int(semester["id"] if isinstance(semester, dict) else semester)
    row = conn.execute("SELECT * FROM academic_semesters WHERE id=?", (sid,)).fetchone()
    teacher = conn.execute("SELECT * FROM teachers WHERE id=?", (int(teacher_id),)).fetchone()
    if not row or not teacher:
        raise ScheduleSnapshotError("教师或所选学期不存在")
    value = dict(row)
    if int(value["teacher_id"]) != int(teacher_id):
        # Semesters are shared within the institution, as in the existing sync.
        from .academic_course_sync_service import _load_semester_by_id
        if not _load_semester_by_id(conn, int(teacher_id), sid):
            raise ScheduleSnapshotError("无权同步该学期")
    if isinstance(semester, dict) and any(semester.get(key) and str(semester[key]) != str(value.get(key)) for key in ("start_date", "end_date", "name")):
        raise ScheduleSnapshotError("学期已发生变化，请重新选择学期")
    return value


def _normalize_snapshot(snapshot: dict, teacher_id: int, semester: dict) -> dict:
    if not isinstance(snapshot, dict) or not isinstance(snapshot.get("official"), list) or not isinstance(snapshot.get("requests"), list):
        raise ScheduleSnapshotError("必须提供完整的正式课表与申请列表")
    if snapshot.get("complete") is False:
        raise ScheduleSnapshotError("不完整快照不能替换已有课表")
    for key, expected in (("teacher_id", teacher_id), ("semester_id", semester["id"])):
        if snapshot.get(key) is not None and int(snapshot[key]) != int(expected):
            raise ScheduleSnapshotError("快照教师或学期不一致")
    official, requests, seen = [], [], set()
    for raw in snapshot["official"]:
        item = {**_identity(raw), **_slot(raw, semester)}
        if not (item["teaching_class_id"] or item["teaching_class_name"]):
            raise ScheduleSnapshotError("正式课表缺少教学班身份")
        key = (_identity_key(item), _slot_key(item), _room(item["room"]))
        if key not in seen:
            official.append(item)
            seen.add(key)
    seen_requests = {}
    for raw in snapshot["requests"]:
        request = {**_identity(raw), **{key: str(raw.get(key) or "").strip() for key in (
            "request_id", "serial", "status", "raw_status", "kind", "reason", "applied_at",
        )}, "details": []}
        if not request["request_id"] or not isinstance(raw.get("details"), list) or not raw["details"]:
            raise ScheduleSnapshotError("申请标识或申请详情缺失")
        detail_ids = set()
        for detail in raw["details"]:
            detail_id = str(detail.get("detail_id") or "").strip()
            if not detail_id or detail_id in detail_ids:
                raise ScheduleSnapshotError("申请详情标识缺失或重复")
            detail_ids.add(detail_id)
            request["details"].append({"detail_id": detail_id, "original": _slot(detail.get("original"), semester),
                                       "proposed": _slot(detail["proposed"], semester) if detail.get("proposed") else None})
        if request["request_id"] in seen_requests:
            if request != seen_requests[request["request_id"]]:
                raise ScheduleSnapshotError("同一申请存在不一致详情")
            continue
        seen_requests[request["request_id"]] = request
        requests.append(request)
    return {"official": official, "requests": requests, "source_summary": copy.deepcopy(snapshot.get("source_summary") or []),
            "teacher_id": teacher_id, "semester_id": int(semester["id"])}


def _load_scope(conn, teacher_id: int, semester_id: int) -> tuple[list[dict], list[dict]]:
    scope_query = """SELECT o.id,o.teacher_id,o.semester_id,o.course_id,o.academic_teaching_class_id AS teaching_class_id,
           o.academic_teaching_class_name AS teaching_class_name,c.academic_course_code AS course_code,c.name AS course_name
           FROM class_offerings o JOIN courses c ON c.id=o.course_id WHERE o.teacher_id=? AND o.semester_id=? ORDER BY o.id"""
    offerings = [dict(row) for row in conn.execute(scope_query, (teacher_id, semester_id))]
    if not offerings:
        return offerings, []
    ids = [row["id"] for row in offerings]
    # Same lock order as manual plan edits: course -> offering -> session.
    if not _sqlite(conn):
        for table, keys in (("courses", sorted({row["course_id"] for row in offerings})), ("class_offerings", ids)):
            marks = ",".join("?" for _ in keys)
            conn.execute(f"SELECT id FROM {table} WHERE id IN ({marks}) ORDER BY id FOR UPDATE", tuple(keys)).fetchall()
        if offerings != [dict(row) for row in conn.execute(scope_query, (teacher_id, semester_id))]:
            raise ScheduleSnapshotError("同步期间课程归属或教务关联已改变，请重新同步课表。")
    marks = ",".join("?" for _ in ids)
    rows = conn.execute(
        f"SELECT * FROM class_offering_sessions WHERE class_offering_id IN ({marks}) ORDER BY id" + ("" if _sqlite(conn) else " FOR UPDATE"), tuple(ids),
    ).fetchall()
    sessions = [dict(row) for row in rows]
    for row in sessions:
        try:
            metadata = json.loads(row.get("schedule_metadata_json") or "{}")
        except (ValueError, TypeError):
            metadata = {}
        metadata = metadata if isinstance(metadata, dict) else {}
        row["slot"] = {"date": row["session_date"], "sections": _sections(row.get("academic_section_text") or metadata.get("section_text")), "room": row.get("academic_location") or ""}
    return offerings, sessions


def _offering_for(identity: dict, offerings: list[dict]) -> dict | None:
    candidates = [row for row in offerings if _same_identity(identity, row)]
    return candidates[0] if len(candidates) == 1 else None


def _covers(official: list[dict], identity: dict, slot: dict, *, room: bool = False) -> bool:
    covered = set()
    for item in official:
        if _same_identity(identity, item) and item["date"] == slot["date"] and (not room or _room(item["room"]) == _room(slot["room"])):
            covered.update(item["sections"])
    return set(slot["sections"]).issubset(covered)


def _bind(conn, teacher_id, semester_id, session: dict, identity: dict, slot: dict, stamp: str, evidence: str) -> str:
    event_key = f"academic:{teacher_id}:{semester_id}:session:{session['id']}"
    current = {**slot, "schedule_status": session.get("schedule_status") or "scheduled"}
    conn.execute(
        """INSERT INTO academic_schedule_session_bindings
           (teacher_id,semester_id,session_id,class_offering_id,event_key,identity_json,original_json,current_json,evidence,updated_at)
           VALUES(?,?,?,?,?,?,?,?,?,?) ON CONFLICT(teacher_id,semester_id,session_id) DO UPDATE SET
           current_json=excluded.current_json,identity_json=excluded.identity_json,evidence=excluded.evidence,updated_at=excluded.updated_at""",
        (teacher_id, semester_id, session["id"], session["class_offering_id"], event_key, _json(_identity(identity)), _json(session["slot"]), _json(current), evidence, stamp),
    )
    return event_key


def _update_session(conn, session: dict, slot: dict, stamp: str, *, cancelled: bool = False) -> bool:
    # Physical attendance/assignment identity stays stable. Teaching content
    # and ordinals are reconciled separately after all positions are known.
    sections = slot["sections"]
    period = str(sections[0]) if len(sections) == 1 else f"{sections[0]}-{sections[-1]}"
    values = dict(session_date=slot["date"], weekday=int(slot["weekday"]) - 1, week_index=slot["week"],
                  academic_section_text=period, academic_location=slot["room"], slot_section_count=len(sections),
                  schedule_status="cancelled" if cancelled else "scheduled")
    if "academic_time_text" in session:
        # This feed supplies periods. Local hours belong to the old plan;
        # consumers resolve the published periods against the school bell times.
        day = "一二三四五六日"[values["weekday"]]
        values["academic_time_text"] = f"星期{day}第{period}节{{{slot['week']}周}}"
    changed = any(session.get(k) != v for k, v in values.items())
    if changed:
        columns = ",".join(f"{key}=?" for key in values)
        conn.execute(f"UPDATE class_offering_sessions SET {columns},updated_at=? WHERE id=? AND class_offering_id=?",
                     (*values.values(), stamp, session["id"], session["class_offering_id"]))
        session.update(values)
    session["slot"] = copy.deepcopy(slot)
    session["schedule_status"] = "cancelled" if cancelled else "scheduled"
    return changed


def _resequence_after_updates(conn, teacher_id: int, semester_id: int, sessions: list[dict], offering_ids: set, stamp: str) -> list[dict]:
    """Repair ordinals on every complete publication, including unchanged replay."""
    from .offering_session_resequence_service import resequence_offerings_after_publish

    if not offering_ids:
        return []
    semester = conn.execute("SELECT start_date FROM academic_semesters WHERE id=?", (int(semester_id),)).fetchone()
    start = date.fromisoformat(str(semester["start_date"])) if semester and semester["start_date"] else None
    monday = start - timedelta(days=start.weekday()) if start else None
    today = _clock(stamp).date()
    return resequence_offerings_after_publish(conn, teacher_id, semester_id, sessions, offering_ids,
                                              week1_monday=monday, today=today, stamp=stamp)


def _repair_legacy_resequence_slots(conn, teacher_id, semester_id, sessions, bindings, official, stamp):
    """Recover only proven old date permutations; never overwrite a manual edit.

    The previous implementation recorded from/to slots while exchanging dates.
    Recover the earliest recorded physical slot only when today's complete
    official schedule still confirms it and the current row/baseline exactly
    matches the last recorded target. Ambiguity remains a reviewable warning.
    """
    warnings, repairs = [], []
    for session in sessions:
        try:
            metadata = json.loads(session.get("schedule_metadata_json") or "{}")
        except (ValueError, TypeError):
            continue
        if not isinstance(metadata, dict) or metadata.get("resequence_identity_version") == 2:
            continue
        history = metadata.get("resequence_history")
        if not isinstance(history, list) or not history:
            continue
        binding = bindings.get(session["id"])
        if not binding or not all(isinstance(item, dict) and isinstance(item.get("from"), dict)
                                  and isinstance(item.get("to"), dict) for item in history):
            continue
        previous, target = history[-1]["to"], history[0]["from"]
        current = json.loads(binding["current_json"])
        identity = json.loads(binding["identity_json"])
        same = lambda a, b: _slot_key(a) == _slot_key(b) and _room(a.get("room")) == _room(b.get("room"))
        try:
            target_day = date.fromisoformat(str(target.get("date") or ""))
        except ValueError:
            _warning(warnings, "legacy_resequence_unresolved", message="历史课次日期记录不完整，保留现状并等待核对。")
            continue
        if (session.get("schedule_status") in {"cancelled", "canceled"}
                or current.get("schedule_status", session.get("schedule_status")) != session.get("schedule_status")
                or not _sections(target.get("sections"))
                or not same(session["slot"], previous) or not same(current, session["slot"])
                or not _covers(official, identity, target, room=bool(target.get("room")))):
            _warning(warnings, "legacy_resequence_unresolved", message="历史课次日期置换无法从当前正式课表唯一核实，保留现状并等待核对。")
            continue
        target = {**target, "weekday": target_day.isoweekday()}
        repairs.append((session, binding, metadata, identity, target))
    candidates = {session["id"]: target for session, _, _, _, target in repairs}
    blocked = set()
    for session, _, _, _, target in repairs:
        overlaps = [row for row in sessions if row["class_offering_id"] == session["class_offering_id"]
                    and row.get("schedule_status") not in {"cancelled", "canceled"}
                    and _slot_key(candidates.get(row["id"], row["slot"])) == _slot_key(target)]
        if len(overlaps) != 1:
            blocked.add(session["class_offering_id"])
    for session, binding, metadata, identity, target in repairs:
        if session["class_offering_id"] in blocked:
            _warning(warnings, "legacy_resequence_unresolved", message="历史课次日期置换存在重叠，保留整门课堂并等待核对。")
            continue
        _update_session(conn, session, target, stamp)
        from .offering_session_resequence_service import _section_text
        metadata.update(resequence_identity_version=2, section_text=_section_text(target["sections"]))
        conn.execute("UPDATE class_offering_sessions SET schedule_metadata_json=? WHERE id=?", (_json(metadata), session["id"]))
        session["schedule_metadata_json"] = _json(metadata)
        _bind(conn, teacher_id, semester_id, session, identity, target, stamp, "legacy_physical_identity_recovered")
        binding["current_json"] = _json({**target, "schedule_status": session["schedule_status"]})
        _warning(warnings, "legacy_resequence_repaired", message="已按完整正式课表和历史记录恢复课次物理身份，并按实际日期重新编号。")
    return warnings


def _split_official(official: list[dict], requests: list[dict], offerings: list[dict], sessions: list[dict]) -> list[dict]:
    """Split merged remote coverage only when known session/request boundaries prove it."""
    result = []
    for item in official:
        boundaries = []
        offering = _offering_for(item, offerings)
        if offering:
            boundaries.extend(row["slot"] for row in sessions if row["class_offering_id"] == offering["id"])
        for request in requests:
            if _same_identity(item, request):
                for detail in request["details"]:
                    boundaries.extend(slot for slot in (detail["original"], detail["proposed"]) if slot)
        pieces = {tuple(slot["sections"]) for slot in boundaries if slot["date"] == item["date"] and slot["sections"]
                  and set(slot["sections"]).issubset(item["sections"])}
        # A merged session must not veto a finer, fully evidenced partition.
        minimal = sorted(piece for piece in pieces if not any(set(other) < set(piece) for other in pieces))
        flattened = [number for piece in minimal for number in piece]
        if minimal and sorted(flattened) == item["sections"] and len(flattened) == len(set(flattened)):
            result.extend({**item, "sections": list(piece)} for piece in minimal)
        else:
            result.append(item)
    return result


def _apply_official_slots(conn, offerings, sessions, split, covered, stamp, bindings, local_conflicts,
                          proven_moves, warnings):
    """Materialize each actual school slot once without transferring attendance histories."""
    from collections import defaultdict
    by_offering, slots = defaultdict(list), defaultdict(dict)
    for row in sessions:
        by_offering[row["class_offering_id"]].append(row)
    for item in split:
        offering = _offering_for(item, offerings)
        if not offering:
            continue
        key = _slot_key(item)
        facts = slots[offering["id"]]
        if key in facts:
            raise ScheduleSnapshotError("同一教学班的同一时间有多条不同教务安排，请核对课程或教室。")
        facts[key] = item
    created, retired, updated = set(), set(), set()
    templates = {}
    if _table_exists(conn, "course_lessons") and covered:
        marks = ",".join("?" for _ in covered)
        for template in conn.execute(f"""SELECT o.id AS offering_pk,t.* FROM course_lessons t
            JOIN class_offerings o ON o.course_id=t.course_id WHERE o.id IN ({marks})
            ORDER BY o.id,t.order_index,t.id""", tuple(sorted(covered))):
            templates.setdefault(template["offering_pk"], []).append(dict(template))
    for oid in sorted(covered):
        rows = by_offering[oid]
        used_templates = {r.get("course_lesson_id") for r in rows}
        available_templates = iter(t for t in templates.get(oid, []) if t["id"] not in used_templates)
        known = defaultdict(list)
        for row in rows:
            current = _slot_key(row["slot"])
            binding = bindings.get(row["id"])
            if row["id"] in local_conflicts and row["id"] not in proven_moves and binding:
                # A local edit cannot erase a previously proven physical
                # association. Prefer the sealed slot if still on this roster.
                previous = _slot_key(json.loads(binding["current_json"]))
                target = slots[oid].get(previous)
                if target and _same_identity(json.loads(binding["identity_json"]), target):
                    current = previous
            known[current].append(row)
        next_index = max((r["order_index"] for r in rows), default=0)
        matched = set()
        for key, slot in sorted(slots[oid].items()):
            candidates = known[key]
            active = [r for r in candidates if r["schedule_status"] not in {"cancelled", "canceled", "suspended"}]
            proven = [r for r in active if r["id"] in proven_moves]
            if len(proven) == 1:
                row = proven[0]
            elif len(active) == 1:
                row = active[0]
            elif len(candidates) == 1:
                row = candidates[0]
            else:
                if candidates:
                    _warning(warnings, "ambiguous_local_sessions", message="同一教务课位有多条旧记录，已建立唯一有效课次，原记录留供核对。")
                # An unexplained new date is a new physical session. Reusing
                # an absent session would reassign its attendance and submissions.
                next_index += 1
                length = len(slot["sections"])
                template = next(available_templates, {})
                row = dict(conn.execute("""INSERT INTO class_offering_sessions
                    (class_offering_id,order_index,title,content,section_count,slot_section_count,session_date,
                     weekday,week_index,academic_section_text,academic_location,schedule_status,course_lesson_id)
                    VALUES(?,?,?,?,?,?,?,?,?,?,?,'scheduled',?) RETURNING *""",
                    (oid, next_index, template.get("title") or slot["course_name"] or "课堂", template.get("content") or "",
                     template.get("section_count") or length, length, slot["date"], slot["weekday"]-1,
                     slot["week"], str(slot["sections"][0]), slot["room"], template.get("id"))).fetchone())
                if template.get("learning_material_id") and "learning_material_id" in row:
                    conn.execute("UPDATE class_offering_sessions SET learning_material_id=? WHERE id=?",
                                 (template["learning_material_id"], row["id"]))
                    row["learning_material_id"] = template["learning_material_id"]
                row["slot"] = slot
                if "schedule_source" in row:
                    conn.execute("""UPDATE class_offering_sessions SET schedule_source='academic_sync',
                        academic_course_code=?,academic_teaching_class_name=? WHERE id=?""",
                        (slot["course_code"], slot["teaching_class_name"], row["id"]))
                    row.update(schedule_source="academic_sync", academic_course_code=slot["course_code"],
                               academic_teaching_class_name=slot["teaching_class_name"])
                created.add(row["id"])
                sessions.append(row)
                rows.append(row)
            matched.add(row["id"])
            if _update_session(conn, row, slot, stamp) and row["id"] not in created:
                updated.add(row["id"])
        for row in rows:
            if row["id"] not in matched and row["schedule_status"] not in {"cancelled", "canceled", "suspended"}:
                conn.execute("""UPDATE class_offering_sessions SET schedule_status='cancelled',updated_at=?
                    WHERE id=? AND class_offering_id=?""", (stamp, row["id"], oid))
                row["schedule_status"] = "cancelled"
                retired.add(row["id"])
    return created, retired, updated


def _warning(warnings: list, code: str, *, request_id: str = "", message: str = "") -> None:
    item = {"code": code, "request_id": request_id, "message": message}
    if item not in warnings:
        warnings.append(item)


def _lesson(item: dict, teacher_id: int, semester_id: int, offering: dict | None, session: dict | None, session_total: int = 0) -> dict:
    suffix = hashlib.sha256(_json([_identity(item), _slot_key(item), item["room"]]).encode()).hexdigest()[:20]
    sid = int(session["id"]) if session else None
    oid = int(offering["id"]) if offering else None
    return {"event_key": f"academic:{teacher_id}:{semester_id}:session:{sid}" if sid else f"academic:{teacher_id}:{semester_id}:official:{suffix}",
            "session_id": sid, "class_offering_id": oid,
            "session_no": int(session["order_index"]) if session else None,
            "session_total": session_total if session else None,
            "binding_status": "bound" if sid else "unresolved",
            "classroom_url": f"/classroom/{oid}?session_id={sid}" if sid and oid else "",
            "counts_towards_total": True, "actual_date": item["date"], "weekday": item["weekday"],
            "sections": item["sections"], "week_index": item["week"], **_identity(item), "classroom": item["room"]}


def _public_slot(slot: dict | None) -> dict | None:
    return {key: slot[key] for key in ("date", "sections", "room")} if slot else None


def _approved_change_relations(lessons: list[dict], history: list[dict]) -> list[dict]:
    """Read-only display evidence; never add old positions to business lessons.

    A recorded approval is effective only while its exact destination is an
    unambiguous official occurrence and its original time is no longer official.
    Retained history may supply the approval when the remote list ages it out.
    Later/rejected requests and subsequent moves naturally invalidate that edge.
    """
    official = [row for row in lessons if row.get("counts_towards_total", True)]
    candidates = []
    for request in history:
        if request.get("status") != "approved" or request.get("kind") != "move":
            continue
        for detail in request.get("details", []):
            original, proposed = detail.get("original"), detail.get("proposed")
            if not original or not proposed or _slot_key(original) == _slot_key(proposed):
                continue
            same_course = [row for row in official if _same_identity(row, request)]
            if any((row.get("actual_date"), tuple(row.get("sections") or [])) == _slot_key(original) for row in same_course):
                continue
            targets = [row for row in same_course
                       if (row.get("actual_date"), tuple(row.get("sections") or [])) == _slot_key(proposed)
                       and (not proposed.get("room") or _room(row.get("classroom")) == _room(proposed["room"]))]
            if len(targets) != 1 or not targets[0].get("event_key"):
                continue
            target = targets[0]
            candidates.append({"request_id": request["request_id"], "detail_id": detail["detail_id"],
                               "kind": "move", "phase": "approved", "target_event_key": target["event_key"],
                               "session_id": target.get("session_id"), "class_offering_id": target.get("class_offering_id"),
                               "original": _public_slot(original), "proposed": _public_slot(proposed),
                               "original_week_index": original["week"], "effective_week_index": proposed["week"]})
    # Multiple approvals claiming the same current occurrence are not evidence
    # of one unique history. Do not invent an order between review decisions.
    counts = {}
    for relation in candidates:
        counts[relation["target_event_key"]] = counts.get(relation["target_event_key"], 0) + 1
    return [relation for relation in candidates if counts[relation["target_event_key"]] == 1]


def _planned_change_relations(lessons: list[dict], requests: list[dict]) -> tuple[list[dict], list[dict]]:
    """Read-only approved plans which still have one official original occurrence.

    An approval is not proof that a physical session moved. These relations are
    display evidence only, including for already stored snapshots; never feed
    them into session numbering, material rebinding or availability writes.
    """
    official = [item for item in lessons if item.get("counts_towards_total", True)]
    groups = {}
    for request in requests:
        if request.get("status") in {"pending", "approved"}:
            for detail in request.get("details", []):
                groups.setdefault((_identity_key(request), _slot_key(detail["original"])), []).append((request, detail))
    relations, warnings = [], []
    for group in groups.values():
        approved = [(request, detail) for request, detail in group if request.get("status") == "approved"]
        if not approved:
            continue
        for request, detail in approved:
            original, proposed = detail["original"], detail.get("proposed")
            sources = [item for item in official if _same_identity(item, request)
                       and (item.get("actual_date"), tuple(item.get("sections") or [])) == _slot_key(original)]
            # No original occurrence means this may already be applied (or is
            # unresolved). The established approved-history adapter owns that.
            if not sources:
                continue
            if len(group) != 1 or len(sources) != 1:
                _warning(warnings, "planned_source_ambiguous", request_id=request["request_id"],
                         message="同一原安排存在多条申请或多条正式课次，计划关系尚不能唯一确认；未选择或合并其中一条。")
                continue
            source = sources[0]
            if request.get("kind") not in {"move", "cancel"} or (request["kind"] == "move" and not proposed):
                continue
            kind = "cancel" if request["kind"] == "cancel" else "room" if _slot_key(original) == _slot_key(proposed) else "move"
            if kind == "room" and _room(source.get("classroom")) == _room(proposed.get("room")):
                # Room-only approval already reflected in this card: the official
                # room is the new one. Keep a display-only marker so the card can
                # say the room was changed by an approved request.
                if _room(original.get("room")) and _room(original.get("room")) != _room(proposed.get("room")) and source.get("event_key"):
                    relations.append({"request_id": request["request_id"], "detail_id": detail["detail_id"],
                                      "kind": "room", "phase": "approved", "approval_status": "approved",
                                      "source_event_key": source["event_key"], "session_id": source.get("session_id"),
                                      "class_offering_id": source.get("class_offering_id"),
                                      "original": _public_slot(original), "proposed": _public_slot(proposed),
                                      "original_week_index": original["week"], "proposed_week_index": proposed["week"]})
                continue
            if kind == "move" and any(_same_identity(item, request)
                    and (item.get("actual_date"), tuple(item.get("sections") or [])) == _slot_key(proposed)
                    for item in official):
                _warning(warnings, "planned_target_ambiguous", request_id=request["request_id"],
                         message="申请的原位置和目标位置均仍有同教学班正式课次，暂不推断它们属于同一次课；请核对正式课表。")
                continue
            if not source.get("event_key"):
                continue
            relations.append({"request_id": request["request_id"], "detail_id": detail["detail_id"],
                              "kind": kind, "phase": "planned", "approval_status": "approved",
                              "source_event_key": source["event_key"], "session_id": source.get("session_id"),
                              "class_offering_id": source.get("class_offering_id"),
                              "original": _public_slot(original), "proposed": _public_slot(proposed),
                              "original_week_index": original["week"],
                              "proposed_week_index": proposed["week"] if proposed else None})
    relations.extend(_draft_change_relations(official, requests))
    return relations, warnings


def _draft_change_relations(official: list[dict], requests: list[dict]) -> list[dict]:
    """Teacher-side unsubmitted 教务 drafts, display-only on their unique original card.

    A draft never changes the official timetable, creates no predicted target
    and raises no warning; ambiguous or unmatched drafts are simply not shown.
    """
    relations = []
    for request in requests:
        if request.get("status") != "draft" or request.get("kind") not in {"move", "cancel"}:
            continue
        for detail in request.get("details", []):
            original, proposed = detail.get("original"), detail.get("proposed")
            if not original or (request["kind"] == "move" and not proposed):
                continue
            sources = [item for item in official if _same_identity(item, request)
                       and (item.get("actual_date"), tuple(item.get("sections") or [])) == _slot_key(original)]
            if len(sources) != 1 or not sources[0].get("event_key"):
                continue
            source = sources[0]
            kind = "cancel" if request["kind"] == "cancel" else "room" if _slot_key(original) == _slot_key(proposed) else "move"
            relations.append({"request_id": request["request_id"], "detail_id": detail.get("detail_id") or "",
                              "kind": kind, "phase": "draft", "approval_status": "draft",
                              "source_event_key": source["event_key"], "session_id": source.get("session_id"),
                              "class_offering_id": source.get("class_offering_id"),
                              "original": _public_slot(original), "proposed": _public_slot(proposed),
                              "original_week_index": original["week"],
                              "proposed_week_index": proposed["week"] if proposed else None})
    return relations


def reconcile_and_publish_snapshot(conn, teacher_id: int, semester: dict | int, snapshot: dict, lease_token: str, *,
                                   now=None, signal_alignment=True) -> dict:
    """Publish atomically without committing. Failed validation leaves old data intact."""
    teacher_id, stamp = int(teacher_id), _stamp(now)
    semester = _load_semester(conn, teacher_id, semester)
    semester_id = int(semester["id"])
    snapshot = _normalize_snapshot(snapshot, teacher_id, semester)
    if _sqlite(conn) and not conn.in_transaction:
        conn.execute("BEGIN IMMEDIATE")
    conn.execute("SAVEPOINT academic_schedule_publication")
    try:
        lease = conn.execute(
            "SELECT * FROM teacher_academic_schedule_sync_state WHERE teacher_id=?" + ("" if _sqlite(conn) else " FOR UPDATE"), (teacher_id,),
        ).fetchone()
        if not lease or lease["lease_token"] != lease_token or not lease_token or lease["lease_expires_at"] <= stamp or lease["status"] != "syncing":
            raise ScheduleSyncLeaseError("同步锁已过期或已由其他任务接管，请重新同步")
        summary = _publish(conn, teacher_id, semester_id, snapshot, lease_token, stamp, signal_alignment=signal_alignment)
        # Check wall time again at publication: a very slow reconciliation cannot publish an expired lease.
        final_stamp = _stamp(now)
        updated = conn.execute(
            """UPDATE teacher_academic_schedule_sync_state SET status='ready',last_success_at=?,error=''
               WHERE teacher_id=? AND lease_token=? AND lease_expires_at>? AND status='syncing'""",
            (final_stamp, teacher_id, lease_token, final_stamp),
        )
        if updated.rowcount != 1:
            raise ScheduleSyncLeaseError("同步锁已过期，结果未发布")
        conn.execute("RELEASE SAVEPOINT academic_schedule_publication")
        return summary
    except Exception:
        conn.execute("ROLLBACK TO SAVEPOINT academic_schedule_publication")
        conn.execute("RELEASE SAVEPOINT academic_schedule_publication")
        raise


def _publish(conn, teacher_id: int, semester_id: int, snapshot: dict, token: str, stamp: str, *, signal_alignment=True) -> dict:
    # Git/local ordinal repairs can refresh this snapshot while holding course
    # and offering locks. Read its revision only after acquiring those locks so
    # a waiting publication cannot reuse a revision written by that repair.
    offerings, sessions = _load_scope(conn, teacher_id, semester_id)
    old = conn.execute("SELECT * FROM teacher_academic_schedule_snapshots WHERE teacher_id=? AND semester_id=?", (teacher_id, semester_id)).fetchone()
    revision = int(old["revision"]) + 1 if old else 1
    session_by_id = {row["id"]: row for row in sessions}
    bindings = [dict(row) for row in conn.execute("SELECT * FROM academic_schedule_session_bindings WHERE teacher_id=? AND semester_id=?", (teacher_id, semester_id)).fetchall()]
    bindings_by_session = {row["session_id"]: row for row in bindings}
    previous_windows = {r["id"]: (r["session_date"], r.get("academic_section_text"), r.get("academic_time_text"), r["schedule_status"])
                        for r in sessions}
    previous_slots = {r["id"]: _school_slot_identity(r) for r in sessions}
    legacy_warnings = _repair_legacy_resequence_slots(conn, teacher_id, semester_id, sessions,
                                                     bindings_by_session, snapshot["official"], stamp)
    local_conflicts = set()
    for session_id, binding in bindings_by_session.items():
        session = session_by_id.get(session_id)
        if not session:
            continue
        expected, actual = json.loads(binding["current_json"]), session["slot"]
        if (_slot_key(expected) != _slot_key(actual) or _room(expected.get("room")) != _room(actual.get("room"))
                or expected.get("schedule_status", session.get("schedule_status")) != session.get("schedule_status")):
            local_conflicts.add(session_id)
    links = {(row["request_id"], row["detail_id"]): dict(row) for row in conn.execute("SELECT * FROM academic_schedule_change_session_links WHERE teacher_id=? AND semester_id=?", (teacher_id, semester_id)).fetchall()}
    warnings, resolved, request_session_ids = legacy_warnings, {}, {}
    official, requests = snapshot["official"], snapshot["requests"]
    changed_sessions, cancelled_sessions = set(), set()
    proven_moves = set()
    approved_updates = {}
    if local_conflicts:
        _warning(warnings, "local_schedule_conflict", message="本地日程存在差异，本次按已核实的教务实际安排更新。")
    # Resolve identities before applying any date change. Never index by sorted date/order.
    for request in requests:
        if request["status"] not in {"draft", "pending", "approved", "returned", "rejected"}:
            _warning(warnings, "unknown_request_status", request_id=request["request_id"], message="申请状态暂无法识别，保留正式课表且不生成该申请的预测，请核对教务状态。")
        offering = _offering_for(request, offerings)
        for detail in request["details"]:
            key = (request["request_id"], detail["detail_id"])
            session = None
            if offering:
                linked = links.get(key)
                if linked and linked["class_offering_id"] == offering["id"]:
                    session = session_by_id.get(linked["session_id"])
                    if session and session["class_offering_id"] != offering["id"]:
                        session = None
                if not session:
                    candidates = {row["id"] for row in sessions if row["class_offering_id"] == offering["id"] and _slot_key(row["slot"]) == _slot_key(detail["original"])}
                    for binding in bindings:
                        if binding["class_offering_id"] == offering["id"] and _same_identity(json.loads(binding["identity_json"]), request):
                            if any(_slot_key(json.loads(binding[field])) == _slot_key(detail["original"]) for field in ("original_json", "current_json")):
                                candidates.add(binding["session_id"])
                    if len(candidates) == 1:
                        session = session_by_id.get(next(iter(candidates)))
                    elif not candidates and request["status"] == "approved" and detail["proposed"]:
                        # First snapshot may already reflect an approved adjustment.
                        candidates = [row for row in sessions if row["class_offering_id"] == offering["id"] and _slot_key(row["slot"]) == _slot_key(detail["proposed"])]
                        if len(candidates) == 1 and not _covers(official, request, detail["original"]):
                            session = candidates[0]
            if session:
                request_session_ids[key] = session["id"]
            if session:
                resolved[key] = session
                _bind(conn, teacher_id, semester_id, session, request, session["slot"], stamp, "request_original_exact")
                conn.execute(
                    """INSERT INTO academic_schedule_change_session_links(teacher_id,semester_id,request_id,detail_id,class_offering_id,session_id,status,updated_at)
                       VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(teacher_id,semester_id,request_id,detail_id,class_offering_id)
                       DO UPDATE SET status=excluded.status,updated_at=excluded.updated_at""",
                    (teacher_id, semester_id, *key, session["class_offering_id"], session["id"], request["status"], stamp),
                )
            elif request["status"] in ("pending", "approved"):
                _warning(warnings, "unresolved_session", request_id=request["request_id"], message="申请课次尚未精确关联课堂，以教务实际安排为准。")
            if request["status"] != "approved":
                continue
            original, proposed = detail["original"], detail["proposed"]
            room_only = proposed and _slot_key(original) == _slot_key(proposed)
            effective = (request["kind"] == "cancel" and not _covers(official, request, original)) or (
                request["kind"] == "move" and proposed and _covers(official, request, proposed, room=bool(proposed["room"]))
                and (room_only or not _covers(official, request, original)))
            if effective and session:
                target = original if request["kind"] == "cancel" else proposed
                approved_updates.setdefault(session["id"], []).append((request, target, session))
            elif not effective:
                _warning(warnings, "approved_not_reflected", request_id=request["request_id"], message="申请已通过，正式课表尚未完整体现；请核对原安排与申请目标。")
    # Resolve all approved claims before writing any session. List order is never
    # an approval priority; contradictory effective targets preserve local state.
    for session_id, updates in approved_updates.items():
        targets = {(_slot_key(target), _room(target["room"]), request["kind"] == "cancel") for request, target, _ in updates}
        if len(targets) != 1:
            for request, _, _ in updates:
                _warning(warnings, "approved_conflict", request_id=request["request_id"], message="同一旧课次指向多个已通过安排，申请归属待核对，实际课次按正式课表排列。")
            continue
        request, target, session = updates[0]
        changed = _update_session(conn, session, target, stamp, cancelled=request["kind"] == "cancel")
        _bind(conn, teacher_id, semester_id, session, request, target, stamp, "approved_official_confirmed")
        if request["kind"] != "cancel":
            proven_moves.add(session_id)
        if changed:
            (cancelled_sessions if request["kind"] == "cancel" else changed_sessions).add(session_id)
    # Keep physical identities/dates intact and number all active sessions by
    # actual chronology. Numbering, material rebinding and snapshot publish form
    # one transaction: failure must retain the previous complete snapshot.
    covered = {o["id"] for item in official if (o := _offering_for(item, offerings))}
    actual_cancellations = {session_by_id[sid]["class_offering_id"] for sid in cancelled_sessions}
    covered.update(oid for oid in actual_cancellations if all(row["id"] in cancelled_sessions or
                   row["schedule_status"] in {"cancelled", "canceled", "suspended"}
                   for row in sessions if row["class_offering_id"] == oid))
    if old:
        previously_known = set(json.loads(old["covered_offering_ids_json"]))
        prior = json.loads(old["snapshot_json"])
        identities = prior.get("covered_teaching_classes", prior["official"] + [json.loads(b["identity_json"]) for b in bindings
                                          if b["evidence"] in {"official_exact", "approved_official_confirmed"}])
        covered.update(o["id"] for i in identities if (o := _offering_for(i, offerings)) and o["id"] in previously_known)
    snapshot["covered_teaching_classes"] = [_identity(o) for o in offerings if o["id"] in covered]
    split = _split_official(official, requests, offerings, sessions)
    created, retired, updated = _apply_official_slots(conn, offerings, sessions, split, covered, stamp, bindings_by_session,
                                                      local_conflicts, proven_moves, warnings)
    changed_sessions.update(updated)
    cancelled_sessions.update(retired)
    resequenced = _resequence_after_updates(conn, teacher_id, semester_id, sessions, covered, stamp)
    dirty = [r["id"] for r in sessions if r["class_offering_id"] in covered and
             previous_windows.get(r["id"]) != (r["session_date"], r.get("academic_section_text"),
                                                r.get("academic_time_text"), r["schedule_status"])]
    if dirty and _table_exists(conn, "attendance_comparison_schedule"):
        conn.executemany("""INSERT INTO attendance_comparison_schedule(session_id,next_check_ms) VALUES(?,0)
            ON CONFLICT(session_id) DO UPDATE SET next_check_ms=0""", [(sid,) for sid in dirty])
    moved = [r["id"] for r in sessions if r["class_offering_id"] in covered and r["id"] in previous_slots
             and previous_slots[r["id"]] != _school_slot_identity(r)]
    if moved:
        from .smart_classroom_workflow_service import invalidate_comparison_observation
        for sid in moved:
            invalidate_comparison_observation(conn, sid, teacher_id)
    for report in resequenced:
        _warning(warnings, "sessions_resequenced", message=f"{report['applied_count']} 个课次重新编号，{report['teaching_updates']} 个课次按教学顺序更新内容。")
    active_ids = {request["request_id"] for request in requests}
    for link in links.values():
        if link["request_id"] not in active_ids:
            conn.execute("UPDATE academic_schedule_change_session_links SET status='missing_unconfirmed',updated_at=? WHERE teacher_id=? AND semester_id=? AND request_id=?", (stamp, teacher_id, semester_id, link["request_id"]))
    lessons, lesson_slots, used_sessions = [], {}, set()
    for item in split:
        offering = _offering_for(item, offerings)
        candidates = [row for row in sessions if offering and row["class_offering_id"] == offering["id"] and row.get("schedule_status") != "cancelled" and _slot_key(row["slot"]) == _slot_key(item)]
        session = candidates[0] if len(candidates) == 1 and candidates[0]["id"] not in used_sessions else None
        if session:
            used_sessions.add(session["id"])
            _bind(conn, teacher_id, semester_id, session, item, session["slot"], stamp, "official_exact")
        elif offering:
            _warning(warnings, "unresolved_official", message="部分正式课次尚未精确关联课堂，保留正式安排且不猜测课堂课次。")
        from .offering_session_resequence_service import is_numbered_session
        total = sum(row["class_offering_id"] == offering["id"] and is_numbered_session(row) for row in sessions) if offering else 0
        lesson = _lesson(item, teacher_id, semester_id, offering, session, total)
        lessons.append(lesson)
        lesson_slots.setdefault((_identity_key(item), _slot_key(item)), []).append(lesson)
    pending_groups = {}
    for request in requests:
        if request["status"] == "pending":
            for detail in request["details"]:
                pending_groups.setdefault((_identity_key(request), _slot_key(detail["original"])), []).append((request, detail))
    for group_key, group in pending_groups.items():
        # Even two identical pending requests remain distinct review decisions.
        if len(group) != 1:
            for request, _ in group:
                _warning(warnings, "pending_conflict", request_id=request["request_id"], message="同一原课次存在多条待审申请，暂不推断唯一调整目标。")
            continue
        request, detail = group[0]
        original, proposed = detail["original"], detail["proposed"]
        sources = lesson_slots.get(group_key, [])
        if len(sources) != 1 or request["kind"] not in ("move", "cancel") or (request["kind"] == "move" and not proposed):
            _warning(warnings, "pending_source_unresolved", request_id=request["request_id"], message="待审申请与正式课表无法唯一对齐，暂不绘制预测位置。")
            continue
        source = sources[0]
        session = resolved.get((request["request_id"], detail["detail_id"]))
        known_session_id = request_session_ids.get((request["request_id"], detail["detail_id"]))
        if proposed and known_session_id and any(
            row["counts_towards_total"] and row.get("session_id") == known_session_id
            and row["actual_date"] == proposed["date"] and row["sections"] == proposed["sections"]
            and (not proposed["room"] or _room(row["classroom"]) == _room(proposed["room"])) for row in lessons
        ):
            _warning(warnings, "pending_target_already_official", request_id=request["request_id"], message="待审申请的拟位置已是该课次的正式安排，未重复生成预测，请核对申请状态。")
            continue
        if session and source["session_id"] != session["id"]:
            _warning(warnings, "pending_identity_conflict", request_id=request["request_id"], message="待审申请与正式课次身份不一致，未建立错误跳转。")
            continue
        kind = "cancel" if request["kind"] == "cancel" else "room" if _slot_key(original) == _slot_key(proposed) else "move"
        proposed_key = f"{source['event_key']}:pending:{request['request_id']}:{detail['detail_id']}" if kind == "move" else None
        source["adjustment"] = {"request_id": request["request_id"], "kind": kind, "phase": "pending", "endpoint": "original",
                                "counterpart_event_key": proposed_key, "counterpart_week_index": proposed["week"] if proposed_key else None,
                                "original": _public_slot(original), "proposed": _public_slot(proposed)}
        if kind == "move":
            if any(row is not source and row["counts_towards_total"] and _same_identity(row, request)
                   and row["actual_date"] == proposed["date"] and set(row["sections"]) & set(proposed["sections"]) for row in lessons):
                _warning(warnings, "pending_target_conflict", request_id=request["request_id"], message="待审申请的拟位置与同教学班另一正式课次重叠；预测保留供核对，不计入正式课时。")
            prediction = {**copy.deepcopy(source), "event_key": proposed_key, "counts_towards_total": False,
                          "actual_date": proposed["date"], "weekday": proposed["weekday"], "week_index": proposed["week"],
                          "sections": proposed["sections"], "classroom": proposed["room"]}
            prediction["adjustment"].update(endpoint="proposed", counterpart_event_key=source["event_key"], counterpart_week_index=original["week"])
            lessons.append(prediction)
    covered = sorted(covered)
    history = {item["request_id"]: item for item in json.loads(old["request_history_json"])} if old else {}
    for item in history.values():
        if item["request_id"] not in active_ids:
            item["presence"] = "missing_unconfirmed"
    for request in requests:
        history[request["request_id"]] = {**request, "presence": "present", "last_seen_at": stamp}
    lessons.sort(key=lambda row: (row["actual_date"], row["sections"], row["event_key"]))
    conn.execute(
        """INSERT INTO teacher_academic_schedule_snapshots(teacher_id,semester_id,revision,published_at,publication_token,
           snapshot_json,request_history_json,lessons_json,warnings_json,covered_offering_ids_json) VALUES(?,?,?,?,?,?,?,?,?,?)
           ON CONFLICT(teacher_id,semester_id) DO UPDATE SET revision=excluded.revision,published_at=excluded.published_at,
           publication_token=excluded.publication_token,snapshot_json=excluded.snapshot_json,request_history_json=excluded.request_history_json,
           lessons_json=excluded.lessons_json,warnings_json=excluded.warnings_json,covered_offering_ids_json=excluded.covered_offering_ids_json""",
        (teacher_id, semester_id, revision, stamp, token, _json(snapshot), _json(list(history.values())), _json(lessons), _json(warnings), _json(covered)),
    )
    if signal_alignment:
        from .smart_classroom_alignment_jobs import signal_offering_alignment
        for offering_id in covered:
            signal_offering_alignment(conn, int(offering_id))
    return {"semester_id": semester_id, "revision": revision, "official_count": sum(row["counts_towards_total"] for row in lessons),
            "predicted_count": sum(not row["counts_towards_total"] for row in lessons), "request_count": len(requests),
            "created_session_ids": sorted(created), "updated_session_ids": sorted(changed_sessions),
            "cancelled_session_ids": sorted(cancelled_sessions), "warnings": warnings}


def _read_snapshot(row: dict) -> dict:
    snapshot = json.loads(row["snapshot_json"])
    lessons = json.loads(row["lessons_json"])
    history = json.loads(row["request_history_json"])
    claims = {}
    for request in snapshot["requests"]:
        if request.get("status") in {"pending", "approved"}:
            for detail in request.get("details", []):
                key = (_identity_key(request), _slot_key(detail["original"]))
                claims[key] = claims.get(key, 0) + 1
    # Older snapshots projected one pending request even when an approved plan
    # claimed that same original occurrence. Reading must not pick that pending
    # target as the winner; retain the official card and the explicit warning.
    displayed = []
    for lesson in lessons:
        change = lesson.get("adjustment") or {}
        key = (_identity_key(lesson), _slot_key(change.get("original") or {}))
        if change.get("phase") == "pending" and claims.get(key, 0) > 1:
            if not lesson.get("counts_towards_total", True):
                continue
            lesson.pop("adjustment", None)
        displayed.append(lesson)
    lessons = displayed
    planned, plan_warnings = _planned_change_relations(lessons, snapshot["requests"])
    planned_requests = {item["request_id"] for item in planned}
    warnings = json.loads(row["warnings_json"])
    for warning in warnings:
        if warning.get("code") == "approved_not_reflected":
            warning["message"] = ("申请已批准、待落实：课表已按批准结果显示，课时统计在教务正式课表更新后同步。"
                                  if warning.get("request_id") in planned_requests else
                                  "申请已批准，但正式课表尚未完整体现且计划位置不能唯一确认；请核对申请明细。")
    return {"semester_id": row["semester_id"], "teacher_id": row["teacher_id"], "lessons": lessons,
            "official_lessons": [item for item in lessons if item["counts_towards_total"]],
            "predicted_lessons": [item for item in lessons if not item["counts_towards_total"]],
            "requests": snapshot["requests"], "request_history": history,
            "approved_changes": _approved_change_relations(lessons, history),
            "planned_changes": planned,
            "covered_offering_ids": json.loads(row["covered_offering_ids_json"]), "warnings": warnings + plan_warnings,
            "sync_state": {"status": "ready", "semester_id": row["semester_id"], "revision": row["revision"], "last_success_at": row["published_at"]}}


def load_teacher_prediction_snapshot(conn, teacher_id: int, semester_id: int) -> dict | None:
    if not _table_exists(conn, "teacher_academic_schedule_snapshots"):
        return None
    row = conn.execute("SELECT * FROM teacher_academic_schedule_snapshots WHERE teacher_id=? AND semester_id=?", (int(teacher_id), int(semester_id))).fetchone()
    if not row:
        return None
    result = _read_snapshot(dict(row))
    state = conn.execute("SELECT status,error,last_attempt_at FROM teacher_academic_schedule_sync_state WHERE teacher_id=?", (int(teacher_id),)).fetchone()
    if state:
        result["sync_state"].update(dict(state))
    return result


def load_teacher_prediction_terms(conn, teacher_id: int) -> list[dict]:
    if not _table_exists(conn, "teacher_academic_schedule_snapshots"):
        return []
    rows = conn.execute(
        """SELECT p.semester_id,p.revision,p.published_at,s.name,s.start_date,s.end_date,s.week_count
           FROM teacher_academic_schedule_snapshots p JOIN academic_semesters s ON s.id=p.semester_id
           WHERE p.teacher_id=? ORDER BY s.start_date DESC,s.id DESC""", (int(teacher_id),),
    ).fetchall()
    return [{**dict(row), "sync_state": {"status": "ready", "semester_id": row["semester_id"], "revision": row["revision"], "last_success_at": row["published_at"]}} for row in rows]


def load_authorized_prediction_lessons(conn, authorized_offering_ids, *, semester_id=None, academic_year=None, term=None) -> dict:
    """Caller supplies live authorized membership IDs; never accepts a student ID as scope."""
    empty = {"lessons": [], "approved_changes": [], "planned_changes": [], "sync_states": [], "warnings": [], "covered_offering_ids": []}
    ids = sorted({int(value) for value in authorized_offering_ids if int(value) > 0})
    if not ids or not _table_exists(conn, "teacher_academic_schedule_snapshots"):
        return empty
    marks = ",".join("?" for _ in ids)
    scope_rows = conn.execute(
        f"SELECT id,teacher_id,semester_id FROM class_offerings WHERE id IN ({marks}) AND semester_id IS NOT NULL", tuple(ids),
    ).fetchall()
    allowed_by_snapshot = {}
    for row in scope_rows:
        key = (row["teacher_id"], row["semester_id"])
        if semester_id is None or int(row["semester_id"]) == int(semester_id):
            allowed_by_snapshot.setdefault(key, set()).add(row["id"])
    if not allowed_by_snapshot:
        return empty
    where = " OR ".join("(p.teacher_id=? AND p.semester_id=?)" for _ in allowed_by_snapshot)
    params = tuple(value for key in allowed_by_snapshot for value in key)
    # Fetch each possibly large JSON snapshot once, not once per enrolled class.
    rows = conn.execute(
        f"""SELECT p.*,s.name AS semester_name FROM teacher_academic_schedule_snapshots p
            JOIN academic_semesters s ON s.id=p.semester_id WHERE {where}""", params,
    ).fetchall()
    snapshots = {}
    for row in rows:
        row = dict(row)
        if semester_id is not None and int(row["semester_id"]) != int(semester_id):
            continue
        identity = parse_semester_identity(row["semester_name"])
        if academic_year or term is not None:
            if identity is None:
                continue
            year_key, term_key = identity.as_year_term()
            if academic_year and str(academic_year) != year_key:
                continue
            if term is not None and str(term) != term_key:
                continue
        key = (row["teacher_id"], row["semester_id"])
        snapshots[key] = _read_snapshot(row)
    for key, snapshot in snapshots.items():
        allowed = allowed_by_snapshot[key]
        empty["lessons"].extend(row for row in snapshot["lessons"] if row.get("class_offering_id") in allowed)
        empty["approved_changes"].extend(row for row in snapshot["approved_changes"] if row.get("class_offering_id") in allowed)
        # Unsubmitted teacher drafts are the teacher's private working state.
        empty["planned_changes"].extend(row for row in snapshot["planned_changes"]
                                        if row.get("class_offering_id") in allowed and row.get("phase") != "draft")
        empty["covered_offering_ids"].extend(value for value in snapshot["covered_offering_ids"] if value in allowed)
        empty["sync_states"].append(snapshot["sync_state"])
        # Request reasons and other classes' diagnostics are not student payloads.
    empty["covered_offering_ids"] = sorted(set(empty["covered_offering_ids"]))
    return empty
