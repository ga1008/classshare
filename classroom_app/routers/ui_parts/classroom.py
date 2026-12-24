from .common import *
from ... import config as classroom_feature_flags
from ...services.classecho_identity import in_cohort, permitted as ce_permitted
from ...services.classecho_companion import available as companion_enabled, browser_channel
from ...services.classecho_surface import page_binding
from ...services.classecho_pilot import lesson_enabled
from ...services.classecho_actions import available as companion_actions
from ...services.classecho_learning import available as companion_learning
from ...services.classecho_identity import enabled as classecho_enabled
from ...services.score_projection_service import load_submission_score_facts
from ...services.offering_membership_service import student_belongs_to_offering
from ...services.ordinary_grade_record_service import ordinary_grade_assignment_kind_info
from ...services.resource_access_service import student_readable_classroom_assignments
from ...services.user_ui_preferences_service import resolve_user_ui_preferences
from ...services.session_learning_materials_service import attach_learning_material_counts
from ...services.session_knowledge_tree_service import attach_session_knowledge_progress


router = APIRouter()


@router.get("/api/classrooms/{class_offering_id}/member-panels/{panel_key}", response_class=HTMLResponse)
def classroom_member_panel(request: Request, class_offering_id: int, panel_key: str,
                           user: dict = Depends(get_current_user)):
    from ...services.resource_access_service import ensure_classroom_access
    from ...services.learning_progress_service import get_class_cultivation_weight_settings
    from ...services.cultivation_alert_service import build_class_cultivation_alert_context
    if user.get("role") != "teacher":
        raise HTTPException(403, "仅教师可查看成员工作区")
    if not classroom_feature_flags.CLASSROOM_MEMBERS_WORKSPACE_ENABLED:
        raise HTTPException(503, "成员工作区暂时停用，请稍后重试。")
    if panel_key not in {"overview", "alerts", "settings", "exams"}:
        raise HTTPException(404, "成员页签不存在")
    with get_db_connection() as conn:
        classroom = dict(ensure_classroom_access(conn, class_offering_id, user))
        context = {"request": request, "classroom": classroom, "user_info": user}
        if panel_key == "overview":
            context["lo"] = build_class_learning_overview(conn, class_offering_id)
        elif panel_key == "alerts":
            context["lo"] = {"alert_summary": build_class_cultivation_alert_context(conn, class_offering_id)}
        elif panel_key == "settings":
            context["weight_settings"] = get_class_cultivation_weight_settings(conn, class_offering_id)
    return templates.TemplateResponse(request, f"partials/classroom_members/{panel_key}.html", context,
                                      headers={"Cache-Control": "private, no-store"})


