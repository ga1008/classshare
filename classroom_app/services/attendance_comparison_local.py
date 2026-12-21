"""Local timetable attendance. Reads server evidence without reading or writing a school account."""
from collections import defaultdict
from datetime import datetime
import ipaddress

from fastapi import HTTPException

from . import login_attendance_calendar_service as calendar
from . import login_attendance_service as local
from .attendance_material_evidence import collect_material_evidence
from .classroom_activity_evidence_service import _chunks, _in, _window_clause
from .login_attendance_settlement_guard import settlement_school_guard
from .login_attendance_settlement_service import assert_no_unpublished_settlement
from .smart_classroom_student_push_service import revoke_for_local_changes

MINUTE = 60_000
DAY = 24 * 60 * MINUTE
EVIDENCE_VERSION = 2
MODES = {"relaxed", "normal", "strict", "exceptional"}
CANCELLED = {"cancelled", "canceled", "suspended"}
LABELS = {
    "in_progress": "课中待确认", "network_unknown": "机房网段待核", "activity_gap": "操作间隔超时",
    "login_window": "登录时间待核", "logout_window": "退出时间待核", "collection_gap": "操作记录不完整",
    "activity_missing": "仅有登录或访问", "unclassified": "需核对",
}
LAN = tuple(ipaddress.ip_network(n) for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "fc00::/7"))

# Only actions emitted for explicit interactions in the classroom clients or
# by a completed student business action. Heartbeats, focus, route entry,
# diagnostics and unknown extension events are not proof of an operation.
LEARNING_ACTIONS = {
    "page_click", "message", "assignment_submit", "assignment_withdraw",
    "assignment_file_select", "assignment_submit_attempt", "assignment_withdraw_attempt",
    "exam_file_select", "exam_page_switch", "exam_question_file_select", "ai_attachment_select", "ai_send_attempt",
}


def observe_teacher_network(conn, offering_id, session_id, user, teacher_ip):
    if user.get("role") != "teacher" or not local.rules.matches_network(teacher_ip, LAN):
        return
    now = local.now_ms()
    sql = """SELECT l.id,l.session_date,l.academic_section_text,l.academic_time_text FROM class_offering_sessions l
        JOIN class_offerings o ON o.id=l.class_offering_id WHERE o.id=? AND o.teacher_id=? AND l.session_date=?
        AND COALESCE(l.schedule_source,'')<>'classecho_instant'
        AND COALESCE(l.schedule_status,'') NOT IN ('canceled','cancelled','suspended')"""
    args = [offering_id, user["id"], local.rules.display_time(now)[:10]]
    if session_id is not None:
        sql += " AND l.id=?"
        args.append(session_id)
    network = local.rules.suggested_network(teacher_ip)
    for lesson in list(conn.execute(sql, args)):
        try:
            window = local.rules.resolve_session_window(dict(lesson))
        except (TypeError, ValueError):
            continue
        start, end = window["starts_at_ms"], window["ends_at_ms"]
        if start <= now < end:
            conn.execute("""INSERT INTO attendance_comparison_schedule(session_id,next_check_ms,teacher_network,network_window)
                VALUES(?,0,?,?) ON CONFLICT(session_id) DO UPDATE SET next_check_ms=0,
                network_conflict=CASE WHEN attendance_comparison_schedule.network_window=excluded.network_window
                    AND attendance_comparison_schedule.teacher_network<>excluded.teacher_network THEN 1 ELSE 0 END,
                teacher_network=excluded.teacher_network, network_window=excluded.network_window
                WHERE attendance_comparison_schedule.network_window IS NULL OR
                    attendance_comparison_schedule.network_window<>excluded.network_window OR
                    (attendance_comparison_schedule.network_conflict=0 AND
                     attendance_comparison_schedule.teacher_network<>excluded.teacher_network)""", (lesson["id"], network, start))


