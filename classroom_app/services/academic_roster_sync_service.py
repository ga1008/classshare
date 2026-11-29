from __future__ import annotations

import html
import json
import re
import time
from dataclasses import dataclass, field
from datetime import date
from typing import Any

import httpx

from ..database import get_db_connection
from ..db.connection import execute_insert_returning_id, get_configured_db_engine
from .academic_calendar_sync_service import prepare_current_semester_from_academic_system
from .academic_class_mapping_service import refresh_teaching_class_mappings_from_roster
from .academic_course_sync_service import (
    _upsert_courses_and_schedule_items,
    build_schedule_items_from_teaching_class_rosters,
    enrich_rosters_with_authoritative_course_data,
    infer_missing_course_metadata_with_ai,
)
from .academic_integration_service import (
    load_teacher_academic_access_method,
    open_authenticated_academic_client,
)
from .academic_service import china_now
from .department_service import infer_department_from_text, normalize_department
from .organization_scope_service import apply_teacher_scope_to_org, load_teacher_org_scope
from .student_lifecycle_service import STUDENT_STATUS_ACTIVE, STUDENT_STATUS_SUSPENDED
from .semester_identity_service import identity_from_semester_record, zf_term_params_from_semester


ACADEMIC_ROSTER_SOURCE = "gxufl_jwxt"
ZF_STUDENT_ROSTER_INDEX_PATH = "/xsxkjk/xsxkcx_cxXsxkIndex.html?gnmkdm=N255005&layout=default"
ZF_TEACHING_CLASS_LIST_PATH = "/xsxkjk/xsxkcx_cxJxbxxList.html?doType=query&gnmkdm=N255005"
ZF_TEACHING_CLASS_STUDENT_LIST_PATH = "/xsxkjk/xsxkcx_cxJxbxsList.html?doType=query&gnmkdm=N255005"
ROSTER_PAGE_SIZE = 500

# Verified against the GXUFL ZFSoft V9 student-roster page. ``nd`` and ``time``
# are frontend cache/sequence markers and are not business filters; the two
# endpoint-specific business inputs are the selected term and, for a roster,
# the stable teaching-class id.
ACADEMIC_QUERY_PARAMETER_CONTRACT = {
    "doType": "URL query switch selecting the jqGrid query response",
    "gnmkdm": "ZF menu/permission code; N255005 identifies student-roster query",
    "xnm": "academic-year start year, for example 2024 for 2024-2025",
    "xqm": "ZF term code: 3=first, 12=second, 16=third",
    "jxb_id": "stable teaching-class id; required only by the student-list endpoint",
    "_search": "jqGrid advanced-search switch; false for an unfiltered list",
    "nd": "millisecond cache-busting nonce; not a business filter",
    "queryModel.showCount": "page size",
    "queryModel.currentPage": "one-based page number",
    "queryModel.sortName": "optional jqGrid sort field",
    "queryModel.sortOrder": "jqGrid sort direction",
    "time": "frontend request sequence/timing marker; not a business filter",
}


FOLLOW_UP_ITEMS = [
    "检查教务教学班与本平台行政班级是否拆分正确",
    "复核学生手机号和邮箱，系统会保留本地已人工维护的联系方式",
    "对教务名单未覆盖但仍保留在本平台的学生进行人工确认",
    "到开设课堂页面确认课程、班级和教务教学班的绑定关系",
]


@dataclass
class AcademicRosterStudent:
    student_number: str
    name: str
    class_name: str
    class_code: str = ""
    gender: str = ""
    email: str = ""
    phone: str = ""
    college: str = ""
    grade: str = ""
    major: str = ""
    school_status: str = ""
    flags: dict[str, Any] = field(default_factory=dict)
    raw_json: dict[str, Any] = field(default_factory=dict)


@dataclass
class AcademicTeachingClassRoster:
    teaching_class_id: str
    teaching_class_name: str
    academic_year: str = ""
    academic_year_name: str = ""
    academic_term: str = ""
    academic_term_name: str = ""
    course_code: str = ""
    course_internal_id: str = ""
    course_code_source: str = ""
    course_name: str = ""
    class_composition: str = ""
    college: str = ""
    teacher_name: str = ""
    schedule_text: str = ""
    location_text: str = ""
    declared_student_count: int = 0
    selected_student_count: int = 0
    raw_json: dict[str, Any] = field(default_factory=dict)
    students: list[AcademicRosterStudent] = field(default_factory=list)


def _now_iso() -> str:
    return china_now().replace(tzinfo=None).isoformat(timespec="seconds")


def _json_dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _normalize_space(value: Any) -> str:
    return re.sub(r"\s+", " ", str(value or "").replace("\u3000", " ")).strip()


def _strip_html(value: Any) -> str:
    text = re.sub(r"<script\b[^>]*>.*?</script>", " ", str(value or ""), flags=re.IGNORECASE | re.DOTALL)
    text = re.sub(r"<style\b[^>]*>.*?</style>", " ", text, flags=re.IGNORECASE | re.DOTALL)
    text = re.sub(r"<[^>]+>", " ", text)
    return _normalize_space(html.unescape(text))


def _parse_int(value: Any) -> int:
    match = re.search(r"\d+", str(value or ""))
    if not match:
        return 0
    try:
        return int(match.group(0))
    except ValueError:
        return 0


def _term_param_candidates(semester: dict[str, Any]) -> list[dict[str, str]]:
    params = zf_term_params_from_semester(semester)
    return [params] if params else []


def _ajax_headers(client: httpx.AsyncClient, *, accept: str = "application/json,text/javascript,*/*;q=0.8") -> dict[str, str]:
    base_url = str(client.base_url).rstrip("/")
    return {
        "Accept": accept,
        "Content-Type": "application/x-www-form-urlencoded;charset=UTF-8",
        "X-Requested-With": "XMLHttpRequest",
        "Origin": base_url,
        "Referer": base_url + ZF_STUDENT_ROSTER_INDEX_PATH,
    }


def _jqgrid_form(
    *,
    page: int,
    show_count: int,
    extra: dict[str, Any],
) -> dict[str, Any]:
    return {
        **extra,
        "_search": "false",
        "nd": str(int(time.time() * 1000)),
        "queryModel.showCount": str(show_count),
        "queryModel.currentPage": str(max(1, int(page or 1))),
        "queryModel.sortName": " ",
        "queryModel.sortOrder": "asc",
        "time": "0",
    }


def _extract_items(payload: Any) -> tuple[list[dict[str, Any]], int, int]:
    if not isinstance(payload, dict):
        return [], 0, 0
    items = payload.get("items")
    if not isinstance(items, list):
        return [], _parse_int(payload.get("totalCount")), _parse_int(payload.get("totalPage"))
    rows = [dict(item) for item in items if isinstance(item, dict)]
    total_count = _parse_int(payload.get("totalCount") or payload.get("totalResult") or len(rows))
    total_page = max(1, _parse_int(payload.get("totalPage") or 1))
    return rows, total_count, total_page


def _clean_teaching_class_name(value: Any) -> str:
    return _strip_html(value).strip()


def _student_status_from_academic(value: Any) -> str:
    status = _normalize_space(value)
    if not status or "在读" in status:
        return STUDENT_STATUS_ACTIVE
    return STUDENT_STATUS_SUSPENDED


