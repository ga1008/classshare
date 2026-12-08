from .common import *
from ...services.background_task_ledger_service import build_background_task_ledger_snapshot
from ...services.ai_durable_job_service import cancel_ai_job_by_id, requeue_ai_job
from ...services import agent_key_service as agent_keys
from ...services.agent_model_gateway_service import configuration_generation
from ...services.signature_service import SignatureServiceError
from ...services.ai_usage_budget_service import (
    AIUsageBudgetError,
    build_ai_usage_dashboard,
    save_offering_ai_budget_config,
)


router = APIRouter()


def _begin_teacher_change(conn, user, teacher_id, expected_revision, *, allow_inactive=False):
    from ...services.teacher_account_service import (
        TeacherAccountConflict, lock_teacher_account_management, require_teacher_account_revision,
    )
    from ...services.account_credentials_service import prepare_credentials_change
    lock_teacher_account_management(conn)
    _require_current_super_admin(conn, user)
    try:
        before = require_teacher_account_revision(conn, teacher_id, expected_revision)
    except TeacherAccountConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    if before["account_status"] == "cancelled":
        raise HTTPException(status_code=400, detail="该教师账号已注销，资料仅供历史查阅。")
    if not allow_inactive and not before["is_active"]:
        raise HTTPException(status_code=400, detail="该教师账号已停用，请先启用再修改。")
    prepare_credentials_change(conn, role="teacher", user_id=int(teacher_id))
    return before


def _teacher_detail_payload(conn, user, teacher_id):
    from ...services.academic_teacher_identity_service import load_teacher_timetable_link_summaries
    teacher = get_teacher_account(conn, teacher_id, include_counts=True)
    links = load_teacher_timetable_link_summaries(conn, [int(teacher_id)], actor_teacher_id=int(user["id"]))
    return {"teacher": teacher, "timetable_links": links.get(int(teacher_id), {})}


def _finish_teacher_change(conn, user, before, *, reset_password=False):
    from ...services.account_credentials_service import actor_authority_changed
    after = get_teacher_account(conn, before["id"])

    def identity(item):
        return (
            item["email"],
            tuple(sorted((m["school_code"], m["employee_number"]) for m in item["memberships"])),
        )

    def authority(item):
        return (
            item["account_status"], item["is_super_admin"],
            tuple(sorted((m["school_code"], m["college"], m["department"], m["is_active"], m["is_primary"])
                         for m in item["memberships"])),
        )

    identity_changed = identity(before) != identity(after)
    authority_changed = authority(before) != authority(after)
    revoke_sessions = reset_password or identity_changed or before["account_status"] != after["account_status"] or before["is_super_admin"] != after["is_super_admin"]
    if reset_password or identity_changed or authority_changed:
        actor_authority_changed(
            conn, role="teacher", user_id=int(before["id"]), reason="teacher_account_management",
            invalidate_sessions=revoke_sessions,
        )
    return {
        **_teacher_detail_payload(conn, user, before["id"]),
        "requires_relogin": bool(revoke_sessions and int(before["id"]) == int(user["id"])),
    }


@router.get("/system/teachers/{teacher_id}", response_class=JSONResponse)
async def api_get_teacher_account_detail(teacher_id: int, user: dict = Depends(get_current_teacher)):
    with get_db_connection() as conn:
        _require_current_super_admin(conn, user)
        try:
            detail = _teacher_detail_payload(conn, user, teacher_id)
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {"status": "success", **detail}


@router.get("/system/background-tasks", response_class=JSONResponse)
async def api_get_background_tasks(user: dict = Depends(get_current_teacher)):
    """Return the unified background task ledger for super-admin diagnostics."""
    with get_db_connection() as conn:
        _require_current_super_admin(conn, user)
        snapshot = build_background_task_ledger_snapshot(conn)
    return {"status": "success", **snapshot}


@router.get("/system/runtime-metrics", response_class=JSONResponse)
async def api_get_runtime_metrics(user: dict = Depends(get_current_teacher)):
    """Runtime metrics for the diagnostics page.

    /api/internal/* is not reachable from the public internet (nginx), so the
    browser reads the same snapshot through this super-admin endpoint.
    """
    with get_db_connection() as conn:
        _require_current_super_admin(conn, user)
    from ...app import internal_metrics

    return await internal_metrics()


@router.get("/system/ai-providers", response_class=JSONResponse)
async def api_get_ai_provider_health(user: dict = Depends(get_current_teacher)):
    """Vendor breaker state from the AI service (its /api/internal/* is compose-network only)."""
    with get_db_connection() as conn:
        _require_current_super_admin(conn, user)
    from ...core import ai_client

    try:
        response = await ai_client.get("/api/internal/provider-health", timeout=10.0)
    except httpx.HTTPError as exc:
        raise HTTPException(503, f"AI 服务不可达：{exc.__class__.__name__}") from exc
    if response.status_code != 200:
        raise HTTPException(503, f"AI 服务返回 HTTP {response.status_code}")
    return {**response.json(), "status": "success"}


