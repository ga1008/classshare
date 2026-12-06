"""管理中心 · 资源库域页面路由（由 manage_pages.py 按域拆出，函数体未改）。"""
from .common import *
from collections import Counter
from datetime import timedelta
from ...db.connection import get_configured_db_engine
from ...dependencies import require_teacher_domain
from ...services.academic_service import serialize_semester_options
from ...services.ai_usage_budget_service import build_ai_usage_dashboard
from ...services.offering_hub_service import build_offering_hub_context
from ...services.profile_service import build_profile_page_context
from .manage_pages_shared import _table_has_column, _password_reset_login_summary_sql, _academic_event_label


router = APIRouter()
_LIBRARY_PAGE_SIZE = 12


def _course_page(courses, *, page=1, query="", status="all", group="none"):
    term = query.strip().lower()
    matched = []
    for course in courses:
        if term and term not in course["search_blob"]:
            continue
        if (status == "active" and not course["is_in_use"]) or (status == "idle" and course["is_in_use"]):
            continue
        if status == "complete" and course["coverage_status"] != "complete":
            continue
        if status == "pending" and course["coverage_status"] == "complete":
            continue
        matched.append(course)
    group_counts = {}
    if group in {"department", "semester"}:
        prefix = "department" if group == "department" else "created_semester"
        matched.sort(key=lambda course: (course[f"{prefix}_group_order"], course[f"{prefix}_group_label"]))
        group_counts = dict(Counter(course[f"{prefix}_group_key"] for course in matched))
    pages = max(1, (len(matched) + _LIBRARY_PAGE_SIZE - 1) // _LIBRARY_PAGE_SIZE)
    page = max(1, min(page, pages))
    start = (page - 1) * _LIBRARY_PAGE_SIZE
    return matched[start:start + _LIBRARY_PAGE_SIZE], {
        "page": page, "pages": pages, "matched": len(matched), "total": len(courses), "groups": group_counts,
    }



@router.get("/manage/library/courses", response_class=HTMLResponse)
def get_manage_courses_page(request: Request, user: dict = Depends(get_current_teacher)):
    """显示课程管理页面 (列表和新建)"""
    with get_db_connection() as conn:
        access = TeacherLibraryAccess(conn, int(user["id"]))
        my_courses = _load_teacher_course_rows(conn, access.teacher_id, access=access, library=True)
        semesters = load_teacher_semester_rows(conn, access.teacher_id, include_calendar_days=False)
        _decorate_course_grouping_context(my_courses, semesters)
        textbooks = [serialize_textbook_row(row) for row in
                     _load_teacher_textbook_rows(conn, access.teacher_id, access=access, view="picker")]
        textbook_options = [{"value": str(book["id"]), "label": f"{book['title']} · {book['author_display']}"} for book in textbooks]
        semester_options = serialize_semester_options(semesters)

    course_page, pagination = _course_page(my_courses)
    course_stats = {
        "course_count": len(my_courses),
        "active_course_count": sum(1 for item in my_courses if item.get("is_in_use")),
        "academic_synced_course_count": sum(1 for item in my_courses if item.get("academic_is_synced")),
        "lesson_count": sum(int(item.get("lesson_count") or 0) for item in my_courses),
        "total_hours": sum(int(item.get("total_hours") or 0) for item in my_courses),
    }

    return templates.TemplateResponse(
        request,
        "manage/courses.html",
        _build_manage_template_context(
            request,
            user,
            page_title="课程管理",
            active_page="courses",
            teacher_is_super_admin=access.is_super_admin,
            extra={
                "my_courses": my_courses,
                "courses_json": [{key: course[key] for key in ("id", "name", "total_hours", "can_manage")}
                                 for course in my_courses],
                "course_page": course_page, "course_pages": pagination["pages"],
                "textbook_options": textbook_options,
                "course_stats": course_stats,
                "academic_sync_semesters": build_academic_sync_semester_options(semester_options),
                "academic_sync_default_semester_id": choose_default_semester_id(semester_options),
                "department_options": collect_department_options(
                    (item.get("department") for item in my_courses),
                ),
            },
        ),
    )


@router.get("/manage/library/courses/list", response_class=JSONResponse, include_in_schema=False)
def get_course_library_list(request: Request, page: int = 1, q: str = "", status: str = "all", group: str = "none",
                            user: dict = Depends(get_current_teacher)):
    teacher_id = int(user["id"])
    with get_db_connection() as conn:
        courses = _load_teacher_course_rows(conn, teacher_id, library=True, search=bool(q.strip()))
        if group == "semester":
            _decorate_course_grouping_context(courses, load_teacher_semester_rows(conn, teacher_id, include_calendar_days=False))
        else:
            _decorate_course_grouping_context(courses, [])
    cards, pagination = _course_page(courses, page=page, query=q, status=status, group=group)
    html = templates.get_template("partials/course_library_cards.html").render(request=request, course_page=cards)
    return JSONResponse({**pagination, "html": html}, headers={"Cache-Control": "private, no-store"})


@router.get("/manage/library/textbooks", response_class=HTMLResponse)
def get_manage_textbooks_page(request: Request, user: dict = Depends(get_current_teacher)):
    with get_db_connection() as conn:
        access = TeacherLibraryAccess(conn, int(user["id"]))
        textbooks = [
            serialize_textbook_row(row)
            for row in _load_teacher_textbook_rows(conn, access.teacher_id, access=access, view="preview")
        ]
        for item in textbooks:
            item["is_owned"] = int(item.get("teacher_id") or 0) == int(user["id"])
            item["can_manage"] = item["is_owned"] or access.is_super_admin
            item["owner_teacher_name"] = str(item.get("owner_teacher_name") or "").strip()

    return templates.TemplateResponse(
        request,
        "manage/textbooks.html",
        _build_manage_template_context(
            request,
            user,
            page_title="教材管理",
            active_page="textbooks",
            teacher_is_super_admin=access.is_super_admin,
            extra={
                "textbooks": textbooks,
                "publisher_distribution": [
                    {"label": key, "value": count} for key, count in
                    Counter(book["publisher"] for book in textbooks if book["publisher"]).items()
                ],
                "textbooks_json": [{key: book[key] for key in (
                    "id", "title", "authors", "author_display", "tags", "publisher", "publication_year", "publication_date",
                    "has_attachment", "attachment_name", "attachment_size", "updated_at", "can_manage",
                    "introduction_preview", "catalog_preview",
                )} for book in textbooks],
            },
        ),
    )

@router.get("/manage/library/textbooks/search", response_class=JSONResponse, include_in_schema=False)
def search_textbook_library(q: str, user: dict = Depends(get_current_teacher)):
    term = q.strip().lower()
    with get_db_connection() as conn:
        rows = _load_teacher_textbook_rows(conn, int(user["id"]), view="picker")
        by_id = {row["id"]: dict(row) for row in rows}
        ids = list(by_id)
        matches = []
        for start in range(0, len(ids), 100):
            batch = ids[start:start + 100]
            placeholders = ",".join("?" for _ in batch)
            for row in conn.execute(f"SELECT id, introduction, catalog_text FROM textbooks WHERE id IN ({placeholders})", batch):
                book = serialize_textbook_row({**by_id[row["id"]], **dict(row)})
                if term in book["search_blob"]:
                    matches.append(book["id"])
    return JSONResponse({"ids": matches}, headers={"Cache-Control": "private, no-store"})