def _student_flags_from_row(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "is_retake": _normalize_space(row.get("CXBJ")),
        "is_second_major": _normalize_space(row.get("FXBJ")),
        "is_minor": _normalize_space(row.get("SFBX")),
        "is_self_study": _normalize_space(row.get("ZXBJ")),
        "student_tag": _normalize_space(row.get("YWXXK")),
        "selection_time": _normalize_space(row.get("XSXKSJ")),
        "external_selection_flag": _normalize_space(row.get("XXKWXBJ")),
    }


def _class_names_from_composition(value: Any) -> list[str]:
    text = _normalize_space(value)
    if not text or text in {"无", "未分班"}:
        return []
    parts = [
        _normalize_space(part)
        for part in re.split(r"[,，、;；+＋/]", text)
        if _normalize_space(part)
    ]
    return list(dict.fromkeys(parts or [text]))


def _class_name_for_student(row: dict[str, Any], roster: AcademicTeachingClassRoster) -> str:
    """Use JXBZC as the authoritative class-name source.

    When one teaching class contains multiple administrative classes, the
    student row's ``BJ`` selects the matching member of ``JXBZC`` instead of
    replacing the composition with the teaching-class alias ``JXBMC``.
    """
    composition_names = _class_names_from_composition(roster.class_composition)
    row_class_name = _normalize_space(row.get("BJ"))
    if len(composition_names) == 1:
        return composition_names[0]
    if row_class_name:
        for candidate in composition_names:
            if row_class_name == candidate or row_class_name in candidate or candidate in row_class_name:
                return candidate
    if composition_names:
        return composition_names[0]
    return row_class_name


def _student_from_row(row: dict[str, Any], roster: AcademicTeachingClassRoster) -> AcademicRosterStudent | None:
    student_number = _normalize_space(row.get("XH") or row.get("XH_ID"))
    name = _normalize_space(row.get("XM"))
    if not student_number or not name:
        return None
    class_name = _class_name_for_student(row, roster)
    if not class_name or class_name in {"无", "未分班"}:
        class_name = f"教务未分班-{roster.teaching_class_name or roster.course_name or '学生'}"
    return AcademicRosterStudent(
        student_number=student_number,
        name=name,
        class_name=class_name,
        class_code=_normalize_space(row.get("BH_ID")),
        gender=_normalize_space(row.get("XB")),
        email=_normalize_space(row.get("DZYX")),
        phone=_normalize_space(row.get("SJHM")),
        college=_normalize_space(row.get("JGMC") or roster.college),
        grade=_normalize_space(row.get("NJMC") or row.get("NJDM_ID")),
        major=_normalize_space(row.get("ZYMC")),
        school_status=_normalize_space(row.get("XJZTMC")),
        flags=_student_flags_from_row(row),
        raw_json=dict(row),
    )


def _teaching_class_from_row(row: dict[str, Any]) -> AcademicTeachingClassRoster:
    return AcademicTeachingClassRoster(
        teaching_class_id=_normalize_space(row.get("JXB_ID")),
        teaching_class_name=_clean_teaching_class_name(row.get("JXBMC")),
        academic_year=_normalize_space(row.get("XNM")),
        academic_year_name=_normalize_space(row.get("XNMMC")),
        academic_term=_normalize_space(row.get("XQM")),
        academic_term_name=_normalize_space(row.get("XQMMC")),
        # KCH_ID on the roster page is an internal course reference, not the
        # official course number.  The latter is resolved from teacher
        # timetable ``kch`` (or an unambiguous public-course match).
        course_internal_id=_normalize_space(row.get("KCH_ID")),
        course_name=_normalize_space(row.get("KCMC")),
        class_composition=_normalize_space(row.get("JXBZC")),
        college=_normalize_space(row.get("XBXX")),
        teacher_name=_normalize_space(row.get("JSXM")),
        schedule_text=_normalize_space(row.get("SKSJ")),
        location_text=_normalize_space(row.get("JXDD")),
        declared_student_count=_parse_int(row.get("RS")),
        selected_student_count=_parse_int(row.get("YSKXS")),
        raw_json=dict(row),
    )


async def _fetch_json(client: httpx.AsyncClient, path: str, data: dict[str, Any]) -> Any:
    response = await client.post(path, data=data, headers=_ajax_headers(client))
    response.raise_for_status()
    try:
        return response.json()
    except (json.JSONDecodeError, ValueError):
        return None


async def _fetch_teaching_classes(
    client: httpx.AsyncClient,
    semester: dict[str, Any],
    sources: list[dict[str, Any]],
) -> tuple[list[AcademicTeachingClassRoster], dict[str, str] | None]:
    try:
        response = await client.get(
            ZF_STUDENT_ROSTER_INDEX_PATH,
            headers={"Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8"},
        )
        sources.append(
            {
                "path": ZF_STUDENT_ROSTER_INDEX_PATH,
                "method": "GET",
                "status_code": response.status_code,
                "url": str(response.url),
            }
        )
    except httpx.HTTPError as exc:
        sources.append(
            {
                "path": ZF_STUDENT_ROSTER_INDEX_PATH,
                "method": "GET",
                "status": "failed",
                "message": str(exc)[:180],
            }
        )

    for term_params in _term_param_candidates(semester):
        all_rows: list[dict[str, Any]] = []
        total_page = 1
        for page in range(1, 50):
            form = _jqgrid_form(page=page, show_count=ROSTER_PAGE_SIZE, extra=term_params)
            payload = await _fetch_json(client, ZF_TEACHING_CLASS_LIST_PATH, form)
            rows, total_count, total_page = _extract_items(payload)
            matching_rows = [
                row
                for row in rows
                if _normalize_space(row.get("XNM")) == term_params["xnm"]
                and _normalize_space(row.get("XQM")) == term_params["xqm"]
            ]
            sources.append(
                {
                    "path": ZF_TEACHING_CLASS_LIST_PATH,
                    "method": "POST",
                    "params": {**term_params, "page": page, "showCount": ROSTER_PAGE_SIZE},
                    "parser": "teaching_class_list",
                    "item_count": len(matching_rows),
                    "rejected_term_mismatch_count": len(rows) - len(matching_rows),
                    "total_count": total_count,
                    "total_page": total_page,
                }
            )
            all_rows.extend(matching_rows)
            if page >= total_page:
                break
        if all_rows:
            return [_teaching_class_from_row(row) for row in all_rows], term_params
    return [], None


async def _fetch_roster_students(
    client: httpx.AsyncClient,
    roster: AcademicTeachingClassRoster,
    sources: list[dict[str, Any]],
) -> list[AcademicRosterStudent]:
    if not roster.teaching_class_id:
        return []
    students: list[AcademicRosterStudent] = []
    total_page = 1
    for page in range(1, 200):
        form = _jqgrid_form(
            page=page,
            show_count=ROSTER_PAGE_SIZE,
            extra={
                "jxb_id": roster.teaching_class_id,
                "xnm": roster.academic_year,
                "xqm": roster.academic_term,
            },
        )
        payload = await _fetch_json(client, ZF_TEACHING_CLASS_STUDENT_LIST_PATH, form)
        rows, total_count, total_page = _extract_items(payload)
        sources.append(
            {
                "path": ZF_TEACHING_CLASS_STUDENT_LIST_PATH,
                "method": "POST",
                "params": {
                    "teaching_class_id": roster.teaching_class_id,
                    "academic_year": roster.academic_year,
                    "academic_term": roster.academic_term,
                    "page": page,
                    "showCount": ROSTER_PAGE_SIZE,
                },
                "parser": "student_roster",
                "item_count": len(rows),
                "total_count": total_count,
                "total_page": total_page,
            }
        )
        for row in rows:
            student = _student_from_row(row, roster)
            if student:
                students.append(student)
        if page >= total_page:
            break
    return students


