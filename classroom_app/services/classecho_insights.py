"""R4. Transient, teacher-confirmed views of the existing classroom interactions.

The interaction ledger has no lesson or run key. Never infer a quiz or Q&A
from its title, recency or number of participants. A selection is valid only
for this request and must still belong to the current host's live frame.
"""

from datetime import datetime

from fastapi import HTTPException

from . import classecho_assistant as assistant
from . import classecho_identity as auth
from .account_control_service import table_exists
from .classroom_interaction_service import ACTIVITY_KIND_LABELS, MAX_OPTIONS
from .offering_membership_service import offering_student_where


ACTIVITY_LIMIT = 24


def _conflict():
    raise HTTPException(409, "场次或互动已变化，请刷新后重新选择")


def _window(c, run):
    # Both clocks have second precision. Exclude the boundary second and any
    # part of this run shared with another lesson of the same offering.
    now = auth.now()
    last = c.execute(
        """SELECT MAX(COALESCE(ended,expires)) AS last_at FROM ce_runs
           WHERE offering=? AND run_id<>? AND expires>=?""",
        (run["offering"], run["run_id"], run["created"]),
    ).fetchone()["last_at"]
    if last is not None and last > now:
        _conflict()
    # The interaction service persists local datetime.now() in ISO format.
    return (datetime.fromtimestamp(max(run["created"], last or 0)).isoformat(),
            datetime.fromtimestamp(now).isoformat())


def _rows(c, run, activity, compare, qna, *, linked=False):
    if not table_exists(c, "classroom_live_activities"):
        raise HTTPException(404, "课堂互动未开放")
    start, end = ("", "9999") if linked else _window(c, run)
    linked_clause = ("AND id IN (SELECT activity_id FROM ce_activity_links WHERE run_id=? AND activity_id IN (?,?))" if linked else "")
    offering = run["offering"]
    # As in the draw pool, support both control markers and pre-migration rosters.
    columns = {column[0] for column in c.execute("SELECT * FROM students WHERE 1=0").description}
    human = ("AND LOWER(COALESCE(s.control_mode,'human'))<>'ai'" if "control_mode" in columns else "")
    registry = ("AND NOT EXISTS (SELECT 1 FROM wanderer_agents w WHERE w.student_id=s.id)"
                if table_exists(c, "wanderer_agents") else "")
    # One statement keeps both samples, the roster and the histograms on the
    # same PostgreSQL snapshot, even as students join, leave or change votes.
    # Response upserts are unique on (activity_id, student_id). Questions are
    # counted as messages; their authors and contents are never looked up.
    return c.execute(
        f"""WITH candidates AS (
              SELECT id,kind,title,status,started_at FROM classroom_live_activities
              WHERE class_offering_id=? AND created_by_teacher_id=?
                AND kind IN ('quiz','qna') AND status IN ('active','closed')
                AND started_at>? AND started_at<=? AND created_at>? AND created_at<=started_at
                {linked_clause}
                AND id BETWEEN 1 AND 9007199254740991
              ORDER BY started_at DESC,id DESC LIMIT ?
            ), roster AS (
              SELECT s.id FROM class_offerings o JOIN students s ON {offering_student_where()}
              WHERE o.id=? AND COALESCE(s.enrollment_status,'active')='active' {human} {registry}
            ), votes AS (
              SELECT r.activity_id,r.option_id,COUNT(*) AS votes
              FROM classroom_live_responses r JOIN roster s ON s.id=r.student_id
              JOIN candidates a ON a.id=r.activity_id AND a.kind='quiz'
              WHERE r.activity_id IN (?,?) AND r.created_at>=a.started_at AND r.created_at<=?
              GROUP BY r.activity_id,r.option_id
            ), signals AS (
              SELECT h.signal_type,ROW_NUMBER() OVER (
                PARTITION BY h.student_id ORDER BY h.updated_at DESC,h.id DESC
              ) AS priority
              FROM classroom_live_help_signals h JOIN roster s ON s.id=h.student_id
              WHERE h.class_offering_id=? AND h.status='active' AND h.updated_at>? AND h.updated_at<=?
            ), totals AS (
              SELECT (SELECT COUNT(*) FROM roster) AS eligible,
                COUNT(CASE WHEN signal_type='help' THEN 1 END) AS help_count,
                COUNT(CASE WHEN signal_type='hand' THEN 1 END) AS hand_count,
                COUNT(CASE WHEN signal_type='slow' THEN 1 END) AS slow_count,
                COUNT(CASE WHEN signal_type='done' THEN 1 END) AS done_count
              FROM signals WHERE priority=1
            ), questions AS (
              SELECT COUNT(*) AS pending,COUNT(CASE WHEN q.is_anonymous=1 THEN 1 END) AS anonymous
              FROM classroom_live_questions q JOIN candidates a ON a.id=q.activity_id AND a.kind='qna'
              WHERE q.activity_id=? AND q.class_offering_id=? AND q.status='open'
                AND q.created_at>=a.started_at AND q.created_at<=?
            )
            SELECT a.id,a.title,a.kind,a.status,t.*,q.*,o.is_correct,COALESCE(v.votes,0) AS votes
            FROM totals t CROSS JOIN questions q LEFT JOIN candidates a ON 1=1
            LEFT JOIN classroom_live_options o ON o.activity_id=a.id AND a.kind='quiz' AND a.id IN (?,?)
            LEFT JOIN votes v ON v.activity_id=a.id AND v.option_id=o.id
            ORDER BY a.started_at DESC,a.id DESC,o.sort_order,o.id LIMIT ?""",
        (offering, run["teacher"], start, end, start, *((run["run_id"],activity,compare) if linked else ()), ACTIVITY_LIMIT, offering, activity, compare, end,
         offering, start, end, qna, offering, end, activity, compare, ACTIVITY_LIMIT + 2 * MAX_OPTIONS + 1),
    ).fetchall()


