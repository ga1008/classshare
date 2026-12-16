from .common import *


router = APIRouter()


@router.get("/system/academic-credentials", response_class=JSONResponse)
async def api_list_academic_credentials(user: dict = Depends(get_current_teacher)):
    """列出当前教师自己的教务系统对接凭据。"""
    with get_db_connection() as conn:
        credentials = list_teacher_academic_credentials(conn, int(user["id"]))
    return {"status": "success", "credentials": credentials}


@router.get("/system/academic-sync-capabilities", response_class=JSONResponse)
async def api_list_academic_sync_capabilities(user: dict = Depends(get_current_teacher)):
    """Return syncable academic-system features and their latest local sync state."""
    with get_db_connection() as conn:
        capabilities = build_academic_sync_capabilities(conn, int(user["id"]))
    return {"status": "success", "capabilities": capabilities}


@router.post("/system/academic-sync", response_class=JSONResponse)
async def api_sync_academic_data(user: dict = Depends(get_current_teacher)):
    """Manually rerun the saved academic-system sync chain."""
    auto_sync = await sync_teacher_academic_data_after_credential_verified(int(user["id"]))
    return {
        "status": auto_sync.get("status") or "unknown",
        "message": auto_sync.get("message") or "教务系统同步已完成。",
        "auto_sync": auto_sync,
    }


@router.post("/system/integration-request-probe", response_class=JSONResponse)
async def api_probe_integration_request(request: Request, user: dict = Depends(get_current_teacher)):
    """Run a bounded read-only-style request probe with the teacher's saved integration credential."""
    payload = await _parse_json_request(request)
    try:
        return await probe_integration_request(int(user["id"]), payload)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=502, detail=f"对接系统请求失败：{str(exc)[:180]}") from exc


@router.get("/system/exam-reminders/email", response_class=JSONResponse)
async def api_get_exam_email_reminder(event_id: int, user: dict = Depends(get_current_teacher)):
    """Return whether the teacher already has an email reminder for an event."""
    state = get_exam_email_reminder_state(teacher_id=int(user["id"]), calendar_event_id=int(event_id))
    return {"status": "success", **state}


@router.post("/system/exam-reminders/email", response_class=JSONResponse)
async def api_set_exam_email_reminder(request: Request, user: dict = Depends(get_current_teacher)):
    """Schedule a one-shot email reminder fired before an invigilation/exam starts."""
    payload = await _parse_json_request(request)
    try:
        event_id = int(payload.get("event_id") or 0)
        lead_value = int(payload.get("lead_value") or 0)
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="请求参数无效。")
    lead_unit = str(payload.get("lead_unit") or "").strip().lower()
    if not event_id:
        raise HTTPException(status_code=400, detail="缺少提醒对应的安排标识。")
    try:
        result = schedule_exam_email_reminder(
            teacher_id=int(user["id"]),
            calendar_event_id=event_id,
            lead_value=lead_value,
            lead_unit=lead_unit,
        )
    except ValueError as exc:
        # No email configured / no recipient — actionable client message.
        return {"status": "email_not_configured", "message": str(exc)}
    status_code = 200 if result.get("status") == "success" else 400
    if result.get("status") in {"not_found"}:
        status_code = 404
    return JSONResponse(result, status_code=status_code)


@router.delete("/system/exam-reminders/email", response_class=JSONResponse)
async def api_cancel_exam_email_reminder(event_id: int, user: dict = Depends(get_current_teacher)):
    """Cancel a previously scheduled email reminder for an event."""
    result = cancel_exam_email_reminder(teacher_id=int(user["id"]), calendar_event_id=int(event_id))
    return {"status": "success", **result}


@router.post("/system/academic-reminders/sync-current", response_class=JSONResponse)
async def api_sync_academic_dashboard_reminders(user: dict = Depends(get_current_teacher)):
    """Resync the academic feeds behind the teacher dashboard reminder widget."""
    result = await sync_teacher_dashboard_reminders(int(user["id"]))
    return {
        "status": result.get("status") or "unknown",
        "message": result.get("message") or "教务提醒刷新已完成。",
        "result": result,
    }


@router.post("/system/academic-invigilations/sync-current", response_class=JSONResponse)
async def api_sync_academic_invigilations(user: dict = Depends(get_current_teacher)):
    """Manually sync current-term invigilation assignments into teacher calendar events."""
    result = await sync_current_teacher_invigilations_from_academic_system(int(user["id"]))
    return {
        "status": result.get("status") or "unknown",
        "message": result.get("message") or "监考安排同步已完成。",
        "result": result,
    }