def _load_current_semester(conn, teacher_id: int, today: date) -> dict[str, Any] | None:
    teacher_scope = load_teacher_org_scope(conn, teacher_id)
    row = conn.execute(
        """
        SELECT *
        FROM academic_semesters
        WHERE lower(TRIM(COALESCE(school_code, ?))) = lower(TRIM(?))
          AND date(start_date) <= date(?)
          AND date(end_date) >= date(?)
        ORDER BY CASE WHEN teacher_id = ? THEN 0 ELSE 1 END, updated_at DESC, id DESC
        LIMIT 1
        """,
        (
            teacher_scope["school_code"],
            teacher_scope["school_code"],
            today.isoformat(),
            today.isoformat(),
            int(teacher_id),
        ),
    ).fetchone()
    return dict(row) if row else None


def _load_semester_by_id(conn, teacher_id: int, semester_id: int) -> dict[str, Any] | None:
    teacher_scope = load_teacher_org_scope(conn, teacher_id)
    row = conn.execute(
        """
        SELECT *
        FROM academic_semesters
        WHERE id = ?
          AND lower(TRIM(COALESCE(school_code, ?))) = lower(TRIM(?))
        LIMIT 1
        """,
        (int(semester_id), teacher_scope["school_code"], teacher_scope["school_code"]),
    ).fetchone()
    return dict(row) if row else None


def build_academic_sync_semester_options(semesters: list[Any]) -> list[dict[str, Any]]:
    """Serialize local semesters with the exact GXUFL query parameters."""
    options: list[dict[str, Any]] = []
    for raw in semesters:
        semester = dict(raw)
        identity = identity_from_semester_record(semester)
        term_params = zf_term_params_from_semester(semester)
        if not identity or not term_params or semester.get("id") is None:
            continue
        options.append(
            {
                "id": int(semester["id"]),
                "name": str(semester.get("name") or identity.canonical_name).strip(),
                "start_date": str(semester.get("start_date") or "")[:10],
                "end_date": str(semester.get("end_date") or "")[:10],
                "is_current": bool(semester.get("is_current")),
                "temporal_status": str(semester.get("temporal_status") or ""),
                "temporal_status_label": str(semester.get("temporal_status_label") or ""),
                "academic_year": f"{identity.start_year}-{identity.end_year}",
                "term_number": identity.term,
                "term_label": f"第{'一' if identity.term == 1 else '二' if identity.term == 2 else '三'}学期",
                "xnm": term_params["xnm"],
                "xqm": term_params["xqm"],
            }
        )
    return options


def _find_course_id(conn, teacher_id: int, roster: AcademicTeachingClassRoster) -> int | None:
    teacher_scope = load_teacher_org_scope(conn, teacher_id)
    teacher_department = normalize_department(teacher_scope.get("department"))
    if roster.course_code:
        row = conn.execute(
            """
            SELECT id
            FROM courses
            WHERE (
                    created_by_teacher_id = ?
                    OR (
                        lower(TRIM(COALESCE(school_code, ?))) = lower(TRIM(?))
                        AND ? != ''
                        AND lower(TRIM(COALESCE(department, ''))) = lower(TRIM(?))
                    )
                  )
              AND academic_source = ?
              AND academic_course_code = ?
            ORDER BY CASE WHEN created_by_teacher_id = ? THEN 0 ELSE 1 END, id DESC
            LIMIT 1
            """,
            (
                int(teacher_id),
                teacher_scope["school_code"],
                teacher_scope["school_code"],
                teacher_department,
                teacher_department,
                ACADEMIC_ROSTER_SOURCE,
                roster.course_code,
                int(teacher_id),
            ),
        ).fetchone()
        if row:
            return int(row["id"])
    if roster.course_name:
        row = conn.execute(
            """
            SELECT id
            FROM courses
            WHERE (
                    created_by_teacher_id = ?
                    OR (
                        lower(TRIM(COALESCE(school_code, ?))) = lower(TRIM(?))
                        AND ? != ''
                        AND lower(TRIM(COALESCE(department, ''))) = lower(TRIM(?))
                    )
                  )
              AND name = ?
            ORDER BY CASE WHEN created_by_teacher_id = ? THEN 0 ELSE 1 END, id ASC
            LIMIT 1
            """,
            (
                int(teacher_id),
                teacher_scope["school_code"],
                teacher_scope["school_code"],
                teacher_department,
                teacher_department,
                roster.course_name,
                int(teacher_id),
            ),
        ).fetchone()
        if row:
            return int(row["id"])
    return None


def _class_metadata(student: AcademicRosterStudent, rosters: list[AcademicTeachingClassRoster]) -> dict[str, Any]:
    return {
        "school_code": "gxufl",
        "source": ACADEMIC_ROSTER_SOURCE,
        "class_code": student.class_code,
        "class_name": student.class_name,
        "college": student.college,
        "grade": student.grade,
        "major": student.major,
        "teaching_classes": [
            {
                "teaching_class_id": roster.teaching_class_id,
                "teaching_class_name": roster.teaching_class_name,
                "course_code": roster.course_code,
                "course_name": roster.course_name,
                "academic_year": roster.academic_year,
                "academic_term": roster.academic_term,
            }
            for roster in rosters[:20]
        ],
    }


