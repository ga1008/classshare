"""Windowed evidence from the student's own authenticated material reader."""
from datetime import datetime, timedelta

from . import login_attendance_service as local
from .behavior_presence_service import ACTIVE_PRESENCE_WINDOW_SECONDS, _load_coverage
from .classroom_activity_evidence_service import _in
from .login_attendance_settlement_guard import _exists


def _timestamp(value):
    if not isinstance(value, (str, datetime)) or not value:
        return None
    try:
        return local.rules.to_ms(value)
    except (OverflowError, TypeError, ValueError, OSError):
        return None


def collect_material_evidence(conn, offering_id, ids, start, end, facts):
    if not _exists(conn, "learning_material_progress"):
        return
    day = local.rules.display_time(start)[:10]
    tomorrow = (datetime.fromtimestamp(end / 1000, local.rules.SHANGHAI)
                + timedelta(days=1)).date().isoformat()
    # The per-class, per-student index limits these reads. Material session_id
    # is a navigation hint and can change on a later visit to the same item.
    rows = conn.execute(f"""SELECT student_id,first_viewed_at,last_viewed_at,mastered_at,mastered,completed,
                mastery_source,progress_rule_version,mastery_attempts,mastery_last_attempt_json,active_seconds,metadata_json
            FROM learning_material_progress WHERE class_offering_id=? AND student_id IN ({_in(ids)})
              AND first_viewed_at<? AND (last_viewed_at>=? OR mastered_at>=? OR mastery_attempts>0 AND updated_at>=?)""",
            (offering_id, *ids, tomorrow, day, day, day))
    for row in rows:
        first = _timestamp(row["first_viewed_at"])
        last = _timestamp(row["last_viewed_at"])
        mastered = _timestamp(row["mastered_at"])
        meta = local._load(row["metadata_json"])
        reader = isinstance(meta, dict) and meta.get("page_key") in {"material_viewer", "material_render_shell"}
        personal = facts[row["student_id"]]
        if reader and first is not None and start <= first < end:
            personal["material_entries"].add(first)
            personal["seen"] = True
            # First receipt and a subsequent reading milestone are both server
            # timestamps. Whole-lifetime totals alone cannot place a reader in
            # this lesson, and a later visit must not move the first milestone.
            continued = (
                mastered is not None and first < mastered < end
                and row["mastered"] and row["completed"] and row["mastery_source"] == "single_tier_fallback"
                and row["progress_rule_version"] == "material_single_tier_fallback_v2"
                and (row["active_seconds"] or 0) > 0
            )
            contained = last is not None and first < last < end and (row["active_seconds"] or 0) > 0
            if continued or contained:
                personal["sources"].add("material_reading")
                personal["operation"].add((mastered if continued else last, ""))
        if reader and isinstance(meta.get("_collection_coverage_v2"), str):
            coverage = _load_coverage(meta["_collection_coverage_v2"])
            spans = coverage["ranges"].get("learning", []) if coverage else []
            for left, right in spans:
                # An initial open can credit a short visible idle interval.
                # Sustained, validated in-window focus beyond that idle limit
                # requires renewed activity in the concrete reader.
                if min(right, end) - max(left, start) > ACTIVE_PRESENCE_WINDOW_SECONDS * 1000:
                    personal["seen"] = True
                    personal["sources"].add("material_reading")
                    personal["operation"].add((min(right, end) - 1, ""))
        if row["mastery_attempts"]:
            attempt = local._load(row["mastery_last_attempt_json"])
            if not isinstance(attempt, dict) or attempt.get("version") != "material_mastery_v2":
                continue
            submitted = _timestamp(attempt.get("submitted_at"))
            grading = attempt.get("grading")
            if (submitted is not None and start <= submitted < end and isinstance(grading, dict)
                    and isinstance(attempt.get("answers"), dict) and attempt["answers"]
                    and grading.get("status") in {"passed", "retry"}):
                personal["seen"] = True
                personal["sources"].add("material_check")
                personal["operation"].add((submitted, ""))