def configure_mode(conn, offering_id, user, mode, revision, teacher_ip):
    local.require_teacher(conn, offering_id, user, lock=True)
    policy = local.load_policy(conn, offering_id)
    if policy["revision"] != revision:
        raise HTTPException(409, "统计设置已更新，请刷新后再试。")
    if mode not in MODES:
        raise HTTPException(422, "统计方式无效。")
    network = None
    if mode in {"strict", "exceptional"} and local.rules.matches_network(teacher_ip, LAN):
        network = local.rules.suggested_network(teacher_ip)
    conn.execute("""INSERT INTO login_attendance_policies(class_offering_id,revision,mode,teacher_network,updated_by,updated_at_ms)
        VALUES(?,?,?,?,?,?) ON CONFLICT(class_offering_id) DO UPDATE SET revision=excluded.revision,
        mode=excluded.mode,teacher_network=excluded.teacher_network,updated_by=excluded.updated_by,updated_at_ms=excluded.updated_at_ms""",
        (offering_id, revision + 1, mode, network, user["id"], local.now_ms()))
    # Revisit existing histories under the teacher's current mode. The
    # historical worker reviews only unresolved rows; full settled classes
    # and their signed or manual decisions are not resubmitted.
    today = local.rules.display_time(local.now_ms())[:10]
    observe_teacher_network(conn, offering_id, None, user, teacher_ip)
    conn.execute("""UPDATE attendance_comparison_schedule SET next_check_ms=0 WHERE session_id IN (
        SELECT l.id FROM class_offering_sessions l WHERE l.class_offering_id=? AND (
            l.session_date=? OR l.session_date<? AND EXISTS (
                SELECT 1 FROM login_attendance_rounds r JOIN login_attendance_records a ON a.round_id=r.id
                WHERE r.session_id=l.id AND r.is_current=1 AND r.state='published' AND a.expected=1
                AND a.manual_confirmed=0 AND a.school_decision_json IS NULL
                AND (a.status='PENDING' OR a.status='ABSENT' AND a.evidence_json LIKE '%"disputed"%')
            )
        )
    )""",
        (offering_id, today, today))
    return local.load_policy(conn, offering_id)


def uncertainty(record, evidence=None):
    if not record["expected"] or record["manual_confirmed"] or local.school_status(record):
        return None, None
    facts = evidence if evidence is not None else local._load(record.get("evidence_json"))
    old = local._dispute_category(record, facts)
    if old:
        return old, local.REASON_LABELS.get(old, "其他待核记录")
    if record["status"] == "PENDING":
        code = facts.get("uncertainty") or "unclassified"
        return code, LABELS.get(code, "需核对")
    return None, None


def _times(start, end):
    return tuple(datetime.fromtimestamp(stamp / 1000, local.rules.SHANGHAI) for stamp in (start, end))