def _upsert_class(
    conn,
    *,
    teacher_id: int,
    student: AcademicRosterStudent,
    rosters: list[AcademicTeachingClassRoster],
    synced_at: str,
    stats: dict[str, int],
    warnings: list[str],
    decision: dict[str, Any] | None = None,
    empty_roster: bool = False,
) -> int | None:
    class_name = student.class_name.strip()
    department = normalize_department(student.college) or normalize_department(student.major) or infer_department_from_text(class_name)
    org_scope = apply_teacher_scope_to_org(
        conn,
        teacher_id,
        college=student.college,
        department=department,
    )
    decision = decision or {}
    if decision.get("action") == "skip":
        return None
    target_id = int(decision.get("target_id") or 0)
    row = None
    if target_id:
        row = conn.execute(
            "SELECT * FROM classes WHERE id = ? AND created_by_teacher_id = ?",
            (target_id, int(teacher_id)),
        ).fetchone()
    force_create = decision.get("action") == "create"
    if row is None and student.class_code and not force_create:
        row = conn.execute(
            """
            SELECT *
            FROM classes
            WHERE academic_source = ?
              AND academic_class_code = ?
              AND (
                    created_by_teacher_id = ?
                    OR lower(TRIM(COALESCE(school_code, ''))) = lower(TRIM(?))
                  )
            ORDER BY CASE WHEN created_by_teacher_id = ? THEN 0 ELSE 1 END, id
            LIMIT 1
            """,
            (
                ACADEMIC_ROSTER_SOURCE,
                student.class_code,
                int(teacher_id),
                org_scope["school_code"],
                int(teacher_id),
            ),
        ).fetchone()
    if row is None and not force_create:
        row = conn.execute(
            """
            SELECT *
            FROM classes
            WHERE lower(TRIM(name)) = lower(TRIM(?))
            ORDER BY
                CASE WHEN created_by_teacher_id = ? THEN 0 ELSE 1 END,
                CASE WHEN lower(TRIM(COALESCE(school_code, ''))) = lower(TRIM(?)) THEN 0 ELSE 1 END,
                id
            LIMIT 1
            """,
            (class_name, int(teacher_id), org_scope["school_code"]),
        ).fetchone()
    message = f"由教务系统同步：{student.college or student.major or class_name}"
    if empty_roster:
        message = (
            f"由教务系统同步：{student.college or student.major or class_name}"
            "（教务系统暂无该教学班的学生名单，通常是学期初选课名单尚未生成；"
            "待教务名单生成后重新执行教务同步即可自动补齐学生）"
        )
    metadata = _json_dumps(_class_metadata(student, rosters))
    if row is None:
        class_id = execute_insert_returning_id(
            conn,
            """
            INSERT INTO classes (
                name, department, created_by_teacher_id,
                school_code, school_name, college,
                academic_source, academic_class_code, academic_class_name,
                academic_college, academic_grade, academic_major,
                academic_sync_at, academic_sync_message, academic_metadata_json
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                class_name,
                department,
                int(teacher_id),
                org_scope["school_code"],
                org_scope["school_name"],
                org_scope["college"],
                ACADEMIC_ROSTER_SOURCE,
                student.class_code,
                class_name,
                student.college,
                student.grade,
                student.major,
                synced_at,
                message,
                metadata,
            ),
        )
        stats["classes_created"] += 1
        return class_id

    if int(row["created_by_teacher_id"]) != int(teacher_id):
        row_school_code = _normalize_space(row["school_code"])
        if row_school_code and row_school_code.casefold() == org_scope["school_code"].casefold():
            stats["classes_reused"] += 1
            return int(row["id"])
        warnings.append(f"班级“{class_name}”与其他学校的同名班级冲突，已跳过以避免跨校误合并。")
        stats["class_conflicts"] += 1
        return None

    selected_fields = set(decision.get("remote_fields") or []) if decision else set()
    updates: dict[str, Any] = {
        "academic_source": ACADEMIC_ROSTER_SOURCE,
        "academic_sync_at": synced_at,
        "academic_sync_message": message,
        "academic_metadata_json": metadata,
    }
    remote_values = {
        "name": class_name,
        "department": department,
        "academic_class_code": student.class_code,
        "academic_class_name": class_name,
        "academic_college": student.college,
        "academic_grade": student.grade,
        "academic_major": student.major,
    }
    if decision:
        for field_name in selected_fields:
            if field_name in remote_values:
                updates[field_name] = remote_values[field_name]
    else:
        updates.update(
            {
                "academic_class_code": student.class_code,
                "academic_class_name": class_name,
                "academic_college": student.college,
                "academic_grade": student.grade,
                "academic_major": student.major,
            }
        )
        if not _normalize_space(row["department"]) and department:
            updates["department"] = department
    if not _normalize_space(row["school_code"]):
        updates["school_code"] = org_scope["school_code"]
    if not _normalize_space(row["school_name"]):
        updates["school_name"] = org_scope["school_name"]
    if not _normalize_space(row["college"]):
        updates["college"] = org_scope["college"]
    assignments = ", ".join(f"{column} = ?" for column in updates)
    conn.execute(
        f"UPDATE classes SET {assignments} WHERE id = ?",
        (*updates.values(), int(row["id"])),
    )
    stats["classes_updated"] += 1
    return int(row["id"])


def _student_metadata(student: AcademicRosterStudent, roster: AcademicTeachingClassRoster) -> dict[str, Any]:
    return {
        "school_code": "gxufl",
        "source": ACADEMIC_ROSTER_SOURCE,
        "academic_student_id": student.raw_json.get("XH_ID"),
        "academic_student_code": student.raw_json.get("XH_ID_CODE"),
        "class_code": student.class_code,
        "class_name": student.class_name,
        "college": student.college,
        "grade": student.grade,
        "major": student.major,
        "school_status": student.school_status,
        "flags": student.flags,
        "latest_teaching_class": {
            "teaching_class_id": roster.teaching_class_id,
            "teaching_class_name": roster.teaching_class_name,
            "course_code": roster.course_code,
            "course_name": roster.course_name,
            "academic_year": roster.academic_year,
            "academic_term": roster.academic_term,
        },
        "raw": student.raw_json,
    }


def _contact_value_for_update(existing: Any, incoming: str, *, existing_source: str, stats: dict[str, int]) -> str:
    current = _normalize_space(existing)
    if not incoming:
        return current
    if not current or existing_source == ACADEMIC_ROSTER_SOURCE:
        return incoming
    if current != incoming:
        stats["contact_conflicts"] += 1
    return current


def _prepare_roster_authority_transitions(conn, *, teacher_id, rosters, reconciliation=None):
    """Prepare affected existing actors before course/class/student mutations.

    Query only the incoming roster numbers and only the requesting teacher's
    current students. A later unexpected authority transition fails closed in
    _upsert_student instead of taking additional task locks mid-transaction.
    """
    from .account_credentials_service import prepare_actor_authority_changes
    from .student_lifecycle_service import normalize_student_enrollment_status
    from fastapi import HTTPException

    teacher = conn.execute("SELECT id,COALESCE(is_active,1) AS is_active FROM teachers WHERE id=?", (int(teacher_id),)).fetchone()
    if not teacher or not int(teacher["is_active"]):
        raise HTTPException(403, "同步所属教师账号已停用或不存在。")
    decisions = (reconciliation or {}).get("class_decisions") or {}
    incoming = {}
    for roster in rosters:
        for student in roster.students:
            if (decisions.get(student.class_name) or {}).get("action") != "skip":
                incoming.setdefault(student.student_number, []).append(student)
    numbers = sorted(incoming)
    affected = set()
    scope_cache = {}
    for offset in range(0, len(numbers), 400):
        chunk = numbers[offset:offset + 400]
        placeholders = ','.join('?' for _ in chunk)
        rows = conn.execute(f"""SELECT s.*,c.name AS current_class_name
            FROM students s JOIN classes c ON c.id=s.class_id
            WHERE c.created_by_teacher_id=? AND s.student_id_number IN ({placeholders})""", (int(teacher_id), *chunk)).fetchall()
        for row in rows:
            for student in incoming[str(row["student_id_number"])]:
                status = _student_status_from_academic(student.school_status)
                decision = decisions.get(student.class_name) or {}
                possible_move = (decision.get("action") == "create"
                    or (decision.get("target_id") and int(decision["target_id"]) != int(row["class_id"]))
                    or _normalize_space(row["current_class_name"]) != _normalize_space(student.class_name))
                scope_key = (student.college, normalize_department(student.college) or normalize_department(student.major))
                if scope_key not in scope_cache:
                    scope_cache[scope_key] = apply_teacher_scope_to_org(conn, teacher_id, college=scope_key[0], department=scope_key[1])
                org_scope = scope_cache[scope_key]
                scope_changes = any(not _normalize_space(row[key]) and _normalize_space(org_scope[key])
                                    for key in ("school_code", "college", "department"))
                if status != STUDENT_STATUS_ACTIVE or normalize_student_enrollment_status(row["enrollment_status"]) != status or possible_move or scope_changes:
                    affected.add(int(row["id"]))
                    break
    return prepare_actor_authority_changes(conn, role="student", user_ids=affected)


def _upsert_student(
    conn,
    *,
    teacher_id: int,
    class_id: int,
    student: AcademicRosterStudent,
    roster: AcademicTeachingClassRoster,
    synced_at: str,
    stats: dict[str, int],
    warnings: list[str],
    prepared_authority_ids: frozenset[int],
) -> int | None:
    existing = conn.execute(
        """
        SELECT s.*, c.created_by_teacher_id AS current_teacher_id, c.name AS current_class_name
        FROM students s
        JOIN classes c ON c.id = s.class_id
        WHERE s.student_id_number = ?
        LIMIT 1
        """,
        (student.student_number,),
    ).fetchone()
    academic_status = _student_status_from_academic(student.school_status)
    department = normalize_department(student.college) or normalize_department(student.major)
    org_scope = apply_teacher_scope_to_org(
        conn,
        teacher_id,
        college=student.college,
        department=department,
    )
    student_flags = _json_dumps(student.flags)
    metadata = _json_dumps(_student_metadata(student, roster))
    message = f"由教务系统同步：{roster.course_name or roster.teaching_class_name}"
    if existing is None:
        from .attendance_withdrawal_service import is_removed_student_number
        if is_removed_student_number(conn, student.student_number):
            return None
        student_id = execute_insert_returning_id(
            conn,
            """
            INSERT INTO students (
                student_id_number, name, class_id, gender, email, phone,
                school_code, school_name, college, department,
                enrollment_status, enrollment_status_updated_at, enrollment_note,
                academic_source, academic_student_id, academic_class_code, academic_class_name,
                academic_college, academic_grade, academic_major, academic_school_status,
                academic_student_flags, academic_sync_at, academic_sync_message, academic_metadata_json
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                student.student_number,
                student.name,
                int(class_id),
                student.gender,
                student.email,
                student.phone,
                org_scope["school_code"],
                org_scope["school_name"],
                org_scope["college"],
                org_scope["department"],
                academic_status,
                synced_at if academic_status != STUDENT_STATUS_ACTIVE else None,
                student.school_status if academic_status != STUDENT_STATUS_ACTIVE else "",
                ACADEMIC_ROSTER_SOURCE,
                _normalize_space(student.raw_json.get("XH_ID") or student.student_number),
                student.class_code,
                student.class_name,
                student.college,
                student.grade,
                student.major,
                student.school_status,
                student_flags,
                synced_at,
                message,
                metadata,
            ),
        )
        stats["students_created"] += 1
        return student_id

    if int(existing["current_teacher_id"]) != int(teacher_id):
        if int(existing["class_id"]) == int(class_id):
            stats["students_reused"] += 1
            return int(existing["id"])
        warnings.append(f"学生“{student.name} / {student.student_number}”已属于其他班级，已跳过自动转班并保留原数据。")
        stats["student_conflicts"] += 1
        return None

    next_email = _contact_value_for_update(
        existing["email"],
        student.email,
        existing_source=str(existing["academic_source"] or ""),
        stats=stats,
    )
    next_phone = _contact_value_for_update(
        existing["phone"],
        student.phone,
        existing_source=str(existing["academic_source"] or ""),
        stats=stats,
    )
    moved = int(existing["class_id"]) != int(class_id)
    from .student_lifecycle_service import normalize_student_enrollment_status
    authority_changed = (academic_status != STUDENT_STATUS_ACTIVE
        or normalize_student_enrollment_status(existing["enrollment_status"]) != academic_status
        or moved
        or any(not _normalize_space(existing[key]) and _normalize_space(org_scope[key])
               for key in ("school_code", "college", "department")))
    if authority_changed and int(existing["id"]) not in prepared_authority_ids:
        from fastapi import HTTPException
        raise HTTPException(409, "学生身份或学籍在同步准备后发生变化，请重新核对名单后同步。")
    if moved:
        stats["students_moved"] += 1
    else:
        stats["students_updated"] += 1

    conn.execute(
        """
        UPDATE students
        SET class_id = ?,
            name = ?,
            gender = CASE WHEN ? != '' THEN ? ELSE gender END,
            email = ?,
            phone = ?,
            school_code = CASE WHEN TRIM(COALESCE(school_code, '')) = '' THEN ? ELSE school_code END,
            school_name = CASE WHEN TRIM(COALESCE(school_name, '')) = '' THEN ? ELSE school_name END,
            college = CASE WHEN TRIM(COALESCE(college, '')) = '' THEN ? ELSE college END,
            department = CASE WHEN TRIM(COALESCE(department, '')) = '' THEN ? ELSE department END,
            enrollment_status = ?,
            enrollment_status_updated_at = CASE
                WHEN COALESCE(enrollment_status, 'active') != ? THEN ?
                ELSE enrollment_status_updated_at
            END,
            enrollment_note = CASE WHEN ? != 'active' THEN ? ELSE enrollment_note END,
            academic_source = ?,
            academic_student_id = ?,
            academic_class_code = ?,
            academic_class_name = ?,
            academic_college = ?,
            academic_grade = ?,
            academic_major = ?,
            academic_school_status = ?,
            academic_student_flags = ?,
            academic_sync_at = ?,
            academic_sync_message = ?,
            academic_metadata_json = ?
        WHERE id = ?
        """,
        (
            int(class_id),
            student.name,
            student.gender,
            student.gender,
            next_email,
            next_phone,
            org_scope["school_code"],
            org_scope["school_name"],
            org_scope["college"],
            org_scope["department"],
            academic_status,
            academic_status,
            synced_at,
            academic_status,
            student.school_status,
            ACADEMIC_ROSTER_SOURCE,
            _normalize_space(student.raw_json.get("XH_ID") or student.student_number),
            student.class_code,
            student.class_name,
            student.college,
            student.grade,
            student.major,
            student.school_status,
            student_flags,
            synced_at,
            message,
            metadata,
            int(existing["id"]),
        ),
    )
    if authority_changed:
        from .account_credentials_service import actor_authority_changed
        actor_authority_changed(conn, role="student", user_id=int(existing["id"]),
                                reason="academic_roster_authority_changed", invalidate_sessions=True)
    return int(existing["id"])