def _sample(activity, rows, eligible):
    if activity is None:
        return None
    items = [r for r in rows if r["id"] == activity and r["kind"] == "quiz"]
    if not 2 <= len(items) <= MAX_OPTIONS or any(r["is_correct"] not in (0, 1) for r in items):
        _conflict()
    options = [{"key": chr(65 + i), "count": r["votes"], "correct": bool(r["is_correct"])}
               for i, r in enumerate(items)]
    answered = sum(o["count"] for o in options)
    if answered > eligible:
        _conflict()
    # Existing single-choice quizzes can mark more than one acceptable answer.
    keys = [o["count"] for o in options if o["correct"]]
    return {"id": activity, "answered": answered, "correct": sum(keys) if keys else None, "options": options}


def read(token, rid, epoch, version, activity=None, compare=None, qna=None):
    if not auth.permitted("INSIGHTS"):
        raise HTTPException(404, "课堂学情未开放")
    with assistant.host_frame(token, rid, epoch, version, "assistant_insights", feature="insights") as (c, device, run, _):
        rows = _rows(c, run, activity, compare, qna)
        totals = rows[0]
        candidates = {}
        for row in rows:
            aid = row["id"]
            if aid is not None and aid not in candidates:
                title = assistant._label(row["title"], 48) or ACTIVITY_KIND_LABELS[row["kind"]]
                candidates[aid] = dict(id=aid, title=title, kind=row["kind"], status=row["status"])
        eligible = totals["eligible"]
        current = _sample(activity, rows, eligible)
        previous = _sample(compare, rows, eligible)
        newest_first = list(candidates)
        if compare and (not current or newest_first.index(compare) <= newest_first.index(activity)):
            _conflict()
        if qna and candidates.get(qna, {}).get("kind") != "qna":
            _conflict()
        return assistant.snapshot(device, run, {
            "eligible": eligible, "activities": list(candidates.values()),
            "current": current, "previous": previous,
            "questions": dict(id=qna, open=totals["pending"], anonymous=totals["anonymous"]) if qna else None,
            "signals": {k: totals[k + "_count"] for k in ("help", "hand", "slow", "done")},
        }, lifetime_ms=30_000)