@router.post("/system/academic-course-exams/sync-current", response_class=JSONResponse)
async def api_sync_academic_course_exams(user: dict = Depends(get_current_teacher)):
    """Manually sync current-term course exam assignments into local classroom schedules."""
    result = await sync_current_teacher_course_exams_from_academic_system(int(user["id"]))
    return {
        "status": result.get("status") or "unknown",
        "message": result.get("message") or "任课考试安排同步已完成。",
        "result": result,
    }


@router.post("/system/academic-credentials", response_class=JSONResponse)
async def api_save_academic_credential(request: Request, user: dict = Depends(get_current_teacher)):
    """保存教务系统账号：先真实登录校验，成功后再加密落库。"""
    payload = await _parse_json_request(request)

    try:
        verification = await verify_academic_credential(payload)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    if not verification.get("ok"):
        raise HTTPException(status_code=400, detail=verification.get("message") or "教务系统账号校验失败。")

    with get_db_connection() as conn:
        try:
            credential = save_verified_academic_credential(conn, int(user["id"]), payload, verification)
            credentials = list_teacher_academic_credentials(conn, int(user["id"]))
            conn.commit()
        except ValueError as exc:
            conn.rollback()
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    auto_sync = await sync_teacher_academic_data_after_credential_verified(int(user["id"]))

    return {
        "status": "success",
        "message": auto_sync.get("message") or "教务系统账号已验证并保存。",
        "verification": verification,
        "credential": credential,
        "credentials": credentials,
        "auto_sync": auto_sync,
    }


@router.post("/system/academic-credentials/{credential_id}/verify", response_class=JSONResponse)
async def api_verify_academic_credential(credential_id: int, user: dict = Depends(get_current_teacher)):
    """使用已保存的加密密码重新校验教务系统连接。"""
    with get_db_connection() as conn:
        try:
            row = get_teacher_academic_credential(conn, int(user["id"]), credential_id)
            payload = build_saved_credential_verification_payload(row)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    try:
        verification = await verify_academic_credential(payload)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    with get_db_connection() as conn:
        try:
            credential = update_academic_credential_verification_status(
                conn,
                int(user["id"]),
                credential_id,
                verification,
            )
            credentials = list_teacher_academic_credentials(conn, int(user["id"]))
            conn.commit()
        except ValueError as exc:
            conn.rollback()
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    auto_sync = None
    if verification.get("ok"):
        auto_sync = await sync_teacher_academic_data_after_credential_verified(int(user["id"]))

    return {
        "status": "success" if verification.get("ok") else "failed",
        "message": (
            auto_sync.get("message")
            if auto_sync
            else verification.get("message") or "教务系统连接校验完成。"
        ),
        "verification": verification,
        "credential": credential,
        "credentials": credentials,
        "auto_sync": auto_sync,
    }


@router.delete("/system/academic-credentials/{credential_id}", response_class=JSONResponse)
async def api_delete_academic_credential(credential_id: int, user: dict = Depends(get_current_teacher)):
    """删除当前教师自己的教务系统凭据。"""
    with get_db_connection() as conn:
        try:
            removed_count = delete_teacher_academic_credential(conn, int(user["id"]), credential_id)
            credentials = list_teacher_academic_credentials(conn, int(user["id"]))
            conn.commit()
        except ValueError as exc:
            conn.rollback()
            raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {
        "status": "success",
        "message": "教务系统对接已删除。",
        "removed_count": removed_count,
        "credentials": credentials,
    }


@router.get("/system/smart-classroom-credentials", response_class=JSONResponse)
async def api_list_smart_classroom_credentials(user: dict = Depends(get_current_teacher)):
    """List the current teacher's saved Smart Classroom access methods."""
    with get_db_connection() as conn:
        credentials = list_teacher_smart_classroom_credentials(conn, int(user["id"]))
    return {"status": "success", "credentials": credentials}


@router.get("/system/smart-classroom-sync-capabilities", response_class=JSONResponse)
async def api_list_smart_classroom_sync_capabilities(user: dict = Depends(get_current_teacher)):
    """Return syncable Smart Classroom features and their latest local sync state."""
    with get_db_connection() as conn:
        capabilities = build_smart_classroom_sync_capabilities(conn, int(user["id"]))
    return {"status": "success", "capabilities": capabilities}


@router.post("/system/smart-classroom-sync", response_class=JSONResponse)
async def api_sync_smart_classroom_data(user: dict = Depends(get_current_teacher)):
    """Manually sync Smart Classroom check-in records."""
    result = await sync_teacher_smart_classroom_checkins(int(user["id"]))
    return {
        "status": result.get("status") or "unknown",
        "message": result.get("message") or "智慧课堂点名同步已完成。",
        "result": result,
        "auto_sync": {
            "status": result.get("status") or "unknown",
            "message": result.get("message") or "",
            "stages": [
                {
                    "key": "checkins",
                    "label": "点名记录",
                    "status": result.get("status") or "unknown",
                    "message": result.get("message") or "",
                    "counts": result.get("counts") or {},
                    "warnings": result.get("warnings") or [],
                }
            ],
        },
    }


