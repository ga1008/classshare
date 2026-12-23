"""One defense draw per scheme. All writes share the classroom roster lock."""
from __future__ import annotations

from datetime import datetime, timedelta
import json
import secrets

from fastapi import HTTPException

from . import collaboration_service as groups


def _minute(value):
    if isinstance(value, str) and len(value) == 16:
        try:
            result = datetime.strptime(value, "%Y-%m-%dT%H:%M")
            if 2000 <= result.year <= 2099 and _iso(result) == value:
                return result
        except ValueError:
            pass
    raise HTTPException(400, "请按北京时间填写完整日期和时间，精确到分钟（2000 至 2099 年）")


def _iso(value):
    return value.isoformat(timespec="minutes")


def normalize_plan(data):
    if not isinstance(data, dict):
        raise HTTPException(400, "请填写答辩时间")
    start = _minute(data.get("start"))
    low, high, gap = (data.get(k) for k in ("min", "max", "gap"))
    if not all(type(n) is int for n in (low, high, gap)) or not 1 <= low < high <= 1440 or not 0 <= gap <= 1440:
        raise HTTPException(400, "每组用时须为 1–1440 分钟的整数范围，最短小于最长，组间休息为 0–1440 分钟")
    breaks = data.get("breaks", [])
    if not isinstance(breaks, list) or len(breaks) > 64:
        raise HTTPException(400, "最多添加 64 段中途休息")
    windows = []
    for item in breaks:
        if not isinstance(item, dict):
            raise HTTPException(400, "请填写完整的休息时段")
        a, b = _minute(item.get("start")), _minute(item.get("end"))
        if b <= a:
            raise HTTPException(400, "休息结束时间须晚于开始时间，跨天请调整日期")
        if b <= start:
            raise HTTPException(400, "休息时段已在答辩开始前结束，请修改或移除")
        windows.append((a, b))
    windows.sort()
    if any(a < previous[1] for previous, (a, _) in zip(windows, windows[1:])):
        raise HTTPException(400, "中途休息时段不能重叠，请调整或合并")
    return {"start": _iso(start), "min": low, "max": high, "gap": gap,
            "breaks": [{"start": _iso(a), "end": _iso(b)} for a, b in windows]}