@router.post("/system/ai-providers/{provider}/{action}", response_class=JSONResponse)
async def api_ai_provider_health_action(provider: str, action: str, user: dict = Depends(get_current_teacher)):
    """Manually open (trip) or close (reset) a vendor breaker; same effect as an automatic trip."""
    if action not in {"trip", "reset"} or not provider.isidentifier():
        raise HTTPException(400, "不支持的操作")
    with get_db_connection() as conn:
        _require_current_super_admin(conn, user)
    from ...core import ai_client

    try:
        response = await ai_client.post(f"/api/internal/provider-health/{provider}/{action}", timeout=10.0)
    except httpx.HTTPError as exc:
        raise HTTPException(503, f"AI 服务不可达：{exc.__class__.__name__}") from exc
    if response.status_code != 200:
        detail = ""
        try:
            detail = str(response.json().get("detail") or "")
        except ValueError:
            pass
        raise HTTPException(response.status_code if 400 <= response.status_code < 500 else 503, detail or f"AI 服务返回 HTTP {response.status_code}")
    label = "已手动熔断" if action == "trip" else "已恢复"
    print(f"[AUDIT] ai_provider_{action} provider={provider} by teacher={user.get('id')}")
    return {**response.json(), "status": "success", "message": f"{provider} {label}。"}


@router.post("/system/ai-jobs/{job_id:int}/requeue", response_class=JSONResponse)
async def api_requeue_ai_job(job_id: int, user: dict = Depends(get_current_teacher)):
    with get_db_connection() as conn:
        _require_current_super_admin(conn, user)
        try:
            job = requeue_ai_job(conn, job_id, reason=f"manual_requeue_by_teacher:{int(user['id'])}")
        except SignatureServiceError as exc:
            raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc
        except (ValueError, FileNotFoundError) as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        conn.commit()
    return {"status": "success", "message": "任务已重新排队。", "job": job}


@router.post("/system/ai-jobs/{job_id:int}/cancel", response_class=JSONResponse)
async def api_cancel_ai_job(job_id: int, user: dict = Depends(get_current_teacher)):
    with get_db_connection() as conn:
        _require_current_super_admin(conn, user)
        try:
            job = cancel_ai_job_by_id(conn, job_id, reason=f"cancelled_by_teacher:{int(user['id'])}")
        except SignatureServiceError as exc:
            raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        conn.commit()
    return {"status": "success", "message": "任务已取消；迟到结果不会被应用。", "job": job}


@router.get("/system/ai-usage", response_class=JSONResponse)
async def api_get_ai_usage_dashboard(user: dict = Depends(get_current_teacher)):
    with get_db_connection() as conn:
        _require_current_super_admin(conn, user)
        dashboard = build_ai_usage_dashboard(conn)
    return {"status": "success", "dashboard": dashboard}


@router.post("/system/ai-budgets/{class_offering_id:int}", response_class=JSONResponse)
async def api_update_ai_budget(class_offering_id: int, request: Request, user: dict = Depends(get_current_teacher)):
    payload = await _parse_json_request(request)
    with get_db_connection() as conn:
        _require_current_super_admin(conn, user)
        try:
            config = save_offering_ai_budget_config(conn, class_offering_id, payload)
        except AIUsageBudgetError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        conn.commit()
        dashboard = build_ai_usage_dashboard(conn)
    return {"status": "success", "message": "课程 AI 周预算已更新。", "config": config, "dashboard": dashboard}


@router.get("/system/password-resets/{request_id}", response_class=JSONResponse)
async def api_get_password_reset_request_detail(
    request_id: int,
    user: dict = Depends(get_current_teacher),
):
    """查看单个找回密码申请详情及学生历史登录信息。"""
    with get_db_connection() as conn:
        request_row = conn.execute(
            """
            SELECT r.*,
                   s.name AS student_name,
                   s.student_id_number,
                   s.password_reset_required,
                   s.password_updated_at,
                   CASE WHEN s.hashed_password IS NULL OR s.hashed_password = '' THEN 0 ELSE 1 END AS has_password,
                   c.name AS current_class_name,
                   reviewer.name AS reviewer_name
            FROM student_password_reset_requests r
            JOIN students s ON s.id = r.student_id
            JOIN classes c ON c.id = r.class_id
            LEFT JOIN teachers reviewer ON reviewer.id = r.reviewed_by_teacher_id
            WHERE r.id = ?
              AND (
                    ? = 1
                    OR r.teacher_id = ?
                    OR c.created_by_teacher_id = ?
                    OR EXISTS (
                        SELECT 1 FROM class_offerings o
                        WHERE o.class_id = r.class_id
                          AND o.teacher_id = ?
                    )
              )
            """,
            (request_id, 1 if is_super_admin_teacher(conn, user["id"]) else 0, user["id"], user["id"], user["id"]),
        ).fetchone()

        if not request_row:
            raise HTTPException(status_code=404, detail="找回密码申请不存在。")

        login_history = list_student_login_history(conn, request_row["student_id"], limit=20)
        security_summary = build_student_security_summary(conn, request_row["student_id"])

    return {
        "status": "success",
        "request": dict(request_row),
        "login_history": login_history,
        "security_summary": security_summary,
    }