def _evidence(conn, offering_id, student_ids, left, start, end, right):
    facts = defaultdict(lambda: {"login": set(), "operation": set(), "logout": set(),
                                 "sources": set(), "class_entries": set(), "material_entries": set(), "study_seconds": 0,
                                 "seen": False, "gap": False})
    for ids in _chunks(list(student_ids)):
        marks = _in(ids)
        collect_material_evidence(conn, offering_id, ids, start, min(right, end), facts)
        for row in conn.execute(f"""SELECT student_id,source,action_kind,class_offering_hint,received_at_ms,ip_address
                FROM login_attendance_access WHERE student_id IN ({marks}) AND received_at_ms>=? AND received_at_ms<?""",
                (*ids, left, right)):
            stamp, ip = row["received_at_ms"], row["ip_address"] or ""
            f = facts[row["student_id"]]
            if start <= stamp < end:
                f["seen"] = True
            if row["source"] == "login":
                f["login"].add((stamp, ip))
            elif row["action_kind"] == "logout":
                f["logout"].add((stamp, ip))
            elif row["action_kind"] == "operation" and start <= stamp < end:
                f["operation"].add((stamp, ip))
                f["sources"].add("business_operation")
        # Legacy server-side login audits and actual classroom actions survive
        # the recent per-request evidence retention. Their clocks are local ISO text.
        clause, times = _window_clause("logged_at", *_times(left, right))
        for row in conn.execute(f"""SELECT student_id,logged_at,ip_address FROM student_login_audit_logs
                WHERE student_id IN ({marks}) AND {clause}""", (*ids, *times)):
            stamp = local.rules.to_ms(row["logged_at"])
            f = facts[row["student_id"]]
            f["login"].add((stamp, row["ip_address"] or ""))
            f["seen"] |= start <= stamp < end
        clause, times = _window_clause("created_at", *_times(start, min(end, right)))
        for row in conn.execute(f"""SELECT user_pk,created_at,action_type,class_offering_id,
                CASE WHEN action_type='page_view' THEN payload_json ELSE NULL END AS page_payload
                FROM classroom_behavior_events
                WHERE user_role='student' AND user_pk IN ({marks}) AND {clause}""",
                (*ids, *times)):
            f = facts[row["user_pk"]]
            f["seen"] = True
            # Legacy homework and exam routes recorded the opening of a specific
            # task as page_view. Generic classroom visits and focus stay passive.
            page = local._load(row["page_payload"]) if row["page_payload"] else {}
            if (isinstance(page, dict) and page.get("page") == "classroom_main"
                    and row["class_offering_id"] == offering_id):
                f["class_entries"].add(local.rules.to_ms(row["created_at"]))
            opened_task = (isinstance(page, dict) and page.get("page") in ("assignment_detail","exam_take")
                           and bool(page.get("assignment_id")))
            if opened_task or row["action_type"] in LEARNING_ACTIONS:
                f["operation"].add((local.rules.to_ms(row["created_at"]), ""))
                f["sources"].add("task_open" if opened_task else "learning_action")
        # A completed student submission or classroom response has its own server
        # timestamp, even when the access collector was offline. Neither proves an IP.
        for table, actor, clock, source, extra in (
            ("submissions", "student_pk_id", "submitted_at",
             "submission", "AND submitted_by_role='student' AND submitted_by_teacher_id IS NULL "
             "AND submission_channel='online' AND is_absence_score=0 "
             "AND (answers_json IS NOT NULL OR started_at IS NOT NULL)"),
            ("classroom_live_responses", "student_id", "created_at", "classroom_response", ""),
            ("classroom_live_responses", "student_id", "updated_at", "classroom_response", ""),
            # Only creation is attributable to this student; teachers can
            # subsequently resolve questions and signals and change updated_at.
            ("classroom_live_questions", "student_id", "created_at", "classroom_question", ""),
            ("classroom_live_help_signals", "student_id", "created_at", "help_signal", ""),
            ("group_chat_messages", "sender_user_pk", "created_at", "group_discussion", "AND sender_role='student'"),
            ("poll_ballots", "voter_id", "created_at", "poll_ballot", ""),
            ("poll_ballots", "voter_id", "updated_at", "poll_ballot", "AND change_count>0"),
        ):
            clause, times = _window_clause(clock, *_times(start, min(end, right)))
            for row in conn.execute(f"""SELECT {actor} AS student_id,{clock} AS receipt_at FROM {table}
                    WHERE {actor} IN ({marks}) AND {clause} {extra}""", (*ids, *times)):
                f = facts[row["student_id"]]
                f["seen"] = True
                f["operation"].add((local.rules.to_ms(row["receipt_at"]), ""))
                f["sources"].add(source)
        # A credited visible/focused interval is an independent local visit
        # only for that class. Its batch may arrive later than the lesson.
        # Require both endpoints inside the window to avoid importing credit
        # from a previous lesson or crediting a replay twice.
        start_clause, start_args = _window_clause("observed_start", *_times(start, min(end, right)))
        end_clause, end_args = _window_clause("observed_end", *_times(start, min(end, right)))
        for row in conn.execute(f"""SELECT user_pk,SUM(learning_delta_seconds) AS credited
                FROM behavior_collection_observations WHERE class_offering_id=? AND user_role='student'
                  AND user_pk IN ({marks}) AND source='browser' AND valid_sample_count>0
                  AND rejected_sample_count=0 AND learning_delta_seconds>0 AND {start_clause} AND {end_clause}
                GROUP BY user_pk""", (offering_id, *ids, *start_args, *end_args)):
            f = facts[row["user_pk"]]
            f["study_seconds"] = int(row["credited"])
            f["seen"] = True
        clause, times = _window_clause("received_at", *_times(start, min(end, right)))
        for row in conn.execute(f"""SELECT DISTINCT user_pk FROM behavior_write_inbox
                WHERE user_role='student' AND user_pk IN ({marks}) AND {clause}
                AND state IN ('pending','quarantined','discarded')""", (*ids, *times)):
            facts[row["user_pk"]]["gap"] = True
        for row in conn.execute(f"""SELECT DISTINCT user_pk FROM behavior_collection_observations
                WHERE user_role='student' AND user_pk IN ({marks}) AND {clause}
                AND (source='client_diagnostic' OR rejected_sample_count>0)""", (*ids, *times)):
            facts[row["user_pk"]]["gap"] = True
    return facts