@router.get("/academic/course-schedule/overview", response_class=JSONResponse)
@router.get("/teaching/course-schedule/overview", response_class=JSONResponse)
async def api_course_schedule_overview(
    year: str = "",
    term: str = "",
    course: str = "",
    class_label: str = "",
    user: dict = Depends(get_current_teacher),
):
    """课时统计页数据：学期选项 + 归集统计 + 按周课表（跟随查询条件变化）。"""
    with get_db_connection() as conn:
        overview = build_teacher_course_schedule_overview(
            conn,
            int(user["id"]),
            year=str(year or "").strip(),
            term=str(term or "").strip(),
            course=str(course or "").strip(),
            class_label=str(class_label or "").strip(),
        )
        conn.commit()
    return JSONResponse({"status": "success", "overview": overview}, headers={"Cache-Control": "private, no-store"})


@router.post("/academic/course-schedule/academic-sync", response_class=JSONResponse)
async def api_sync_academic_course_schedule(request: Request, user: dict = Depends(get_current_teacher)):
    """Sync the explicitly selected JWXT term and its adjustment applications."""
    from ...services.academic_schedule_sync_service import sync_teacher_academic_schedule

    payload = await _parse_json_request(request)
    raw_id = payload.get('semester_id')
    semester_id = None
    if raw_id is not None:
        id_text = str(raw_id)
        if (isinstance(raw_id, bool) or not id_text.isascii() or not id_text.isdigit()
                or len(id_text) > 19):
            raise HTTPException(status_code=400, detail='学期编号无效。')
        semester_id = int(id_text)
        if not 0 < semester_id <= 9223372036854775807:
            raise HTTPException(status_code=400, detail='学期编号无效。')
    result = await sync_teacher_academic_schedule(
        int(user['id']), year=str(payload.get('year') or '').strip(),
        term=str(payload.get('term') or '').strip(), semester_id=semester_id,
    )
    overview = None
    if result.get('status') == 'success':
        with get_db_connection() as conn:
            overview = build_teacher_course_schedule_overview(
                conn, int(user['id']), year=str(result['year']), term=str(result['term']),
                course=str(payload.get('course') or '').strip(), class_label=str(payload.get('class_label') or '').strip(),
            )
    return JSONResponse({'status': result['status'], 'message': result['message'],
                         'result': result, 'overview': overview}, headers={'Cache-Control': 'private, no-store'})


@router.post("/academic/course-schedule/sync", response_class=JSONResponse)
@router.post("/teaching/course-schedule/sync", response_class=JSONResponse)
async def api_sync_course_schedule(request: Request, user: dict = Depends(get_current_teacher)):
    """立即从智慧课堂同步教师课程表（替换本地对应学期数据），并返回最新概览。"""
    try:
        payload = await _parse_json_request(request)
    except HTTPException:
        payload = {}  # 允许无请求体触发同步
    result = await sync_teacher_course_schedule(int(user["id"]))
    with get_db_connection() as conn:
        overview = build_teacher_course_schedule_overview(
            conn,
            int(user["id"]),
            year=str(payload.get("year") or "").strip(),
            term=str(payload.get("term") or "").strip(),
            course=str(payload.get("course") or "").strip(),
            class_label=str(payload.get("class_label") or "").strip(),
        )
        conn.commit()
    return {
        "status": result.get("status") or "unknown",
        "message": result.get("message") or "智慧课堂课程表同步已完成。",
        "result": result,
        "overview": overview,
    }


@router.post("/system/smart-classroom-credentials", response_class=JSONResponse)
async def api_save_smart_classroom_credential(request: Request, user: dict = Depends(get_current_teacher)):
    """Verify and save a Smart Classroom credential for later sync jobs."""
    payload = await _parse_json_request(request)

    try:
        from ...services.smart_classroom_integration_service import prepare_smart_classroom_credential_edit
        with get_db_connection() as conn:
            payload = prepare_smart_classroom_credential_edit(conn, int(user["id"]), payload)
        verification = await verify_smart_classroom_credential(payload)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    if not verification.get("ok"):
        raise HTTPException(status_code=400, detail={
            "message": verification.get("message") or "智慧课堂账号校验失败。",
            "code": verification.get("error_code") or "credential_invalid",
        })

    with get_db_connection() as conn:
        try:
            credential = save_verified_smart_classroom_credential(conn, int(user["id"]), payload, verification)
            credentials = list_teacher_smart_classroom_credentials(conn, int(user["id"]))
            conn.commit()
        except ValueError as exc:
            conn.rollback()
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    auto_sync = await sync_teacher_smart_classroom_data_after_credential_verified(int(user["id"]))

    return {
        "status": "success",
        "message": auto_sync.get("message") or "智慧课堂账号已验证并保存。",
        "verification": verification,
        "credential": credential,
        "credentials": credentials,
        "auto_sync": auto_sync,
    }