def schedule(plan, count):
    """Earliest-fit is monotone in both arrival and duration, so two passes
    bound every possible mix. A defense cannot straddle a break. The minimum
    gap is elapsed time and can overlap a fixed break. No trailing gap.
    """
    origin = _minute(plan["start"])
    windows = [(_minute(b["start"]), _minute(b["end"])) for b in plan["breaks"]]
    slots = [{"start": [], "end": []} for _ in range(count)]
    totals = []
    for duration in (plan["min"], plan["max"]):
        length = timedelta(minutes=duration)
        cursor, i = origin, 0
        for slot in slots:
            while i < len(windows) and cursor + length > windows[i][0]:
                cursor = max(cursor, windows[i][1])
                i += 1
            slot["start"].append(_iso(cursor))
            cursor += length
            slot["end"].append(_iso(cursor))
            if slot is not slots[-1]:
                cursor += timedelta(minutes=plan["gap"])
        totals.append((cursor - origin) // timedelta(minutes=1))
    return {"minutes": totals, "slots": slots}


def _roster(conn, scheme, user):
    student = groups._user_pk(user) if groups._is_student(user) else -1
    rows = conn.execute(
        """SELECT g.id, g.name, g.leader_student_id,
                  MAX(CASE WHEN m.student_id = ? THEN 1 ELSE 0 END) AS mine,
                  MAX(CASE WHEN m.student_id = g.leader_student_id THEN 1 ELSE 0 END) AS led
           FROM study_groups g JOIN study_group_members m ON m.group_id = g.id AND m.status = 'active'
           WHERE g.scheme_id = ? AND g.class_offering_id = ? AND g.status = 'active'
           GROUP BY g.id, g.name, g.group_index, g.leader_student_id ORDER BY g.group_index, g.id""",
        (student, scheme["id"], scheme["class_offering_id"]),
    ).fetchall()
    eligible = {str(row["id"]): row["name"] for row in rows}
    mine = next((row for row in rows if row["mine"]), None)
    return eligible, (str(mine["id"]) if mine else None), bool(mine and mine["led"] and mine["leader_student_id"] != student)


def _metadata(scheme):
    try:
        meta = json.loads(scheme["metadata_json"] or "{}")
        if isinstance(meta, dict) and isinstance(meta.get("defense_order", {}), dict):
            return meta
    except ValueError:
        pass
    raise HTTPException(409, "分组方案数据异常，请联系管理员核对")


def _view(scheme, user, roster, draw):
    eligible, mine, needs_leader = roster
    members = draw.get("groups", eligible)
    numbers = draw.get("numbers", {})
    phase = draw.get("phase", "idle")
    plan = draw.get("plan")
    readonly = scheme["status"] != groups.SCHEME_STATUS_ACTIVE or groups._scheme_is_expired(scheme.get("expires_at"))
    teacher = groups._is_teacher(user)
    result = {
        "name": scheme["name"], "teacher": teacher, "readonly": readonly, "phase": phase,
        "round": draw.get("round", "initial"), "revision": draw.get("revision", 0),
        "plan_revision": draw.get("plan_revision", 0),
        "my_group": mine, "needs_leader": needs_leader,
        "can_join": bool(not readonly and phase == "open" and mine in members and mine not in numbers and not needs_leader),
        "plan": plan, "count": len(members), "assigned": len(numbers),
        "groups": [{"id": key, "name": name, "number": numbers.get(key), "absent": key not in eligible}
                   for key, name in members.items()],
        "excluded": [name for key, name in eligible.items() if key not in members],
    }
    if plan:
        result.update(schedule(plan, len(members)))
    return result


def read_order(conn, scheme_id, user):
    scheme = groups._ensure_scheme_access(conn, scheme_id, user)
    return _view(scheme, user, _roster(conn, scheme, user), _metadata(scheme).get("defense_order", {}))


def change_order(conn, scheme_id, user, data):
    action = data.get("action")
    if action not in ("start", "preview", "join", "auto", "finish", "clear", "reschedule"):
        raise HTTPException(400, "不支持的排序操作")
    if action == "join":
        if not groups._is_student(user):
            raise HTTPException(403, "仅学生可代表小组抽签")
    elif not groups._is_teacher(user):
        raise HTTPException(403, "仅教师可管理分组排序")

    load = groups._ensure_scheme_access if action == "preview" else groups._lock_scheme_memberships
    scheme = load(conn, scheme_id, user)
    groups._require_scheme_editable(scheme)
    meta = _metadata(scheme)
    draw = meta.get("defense_order", {})
    roster = _roster(conn, scheme, user)
    eligible, mine, needs_leader = roster
    if data.get("round") != draw.get("round", "initial"):
        raise HTTPException(409, "排序轮次已变化，请刷新后核对")
    phase = draw.get("phase", "idle")
    revision = draw.get("revision", 0)
    if action in ("preview", "start", "reschedule"):
        plan = normalize_plan(data.get("plan"))
        if action == "preview":
            count = len(draw.get("groups", eligible))
            timing = schedule(plan, count)
            return {"count": count, "minutes": timing["minutes"],
                    "end": timing["slots"][-1]["end"] if count else []}
    if action == "start":
        if phase != "idle":
            raise HTTPException(409, "已有排序，请先核对本轮结果")
        if not eligible:
            raise HTTPException(400, "请先为小组分配成员")
        if data.get("group_ids") != list(eligible):
            raise HTTPException(409, "参与小组有变化，请刷新核对后重新开始")
        draw = {"round": secrets.token_hex(16), "phase": "open", "plan": plan,
                "groups": eligible, "numbers": {}, "revision": 1}
    elif phase == "idle":
        raise HTTPException(409, "排序尚未开始，请刷新后核对")
    elif action == "clear":
        if data.get("revision") != revision:
            raise HTTPException(409, "排序结果已更新，请刷新核对后再清空")
        # Keep a new generation even while idle to reject delayed start/clear requests.
        draw = {"round": secrets.token_hex(16)}
    elif action == "reschedule":
        if data.get("plan_revision") != draw.get("plan_revision", 0):
            raise HTTPException(409, "其他窗口已修改时间，请刷新后重新核对")
        draw.update(plan=plan, revision=revision + 1, plan_revision=revision + 1)
    else:
        numbers = draw["numbers"]
        if action == "join":
            if not mine or mine not in draw["groups"] or needs_leader:
                raise HTTPException(403, "请由本轮参与小组的组长抽签，无组长时本组成员均可参加")
            if data.get("group_id") != mine:
                raise HTTPException(409, "所在小组已变更，请刷新后核对")
            if mine in numbers:
                return _view(scheme, user, roster, draw)
        if phase != "open":
            raise HTTPException(409, "排序已结束，请刷新查看结果")
        remaining = list(set(range(1, len(draw["groups"]) + 1)) - set(numbers.values()))
        if action == "join":
            numbers[mine] = secrets.choice(remaining)
        else:
            secrets.SystemRandom().shuffle(remaining)
            for key in draw["groups"]:
                if key not in numbers:
                    numbers[key] = remaining.pop()
            if action == "finish":
                draw["phase"] = "finished"
        draw["revision"] = revision + 1
    meta["defense_order"] = draw
    conn.execute("UPDATE group_schemes SET metadata_json = ?, updated_at = ? WHERE id = ?",
                 (json.dumps(meta, ensure_ascii=False, separators=(",", ":")), groups._now_iso(), scheme_id))
    return _view(scheme, user, roster, draw)