def _observations(facts, policy, window, now):
    start, end = window["starts_at_ms"], window["ends_at_ms"]
    mode, network = policy["mode"], policy.get("teacher_network")
    limited = mode in {"strict", "exceptional"}
    login_start = start - policy["before_minutes"] * MINUTE if mode == "exceptional" else start
    login_end = start + 10 * MINUTE if mode == "exceptional" else end
    exit_start, exit_end = end - 10 * MINUTE, end + policy["after_minutes"] * MINUTE
    def applicable(points, left, right):
        return [(t, ip) for t, ip in points if left <= t < right and t <= now]
    def matching(points):
        return sorted({t for t, ip in points if not limited or network and local.rules.matches_network(ip, [network])})
    logins = applicable(facts["login"], login_start, login_end + int(mode == "exceptional"))
    operations = applicable(facts["operation"], start, end)
    exits = applicable(facts["logout"], exit_start, exit_end + 1)
    matched = matching(operations)
    gap = None
    if mode == "exceptional" and matched:
        points = [start, *matched, min(now, end)]
        gap = max(b - a for a, b in zip(points, points[1:]))
    return {
        "login_count": len({t for t, _ in logins}), "operation_count": len({t for t, _ in operations}),
        "logout_count": len({t for t, _ in exits}),
        "first_login_ms": min((t for t, _ in logins), default=None),
        "first_operation_ms": min((t for t, _ in operations), default=None),
        "last_operation_ms": max((t for t, _ in operations), default=None),
        "last_logout_ms": max((t for t, _ in exits), default=None),
        "matched_login_count": len(matching(logins)), "matched_operation_count": len(matched),
        "matched_logout_count": len(matching(exits)), "operation_sources": sorted(facts["sources"]),
        "class_entry_count": len(facts["class_entries"]), "first_class_entry_ms": min(facts["class_entries"], default=None),
        "material_entry_count": len(facts["material_entries"]), "first_material_entry_ms": min(facts["material_entries"], default=None),
        "measured_study_seconds": facts["study_seconds"],
        "login_window_start_ms": login_start, "login_window_end_ms": login_end,
        "logout_window_start_ms": exit_start, "logout_window_end_ms": exit_end,
        "max_operation_gap_ms": gap, "collection_gap": bool(facts["gap"]),
        "retention_expired": now - end >= 90 * DAY,
        "network_state": ("not_required" if not limited else "unknown" if not network
                          else "matched" if matched else "unverified"),
    }


def decide(facts, observed, mode, end, now):
    if mode == "relaxed" and observed["matched_login_count"]:
        return "PRESENT", None
    if mode in {"normal", "strict"} and observed["matched_operation_count"]:
        return "PRESENT", None
    if observed["network_state"] == "unknown":
        return "PENDING", "network_unknown"
    if observed["network_state"] == "unverified" and observed["operation_count"]:
        return "PENDING", "network_unknown"
    if mode == "exceptional" and observed["matched_operation_count"]:
        if not observed["matched_login_count"]:
            return "PENDING", "login_window"
        if observed["max_operation_gap_ms"] > 20 * MINUTE:
            return "PENDING", "activity_gap"
        if now < end:
            return "PENDING", "in_progress"
        if not observed["matched_logout_count"]:
            return "PENDING", "logout_window"
        return "PRESENT", None
    if now < end:
        return "PENDING", "in_progress"
    if facts["gap"] or observed["retention_expired"] or not facts["seen"]:
        return "PENDING", "collection_gap"
    if mode != "relaxed" and facts["seen"]:
        return "PENDING", "activity_missing"
    return "PENDING", "login_window"