@router.post("/system/super-admin", response_class=JSONResponse)
async def api_update_super_admin_teacher(
    teacher_id: int = Form(...),
    user: dict = Depends(get_current_teacher),
):
    """兼容旧入口：为教师授予超管权限。"""
    with get_db_connection() as conn:
        _require_current_super_admin(conn, user, "只有当前超管教师可以调整超管身份。")
        try:
            teacher = grant_teacher_super_admin(conn, teacher_id=teacher_id)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        conn.commit()

    return {
        "status": "success",
        "message": f"已授予 {teacher['name']} 超管权限。",
        "teacher": teacher,
    }


@router.get("/system/organizations/tree", response_class=JSONResponse)
async def api_list_organization_tree(
    q: str = "",
    include_inactive: int = 0,
    user: dict = Depends(get_current_teacher),
):
    with get_db_connection() as conn:
        _require_current_super_admin(conn, user)
        return {
            "status": "success",
            **list_organization_tree(
                conn,
                query=q,
                include_inactive=bool(int(include_inactive or 0)),
            ),
        }


@router.get("/system/organizations/schools", response_class=JSONResponse)
async def api_list_organization_school_options(
    q: str = "",
    include_inactive: int = 0,
    user: dict = Depends(get_current_teacher),
):
    with get_db_connection() as conn:
        _require_current_super_admin(conn, user)
        return {
            "status": "success",
            "items": list_school_options(
                conn,
                query=q,
                include_inactive=bool(int(include_inactive or 0)),
            ),
        }