@router.get("/classroom/{class_offering_id}", response_class=HTMLResponse)
def classroom_main(
    request: Request,
    class_offering_id: int,
    background_tasks: BackgroundTasks,
    user: dict = Depends(get_current_user),
):
    """V4.0: 替换旧的 /app，这是特定班级课堂的主界面"""
    student_security_summary = None
    classroom_page = None
    teacher_daily_sync_task_id = None
    with get_db_connection() as conn:
        offering = conn.execute(
            """SELECT o.*,
                      COALESCE(s.name, o.semester) as semester_display,
                      c.name as course_name,
                      c.description as course_description,
                      c.credits as course_credits,
                      cl.name as class_name,
                      cl.description as class_description,
                      t.name as teacher_name,
                      tb.title as textbook_title,
                      (
                          SELECT COUNT(*)
                          FROM students s
                          WHERE (s.class_id = o.class_id
                                 OR EXISTS (SELECT 1 FROM class_offering_class_links cocl_m
                                            WHERE cocl_m.offering_id = o.id
                                              AND cocl_m.class_id = s.class_id))
                            AND COALESCE(s.enrollment_status, 'active') = 'active'
                      ) as class_student_count
               FROM class_offerings o
                        JOIN courses c ON o.course_id = c.id
                        JOIN classes cl ON o.class_id = cl.id
                        JOIN teachers t ON o.teacher_id = t.id
                        LEFT JOIN academic_semesters s ON s.id = o.semester_id
                        LEFT JOIN textbooks tb ON tb.id = o.textbook_id
               WHERE o.id = ?""",
            (class_offering_id,)
        ).fetchone()

        if not offering: raise HTTPException(404, "未找到此课堂")

        offering_data = dict(offering)
        combined_display_name = str(offering_data.get("combined_class_names") or "").strip()
        if combined_display_name:
            offering_data["primary_class_name"] = offering_data.get("class_name")
            offering_data["class_name"] = combined_display_name
        offering_data["semester"] = offering_data.get("semester_display") or offering_data.get("semester")
        offering_data = attach_home_learning_material_briefs(
            conn,
            [offering_data],
            teacher_id=int(offering_data["teacher_id"]),
            markdown_only=True,
        )[0]
        course_id = offering_data['course_id']

        if user['role'] == 'student':
            student_class = conn.execute(
                """
                SELECT class_id, COALESCE(enrollment_status, 'active') AS enrollment_status
                FROM students
                WHERE id = ?
                """,
                (user['id'],),
            ).fetchone()
            if (
                not student_class
                or not student_belongs_to_offering(
                    conn,
                    student_class_id=int(student_class['class_id'] or 0),
                    offering=offering_data,
                )
                or normalize_student_enrollment_status(student_class["enrollment_status"]) != STUDENT_STATUS_ACTIVE
            ):
                raise HTTPException(403, "您未加入此课堂")
            student_security_summary = build_student_security_summary(conn, int(user['id']))
            try:
                maybe_send_student_attendance_alert(
                    conn,
                    class_offering_id=int(class_offering_id),
                    student_id=int(user["id"]),
                )
            except Exception as exc:
                print(f"[SMART_ATTENDANCE] 学生考勤提醒创建失败: {exc}")
                try:
                    conn.rollback()
                except Exception:
                    pass
        elif user['role'] == 'teacher':
            if offering_data['teacher_id'] != user['id']:
                raise HTTPException(403, "您不是此课堂的教师")
            if offering_data.get("schedule_source") != "classecho_instant":
                from ...services.attendance_comparison_local import observe_teacher_network
                from ...services.trusted_network_service import client_network
                observe_teacher_network(conn, class_offering_id, None, user, client_network(request)["ip"])
                try:
                    teacher_daily_sync_task_id = maybe_enqueue_teacher_daily_checkin_sync(
                        conn,
                        class_offering_id=int(class_offering_id),
                        teacher_id=int(user["id"]),
                    )
                except Exception as exc:
                    print(f"[SMART_ATTENDANCE] 教师每日后台同步任务入队失败: {exc}")
                    try:
                        conn.rollback()
                    except Exception:
                        pass

        if 'session_id' in request.query_params:
            from ...services.classroom_session_link_service import resolve_requested_classroom_session
            resolve_requested_classroom_session(conn, int(class_offering_id), request.query_params['session_id'])

        if user['role'] == 'teacher':
            files_cursor = conn.execute(
                "SELECT * FROM course_files WHERE course_id = ?",
                (course_id,)
            )
        else:
            files_cursor = conn.execute(
                """
                SELECT *
                FROM course_files
                WHERE course_id = ?
                  AND LOWER(COALESCE(is_public, '0')) IN ('1', 'true', 't', 'yes')
                  AND LOWER(COALESCE(is_teacher_resource, '0')) NOT IN ('1', 'true', 't', 'yes')
                """,
                (course_id,)
            )

        def format_size(size_bytes: int) -> str:
            """辅助函数：将字节大小转换为人类可读格式"""
            for unit in ['B', 'KB', 'MB', 'GB', 'TB']:
                if size_bytes < 1024:
                    return f"{size_bytes:.2f} {unit}"
                size_bytes /= 1024
            return f"{size_bytes:.2f} PB"

        # 修复：从 V3.2 复制，但 V4.0 还不支持显示大小
        files_info = [{"id": row['id'], "name": row['file_name'], "size": format_size(row['file_size'])} for row in files_cursor]

        close_overdue_assignments(conn)
        teacher_assignment_filter = (
            f"AND {personal_stage_assignment_filter_sql('assignments')}"
            if user["role"] == "teacher"
            else ""
        )
        assignments_cursor = conn.execute(
            f"""
            SELECT *
            FROM assignments
            WHERE course_id = ? AND class_offering_id = ?
            {teacher_assignment_filter}
            ORDER BY created_at DESC
            """,
            (course_id, class_offering_id)
        )
        assignment_rows = list(assignments_cursor)
        if user['role'] == 'student':
            assignment_rows = student_readable_classroom_assignments(
                conn, assignment_rows, class_offering_id=class_offering_id, student_id=int(user['id']),
            )
        score_facts = load_submission_score_facts(
            conn, assignment_ids=[row['id'] for row in assignment_rows],
            student_id=int(user['id']), student_view=True,
        ) if user['role'] == 'student' else []
        scores_by_assignment = {str(row['assignment_id']): row for row in score_facts}
        assignments = []
        for row in assignment_rows:
            assignment = _enrich_assignment_upload_config(dict(row))
            assignment.update(ordinary_grade_assignment_kind_info(assignment))
            if user['role'] == 'student':
                submission = scores_by_assignment.get(str(assignment['id']))
                if submission:
                    submission_dict = dict(submission)
                    can_resubmit = submission_resubmission_accepts(submission_dict)
                    assignment['can_resubmit_submission'] = can_resubmit
                    assignment['resubmission_state'] = submission_resubmission_state(submission_dict)
                    assignment['resubmission_due_at'] = submission_dict.get('resubmission_due_at')
                    assignment['submission_status'] = submission_effective_status(submission_dict)
                    assignment['has_effective_score'] = bool(submission.get('score_visible'))
                    assignment['is_absence_score'] = bool(submission.get('is_absence_score'))
                    assignment['is_regrading'] = bool(submission.get('is_regrading'))
                    if submission.get('is_absence_score'):
                        assignment['submission_status'] = 'unsubmitted'
                    assignment['submission_score'] = submission['score']
                    assignment['submission_id'] = submission['id']
                    assignment['submission_feedback_md'] = submission['feedback_md']
                    assignment['submission_feedback_preview'] = _plain_feedback_preview(submission['feedback_md'])
                    if submission.get('group_binding_id'):
                        assignment['is_group_assignment'] = True
                        assignment['group_pending'] = submission.get('grade_display_state') == 'group_pending'
                else:
                    assignment['submission_status'] = 'unsubmitted'
                    assignment['can_resubmit_submission'] = False
                    assignment['resubmission_state'] = 'none'
                    assignment['submission_id'] = None
                    assignment['submission_feedback_md'] = None
                    assignment['submission_feedback_preview'] = ""
            assignments.append(assignment)

        if user['role'] == 'teacher':
            _attach_teacher_assignment_card_metrics(conn, assignments, offering_data, user)

        session_rows = conn.execute(
            """
            SELECT id,
                   course_lesson_id,
                   order_index,
                   title,
                   content,
                   section_count,
                   slot_section_count,
                   session_date,
                   weekday,
                   week_index,
                   learning_material_id,
                   schedule_source,
                   academic_occurrence_id,
                   academic_sync_item_id,
                   academic_course_code,
                   academic_teaching_class_name,
                   academic_weeks_text,
                   academic_section_text,
                   academic_time_text,
                   academic_campus,
                   academic_location,
                   academic_classroom_id,
                   academic_classroom_code,
                   academic_classroom_type,
                   schedule_status,
                   is_non_periodic,
                   schedule_note,
                   schedule_metadata_json
            FROM class_offering_sessions
            WHERE class_offering_id = ?
            ORDER BY order_index, session_date
            """,
            (class_offering_id,),
        ).fetchall()
        if user["role"] == "teacher" and any(row["schedule_source"] == "classecho_instant" for row in session_rows):
            from ...services.classecho_identity import enabled
            offering_data["instant_archive"] = enabled("ENABLED") and enabled("EVIDENCE")
        session_items = attach_learning_material_briefs(
            conn,
            [dict(row) for row in session_rows],
            teacher_id=int(offering_data["teacher_id"]),
            markdown_only=True,
        )
        attach_generation_tasks(
            conn,
            session_items,
            teacher_id=int(offering_data["teacher_id"]),
        )
        readable_material_ids = attach_learning_material_counts(conn, class_offering_id, session_items, offering_data, user=user)
        if readable_material_ids is not None:
            if offering_data.get("home_learning_material_id") not in readable_material_ids:
                offering_data["home_learning_material_id"] = None
                offering_data["home_learning_material"] = None
            for session in session_items:
                if session.get("learning_material_id") not in readable_material_ids:
                    session["learning_material_id"] = None
                    session["learning_material"] = None
        attach_session_knowledge_progress(conn, class_offering_id, session_items)
        teaching_plan = decorate_offering_sessions(
            session_items,
            home_material=offering_data.get("home_learning_material"),
            include_home_placeholder=user["role"] == "teacher",
        )
        _home_material_count = int(offering_data.get("home_learning_material_count") or 0)
        if teaching_plan.get("home_entry"):
            teaching_plan["home_entry"]["learning_material_count"] = _home_material_count
        for _entry in teaching_plan.get("timeline_entries", []):
            if _entry.get("is_home_entry"):
                _entry["learning_material_count"] = _home_material_count
        academic_course_exams = load_classroom_course_exam_status_for_user(
            conn,
            class_offering_id=class_offering_id,
            user=user,
        )
        teaching_plan = merge_course_exams_into_teaching_plan(
            teaching_plan,
            academic_course_exams,
        )
        if teaching_plan.get("schedule_summary") and not offering_data.get("schedule_info"):
            offering_data["schedule_info"] = teaching_plan["schedule_summary"]

        classroom_page = build_classroom_page_context(
            conn=conn,
            user=user,
            classroom=offering_data,
            assignments=assignments,
            shared_files=files_info,
        )
        classroom_page["teaching_plan"] = teaching_plan
        classroom_page["academic_course_exams"] = academic_course_exams
        if user["role"] == "student":
            try:
                classroom_page["learning_progress"] = serialize_student_learning_progress(
                    conn,
                    class_offering_id,
                    int(user["id"]),
                )
            except Exception as exc:
                print(f"[LEARNING_PROGRESS] 学生修为信息加载失败: {exc}")
                try:
                    conn.rollback()
                except Exception:
                    pass
                classroom_page["learning_progress"] = None
                classroom_page["learning_progress_error"] = "修为暂时无法读取，请稍后重试"
        else:
            try:
                classroom_page["learning_overview"] = build_class_learning_overview(
                    conn,
                    class_offering_id,
                )
            except Exception as exc:
                print(f"[LEARNING_PROGRESS] 课堂修为概览加载失败: {exc}")
                try:
                    conn.rollback()
                except Exception:
                    pass
                classroom_page["learning_overview"] = None
        pending_attendance_appeals = 0
        if user["role"] == "teacher":
            try:
                from ...services.login_attendance_service import count_pending_appeals
                pending_attendance_appeals = count_pending_appeals(conn, class_offering_id)
            except Exception:
                pending_attendance_appeals = 0
        from ...services.classecho_quiz import has_entry
        quiz_entry = has_entry(conn, user, class_offering_id)
        resolve_user_ui_preferences(request, user, conn=conn)

    try:
        record_behavior_event(
            class_offering_id=class_offering_id,
            user_pk=int(user["id"]),
            user_role=str(user["role"]),
            display_name=str(user.get("name") or user.get("username") or user["id"]),
            action_type="page_view",
            session_started_at=str(user.get("login_time") or "").strip() or None,
            summary_text=f"进入课堂页面：{offering_data.get('course_name') or class_offering_id}",
            payload={
                "page": "classroom_main",
                "class_name": offering_data.get("class_name"),
                "course_name": offering_data.get("course_name"),
            },
            page_key="classroom_discussion",
        )
    except Exception as exc:
        print(f"[BEHAVIOR] 记录课堂页面访问失败: {exc}")

    try:
        schedule_discussion_mood_refresh_soon(
            class_offering_id,
            reason="page_view",
        )
    except Exception as exc:
        print(f"[DISCUSSION_MOOD] 课堂页面预热失败: {exc}")

    if teacher_daily_sync_task_id:
        background_tasks.add_task(
            run_teacher_daily_checkin_sync_task,
            int(teacher_daily_sync_task_id),
            teacher_id=int(user["id"]),
            class_offering_id=int(class_offering_id),
        )

    channel = browser_channel(request)
    return templates.TemplateResponse(request, "classroom_main_v4.html", {
        "ce_channel": channel,
        "ce_quiz_entry": quiz_entry,
        "ce_surface_page": page_binding(user, class_offering_id),
        "ce_lesson_sources": user.get("role") == "teacher" and lesson_enabled(class_offering_id),
        "companion_enabled": bool(channel) and companion_enabled() and in_cohort(user["role"], class_offering_id),
        "companion_enroll": ce_permitted("COMPANION_ENROLL"),
        "companion_commands": ce_permitted("COMPANION_COMMANDS"),
        "companion_actions": companion_actions(),
        "companion_learning": companion_learning(),
        "companion_archive": classecho_enabled("EVIDENCE") and ce_permitted("RECORDING_LINK"),
        "request": request,
        "user_info": user,
        "classroom": offering_data,
        "classroom_page": classroom_page,
        "classroom_members_workspace_enabled": classroom_feature_flags.CLASSROOM_MEMBERS_WORKSPACE_ENABLED,
        "shared_files": files_info,
        "assignments": assignments,
        "student_security_summary": student_security_summary,
        "learning_stage_options": get_learning_stage_options(),
        "pending_attendance_appeals": pending_attendance_appeals,
    })