def _corroborated_visit(facts, window, supplement):
    school = supplement.get("school_window") or {}
    start, end = school.get("starts_at_ms"), school.get("ends_at_ms")
    if not isinstance(start, int) or not isinstance(end, int):
        return False
    left = max(start, window["starts_at_ms"])
    right = min(end, window["ends_at_ms"])
    if left >= right:
        return False
    if (any(left <= stamp < right for stamp, _ in facts["login"])
            or any(left <= stamp < right for stamp in facts["class_entries"] | facts["material_entries"])):
        return True
    # Aggregated credit can only be attributed to its complete observation window.
    return bool(facts["study_seconds"] and left == window["starts_at_ms"] and right == window["ends_at_ms"])


def _scope(conn, offering_id, session_id, user):
    offering = local.require_teacher(conn, offering_id, user, lock=True)
    _, lessons = calendar.semester_sessions(conn, offering, session_id, lock=True)
    lesson = lessons[0]
    if lesson["schedule_status"] in CANCELLED:
        raise HTTPException(409, "本课已停课。")
    row = conn.execute("""SELECT id FROM login_attendance_rounds WHERE session_id=? AND class_offering_id=?
        AND is_current=1 AND state<>'void'""", (session_id, offering_id)).fetchone()
    return offering, lesson, local.load_round(conn, row["id"], lock=True) if row else None


def schedule_viewed_history(conn, offering_id, lesson_ids, user):
    """Queue only viewed historical timetable slots without making the GET scan evidence."""
    if not lesson_ids or user.get("role") != "teacher":
        return
    cutoff = local.rules.display_time(local.now_ms() - 190 * DAY)[:10]
    for group in _chunks(sorted(set(lesson_ids))):
        conn.execute(f"""INSERT INTO attendance_comparison_schedule(session_id,next_check_ms)
            SELECT l.id,0 FROM class_offering_sessions l JOIN class_offerings o ON o.id=l.class_offering_id
            LEFT JOIN login_attendance_policies p ON p.class_offering_id=o.id
            WHERE o.id=? AND o.teacher_id=? AND p.closed_at_ms IS NULL AND l.id IN ({_in(group)})
            AND COALESCE(l.schedule_source,'')<>'classecho_instant'
            AND l.session_date<? AND COALESCE(l.schedule_status,'') NOT IN ('cancelled','canceled','suspended')
            AND NOT EXISTS(SELECT 1 FROM login_attendance_rounds r WHERE r.session_id=l.id
                            AND r.is_current=1 AND r.state<>'void')
            ON CONFLICT(session_id) DO NOTHING""", (offering_id, user["id"], *group, cutoff))


def _save_due(conn, session_id, stamp):
    conn.execute("""INSERT INTO attendance_comparison_schedule(session_id,next_check_ms,evidence_version) VALUES(?,?,?)
        ON CONFLICT(session_id) DO UPDATE SET next_check_ms=excluded.next_check_ms,
        evidence_version=excluded.evidence_version""", (session_id, stamp, EVIDENCE_VERSION))