@router.post("/system/smart-classroom-credentials/{credential_id}/verify", response_class=JSONResponse)
async def api_verify_smart_classroom_credential(credential_id: int, user: dict = Depends(get_current_teacher)):
    """Re-verify a saved Smart Classroom credential."""
    with get_db_connection() as conn:
        try:
            row = get_teacher_smart_classroom_credential(conn, int(user["id"]), credential_id)
            payload = build_saved_smart_classroom_verification_payload(row)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    try:
        verification = await verify_smart_classroom_credential(payload)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    with get_db_connection() as conn:
        try:
            credential = update_smart_classroom_credential_verification_status(
                conn,
                int(user["id"]),
                credential_id,
                verification,
            )
            credentials = list_teacher_smart_classroom_credentials(conn, int(user["id"]))
            conn.commit()
        except ValueError as exc:
            conn.rollback()
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    auto_sync = None
    if verification.get("ok"):
        auto_sync = await sync_teacher_smart_classroom_data_after_credential_verified(int(user["id"]))

    return {
        "status": "success" if verification.get("ok") else "failed",
        "message": (
            auto_sync.get("message")
            if auto_sync
            else verification.get("message") or "智慧课堂连接校验完成。"
        ),
        "verification": verification,
        "credential": credential,
        "credentials": credentials,
        "auto_sync": auto_sync,
    }


@router.delete("/system/smart-classroom-credentials/{credential_id}", response_class=JSONResponse)
async def api_delete_smart_classroom_credential(credential_id: int, user: dict = Depends(get_current_teacher)):
    """Delete a saved Smart Classroom credential for the current teacher."""
    with get_db_connection() as conn:
        try:
            removed_count = delete_teacher_smart_classroom_credential(conn, int(user["id"]), credential_id)
            credentials = list_teacher_smart_classroom_credentials(conn, int(user["id"]))
            conn.commit()
        except ValueError as exc:
            conn.rollback()
            raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {
        "status": "success",
        "message": "智慧课堂对接已删除。",
        "removed_count": removed_count,
        "credentials": credentials,
    }


# --------------------------------------------------------------------------- #
# 校园公文通 (official-document) integration
# --------------------------------------------------------------------------- #


@router.get("/system/gongwen-credentials", response_class=JSONResponse)
async def api_list_gongwen_credentials(user: dict = Depends(get_current_teacher)):
    """List the current teacher's saved 校园公文通 credentials."""
    with get_db_connection() as conn:
        credentials = list_teacher_gongwen_credentials(conn, int(user["id"]))
    return {"status": "success", "credentials": credentials}


@router.get("/system/gongwen-sync-capabilities", response_class=JSONResponse)
async def api_list_gongwen_sync_capabilities(user: dict = Depends(get_current_teacher)):
    """Return the syncable 公文 features and their latest local sync state."""
    from ...services.gongwen_document_sync_service import build_gongwen_sync_overview

    with get_db_connection() as conn:
        scope, is_admin = _gongwen_viewer(conn, user)
        capabilities = build_gongwen_sync_capabilities(conn, scope, is_super_admin=is_admin)
        overview = build_gongwen_sync_overview(conn, int(user["id"]), scope, is_super_admin=is_admin)
    return {"status": "success", "capabilities": capabilities, "overview": overview}


@router.post("/system/gongwen-sync", response_class=JSONResponse)
async def api_sync_gongwen_documents(user: dict = Depends(get_current_teacher)):
    """Manually rerun the 公文 document sync with the saved credential."""
    auto_sync = await sync_teacher_gongwen_data_after_credential_verified(int(user["id"]))
    return {
        "status": auto_sync.get("status") or "unknown",
        "message": auto_sync.get("message") or "公文同步已完成。",
        "auto_sync": auto_sync,
    }


@router.post("/system/gongwen-credentials", response_class=JSONResponse)
async def api_save_gongwen_credential(request: Request, user: dict = Depends(get_current_teacher)):
    """Verify (login via unified-auth + captcha) and save a 公文 credential."""
    payload = await _parse_json_request(request)
    try:
        verification = await verify_gongwen_credential(payload)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    if not verification.get("ok"):
        raise HTTPException(status_code=400, detail=verification.get("message") or "校园公文通账号校验失败。")

    with get_db_connection() as conn:
        try:
            credential = save_verified_gongwen_credential(conn, int(user["id"]), payload, verification)
            schedule_gongwen_auto_sync(conn, int(user["id"]))
            schedule_gongwen_parse_worker(conn)
            credentials = list_teacher_gongwen_credentials(conn, int(user["id"]))
            conn.commit()
        except ValueError as exc:
            conn.rollback()
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    auto_sync = await sync_teacher_gongwen_data_after_credential_verified(int(user["id"]))

    return {
        "status": "success",
        "message": auto_sync.get("message") or "校园公文通账号已验证并保存。",
        "verification": verification,
        "credential": credential,
        "credentials": credentials,
        "auto_sync": auto_sync,
    }