def _upsert_roster_item(
    conn,
    *,
    teacher_id: int,
    semester: dict[str, Any],
    roster: AcademicTeachingClassRoster,
    course_id: int | None,
    synced_at: str,
    source_url: str,
) -> int:
    sql = """
        INSERT INTO teacher_academic_roster_sync_items (
            teacher_id, semester_id, course_id, school_code,
            academic_year, academic_year_name, academic_term, academic_term_name,
            course_code, course_name, teaching_class_id, teaching_class_name,
            class_composition, college, teacher_name, schedule_text, location_text,
            declared_student_count, selected_student_count, raw_json, source_url,
            synced_at, updated_at
        )
        VALUES (?, ?, ?, 'gxufl', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT (teacher_id, school_code, academic_year, academic_term, teaching_class_id)
        DO UPDATE SET
            semester_id = excluded.semester_id,
            course_id = excluded.course_id,
            academic_year_name = excluded.academic_year_name,
            academic_term_name = excluded.academic_term_name,
            course_code = excluded.course_code,
            course_name = excluded.course_name,
            teaching_class_name = excluded.teaching_class_name,
            class_composition = excluded.class_composition,
            college = excluded.college,
            teacher_name = excluded.teacher_name,
            schedule_text = excluded.schedule_text,
            location_text = excluded.location_text,
            declared_student_count = excluded.declared_student_count,
            selected_student_count = excluded.selected_student_count,
            raw_json = excluded.raw_json,
            source_url = excluded.source_url,
            synced_at = excluded.synced_at,
            updated_at = excluded.updated_at
        """
    params = (
        int(teacher_id),
        int(semester["id"]),
        course_id,
        roster.academic_year,
        roster.academic_year_name,
        roster.academic_term,
        roster.academic_term_name,
        roster.course_code,
        roster.course_name,
        roster.teaching_class_id,
        roster.teaching_class_name,
        roster.class_composition,
        roster.college,
        roster.teacher_name,
        roster.schedule_text,
        roster.location_text,
        roster.declared_student_count,
        roster.selected_student_count,
        _json_dumps(roster.raw_json),
        source_url,
        synced_at,
        synced_at,
    )
    if get_configured_db_engine() == "postgres":
        row = conn.execute(f"{sql} RETURNING id", params).fetchone()
        return int(row["id"]) if row else 0

    conn.execute(sql, params)
    row = conn.execute(
        """
        SELECT id
        FROM teacher_academic_roster_sync_items
        WHERE teacher_id = ?
          AND school_code = 'gxufl'
          AND academic_year = ?
          AND academic_term = ?
          AND teaching_class_id = ?
        LIMIT 1
        """,
        (int(teacher_id), roster.academic_year, roster.academic_term, roster.teaching_class_id),
    ).fetchone()
    return int(row["id"]) if row else 0