def refresh_local(conn, offering_id, session_id, user, *, student_id=None, student_ids=None, force=False, pending_only=False, scheduled=False):
    offering, lesson, current = _scope(conn, offering_id, session_id, user)
    if pending_only and current is None:
        return {"round_id": None, "changed": 0, "processed": 0, "resolved": 0, "remaining": 0}
    try:
        source, window = local.comparison_evidence_window(current, lesson)
    except (TypeError, ValueError) as exc:
        raise HTTPException(409, "请先对齐本课的日期及起止时间。") from exc
    now = local.now_ms()
    start, end = window["starts_at_ms"], window["ends_at_ms"]
    window_changed = (source == "comparison_register" and
                      (current["starts_at_ms"], current["ends_at_ms"]) != (start, end))
    if scheduled and current and current["state"] == "published" and now - end >= DAY and not window_changed:
        pending_only = True
    if now < start:
        if force or pending_only:
            raise HTTPException(409, "本课尚未开始。")
        _save_due(conn, session_id, start)
        return {"round_id": current and current["id"], "changed": 0}
    policy = local.load_policy(conn, offering_id)
    observed = conn.execute("""SELECT teacher_network FROM attendance_comparison_schedule
        WHERE session_id=? AND network_window=? AND network_conflict=0""", (session_id, start)).fetchone()
    policy["teacher_network"] = observed["teacher_network"] if observed else None
    if policy["closed_at_ms"]:
        if force or pending_only:
            raise HTTPException(409, "课程已结课。")
        _save_due(conn, session_id, now + 180 * DAY)
        return {"round_id": current and current["id"], "changed": 0}
    if not current:
        rid = calendar._manual_round(conn, offering, lesson, user, time_source="comparison_register")
        current = local.load_round(conn, rid, lock=True)
    rid = current["id"]
    source = local._load(current["context_json"]).get("time_source")
    if current["state"] != "published" or (not (force or pending_only) and source not in {"manual_register", "school_register", "comparison_register"}):
        if force or pending_only:
            raise HTTPException(409, "请等待原点名轮次结算后恢复。")
        _save_due(conn, session_id, now + (MINUTE if current["state"] != "published" else 180 * DAY))
        return {"round_id": rid, "changed": 0}
    assert_no_unpublished_settlement(conn, rid)
    if window_changed and not pending_only:
        settlement_school_guard(conn, rid)
        context = {**local._load(current["context_json"]), **local._context(conn, offering, lesson)}
        conn.execute("""UPDATE login_attendance_rounds SET starts_at_ms=?,ends_at_ms=?,window_start_ms=?,
            window_end_ms=?,ended_at_ms=?,settle_at_ms=?,context_json=?,revision=revision+1 WHERE id=?""",
            (start, end, start, end, end, end, local._json(context), rid))
        local._audit(conn, rid, "comparison_window_realigned", user if force else None,
                     before={"start": current["starts_at_ms"], "end": current["ends_at_ms"]}, after=window)
    roster = local._records(conn, rid)
    target_ids = {student_id} if student_id is not None else (set(student_ids) if student_ids else None)
    if student_id is not None and not any(r["student_id"] == student_id for r in roster):
        raise HTTPException(404, "学生不在本课次的名单中。")
    eligible = []
    for r in roster:
        selected = target_ids is None or r["student_id"] in target_ids
        if (selected or window_changed and not pending_only) and r["expected"]:
            old = local._load(r["evidence_json"])
            if pending_only:
                if uncertainty(r, old)[0] is not None:
                    eligible.append(r)
                continue
            # An automatic historical replay uses the teacher's earlier decision
            # rule when preserving already-settled facts from a different mode.
            keep_mode = (now > end and not window_changed and not uncertainty(r, old)[0]
                         and old.get("mode", policy["mode"]) != policy["mode"])
            if (force and selected) or (not keep_mode and not r["manual_confirmed"] and not local.school_status(r) and
                                       (r["status"] == "PENDING" or old.get("comparison"))):
                eligible.append(r)
    right = min(now + 1, end + policy["after_minutes"] * MINUTE + 1)
    ids = [r["student_id"] for r in eligible]
    facts = _evidence(conn, offering_id, ids, start - policy["before_minutes"] * MINUTE, start, end, right) if ids else {}
    from .attendance_comparison_evidence import lesson_evidence
    supplemental = lesson_evidence(conn, offering, lesson, eligible, window, policy) if eligible else {}
    changed, details, decisions, remaining = [], [], [], 0
    for r in eligible:
        sid = r["student_id"]
        f = facts[sid]
        observed = _observations(f, policy, window, now)
        status, missing = decide(f, observed, policy["mode"], end, now)
        supplement = supplemental.get(sid)
        chosen = None
        if supplement:
            source_key = supplement["source"]
            if source_key in {"leave_student", "leave_teacher", "approved_appeal"}:
                chosen = supplement
            elif status == "PENDING" and source_key == "school_self_checkin":
                chosen = supplement
            elif status == "PENDING" and source_key == "school_leave" and not observed["operation_count"]:
                chosen = supplement
            elif (status == "PENDING" and source_key == "school_checked" and policy["mode"] == "normal"
                  and _corroborated_visit(f, window, supplement)):
                chosen = {**supplement, "source": "school_checked_with_local_entry",
                          "label": "本人课中登录或进入本课堂，智慧课堂出勤已佐证"}
        if chosen:
            status, missing = chosen["status"], None
        previous = local._load(r["evidence_json"])
        # Retention may remove the events that originally proved a decision. Only
        # reuse a finalized observation made under the very same rule and window.
        if (status == "PENDING" and (now - end >= 90 * DAY or not force and r["status"] == "PRESENT")
                and previous.get("comparison") and not previous.get("review_source") and not previous.get("leave_id")
                and previous.get("final_decision") and r["status"] in {"PRESENT", "ABSENT"}
                and not r["manual_confirmed"] and not local.school_status(r)
                and previous.get("mode") == policy["mode"] and previous.get("window") == window
                and previous.get("network") == policy["teacher_network"]):
            continue
        remaining += int(status == "PENDING")
        evidence = {"comparison": True, "mode": policy["mode"], "window": window, "network": policy["teacher_network"],
                    "uncertainty": missing, "uncertainty_label": LABELS.get(missing), "observations": observed,
                    "final_decision": status != "PENDING", "reason_code": missing or "timetable_observed"}
        if chosen:
            evidence.update(review_source=chosen["source"], review_label=chosen["label"],
                            review_reference=chosen["reference"])
            if chosen.get("school_evidence") in {"observed", "archive"}:
                evidence["review_school_evidence"] = chosen["school_evidence"]
                evidence["review_school_status"] = chosen["status"]
            if chosen.get("leave_id") is not None:
                evidence["leave_id"] = chosen["leave_id"]
        elif (status == "PENDING" and supplement and supplement["source"] == "school_checked"
              and policy["mode"] == "normal" and supplement.get("school_synced_at")):
            evidence["school_unpaired"] = {"reference": supplement["reference"], "synced_at": supplement["school_synced_at"]}
        reason = LABELS.get(missing) or (chosen["label"] if chosen else "按课次操作记录统计")
        was_unresolved = uncertainty(r, previous)[0] is not None
        decision_changed = (r["status"] != status or local.confirmed_record_status(r, "published") != status
                            or was_unresolved != (status == "PENDING") or r["manual_confirmed"] or local.school_status(r))
        if decision_changed:
            changed.append((status, status, local._json(evidence), reason, now, r["id"], r["revision"]))
            decisions.append({"student_id": sid, "before": local.record_status(r), "after": status,
                              "revision": r["revision"] + 1, "uncertainty": missing})
        elif previous != evidence:
            details.append((local._json(evidence), reason, now, r["id"], r["revision"]))
    if details:
        # Notes and counts are not a new attendance decision. Preserve the
        # version frozen by a school write. Manual category edits check the
        # current category again under the same round lock.
        conn.executemany("""UPDATE login_attendance_records SET evidence_json=?,reason=?,quality='timetable_observed',
            updated_at_ms=? WHERE id=? AND revision=?""", details)
    if changed:
        settlement_school_guard(conn, rid)
        revoke_for_local_changes(conn, rid, [d["student_id"] for d in decisions])
        conn.executemany("""UPDATE login_attendance_records SET status=?,suggestion=?,quality='timetable_observed',
            evidence_json=?,reason=?,manual_confirmed=0,school_decision_json=NULL,decided_by=NULL,decided_at_ms=NULL,
            first_seen_ms=NULL,last_seen_ms=NULL,deviation_ms=NULL,updated_at_ms=?,revision=revision+1
            WHERE id=? AND revision=?""", changed)
        conn.execute("UPDATE login_attendance_rounds SET revision=revision+1,evaluated_at_ms=? WHERE id=?", (now, rid))
        resolved = {d["student_id"] for d in decisions if d["after"] in {"PRESENT", "SICK_LEAVE", "PERSONAL_LEAVE"}
                    and d["before"] != d["after"]}
        if resolved:
            local._cancel_appeals(conn, rid, resolved, user, "课次操作记录或假条已确认。")
        action = "comparison_pending_review" if pending_only else "comparison_restore" if force else "comparison_evaluated"
        local._audit(conn, rid, action, user if force or pending_only else None,
                     after={"mode": policy["mode"], "window": window, "records": decisions})
    if pending_only and window_changed:
        # This scoped review deliberately left the round and the other
        # students in their old window. Only a full scan can realign them.
        _save_due(conn, session_id, 0)
    elif student_id is None:
        # Recheck recent delayed behavior receipts without keeping every old
        # lesson in a permanent polling loop.
        if now <= end + policy["after_minutes"] * MINUTE:
            next_check = now + MINUTE
        elif now - end < DAY:
            next_check = now + 15 * MINUTE
        else:
            next_check = now + 180 * DAY
        _save_due(conn, session_id, next_check)
    return {"round_id": rid, "changed": len(changed) + len(details), "processed": len(eligible),
            "resolved": len(eligible) - remaining, "remaining": remaining}