@router.post("/system/gongwen-credentials/{credential_id}/verify", response_class=JSONResponse)
async def api_verify_gongwen_credential(credential_id: int, user: dict = Depends(get_current_teacher)):
    """Re-verify a saved 公文 credential using the stored encrypted password."""
    with get_db_connection() as conn:
        try:
            row = get_teacher_gongwen_credential(conn, int(user["id"]), credential_id)
            payload = build_saved_gongwen_verification_payload(row)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    try:
        verification = await verify_gongwen_credential(payload)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    with get_db_connection() as conn:
        try:
            credential = update_gongwen_credential_verification_status(
                conn, int(user["id"]), credential_id, verification
            )
            if verification.get("ok"):
                schedule_gongwen_auto_sync(conn, int(user["id"]))
            credentials = list_teacher_gongwen_credentials(conn, int(user["id"]))
            conn.commit()
        except ValueError as exc:
            conn.rollback()
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    auto_sync = None
    if verification.get("ok"):
        auto_sync = await sync_teacher_gongwen_data_after_credential_verified(int(user["id"]))

    return {
        "status": "success" if verification.get("ok") else "failed",
        "message": (
            auto_sync.get("message")
            if auto_sync
            else verification.get("message") or "校园公文通连接校验完成。"
        ),
        "verification": verification,
        "credential": credential,
        "credentials": credentials,
        "auto_sync": auto_sync,
    }


@router.delete("/system/gongwen-credentials/{credential_id}", response_class=JSONResponse)
async def api_delete_gongwen_credential(credential_id: int, user: dict = Depends(get_current_teacher)):
    """Delete one of the current teacher's 公文 credentials."""
    with get_db_connection() as conn:
        try:
            removed_count = delete_teacher_gongwen_credential(conn, int(user["id"]), credential_id)
            # Stop the recurring sync once the teacher has no 公文 credential left.
            if not list_teacher_gongwen_credentials(conn, int(user["id"])):
                cancel_gongwen_auto_sync(conn, int(user["id"]))
            credentials = list_teacher_gongwen_credentials(conn, int(user["id"]))
            conn.commit()
        except ValueError as exc:
            conn.rollback()
            raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {
        "status": "success",
        "message": "校园公文通对接已删除。",
        "removed_count": removed_count,
        "credentials": credentials,
    }


def _gongwen_viewer(conn, user: dict) -> tuple[dict[str, str], bool]:
    """Resolve the requesting teacher's org scope + super-admin flag."""
    teacher_id = int(user["id"])
    return load_teacher_org_scope(conn, teacher_id), bool(is_super_admin_teacher(conn, teacher_id))


@router.get("/gongwen/documents", response_class=JSONResponse)
async def api_list_gongwen_documents(
    request: Request,
    keyword: str = "",
    category: str = "",
    author: str = "",
    sender: str = "",
    parse_status: str = "",
    has_attachment: int = 0,
    unread: int = 0,
    favorite: int = 0,
    follow: int = 0,
    limit: int = 10,
    offset: int = 0,
    with_facets: int = 0,
    user: dict = Depends(get_current_teacher),
):
    """List campus-visible 公文 for the teacher (归属 + 开放范围 filtered)."""
    from ...services.gongwen_follow_service import load_follow_hits_for_documents

    limit = max(1, min(int(limit or 10), 100))
    offset = max(0, int(offset or 0))
    with get_db_connection() as conn:
        scope, is_admin = _gongwen_viewer(conn, user)
        result = list_visible_gongwen_documents(
            conn,
            scope,
            is_super_admin=is_admin,
            keyword=keyword,
            category=category,
            author=author,
            sender=sender,
            parse_status=parse_status,
            has_attachment=bool(int(has_attachment or 0)),
            unread_only=bool(int(unread or 0)),
            favorite_only=bool(int(favorite or 0)),
            follow_teacher_id=int(user["id"]) if int(follow or 0) else None,
            limit=limit,
            offset=offset,
        )
        hits = load_follow_hits_for_documents(
            conn, int(user["id"]), [doc["id"] for doc in result["documents"]]
        )
        for doc in result["documents"]:
            doc["follow_hit"] = hits.get(doc["id"])
        summary = count_visible_gongwen_documents(conn, scope, is_super_admin=is_admin)
        summary["pending_parses"] = count_pending_parses(conn)
        facets = build_gongwen_facets(conn, scope, is_super_admin=is_admin) if int(with_facets or 0) else None
    payload = {
        "status": "success",
        "documents": result["documents"],
        "total": result["total"],
        "summary": summary,
    }
    if facets is not None:
        payload["facets"] = facets
        payload["categories"] = facets["categories"]
    return payload