def _upsert_membership(
    conn,
    *,
    teacher_id: int,
    semester: dict[str, Any],
    sync_item_id: int,
    class_id: int,
    student_id: int,
    roster: AcademicTeachingClassRoster,
    student: AcademicRosterStudent,
    synced_at: str,
    source_url: str,
) -> None:
    conn.execute(
        """
        INSERT INTO teacher_academic_roster_memberships (
            teacher_id, semester_id, sync_item_id, class_id, student_id, school_code,
            academic_year, academic_term, course_code, course_name,
            teaching_class_id, teaching_class_name, admin_class_code, admin_class_name,
            student_number, student_name, school_status, raw_json, source_url,
            synced_at, updated_at
        )
        VALUES (?, ?, ?, ?, ?, 'gxufl', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT (teacher_id, school_code, academic_year, academic_term, teaching_class_id, student_number)
        DO UPDATE SET
            semester_id = excluded.semester_id,
            sync_item_id = excluded.sync_item_id,
            class_id = excluded.class_id,
            student_id = excluded.student_id,
            course_code = excluded.course_code,
            course_name = excluded.course_name,
            teaching_class_name = excluded.teaching_class_name,
            admin_class_code = excluded.admin_class_code,
            admin_class_name = excluded.admin_class_name,
            student_name = excluded.student_name,
            school_status = excluded.school_status,
            raw_json = excluded.raw_json,
            source_url = excluded.source_url,
            synced_at = excluded.synced_at,
            updated_at = excluded.updated_at
        """,
        (
            int(teacher_id),
            int(semester["id"]),
            int(sync_item_id),
            int(class_id),
            int(student_id),
            roster.academic_year,
            roster.academic_term,
            roster.course_code,
            roster.course_name,
            roster.teaching_class_id,
            roster.teaching_class_name,
            student.class_code,
            student.class_name,
            student.student_number,
            student.name,
            student.school_status,
            _json_dumps(student.raw_json),
            source_url,
            synced_at,
            synced_at,
        ),
    )


def summarize_empty_teaching_classes(
    rosters: list[AcademicTeachingClassRoster],
) -> list[dict[str, Any]]:
    """List teaching classes whose academic student roster came back empty.

    This is expected early in a semester: the timetable already carries the
    class composition (JXBZC) and a head count, but the selection module has
    not generated per-student rows yet, so every roster query returns zero.
    """
    return [
        {
            "course_name": roster.course_name,
            "teaching_class_name": roster.teaching_class_name,
            "class_composition": roster.class_composition,
            "selected_student_count": roster.selected_student_count,
        }
        for roster in rosters
        if not roster.students
    ]


def build_empty_roster_warnings(empty_teaching_classes: list[dict[str, Any]]) -> list[str]:
    warnings: list[str] = []
    for empty in empty_teaching_classes:
        label = empty.get("teaching_class_name") or empty.get("course_name") or "未命名教学班"
        composition = empty.get("class_composition") or "对应班级"
        warnings.append(
            f"教学班「{label}」在教务系统中暂无学生名单（选课人数为 0，学期初教务处通常还没生成选课名单）。"
            f"系统已按教学班组成保留「{composition}」空班级；待教务名单生成后重新执行“教务同步”即可自动补齐学生，"
            "也可先用“名单模板”手动导入。"
        )
    return warnings


def _mark_stale_students(
    conn,
    *,
    teacher_id: int,
    semester_id: int,
    class_ids: set[int],
    synced_at: str,
) -> int:
    if not class_ids:
        return 0
    placeholders = ",".join("?" for _ in class_ids)
    cursor = conn.execute(
        f"""
        UPDATE students
        SET academic_sync_message = '本次教务名单同步未再次出现，请人工复核是否退选、转班或不属于当前任课名单。'
        WHERE class_id IN ({placeholders})
          AND academic_source = ?
          AND EXISTS (
                SELECT 1
                FROM teacher_academic_roster_memberships previous_membership
                WHERE previous_membership.student_id = students.id
                  AND previous_membership.teacher_id = ?
                  AND previous_membership.semester_id = ?
                  AND previous_membership.synced_at < ?
          )
          AND NOT EXISTS (
                SELECT 1
                FROM teacher_academic_roster_memberships current_membership
                WHERE current_membership.student_id = students.id
                  AND current_membership.teacher_id = ?
                  AND current_membership.semester_id = ?
                  AND current_membership.synced_at >= ?
          )
        """,
        [
            *sorted(class_ids),
            ACADEMIC_ROSTER_SOURCE,
            int(teacher_id),
            int(semester_id),
            synced_at,
            int(teacher_id),
            int(semester_id),
            synced_at,
        ],
    )
    return int(cursor.rowcount or 0)