_UNSPECIFIED = object()


def manual_local(conn, offering_id, session_id, user, *, changes, category=None,
                 expected_round_id=_UNSPECIFIED, expected_slot_revision=None):
    offering, lesson, current = _scope(conn, offering_id, session_id, user)
    if expected_round_id is not _UNSPECIFIED and expected_round_id != (current and current["id"]):
        raise HTTPException(409, "本课有效点名轮次已变化，请刷新后核对。")
    if expected_slot_revision is not None and expected_slot_revision != calendar._slot_revision(lesson):
        raise HTTPException(409, "本课日期、节次或排课信息已变化，请刷新后核对。")
    if local.load_policy(conn, offering_id)["closed_at_ms"]:
        raise HTTPException(409, "课程已结课。")
    note = calendar._edit_note(lesson, None, local.now_ms())
    if note:
        raise HTTPException(409, note)
    if not current:
        if any(c["revision"] != 0 for c in changes):
            raise HTTPException(409, "课次名单已变化。")
        try:
            local.rules.resolve_session_window(lesson)
            source = "comparison_register"
        except (TypeError, ValueError):
            if lesson["session_date"] >= local.rules.display_time(local.now_ms())[:10]:
                raise HTTPException(409, "请先对齐本课起止时间。")
            source = "manual_register"
        rid = calendar._manual_round(conn, offering, lesson, user, time_source=source)
        current = local.load_round(conn, rid, lock=True)
        changes = [{**c, "revision": 1} for c in changes]
    rid = current["id"]
    assert_no_unpublished_settlement(conn, rid)
    if not changes or len(changes) > 500:
        raise HTTPException(422, "没有可更新的学生或人数超出限制。")
    records = {r["student_id"]: r for r in local._records(conn, rid)}
    if category and category not in LABELS and category not in local.rules.DISPUTE_CATEGORIES:
        raise HTTPException(422, "不确定分类无效。")
    for c in changes:
        row = records.get(c["student_id"])
        if not row or c["revision"] != row["revision"]:
            raise HTTPException(409, "学生状态已变化，请刷新后重试。")
        if category:
            actual, _ = uncertainty(row)
            if actual != category or c["status"] not in {"PRESENT", "ABSENT"}:
                raise HTTPException(409, "学生分类或状态已变化，请刷新后重试。")
    settlement_school_guard(conn, rid)
    revoke_for_local_changes(conn, rid, [c["student_id"] for c in changes])
    result = local.change_records(conn, rid, user, {"records": changes, "reason": "教师手动更正课次状态"},
                                  include_round=False, automatic_sync=False)
    if any(r["result"] != "updated" for r in result["results"]):
        raise HTTPException(409, "学生状态已变化，请刷新后重试。")
    return {"round_id": rid, "changed": len(changes)}