@router.post("/system/organizations/schools", response_class=JSONResponse)
async def api_create_organization_school(request: Request, user: dict = Depends(get_current_teacher)):
    payload = await _parse_json_request(request)
    with get_db_connection() as conn:
        _require_current_super_admin(conn, user)
        try:
            item = create_school(
                conn,
                school_code=str(payload.get("school_code") or ""),
                school_name=str(payload.get("school_name") or ""),
                display_order=int(payload.get("display_order") or 0),
                actor_teacher_id=int(user["id"]),
            )
        except (OrganizationManagementError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        conn.commit()
    return {"status": "success", "message": "学校已保存。", "item": item}


@router.patch("/system/organizations/schools/{school_id:int}", response_class=JSONResponse)
async def api_update_organization_school(
    school_id: int,
    request: Request,
    user: dict = Depends(get_current_teacher),
):
    payload = await _parse_json_request(request)
    with get_db_connection() as conn:
        _require_current_super_admin(conn, user)
        try:
            item = update_school(
                conn,
                school_id=school_id,
                school_name=str(payload.get("school_name") or ""),
                display_order=int(payload.get("display_order") or 0),
                is_active=_form_bool(payload.get("is_active", "1")),
                actor_teacher_id=int(user["id"]),
            )
        except (OrganizationManagementError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        conn.commit()
    return {"status": "success", "message": "学校已更新。", "item": item}


@router.delete("/system/organizations/schools/{school_id:int}", response_class=JSONResponse)
async def api_delete_organization_school(school_id: int, user: dict = Depends(get_current_teacher)):
    with get_db_connection() as conn:
        _require_current_super_admin(conn, user)
        try:
            item = delete_school(conn, school_id=school_id, actor_teacher_id=int(user["id"]))
        except OrganizationManagementError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        conn.commit()
    return {"status": "success", "message": "学校已停用，历史资源不会被删除。", "item": item}


@router.post("/system/organizations/colleges", response_class=JSONResponse)
async def api_create_organization_college(request: Request, user: dict = Depends(get_current_teacher)):
    payload = await _parse_json_request(request)
    with get_db_connection() as conn:
        _require_current_super_admin(conn, user)
        try:
            item = create_college(
                conn,
                school_code=str(payload.get("school_code") or ""),
                college_name=str(payload.get("college_name") or ""),
                display_order=int(payload.get("display_order") or 0),
                actor_teacher_id=int(user["id"]),
            )
        except (OrganizationManagementError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        conn.commit()
    return {"status": "success", "message": "学院已保存。", "item": item}


@router.patch("/system/organizations/colleges/{college_id:int}", response_class=JSONResponse)
async def api_update_organization_college(
    college_id: int,
    request: Request,
    user: dict = Depends(get_current_teacher),
):
    payload = await _parse_json_request(request)
    with get_db_connection() as conn:
        _require_current_super_admin(conn, user)
        try:
            item = update_college(
                conn,
                college_id=college_id,
                college_name=str(payload.get("college_name") or ""),
                display_order=int(payload.get("display_order") or 0),
                is_active=_form_bool(payload.get("is_active", "1")),
                actor_teacher_id=int(user["id"]),
            )
        except (OrganizationManagementError, ValueError, sqlite3.IntegrityError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        conn.commit()
    return {"status": "success", "message": "学院已更新。", "item": item}


@router.delete("/system/organizations/colleges/{college_id:int}", response_class=JSONResponse)
async def api_delete_organization_college(college_id: int, user: dict = Depends(get_current_teacher)):
    with get_db_connection() as conn:
        _require_current_super_admin(conn, user)
        try:
            item = delete_college(conn, college_id=college_id, actor_teacher_id=int(user["id"]))
        except OrganizationManagementError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        conn.commit()
    return {"status": "success", "message": "学院已停用，历史资源不会被删除。", "item": item}


@router.post("/system/organizations/departments", response_class=JSONResponse)
async def api_create_organization_department(request: Request, user: dict = Depends(get_current_teacher)):
    payload = await _parse_json_request(request)
    with get_db_connection() as conn:
        _require_current_super_admin(conn, user)
        try:
            item = create_department(
                conn,
                school_code=str(payload.get("school_code") or ""),
                college_name=str(payload.get("college_name") or ""),
                department_name=str(payload.get("department_name") or ""),
                display_order=int(payload.get("display_order") or 0),
                actor_teacher_id=int(user["id"]),
            )
        except (OrganizationManagementError, ValueError, sqlite3.IntegrityError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        conn.commit()
    return {"status": "success", "message": "系部已保存。", "item": item}


@router.patch("/system/organizations/departments/{department_id:int}", response_class=JSONResponse)
async def api_update_organization_department(
    department_id: int,
    request: Request,
    user: dict = Depends(get_current_teacher),
):
    payload = await _parse_json_request(request)
    with get_db_connection() as conn:
        _require_current_super_admin(conn, user)
        try:
            item = update_department(
                conn,
                department_id=department_id,
                department_name=str(payload.get("department_name") or ""),
                display_order=int(payload.get("display_order") or 0),
                is_active=_form_bool(payload.get("is_active", "1")),
                actor_teacher_id=int(user["id"]),
            )
        except (OrganizationManagementError, ValueError, sqlite3.IntegrityError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        conn.commit()
    return {"status": "success", "message": "系部已更新。", "item": item}


@router.delete("/system/organizations/departments/{department_id:int}", response_class=JSONResponse)
async def api_delete_organization_department(department_id: int, user: dict = Depends(get_current_teacher)):
    with get_db_connection() as conn:
        _require_current_super_admin(conn, user)
        try:
            item = delete_department(conn, department_id=department_id, actor_teacher_id=int(user["id"]))
        except OrganizationManagementError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        conn.commit()
    return {"status": "success", "message": "系部已停用，历史资源不会被删除。", "item": item}


@router.get("/system/agent-keys/status", response_class=JSONResponse)
async def api_get_agent_key_dashboard(user: dict = Depends(get_current_teacher)):
    with get_db_connection() as conn:
        _require_current_super_admin(conn, user)
        dashboard = build_agent_key_dashboard(conn)
    return {"status": "success", "dashboard": dashboard}


@router.post("/system/agent-keys", response_class=JSONResponse)
async def api_create_agent_key(request: Request, user: dict = Depends(get_current_teacher)):
    payload = await _parse_json_request(request)
    with get_db_connection() as conn:
        _require_current_super_admin(conn, user)
    try:
        prepared = agent_keys.prepare_agent_api_key(payload)
        test_result = None
        if prepared["test_on_save"] or prepared["make_active"]:
            test_result = await agent_keys.test_agent_api_key_value(
                api_key=prepared["api_key"], base_url=prepared["base_url"], model=prepared["model"])
        with get_db_connection() as conn:
            _require_current_super_admin(conn, user)
            result = create_agent_api_key(conn, prepared, teacher_id=int(user["id"]), test_result=test_result)
            conn.commit()
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    status_value = "success" if result.get("saved") else "warning"
    return {
        "status": status_value,
        "message": result.get("message") or ("Agent API Key 已保存。" if result.get("saved") else "Agent API Key 测试失败，未保存。"),
        **result,
    }


async def _test_agent_key_configuration(key_id: int, user: dict, *, activate: bool = False):
    try:
        with get_db_connection() as conn:
            _require_current_super_admin(conn, user)
            item, secret = agent_keys.load_agent_api_key_secret(conn, key_id)
            expected = configuration_generation(item)
        probe = await agent_keys.test_agent_api_key_value(
            api_key=secret, base_url=item["base_url"], model=item["model"])
        with get_db_connection() as conn:
            _require_current_super_admin(conn, user)
            result = agent_keys.record_saved_agent_key_test(
                conn, key_id, teacher_id=int(user["id"]), expected_configuration=expected,
                result=probe, activate=activate)
            conn.commit()
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    test_status = (result.get("test_result") or {}).get("status")
    return {
        "status": "success" if test_status == "valid" else "warning",
        "message": result.get("message") or "测试完成。",
        **result,
    }


@router.post("/system/agent-keys/{key_id}/test", response_class=JSONResponse)
async def api_test_agent_key(key_id: int, user: dict = Depends(get_current_teacher)):
    return await _test_agent_key_configuration(key_id, user)


@router.post("/system/agent-keys/{key_id}/activate", response_class=JSONResponse)
async def api_activate_agent_key(key_id: int, user: dict = Depends(get_current_teacher)):
    return await _test_agent_key_configuration(key_id, user, activate=True)


@router.delete("/system/agent-keys/{key_id}", response_class=JSONResponse)
async def api_delete_agent_key(key_id: int, user: dict = Depends(get_current_teacher)):
    with get_db_connection() as conn:
        _require_current_super_admin(conn, user)
        try:
            result = delete_agent_api_key(conn, key_id)
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        conn.commit()
    return {"status": "success", **result}


@router.post("/system/agent-keys/usage/refresh", response_class=JSONResponse)
async def api_refresh_agent_runtime_usage(user: dict = Depends(get_current_teacher)):
    with get_db_connection() as conn:
        _require_current_super_admin(conn, user)
        usage = await fetch_agent_runtime_usage(conn, teacher_id=int(user["id"]))
        conn.commit()
        dashboard = build_agent_key_dashboard(conn)
    return {"status": usage.get("status") or "success", "usage": usage, "dashboard": dashboard}


@router.post("/system/teachers", response_class=JSONResponse)
async def api_create_teacher_account(
    name: str = Form(...),
    email: str = Form(...),
    password: str = Form(...),
    is_super_admin: str = Form(default=""),
    school_code: str = Form(default=""),
    school_name: str = Form(default=""),
    college: str = Form(default=""),
    department: str = Form(default=""),
    employee_number: str = Form(default=""),
    user: dict = Depends(get_current_teacher),
):
    """新增教师账号，仅超管可用。"""
    from ...services.teacher_account_service import lock_teacher_account_management
    with get_db_connection() as conn:
        lock_teacher_account_management(conn)
        _require_current_super_admin(conn, user)
        try:
            teacher = create_teacher_account(
                conn,
                actor_teacher_id=int(user["id"]),
                name=name,
                email=email,
                password=password,
                is_super_admin=_form_bool(is_super_admin),
                school_code=school_code,
                school_name=school_name,
                college=college,
                department=department,
                employee_number=employee_number,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        detail = _teacher_detail_payload(conn, user, teacher["id"])
        conn.commit()
    return {"status": "success", "message": "教师账号已创建。", **detail}


@router.post("/system/teachers/{teacher_id}", response_class=JSONResponse)
async def api_update_teacher_account(
    teacher_id: int,
    name: str = Form(...),
    email: str = Form(...),
    phone: str = Form(default=""),
    wechat: str = Form(default=""),
    qq: str = Form(default=""),
    homepage_url: str = Form(default=""),
    description: str = Form(default=""),
    school_code: str = Form(default=""),
    school_name: str = Form(default=""),
    college: str = Form(default=""),
    department: str = Form(default=""),
    employee_number: str = Form(default=""),
    expected_revision: str = Form(default=""),
    user: dict = Depends(get_current_teacher),
):
    """修改教师账号资料，仅超管可用。"""
    with get_db_connection() as conn:
        before = _begin_teacher_change(conn, user, teacher_id, expected_revision)
        try:
            teacher = update_teacher_account(
                conn,
                teacher_id=teacher_id,
                name=name,
                email=email,
                phone=phone,
                wechat=wechat,
                qq=qq,
                homepage_url=homepage_url,
                description=description,
                school_code=school_code,
                school_name=school_name,
                college=college,
                department=department,
                employee_number=employee_number,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        detail = _finish_teacher_change(conn, user, before)
        conn.commit()
    return {"status": "success", "message": "教师资料已更新。", **detail}


@router.post("/system/teachers/{teacher_id}/memberships", response_class=JSONResponse)
async def api_upsert_teacher_membership(
    teacher_id: int,
    school_code: str = Form(default=""),
    school_name: str = Form(default=""),
    college: str = Form(default=""),
    department: str = Form(default=""),
    is_primary: str = Form(default=""),
    employee_number: str = Form(default=""),
    expected_revision: str = Form(default=""),
    user: dict = Depends(get_current_teacher),
):
    """为教师新增或恢复一个学校任教归属；同一学校只保留一个系部归属。"""
    with get_db_connection() as conn:
        before = _begin_teacher_change(conn, user, teacher_id, expected_revision)
        try:
            membership = upsert_teacher_membership(
                conn,
                teacher_id=teacher_id,
                school_code=school_code,
                school_name=school_name,
                college=college,
                department=department,
                is_primary=_form_bool(is_primary),
                actor_teacher_id=int(user["id"]),
                employee_number=employee_number,
            )
            teacher = get_teacher_account(conn, teacher_id)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        detail = _finish_teacher_change(conn, user, before)
        conn.commit()
    return {"status": "success", "message": "任教归属已保存。", "membership": membership, **detail}


@router.post("/system/teachers/{teacher_id}/memberships/{membership_id}/primary", response_class=JSONResponse)
async def api_set_teacher_primary_membership(
    teacher_id: int,
    membership_id: int,
    expected_revision: str = Form(default=""),
    user: dict = Depends(get_current_teacher),
):
    """设置教师默认任教归属，并同步教师主档案上的组织字段。"""
    with get_db_connection() as conn:
        before = _begin_teacher_change(conn, user, teacher_id, expected_revision)
        try:
            membership = set_teacher_primary_membership(
                conn,
                teacher_id=teacher_id,
                membership_id=membership_id,
            )
            teacher = get_teacher_account(conn, teacher_id)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        detail = _finish_teacher_change(conn, user, before)
        conn.commit()
    return {"status": "success", "message": "默认任教归属已更新。", "membership": membership, **detail}


@router.delete("/system/teachers/{teacher_id}/memberships/{membership_id}", response_class=JSONResponse)
async def api_deactivate_teacher_membership(
    teacher_id: int,
    membership_id: int,
    expected_revision: str = Form(default=""),
    user: dict = Depends(get_current_teacher),
):
    """停用教师的一个任教归属；至少保留一个启用归属。"""
    with get_db_connection() as conn:
        before = _begin_teacher_change(conn, user, teacher_id, expected_revision)
        try:
            membership = deactivate_teacher_membership(
                conn,
                teacher_id=teacher_id,
                membership_id=membership_id,
                actor_teacher_id=int(user["id"]),
            )
            teacher = get_teacher_account(conn, teacher_id)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        detail = _finish_teacher_change(conn, user, before)
        conn.commit()
    return {"status": "success", "message": "任教归属已停用。", "membership": membership, **detail}


@router.post("/system/teachers/{teacher_id}/reset-password", response_class=JSONResponse)
async def api_reset_teacher_account_password(
    teacher_id: int,
    password: str = Form(...),
    expected_revision: str = Form(default=""),
    user: dict = Depends(get_current_teacher),
):
    """重置教师账号密码，仅超管可用。"""
    with get_db_connection() as conn:
        before = _begin_teacher_change(conn, user, teacher_id, expected_revision)
        try:
            teacher = reset_teacher_password(conn, teacher_id=teacher_id, password=password)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        detail = _finish_teacher_change(conn, user, before, reset_password=True)
        conn.commit()

    return {
        "status": "success",
        "message": f"已重置 {teacher['name']} 的密码，并清理其当前登录会话。",
        **detail,
        "password_hint": TEACHER_PASSWORD_HINT,
    }


@router.post("/system/teachers/{teacher_id}/super-admin/grant", response_class=JSONResponse)
async def api_grant_teacher_account_super_admin(
    teacher_id: int,
    expected_revision: str = Form(default=""),
    user: dict = Depends(get_current_teacher),
):
    """授予教师超管权限，仅超管可用。"""
    with get_db_connection() as conn:
        before = _begin_teacher_change(conn, user, teacher_id, expected_revision)
        try:
            teacher = grant_teacher_super_admin(conn, teacher_id=teacher_id)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        detail = _finish_teacher_change(conn, user, before)
        conn.commit()
    return {"status": "success", "message": f"已授予 {teacher['name']} 超管权限。", **detail}


@router.post("/system/teachers/{teacher_id}/super-admin/revoke", response_class=JSONResponse)
async def api_revoke_teacher_account_super_admin(
    teacher_id: int,
    expected_revision: str = Form(default=""),
    user: dict = Depends(get_current_teacher),
):
    """撤销教师超管权限，仅超管可用。"""
    with get_db_connection() as conn:
        before = _begin_teacher_change(conn, user, teacher_id, expected_revision)
        try:
            teacher = revoke_teacher_super_admin(conn, teacher_id=teacher_id)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        detail = _finish_teacher_change(conn, user, before)
        conn.commit()

    return {"status": "success", "message": f"已撤销 {teacher['name']} 的超管权限。", **detail}


@router.delete("/system/teachers/{teacher_id}", response_class=JSONResponse)
@router.post("/system/teachers/{teacher_id}/deactivate", response_class=JSONResponse)
async def api_delete_teacher_account(
    teacher_id: int,
    expected_revision: str = Form(default=""),
    user: dict = Depends(get_current_teacher),
):
    """Temporarily suspend login while keeping teaching history and memberships."""
    with get_db_connection() as conn:
        before = _begin_teacher_change(conn, user, teacher_id, expected_revision, allow_inactive=True)
        try:
            teacher = deactivate_teacher_account(
                conn,
                teacher_id=teacher_id,
                actor_teacher_id=int(user["id"]),
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        detail = _finish_teacher_change(conn, user, before)
        conn.commit()

    return {
        "status": "success",
        "message": f"已停用 {teacher['name']} 的登录账号，历史教学数据已保留。",
        **detail,
    }


@router.post("/system/teachers/{teacher_id}/activate", response_class=JSONResponse)
async def api_activate_teacher_account(
    teacher_id: int, expected_revision: str = Form(default=""), user: dict = Depends(get_current_teacher),
):
    from ...services.teacher_account_service import activate_teacher_account
    with get_db_connection() as conn:
        before = _begin_teacher_change(conn, user, teacher_id, expected_revision, allow_inactive=True)
        try:
            activate_teacher_account(conn, teacher_id=teacher_id, actor_teacher_id=int(user["id"]))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        detail = _finish_teacher_change(conn, user, before)
        conn.commit()
    return {"status": "success", "message": "教师账号已启用，任教归属已恢复；超管权限需另行授予。", **detail}


@router.post("/system/teachers/{teacher_id}/cancel", response_class=JSONResponse)
async def api_cancel_teacher_account(
    teacher_id: int, expected_revision: str = Form(default=""), user: dict = Depends(get_current_teacher),
):
    from ...services.teacher_account_service import cancel_teacher_account
    with get_db_connection() as conn:
        before = _begin_teacher_change(conn, user, teacher_id, expected_revision, allow_inactive=True)
        try:
            cancel_teacher_account(conn, teacher_id=teacher_id, actor_teacher_id=int(user["id"]))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        detail = _finish_teacher_change(conn, user, before)
        conn.commit()
    return {"status": "success", "message": "教师账号已注销，登录及关联已失效，历史教学数据完整保留。", **detail}


@router.get("/system/blog-crawler/status", response_class=JSONResponse)
async def api_get_blog_news_crawler_status(user: dict = Depends(get_current_teacher)):
    with get_db_connection() as conn:
        _require_current_super_admin(conn, user)
        dashboard = load_blog_news_crawler_dashboard(conn)
        dashboard["current_teacher_is_super_admin"] = is_super_admin_teacher(conn, user["id"])
    return {"status": "success", "dashboard": dashboard}


@router.post("/system/blog-crawler/config", response_class=JSONResponse)
async def api_update_blog_news_crawler_config(request: Request, user: dict = Depends(get_current_teacher)):
    try:
        payload = await request.json()
    except json.JSONDecodeError:
        raise HTTPException(status_code=400, detail="请求数据格式不正确。")
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="请求数据格式不正确。")

    with get_db_connection() as conn:
        _require_current_super_admin(conn, user)
        config = update_blog_news_crawler_config(conn, payload, teacher_id=user["id"])
        conn.commit()
    return {"status": "success", "message": "AI 博客管家设置已保存。", "config": config}


@router.post("/system/blog-crawler/run", response_class=JSONResponse)
async def api_enqueue_blog_news_crawler_run(user: dict = Depends(get_current_teacher)):
    with get_db_connection() as conn:
        _require_current_super_admin(conn, user)
        run = enqueue_blog_news_crawler_run(conn, trigger_source="manual")
        conn.commit()
    return {"status": "success", "message": "已加入执行队列。", "run": run}


@router.post("/system/blog-crawler/cancel-pending", response_class=JSONResponse)
async def api_cancel_blog_news_crawler_pending_runs(user: dict = Depends(get_current_teacher)):
    with get_db_connection() as conn:
        _require_current_super_admin(conn, user)
        count = cancel_pending_blog_news_crawler_runs(conn)
        conn.commit()
    return {"status": "success", "message": f"已取消 {count} 个待执行任务。", "cancelled_count": count}


@router.post("/system/password-resets/{request_id}/approve", response_class=JSONResponse)
async def api_approve_password_reset_request(
    request_id: int,
    review_note: str = Form(default=""),
    user: dict = Depends(get_current_teacher),
):
    """教师通过学生找回密码申请。"""
    from ...services.account_credentials_service import credentials_changed, prepare_credentials_change
    with get_db_connection() as conn:
        request_row = conn.execute(
            """
            SELECT r.id, r.student_id, r.teacher_id, r.status
            FROM student_password_reset_requests r
            JOIN classes c ON c.id = r.class_id
            WHERE r.id = ?
              AND (
                    ? = 1
                    OR r.teacher_id = ?
                    OR c.created_by_teacher_id = ?
                    OR EXISTS (
                        SELECT 1 FROM class_offerings o
                        WHERE o.class_id = r.class_id
                          AND o.teacher_id = ?
                    )
              )
            """,
            (request_id, 1 if is_super_admin_teacher(conn, user["id"]) else 0, user["id"], user["id"], user["id"]),
        ).fetchone()
        if not request_row:
            raise HTTPException(status_code=404, detail="找回密码申请不存在。")
        if request_row["status"] != "pending":
            raise HTTPException(status_code=400, detail="该申请当前不能再执行通过操作。")

        prepare_credentials_change(conn, role="student", user_id=int(request_row["student_id"]))
        reviewed_at = datetime.now().isoformat()
        changed = conn.execute(
            """
            UPDATE student_password_reset_requests
            SET status = 'approved', reviewed_at = ?, reviewed_by_teacher_id = ?, review_note = ?
            WHERE id = ? AND status = 'pending'
            """,
            (reviewed_at, user["id"], review_note.strip(), request_id),
        )
        if changed.rowcount != 1:
            raise HTTPException(status_code=409, detail="找回密码申请已被处理，请刷新后核对。")
        credentials_changed(conn, role="student", user_id=int(request_row["student_id"]), invalidate_sessions=True)
        conn.execute(
            """
            UPDATE students
            SET password_reset_required = 1
            WHERE id = ?
            """,
            (request_row["student_id"],),
        )
        mark_password_reset_request_notification_read(conn, request_id, user["id"])
        conn.commit()

    return {
        "status": "success",
        "message": "已通过该申请，学生可重新使用姓名和学号登录并设置新密码。",
    }


@router.post("/system/password-resets/{request_id}/reject", response_class=JSONResponse)
async def api_reject_password_reset_request(
    request_id: int,
    review_note: str = Form(default=""),
    user: dict = Depends(get_current_teacher),
):
    """教师拒绝学生找回密码申请。"""
    with get_db_connection() as conn:
        request_row = conn.execute(
            """
            SELECT r.id, r.status
            FROM student_password_reset_requests r
            JOIN classes c ON c.id = r.class_id
            WHERE r.id = ?
              AND (
                    ? = 1
                    OR r.teacher_id = ?
                    OR c.created_by_teacher_id = ?
                    OR EXISTS (
                        SELECT 1 FROM class_offerings o
                        WHERE o.class_id = r.class_id
                          AND o.teacher_id = ?
                    )
              )
            """,
            (request_id, 1 if is_super_admin_teacher(conn, user["id"]) else 0, user["id"], user["id"], user["id"]),
        ).fetchone()
        if not request_row:
            raise HTTPException(status_code=404, detail="找回密码申请不存在。")
        if request_row["status"] != "pending":
            raise HTTPException(status_code=400, detail="该申请当前不能再执行拒绝操作。")

        conn.execute(
            """
            UPDATE student_password_reset_requests
            SET status = 'rejected', reviewed_at = ?, reviewed_by_teacher_id = ?, review_note = ?
            WHERE id = ?
            """,
            (datetime.now().isoformat(), user["id"], review_note.strip(), request_id),
        )
        mark_password_reset_request_notification_read(conn, request_id, user["id"])
        conn.commit()

    return {"status": "success", "message": "已拒绝该找回密码申请。"}


@router.post("/system/repair-submission-files", response_class=JSONResponse)
async def api_repair_submission_files(user: dict = Depends(get_current_teacher)):
    """Repair stale stored_path entries and recover orphaned submission files.

    This is an administrative action that:
    1. Fixes stored_path values that point to wrong drives / directories
    2. Discovers files on disk with no DB record and reconstructs entries
    """
    try:
        with get_db_connection() as conn:
            _require_current_super_admin(conn, user)
            report = run_full_alignment(conn)
    except Exception as exc:
        traceback.print_exc()
        raise HTTPException(500, f"修复失败: {exc}")

    return {
        "status": "success",
        "message": (
            f"路径修复: {report['stale_path_repair']['paths_repaired']} 条已修复, "
            f"{report['stale_path_repair']['paths_still_missing']} 条仍缺失; "
            f"孤立文件恢复: {report['orphan_recovery']['orphan_files_recovered']} 个文件已恢复, "
            f"{report['orphan_recovery']['orphan_submissions_created']} 条提交记录已重建"
        ),
        "report": report,
    }