def _persist_rosters(
    conn,
    *,
    teacher_id: int,
    semester: dict[str, Any],
    rosters: list[AcademicTeachingClassRoster],
    source_summary: list[dict[str, Any]],
    synced_at: str,
    reconciliation: dict[str, Any] | None = None,
    course_identity_map: dict[str, int] | None = None,
    prepared_authority_ids: frozenset[int],
) -> dict[str, Any]:
    # Serialize publication with an explicit account removal. An older school
    # response must never re-register a student immediately after deletion.
    from .attendance_withdrawal_service import lock_school_roster
    lock_school_roster(conn)
    stats = {
        "classes_created": 0,
        "classes_updated": 0,
        "classes_reused": 0,
        "class_conflicts": 0,
        "students_created": 0,
        "students_updated": 0,
        "students_reused": 0,
        "students_moved": 0,
        "student_conflicts": 0,
        "contact_conflicts": 0,
        "memberships_upserted": 0,
        "stale_students": 0,
    }
    warnings: list[str] = []
    touched_class_ids: set[int] = set()
    class_cache: dict[str, int | None] = {}
    student_cache: dict[str, int | None] = {}
    student_class_cache: dict[str, int] = {}
    course_count = len({roster.course_code or roster.course_name for roster in rosters if roster.course_code or roster.course_name})
    roster_results: list[dict[str, Any]] = []
    reconciliation = reconciliation or {}
    class_decisions = reconciliation.get("class_decisions") or {}
    course_identity_map = course_identity_map or {}

    rosters_by_class_name: dict[str, list[AcademicTeachingClassRoster]] = {}
    for roster in rosters:
        for class_name in _class_names_from_composition(roster.class_composition):
            rosters_by_class_name.setdefault(class_name, []).append(roster)
        for student in roster.students:
            rosters_by_class_name.setdefault(student.class_name, []).append(roster)

    # Create/reuse every administrative class declared by JXBZC, including a
    # valid empty teaching class whose student list currently has no rows.
    for class_name, related_rosters in rosters_by_class_name.items():
        sample_student = next(
            (
                student
                for related_roster in related_rosters
                for student in related_roster.students
                if student.class_name == class_name
            ),
            None,
        )
        has_roster_students = sample_student is not None
        if sample_student is None:
            sample_roster = related_rosters[0]
            sample_student = AcademicRosterStudent(
                student_number="",
                name="",
                class_name=class_name,
                college=sample_roster.college,
            )
        class_id = _upsert_class(
            conn,
            teacher_id=teacher_id,
            student=sample_student,
            rosters=related_rosters,
            synced_at=synced_at,
            stats=stats,
            warnings=warnings,
            decision=dict(class_decisions.get(class_name) or {}),
            empty_roster=not has_roster_students,
        )
        class_cache[class_name] = class_id
        if class_id:
            touched_class_ids.add(int(class_id))

    for roster in rosters:
        course_id = (
            course_identity_map.get(f"code:{roster.course_code.casefold()}")
            or course_identity_map.get(f"internal:{roster.course_internal_id.casefold()}")
            or course_identity_map.get(f"name:{roster.course_name.casefold()}")
            or _find_course_id(conn, teacher_id, roster)
        )
        source_url = str(source_summary[-1].get("path") if source_summary else ZF_TEACHING_CLASS_STUDENT_LIST_PATH)
        sync_item_id = _upsert_roster_item(
            conn,
            teacher_id=teacher_id,
            semester=semester,
            roster=roster,
            course_id=course_id,
            synced_at=synced_at,
            source_url=source_url,
        )
        roster_class_ids: set[int] = set()
        imported_count = 0
        for student in roster.students:
            if student.class_name not in class_cache:
                class_id = _upsert_class(
                    conn,
                    teacher_id=teacher_id,
                    student=student,
                    rosters=rosters_by_class_name.get(student.class_name, [roster]),
                    synced_at=synced_at,
                    stats=stats,
                    warnings=warnings,
                    decision=dict(class_decisions.get(student.class_name) or {}),
                )
                class_cache[student.class_name] = class_id
            else:
                class_id = class_cache[student.class_name]
            if not class_id:
                continue
            touched_class_ids.add(int(class_id))
            roster_class_ids.add(int(class_id))
            cached_student_id = student_cache.get(student.student_number)
            cached_class_id = student_class_cache.get(student.student_number)
            if cached_student_id is not None and cached_class_id == int(class_id):
                student_id = cached_student_id
            else:
                student_id = _upsert_student(
                    conn,
                    teacher_id=teacher_id,
                    class_id=int(class_id),
                    student=student,
                    roster=roster,
                    synced_at=synced_at,
                    stats=stats,
                    warnings=warnings,
                    prepared_authority_ids=prepared_authority_ids,
                )
                student_cache[student.student_number] = student_id
                if student_id:
                    student_class_cache[student.student_number] = int(class_id)
            if not student_id:
                continue
            _upsert_membership(
                conn,
                teacher_id=teacher_id,
                semester=semester,
                sync_item_id=sync_item_id,
                class_id=int(class_id),
                student_id=int(student_id),
                roster=roster,
                student=student,
                synced_at=synced_at,
                source_url=source_url,
            )
            stats["memberships_upserted"] += 1
            imported_count += 1

        unique_class_id = next(iter(roster_class_ids)) if len(roster_class_ids) == 1 else None
        conn.execute(
            """
            UPDATE teacher_academic_roster_sync_items
            SET class_id = ?,
                imported_student_count = ?,
                updated_at = ?
            WHERE id = ?
            """,
            (unique_class_id, imported_count, synced_at, int(sync_item_id)),
        )
        roster_results.append(
            {
                "course_name": roster.course_name,
                "teaching_class_name": roster.teaching_class_name,
                "class_composition": roster.class_composition,
                "declared_student_count": roster.declared_student_count,
                "imported_student_count": imported_count,
                "class_count": len(roster_class_ids),
            }
        )

    empty_teaching_classes = summarize_empty_teaching_classes(rosters)
    warnings.extend(build_empty_roster_warnings(empty_teaching_classes))

    stats["stale_students"] = _mark_stale_students(
        conn,
        teacher_id=teacher_id,
        semester_id=int(semester["id"]),
        class_ids=touched_class_ids,
        synced_at=synced_at,
    )
    mapping_result = refresh_teaching_class_mappings_from_roster(
        conn,
        teacher_id=int(teacher_id),
        semester_id=int(semester["id"]),
        synced_at=synced_at,
    )
    if stats["contact_conflicts"]:
        warnings.append("部分学生联系方式与本地人工维护值不同，系统保留了本地值，并把教务原始值写入元数据以便复核。")
    if stats["stale_students"]:
        warnings.append(f"{stats['stale_students']} 名既有教务同步学生本次未在名单中出现，系统已标记复核但未自动删除。")

    return {
        **stats,
        "course_count": course_count,
        "teaching_class_count": len(rosters),
        "roster_student_count": sum(len(roster.students) for roster in rosters),
        "touched_class_count": len(touched_class_ids),
        "empty_teaching_class_count": len(empty_teaching_classes),
        "empty_teaching_classes": empty_teaching_classes,
        "class_mapping_count": int(mapping_result.get("mapping_count") or 0),
        "class_ids_by_name": {name: int(class_id) for name, class_id in class_cache.items() if class_id},
        "rosters": roster_results,
        "warnings": warnings,
    }


async def _fetch_all_rosters(
    client: httpx.AsyncClient,
    semester: dict[str, Any],
) -> tuple[list[AcademicTeachingClassRoster], list[dict[str, Any]]]:
    sources: list[dict[str, Any]] = []
    rosters, term_params = await _fetch_teaching_classes(client, semester, sources)
    if not rosters:
        return [], sources
    for roster in rosters:
        if term_params:
            roster.academic_year = roster.academic_year or term_params.get("xnm", "")
            roster.academic_term = roster.academic_term or term_params.get("xqm", "")
        roster.students = await _fetch_roster_students(client, roster, sources)
    return rosters, sources


