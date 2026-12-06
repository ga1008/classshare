"""Look up scoped, independently verifiable decisions for an attendance comparison."""
from . import login_attendance_service as local
from .attendance_leave_service import _window as lesson_window, planned_for_lessons
from .login_attendance_settlement_guard import _exists


def _approved_decisions(conn, offering, lesson, records):
    if not records or not _exists(conn, "approval_requests"):
        return {}, {}
    by_student = {r["student_id"]: r for r in records}
    ids = tuple(by_student)
    rows = conn.execute(f"""SELECT id,status,request_type,subject_type,subject_id,applicant_user_pk,payload_json,
        decision_payload_json,decided_at FROM approval_requests WHERE class_offering_id=?
        AND applicant_role='student' AND (status='pending' OR
             (status='approved' AND decided_by_role='teacher' AND decided_by_user_pk=?))
        AND request_type IN ('login_attendance_appeal','smart_attendance_appeal')
        AND applicant_user_pk IN ({','.join('?' for _ in ids)}) ORDER BY decided_at,id""",
        (offering["id"], offering["teacher_id"], *ids))
    requests, disputed = [], {}
    for row in rows:
        payload = local._load(row["payload_json"])
        decision = local._load(row["decision_payload_json"])
        sid = row["applicant_user_pk"]
        if (payload.get("session_id") != lesson["id"] or payload.get("student_id") != sid
                or payload.get("history_only") or payload.get("deleted_archive")):
            continue
        if row["request_type"] == "login_attendance_appeal" and (
                row["subject_type"] != "login_attendance_record" or row["subject_id"] != str(by_student[sid]["id"])
                or payload.get("round_id") != by_student[sid]["round_id"]):
            continue
        if row["status"] == "pending":
            disputed.setdefault(sid,set()).add("PENDING")
        elif decision.get("status") in local.rules.STATUS_LABELS and decision["status"] != "PENDING":
            disputed.setdefault(sid,set()).add(decision["status"])
            requests.append((row, payload, decision))
    if not requests:
        return {}, disputed
    round_id = records[0]["round_id"]
    manual, moved = {}, 0
    for row in conn.execute("""SELECT id,record_id,actor_id,after_json,created_at_ms,action FROM login_attendance_audit
        WHERE round_id=? AND (action='comparison_window_realigned' OR
        (record_id IS NOT NULL AND actor_id IS NOT NULL)) ORDER BY id""", (round_id,)):
        if row["action"] == "comparison_window_realigned":
            moved = row["created_at_ms"]
        else:
            manual[row["record_id"]] = row
    remote_facts = None
    resolved = {}
    for row, payload, decision in requests:
        record = by_student[row["applicant_user_pk"]]
        audit = manual.get(record["id"])
        if row["request_type"] == "login_attendance_appeal":
            if (not audit or audit["action"] != "manual_decision"
                    or audit["actor_id"] != offering["teacher_id"] or audit["created_at_ms"] <= moved):
                continue
            after = local._load(audit["after_json"])
            if (after.get("status") != decision["status"] or not isinstance(decision.get("record_revision"), int)
                    or after.get("revision") != decision["record_revision"]):
                continue
        else:
            # An approved school appeal is keyed to the exact source fingerprint.
            # Reuse the dashboard's verified PDF/API rows and its fingerprint contract.
            if remote_facts is None:
                from .attendance_dashboard_service import _fact_rows
                _, candidates = _fact_rows(conn, offering, None, lesson["id"], lessons=[lesson])
                remote_facts = {fact["source_key"]: fact for options in candidates.values()
                                for name, fact in options.items() if name != "local" and fact}
            fact = remote_facts.get(row["subject_id"])
            try:
                decided = local.rules.to_ms(row["decided_at"])
            except (TypeError, ValueError):
                continue
            if (row["subject_type"] != "smart_attendance_source" or not fact or not decided
                    or (audit and audit["created_at_ms"] > decided) or moved >= decided
                    or fact["student_id"] != record["student_id"] or fact["session_id"] != lesson["id"]
                    or decision.get("source_fingerprint") != fact["source_fingerprint"]):
                continue
        if "PENDING" not in disputed[record["student_id"]]:
            resolved[record["student_id"]] = {"status": decision["status"], "source": "approved_appeal",
                "label": "任课教师已审批签到申诉", "reference": f"approval:{row['id']}"}
    return resolved, disputed


def lesson_evidence(conn, offering, lesson, records, window, policy):
    if not records or lesson.get("schedule_status") in {"cancelled","canceled","suspended"}:
        return {}
    ids = [r["student_id"] for r in records]
    actual = (window["starts_at_ms"], window["ends_at_ms"])
    leaves = planned_for_lessons(conn, offering, [{**lesson, "_confirmed_window": actual}], ids)
    result = {}
    for (_, sid), leave in leaves.items():
        teacher = leave["actor_role"] == "teacher"
        result[sid] = {"status": leave["leave_type"], "source": "leave_teacher" if teacher else "leave_student",
                       "label": "教师代登记请假材料" if teacher else "学生已登记请假材料",
                       "leave_id": leave["id"], "reference": f"leave:{leave['id']}"}
    others = [r for r in records if r["student_id"] not in result]
    approvals, disputed = _approved_decisions(conn, offering, lesson, others)
    result.update(approvals)
    from .attendance_school_corroboration import school_checks
    remaining = [r for r in others if r["student_id"] not in result]
    scheduled = lesson_window(lesson) if remaining else None
    if scheduled:
        start, end = max(actual[0], scheduled[0]), min(actual[1], scheduled[1])
        if start < end:
            for sid, school in school_checks(conn, offering, lesson, remaining).items():
                if disputed.get(sid, set()) - {school["status"]}:
                    continue
                if school["source"] == "school_leave" or policy["mode"] == "normal":
                    result[sid] = {**school, "school_window": {"starts_at_ms":start, "ends_at_ms":end}}
    return result
