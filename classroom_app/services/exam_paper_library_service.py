"""Request-scoped teacher exam library summaries and classroom task details."""

from __future__ import annotations

import json
import math

from .assessment_question_contract import CHOICE_QUESTION_TYPES, TEXT_QUESTION_TYPES
from .exam_paper_management_service import _exam_scope_label, _normalize_exam_open_scope
from .ordinary_grade_record_service import ordinary_grade_assignment_kind_info
from .resource_access_service import TeacherLibraryAccess, SCOPE_PRIVATE


_AUTHORITY_COLUMNS = """
    ep.id, ep.teacher_id, ep.owner_role, ep.owner_user_pk, ep.scope_level,
    ep.school_code, ep.school_name, ep.college, ep.department
"""
_LIBRARY_PAPER = """NOT EXISTS (
    SELECT 1 FROM learning_stage_exam_attempts stage WHERE stage.exam_paper_id = ep.id
)"""


def _question_metrics(raw):
    try:
        data = json.loads(raw) if raw else None
    except (ValueError, TypeError):
        data = None
    pages = data.get("pages") if isinstance(data, dict) else None
    if not isinstance(pages, list):
        pages = []
    counts = {}
    question_count = 0
    total = 0.0
    for page in pages:
        questions = page.get("questions") if isinstance(page, dict) else None
        if not isinstance(questions, list):
            continue
        for question in questions:
            if not isinstance(question, dict):
                continue
            question_count += 1
            kind = str(question.get("type") or "").strip()
            if kind:
                counts[kind] = counts.get(kind, 0) + 1
            points = question.get("points")
            if points is None:
                points = question.get("score")
            if points is None:
                points = question.get("max_score")
            if points is None and isinstance(question.get("grading"), dict):
                points = question["grading"].get("points")
            try:
                value = float(points or 0)
                if math.isfinite(value):
                    total += value
            except (ValueError, TypeError, OverflowError):
                pass
    if not question_count:
        profile = "empty"
    elif counts and counts.keys() <= CHOICE_QUESTION_TYPES:
        profile = "objective"
    elif counts and counts.keys() <= TEXT_QUESTION_TYPES:
        profile = "subjective"
    else:
        profile = "mixed"
    return {
        "page_count": len(pages), "question_count": question_count,
        "total_points": round(total, 1) if math.isfinite(total) else 0.0,
        "question_type_counts": counts, "question_types": sorted(counts), "question_profile": profile,
    }


def load_exam_library(conn, teacher_id: int | str, *, paper_ids=None) -> tuple[list[dict], bool]:
    """Return summaries in catalog order, or the authorized subset in requested order."""
    teacher_id = int(teacher_id)
    access = TeacherLibraryAccess(conn, teacher_id)
    requested_ids = None if paper_ids is None else list(dict.fromkeys(paper_ids))
    if requested_ids == []:
        return [], access.is_super_admin
    id_filter = ""
    if requested_ids is not None:
        id_filter = "AND ep.id IN (" + ",".join("?" for _ in requested_ids) + ")"
    candidates = conn.execute(f"""
        SELECT {_AUTHORITY_COLUMNS}
        FROM exam_papers ep
        WHERE (? = 1 OR ep.teacher_id = ? OR COALESCE(ep.scope_level, 'private') != 'private')
          AND {_LIBRARY_PAPER} {id_filter}
        ORDER BY ep.updated_at DESC NULLS LAST, ep.id
    """, (int(access.is_super_admin), teacher_id, *(requested_ids or [])))
    ids = [row["id"] for row in candidates if access.can_use(row)]

    summaries = {}
    # Keep wide question data out of both the candidate sort and the returned
    # catalog. Small batches also bound the PG driver's buffered result size.
    for start in range(0, len(ids), 32):
        batch = ids[start:start + 32]
        placeholders = ",".join("?" for _ in batch)
        rows = conn.execute(f"""
            SELECT {_AUTHORITY_COLUMNS},
                   ep.title, ep.description, ep.tags_json, ep.questions_json,
                   ep.status, ep.ai_gen_status, ep.ai_gen_task_id, ep.ai_gen_error,
                   ep.created_at, ep.updated_at,
                   (SELECT COUNT(*) FROM assignments a WHERE a.exam_paper_id = ep.id
                      AND NOT EXISTS (SELECT 1 FROM learning_stage_exam_attempts stage
                                      WHERE stage.assignment_id = a.id)) AS assigned_count
            FROM exam_papers ep
            WHERE ep.id IN ({placeholders}) AND {_LIBRARY_PAPER}
        """, batch)
        for row in rows:
            if not access.can_use(row):
                continue
            paper = dict(row)
            paper.update(_question_metrics(paper.pop("questions_json")))
            try:
                tags = json.loads(paper["tags_json"] or "[]")
            except (ValueError, TypeError):
                tags = []
            paper["tags_json"] = [tag for tag in tags if isinstance(tag, str)] if isinstance(tags, list) else []
            paper["is_owned"] = paper["teacher_id"] == teacher_id
            paper["can_manage"] = access.can_manage(paper)
            paper["is_shared_paper"] = not paper["is_owned"]
            paper["scope_level"] = _normalize_exam_open_scope(paper["scope_level"], default=SCOPE_PRIVATE)
            paper["scope_label"] = _exam_scope_label(paper["scope_level"])
            paper["source_type"] = "ai" if paper["ai_gen_task_id"] or paper["ai_gen_status"] else "manual"
            if paper["status"] == "generating" and paper["ai_gen_status"] == "completed":
                paper["status"] = "ready"
            summaries[paper["id"]] = paper
    order = ids if requested_ids is None else requested_ids
    return [summaries[paper_id] for paper_id in order if paper_id in summaries], access.is_super_admin


def attach_exam_library_usages(conn, teacher_id: int, papers: list[dict]) -> None:
    """Attach this teacher's classroom tasks only to the cards being rendered."""
    if not papers:
        return
    by_id = {paper["id"]: paper for paper in papers}
    for paper in papers:
        paper["ordinary_grade_usages"] = []
    placeholders = ",".join("?" for _ in by_id)
    rows = conn.execute(f"""
        SELECT a.id AS assignment_id, a.exam_paper_id, a.title AS assignment_title,
               a.class_offering_id, a.ordinary_grade_kind_override, a.assessment_kind,
               a.assessment_kind_version, a.assessment_kind_source, a.ordinary_grade_kind_updated_at,
               a.ordinary_grade_kind_updated_by_teacher_id, c.name AS course_name, cl.name AS class_name,
               COALESCE(s.name, o.semester) AS semester_display
        FROM assignments a
        JOIN class_offerings o ON o.id = a.class_offering_id
        JOIN courses c ON c.id = o.course_id
        JOIN classes cl ON cl.id = o.class_id
        LEFT JOIN academic_semesters s ON s.id = o.semester_id
        WHERE o.teacher_id = ? AND a.exam_paper_id IN ({placeholders})
          AND NOT EXISTS (SELECT 1 FROM learning_stage_exam_attempts stage WHERE stage.assignment_id = a.id)
        ORDER BY COALESCE(s.start_date, o.created_at) DESC, a.created_at DESC, a.id DESC
    """, (teacher_id, *by_id))
    for row in rows:
        usage = dict(row)
        usage.update(ordinary_grade_assignment_kind_info(usage))
        by_id[usage["exam_paper_id"]]["ordinary_grade_usages"].append(usage)