@router.get("/gongwen/documents/{document_id}/reader", response_class=JSONResponse)
async def api_gongwen_document_reader(
    document_id: int,
    refresh: int = 0,
    user: dict = Depends(get_current_teacher),
):
    """Parsed, in-page reader view of a 公文 (正文 + 附件 文本/表格/PDF)."""
    from ...services.gongwen_follow_service import load_follow_hits_for_documents, mark_follow_hit_seen

    with get_db_connection() as conn:
        scope, is_admin = _gongwen_viewer(conn, user)
    reader = await build_gongwen_document_reader(
        scope, int(document_id), is_super_admin=is_admin, refresh=bool(int(refresh or 0))
    )
    if reader is None:
        raise HTTPException(status_code=404, detail="公文不存在或无权访问。")
    # 打开阅览即视为已查看该公文的关注命中（首页「您的关注」计数随之减少）。
    with get_db_connection() as conn:
        hits = load_follow_hits_for_documents(conn, int(user["id"]), [int(document_id)])
        reader["follow_hit"] = hits.get(int(document_id))
        mark_follow_hit_seen(conn, int(user["id"]), int(document_id))
        conn.commit()
    return {"status": "success", "document": reader}


@router.get("/gongwen/documents/{document_id}/parts/{part_index}/preview", response_class=JSONResponse)
async def api_gongwen_part_preview(
    document_id: int,
    part_index: int,
    user: dict = Depends(get_current_teacher),
):
    """Rich structured preview for one part of a 公文 (Word/Excel/CSV merged tables, PDF, Image)."""
    from ...services.gongwen_preview_service import build_gongwen_part_preview

    with get_db_connection() as conn:
        scope, is_admin = _gongwen_viewer(conn, user)
    preview = await build_gongwen_part_preview(
        scope, int(document_id), int(part_index), is_super_admin=is_admin
    )
    if preview is None:
        raise HTTPException(status_code=404, detail="公文附件不存在或无权访问。")
    return {"status": "success", "preview": preview}


@router.get("/gongwen/documents/{document_id}/parts/{part_index}/pdf")
async def api_gongwen_part_pdf(
    document_id: int,
    part_index: int,
    user: dict = Depends(get_current_teacher),
):
    """On-demand Office-to-PDF native layout preview (Word/Excel)."""
    from ...services.document_render_service import DocumentRenderError, DocumentRenderQueueBusy
    from ...services.gongwen_preview_service import render_gongwen_part_pdf
    from ...services.libreoffice_service import LibreOfficeBusy, LibreOfficeUnavailable

    with get_db_connection() as conn:
        scope, is_admin = _gongwen_viewer(conn, user)
    try:
        rendered = await render_gongwen_part_pdf(
            scope, int(document_id), int(part_index), is_super_admin=is_admin
        )
    except (LibreOfficeBusy, DocumentRenderQueueBusy) as exc:
        raise HTTPException(status_code=503, detail=str(exc) or "文档版式渲染繁忙，请稍后重试。", headers={"Retry-After": "8"}) from exc
    except (LibreOfficeUnavailable, DocumentRenderError, OSError, RuntimeError) as exc:
        raise HTTPException(status_code=503, detail="原版版式预览暂不可用，请使用结构化预览或下载查看。") from exc
    if rendered is None:
        raise HTTPException(status_code=404, detail="该文件暂不支持原版版式预览。")
    pdf_path, filename = rendered
    return FileResponse(str(pdf_path), filename=filename, media_type="application/pdf", content_disposition_type="inline")


@router.get("/gongwen/documents/search", response_class=JSONResponse)
async def api_search_gongwen_documents(
    q: str = "",
    category: str = "",
    limit: int = 20,
    user: dict = Depends(get_current_teacher),
):
    """Keyword search interface across visible documents (reminders/retrieval)."""
    limit = max(1, min(int(limit or 20), 100))
    with get_db_connection() as conn:
        scope, is_admin = _gongwen_viewer(conn, user)
        documents = search_visible_gongwen_documents(conn, scope, q, is_super_admin=is_admin, category=category, limit=limit)
    return {"status": "success", "documents": documents}


@router.get("/gongwen/scope-options", response_class=JSONResponse)
async def api_gongwen_scope_options(user: dict = Depends(get_current_teacher)):
    """Org options (current teacher college/department) + openness levels per
    attribution level, for the 归属/开放 editor."""
    with get_db_connection() as conn:
        scope = load_teacher_org_scope(conn, int(user["id"]))
    return {
        "status": "success",
        "teacher_org": {
            "school_code": scope.get("school_code", ""),
            "school_name": scope.get("school_name", ""),
            "college": scope.get("college", ""),
            "department": scope.get("department", ""),
        },
        "openness_by_level": {
            "school": gongwen_openness_options("school"),
            "college": gongwen_openness_options("college"),
            "department": gongwen_openness_options("department"),
        },
    }