async def _sync_current_teacher_rosters_without_reconciliation(
    teacher_id: int,
    semester_id: int | None = None,
) -> dict[str, Any]:
    """Build the ZFSoft jqGrid form while keeping business filters in ``extra``."""
    with get_db_connection() as conn:
        access_payload = load_teacher_academic_access_method(conn, teacher_id, school_code="gxufl")
        teacher_scope = load_teacher_org_scope(conn, teacher_id)
        semester = (
            _load_semester_by_id(conn, teacher_id, int(semester_id))
            if semester_id is not None
            else _load_current_semester(conn, teacher_id, china_now().date())
        )

    if not access_payload:
        return {
            "status": "missing_credential",
            "message": "请先在系统设置中配置并验证教务系统账号，再同步班级与学生名单。",
        }

    if semester_id is not None and not semester:
        return {
            "status": "invalid_semester",
            "message": "所选学年学期不存在、已被删除，或不属于当前学校。请刷新页面后重新选择。",
        }

    if not semester:
        semester_result = await prepare_current_semester_from_academic_system(teacher_id)
        if semester_result.get("status") != "success":
            return {
                "status": "no_current_semester",
                "message": semester_result.get("message") or "未能从教务系统识别当前学期，暂不能同步班级名单。",
                "source_summary": semester_result.get("source_summary") or [],
            }
        with get_db_connection() as conn:
            semester = _load_semester_by_id(conn, teacher_id, int(semester_result["semester_id"]))

    if not semester:
        return {
            "status": "no_current_semester",
            "message": "请先新建或从教务系统同步当前学期，再同步班级与学生名单。",
        }

    try:
        async with open_authenticated_academic_client(access_payload) as (client, profile, login_result):
            rosters, source_summary = await _fetch_all_rosters(client, semester)
            identity_warnings: list[str] = []
            if rosters:
                identity_sources, identity_warnings = await enrich_rosters_with_authoritative_course_data(
                    client,
                    semester,
                    rosters,
                    teacher_department=str(teacher_scope.get("department") or ""),
                )
                source_summary.extend(identity_sources)
    except (ValueError, httpx.HTTPError) as exc:
        return {
            "status": "academic_login_failed",
            "message": f"教务系统登录或学生名单访问失败：{str(exc)[:180]}",
        }

    if not rosters:
        return {
            "status": "no_rosters",
            "message": "已登录教务系统，但没有查询到当前学期的教学班与学生名单。",
            "semester_id": int(semester["id"]),
            "semester_name": str(semester.get("name") or ""),
            "source_summary": source_summary,
        }

    course_source_url = ZF_TEACHING_CLASS_LIST_PATH
    schedule_items = build_schedule_items_from_teaching_class_rosters(
        rosters,
        source_url=course_source_url,
    )
    ai_enrichment, ai_enrichment_summary = await infer_missing_course_metadata_with_ai(schedule_items)
    synced_at = _now_iso()
    with get_db_connection() as conn:
        try:
            prepared_authority_ids = _prepare_roster_authority_transitions(conn, teacher_id=teacher_id, rosters=rosters)
            course_result = _upsert_courses_and_schedule_items(
                conn,
                teacher_id=teacher_id,
                semester=semester,
                items=schedule_items,
                source_summary=source_summary,
                ai_enrichment=ai_enrichment,
                ai_enrichment_summary=ai_enrichment_summary,
            )
            roster_result = _persist_rosters(
                conn,
                teacher_id=teacher_id,
                semester=semester,
                rosters=rosters,
                source_summary=source_summary,
                synced_at=synced_at,
                prepared_authority_ids=prepared_authority_ids,
            )
            conn.commit()
        except Exception:
            conn.rollback()
            raise

    warnings = list(
        dict.fromkeys(
            [
                *identity_warnings,
                *(course_result.get("warnings") or []),
                *(roster_result.get("warnings") or []),
            ]
        )
    )
    term_params = zf_term_params_from_semester(semester) or {}
    semester_identity = identity_from_semester_record(semester)
    return {
        "status": "success",
        "message": (
            f"已从教务系统同步 {course_result['course_count']} 门课程、{roster_result['teaching_class_count']} 个教学班、"
            f"{roster_result['touched_class_count']} 个本平台班级、{roster_result['roster_student_count']} 条学生名单关系。"
            f"已更新 {roster_result['class_mapping_count']} 条教学班名称转换关系。"
            "课程、班级和学生已一次性合并，本地名单与人工联系方式均未自动删除。"
        ),
        "semester_id": int(semester["id"]),
        "semester_name": str(semester.get("name") or ""),
        "academic_year": f"{term_params.get('xnm', '')}-{int(term_params.get('xnm') or 0) + 1}" if term_params.get("xnm") else "",
        "academic_term": int(semester_identity.term) if semester_identity else 0,
        "xnm": term_params.get("xnm", ""),
        "xqm": term_params.get("xqm", ""),
        "synced_at": synced_at,
        "created_count": course_result["created_count"],
        "updated_count": course_result["updated_count"],
        "courses_created": course_result["created_count"],
        "courses_updated": course_result["updated_count"],
        "course_count": course_result["course_count"],
        "schedule_item_count": course_result["schedule_item_count"],
        "occurrence_count": course_result.get("occurrence_count") or 0,
        "offering_update_count": course_result.get("offering_update_count") or 0,
        "courses": course_result["courses"],
        "unresolved_course_fields": course_result.get("unresolved_course_fields") or [],
        "ai_enrichment": course_result.get("ai_enrichment") or ai_enrichment_summary,
        "classes_created": roster_result["classes_created"],
        "classes_updated": roster_result["classes_updated"],
        "classes_reused": roster_result.get("classes_reused") or 0,
        "students_created": roster_result["students_created"],
        "students_updated": roster_result["students_updated"],
        "students_reused": roster_result.get("students_reused") or 0,
        "students_moved": roster_result["students_moved"],
        "memberships_upserted": roster_result["memberships_upserted"],
        "teaching_class_count": roster_result["teaching_class_count"],
        "roster_student_count": roster_result["roster_student_count"],
        "touched_class_count": roster_result["touched_class_count"],
        "empty_teaching_class_count": roster_result.get("empty_teaching_class_count") or 0,
        "empty_teaching_classes": roster_result.get("empty_teaching_classes") or [],
        "class_mapping_count": roster_result["class_mapping_count"],
        "class_conflicts": roster_result["class_conflicts"],
        "student_conflicts": roster_result["student_conflicts"],
        "contact_conflicts": roster_result["contact_conflicts"],
        "stale_students": roster_result["stale_students"],
        "rosters": roster_result["rosters"],
        "warnings": warnings,
        "follow_up_items": [*warnings[:3], *FOLLOW_UP_ITEMS],
        "remaining_setup": ["选择教材", "复核教务接口未提供且无法可靠推断的空白字段"],
        "source_contract": {
            "course_name_field": "KCMC",
            "teaching_class_alias_field": "JXBMC",
            "class_name_field": "JXBZC",
            "teaching_class_list_path": ZF_TEACHING_CLASS_LIST_PATH,
            "student_roster_path": ZF_TEACHING_CLASS_STUDENT_LIST_PATH,
            "parameter_roles": ACADEMIC_QUERY_PARAMETER_CONTRACT,
        },
        "source_summary": source_summary,
    }


async def sync_current_teacher_rosters_from_academic_system(
    teacher_id: int,
    semester_id: int | None = None,
) -> dict[str, Any]:
    """Synchronize safely, pausing whenever a mutable identity could affect a classroom.

    The explicit preview/apply API uses the same reconciliation service.  This
    wrapper also protects background and legacy callers: conflict-free imports
    still complete automatically, while identity or linked-session changes are
    staged for teacher review instead of silently creating parallel resources.
    """
    if semester_id is None:
        with get_db_connection() as conn:
            semester = _load_current_semester(conn, teacher_id, china_now().date())
        if not semester:
            return await _sync_current_teacher_rosters_without_reconciliation(teacher_id, semester_id=None)
        semester_id = int(semester["id"])
    from .academic_sync_reconciliation_service import run_protected_teacher_academic_sync

    return await run_protected_teacher_academic_sync(int(teacher_id), int(semester_id))