@router.get("/gongwen/follow-settings", response_class=JSONResponse)
async def api_get_gongwen_follow_settings(user: dict = Depends(get_current_teacher)):
    """当前教师的公文关注设置（关注项目 + 关注关键字）。"""
    from ...services.gongwen_follow_service import get_teacher_display_name, get_teacher_follow_settings

    with get_db_connection() as conn:
        settings = get_teacher_follow_settings(conn, int(user["id"]))
        name = get_teacher_display_name(conn, int(user["id"]))
    # 教师姓名自动作为关键字参与匹配（系统项，前端只展示不可删）。
    settings["auto_keywords"] = [name] if name else []
    return {"status": "success", "settings": settings}


@router.post("/gongwen/follow-settings", response_class=JSONResponse)
async def api_save_gongwen_follow_settings(request: Request, user: dict = Depends(get_current_teacher)):
    """保存公文关注设置，并确保后台匹配 worker 已启动。"""
    from ...services.gongwen_follow_service import (
        save_teacher_follow_settings,
        schedule_gongwen_follow_worker,
    )

    payload = await _parse_json_request(request)
    with get_db_connection() as conn:
        try:
            settings = save_teacher_follow_settings(
                conn,
                int(user["id"]),
                items=payload.get("items"),
                keywords=payload.get("keywords"),
                enabled=bool(payload.get("enabled", True)),
            )
            # 教师姓名自动作为关键字 → 只要启用了关注就武装后台匹配 worker。
            if settings["enabled"]:
                schedule_gongwen_follow_worker(conn)
            conn.commit()
        except ValueError as exc:
            conn.rollback()
            raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"status": "success", "message": "关注设置已保存，新解析的公文将自动匹配并提醒。", "settings": settings}


@router.post("/gongwen/follow-rescan", response_class=JSONResponse)
async def api_rescan_gongwen_follow(user: dict = Depends(get_current_teacher)):
    """重新发现：后台把所有已解析公文重新过一遍当前教师的关注设置。"""
    from ...services.gongwen_follow_service import (
        effective_keywords,
        get_teacher_display_name,
        get_teacher_follow_settings,
        schedule_gongwen_follow_rescan,
    )

    with get_db_connection() as conn:
        settings = get_teacher_follow_settings(conn, int(user["id"]))
        name = get_teacher_display_name(conn, int(user["id"]))
        keywords = effective_keywords(settings["keywords"], name)
        if not settings["enabled"] or (not settings["items"] and not keywords):
            raise HTTPException(status_code=400, detail="请先保存至少一个关注项目或关键字，再执行重新发现。")
        schedule_gongwen_follow_rescan(conn, int(user["id"]))
        conn.commit()
    return {
        "status": "success",
        "message": "已开始重新发现：后台将扫描全部已解析公文并匹配你的关注设置，完成后通过站内信（含邮件）汇总提醒。",
    }


@router.get("/gongwen/follow-hits", response_class=JSONResponse)
async def api_list_gongwen_follow_hits(limit: int = 20, user: dict = Depends(get_current_teacher)):
    """当前教师的关注命中记录（「您的关注」列表）。"""
    from ...services.gongwen_follow_service import count_unseen_follow_hits, list_teacher_follow_hits

    limit = max(1, min(int(limit or 20), 100))
    with get_db_connection() as conn:
        hits = list_teacher_follow_hits(conn, int(user["id"]), limit=limit)
        unseen = count_unseen_follow_hits(conn, int(user["id"]))
    return {"status": "success", "hits": hits, "unseen": unseen}


@router.get("/gongwen/documents/{document_id}", response_class=JSONResponse)
async def api_get_gongwen_document(document_id: int, user: dict = Depends(get_current_teacher)):
    """Return one visible document with full content — retrieval for reminders."""
    with get_db_connection() as conn:
        scope, is_admin = _gongwen_viewer(conn, user)
        document = get_visible_gongwen_document(conn, scope, document_id, is_super_admin=is_admin)
    if document is None:
        raise HTTPException(status_code=404, detail="公文不存在或无权访问。")
    return {"status": "success", "document": document}


@router.post("/gongwen/documents/{document_id}/scope", response_class=JSONResponse)
async def api_set_gongwen_document_scope(document_id: int, request: Request, user: dict = Depends(get_current_teacher)):
    """Set a document's 归属 (学院/系部) and 开放范围 (campus-restricted)."""
    payload = await _parse_json_request(request)
    with get_db_connection() as conn:
        scope, is_admin = _gongwen_viewer(conn, user)
        try:
            document = set_gongwen_document_scope(
                conn,
                scope,
                int(document_id),
                college=payload.get("college"),
                department=payload.get("department"),
                openness=payload.get("openness"),
                is_super_admin=is_admin,
            )
            conn.commit()
        except ValueError as exc:
            conn.rollback()
            raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"status": "success", "message": "已更新公文归属与开放范围。", "document": document}


@router.post("/gongwen/documents/{document_id}/parts/{part_index}/text", response_class=JSONResponse)
async def api_update_gongwen_part_text(
    document_id: int,
    part_index: int,
    request: Request,
    user: dict = Depends(get_current_teacher),
):
    """Save a manually corrected parsed text for one reader part (fullscreen editor)."""
    from ...services.gongwen_parse_service import update_gongwen_part_text

    payload = await _parse_json_request(request)
    with get_db_connection() as conn:
        scope, is_admin = _gongwen_viewer(conn, user)
        try:
            part = update_gongwen_part_text(
                conn, scope, int(document_id), int(part_index),
                str(payload.get("text") or ""), is_super_admin=is_admin,
            )
            conn.commit()
        except ValueError as exc:
            conn.rollback()
            raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"status": "success", "message": "解析文本已保存。", "part": part}


@router.get("/gongwen/documents/{document_id}/package")
async def api_download_gongwen_document_package(
    document_id: int,
    user: dict = Depends(get_current_teacher),
):
    """打包下载：正文 + 全部附件（含压缩包解压文件）打成一个 zip，
    文件与 zip 均以「文号 标题」重命名，替代上游的哈希文件名。"""
    from starlette.background import BackgroundTask

    from ...services.gongwen_package_service import build_gongwen_package

    with get_db_connection() as conn:
        scope, is_admin = _gongwen_viewer(conn, user)
    try:
        package = await build_gongwen_package(scope, int(document_id), is_super_admin=is_admin)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    zip_path = Path(package["zip_path"])
    return FileResponse(
        str(zip_path),
        filename=package["download_name"],
        media_type="application/zip",
        content_disposition_type="attachment",
        background=BackgroundTask(lambda: zip_path.unlink(missing_ok=True)),
    )


@router.get("/gongwen/documents/{document_id}/file")
async def api_download_gongwen_document_file(
    document_id: int,
    which: str = "primary",
    entry: str = "",
    inline: int = 0,
    user: dict = Depends(get_current_teacher),
):
    """Serve the document attachment: cache the public CDN file locally on first
    access, then stream it; fall back to a host-validated redirect on failure.
    ``inline=1`` serves with ``Content-Disposition: inline`` so a PDF renders in
    the reader's iframe instead of triggering a download. ``which=extracted``
    serves a file unpacked from a compressed attachment (``entry`` = the safe
    relative path inside the document's extraction directory)."""
    from fastapi.responses import RedirectResponse

    disposition = "inline" if int(inline or 0) else "attachment"
    if str(which) == "extracted":
        from ...services.gongwen_archive_service import resolve_extracted_file

        with get_db_connection() as conn:
            scope, is_admin = _gongwen_viewer(conn, user)
            document = get_visible_gongwen_document(conn, scope, int(document_id), is_super_admin=is_admin)
        if document is None:
            raise HTTPException(status_code=404, detail="公文不存在或无权访问。")
        resolved = resolve_extracted_file(document, entry)
        if resolved is None:
            raise HTTPException(status_code=404, detail="解压文件不存在或已被清理，可重新解析该公文。")
        return FileResponse(str(resolved), filename=resolved.name, content_disposition_type=disposition)

    which = "attachment" if str(which) == "attachment" else "primary"
    with get_db_connection() as conn:
        scope, is_admin = _gongwen_viewer(conn, user)
        document = get_visible_gongwen_document(conn, scope, int(document_id), is_super_admin=is_admin)
    result = await ensure_local_attachment(scope, int(document_id), which, is_super_admin=is_admin)
    status = result.get("status")
    if status == "not_found":
        raise HTTPException(status_code=404, detail="公文不存在或无权访问。")
    if status == "no_file":
        raise HTTPException(status_code=404, detail="该公文暂无可下载的附件。")
    if status == "local":
        from ...services.gongwen_package_service import readable_file_name

        path = Path(result["local_path"])
        # 上游文件名是一串哈希 → 下载时改用「文号 标题（正文/附件）」可读名。
        filename = readable_file_name(document, which, path.name) if document else path.name
        return FileResponse(str(path), filename=filename, content_disposition_type=disposition)
    # status == "redirect": cache failed but the CDN file is public.
    return RedirectResponse(url=str(result.get("remote_url")), status_code=302)
