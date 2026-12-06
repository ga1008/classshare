from .common import *
from fastapi import Response
from fastapi.routing import APIRoute
from starlette.datastructures import MutableHeaders
from ...services.student_auth_service import build_password_reset_class_hint, matches_password_reset_class
from ...services.remember_login_service import clear_remember_cookie, update_remember_after_login
from ...services.remember_login_service import current_selector as _remember_selector
from ...services.remember_login_service import revoke_remember_selector as _revoke_remember_selector


def forget_this_device(request, *, conn=None) -> None:
    selector = _remember_selector(request)
    if not selector:
        return
    if conn is not None:
        _revoke_remember_selector(conn, selector, "logout")
    else:
        with get_db_connection() as active_conn:
            _revoke_remember_selector(active_conn, selector, "logout")
            active_conn.commit()


class _AuthRoute(APIRoute):
    async def handle(self, scope, receive, send):
        # Wrap the route's final ASGI response, including the existing exception
        # handlers' JSON/redirects and FastAPI validation errors. Do not replace
        # authentication or application error handling just to add this header.
        async def send_no_store(message):
            if scope["method"] == "POST" and message["type"] == "http.response.start":
                MutableHeaders(scope=message)["Cache-Control"] = "no-store"
            await send(message)

        await super().handle(scope, receive, send_no_store)


router = APIRouter(route_class=_AuthRoute)


def _login_form_error(request, *, role, next_url, message, identifier="", email="", school_name="", status_code=400):
    return templates.TemplateResponse(
        request,
        "teacher_login_v4.html" if role == "teacher" else "student_login_v4.html",
        {**_build_login_page_context(
            request, next_url, login_error=message,
            login_identifier=identifier, login_email=email,
        ), "login_school_name": school_name},
        status_code=status_code,
        headers={"Cache-Control": "no-store"},
    )


def _wants_remember(value) -> bool:
    return str(value or "").strip().lower() in {"1", "true", "on", "yes"}


def _student_login_redirect(student_row, client_ip, safe_next, *, request=None, remember=False, access_token=None):
    if access_token is None:
        access_token, _ = _build_student_login_token(student_row, client_ip)
    response = RedirectResponse(url=safe_next, status_code=status.HTTP_303_SEE_OTHER)
    apply_access_token_cookie(response, access_token)
    if request is not None:
        update_remember_after_login(request, response, access_token, remember)
    response.set_cookie("cultivation_reveal", "1", max_age=60, httponly=False, samesite="lax")
    return response


def _student_auth_flow_page(
    request, *, step, next_url=None, error="", status_code=200,
    name="", student_id_number="", class_name="", setup_token="", student=None,
):
    # Explicit fields only: never pass submitted passwords or the full form to
    # Jinja. A verified setup token is carried in the POST body, never the URL.
    context = _build_login_page_context(request, next_url)
    context.update({
        "auth_step": step, "auth_error": error, "auth_name": name,
        "auth_student_id_number": student_id_number, "auth_class_name": class_name,
        "setup_token": setup_token, "auth_student": student,
        "identity_entry_url": build_login_url("/student/login/identity", context["next_url"]),
        "forgot_entry_url": build_login_url("/student/password/forgot", context["next_url"]),
    })
    return templates.TemplateResponse(
        request, "student_auth_flow_v4.html", context, status_code=status_code,
        headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"},
    )


@router.get("/student/login/identity", response_class=HTMLResponse)
def student_identity_login_page(request: Request, next: Optional[str] = None):
    return _student_auth_flow_page(request, step="identity", next_url=next)


@router.post("/student/login/identity", response_class=HTMLResponse)
def handle_student_identity_login(
    request: Request, name: str = Form(default=""), student_id_number: str = Form(default=""),
    next: Optional[str] = Form(default=None),
):
    safe_next = sanitize_next_path(next, fallback="/dashboard")
    name, student_id_number = name.strip(), student_id_number.strip()
    try:
        if not name or not student_id_number:
            raise HTTPException(status_code=400, detail="请填写姓名和学号。")
        result = _perform_student_identity_login(name, student_id_number, safe_next)
    except HTTPException as exc:
        if exc.status_code not in {400, 403, 409}:
            raise
        return _student_auth_flow_page(
            request, step="identity", next_url=safe_next, error=str(exc.detail),
            status_code=exc.status_code, name=name, student_id_number=student_id_number,
        )
    return _student_auth_flow_page(
        request, step="setup", next_url=safe_next,
        setup_token=result["setup_token"], student=result["student"],
    )


@router.post("/student/password/setup", response_class=HTMLResponse)
async def handle_student_password_setup(
    request: Request, setup_token: str = Form(default=""), password: str = Form(default=""),
    confirm_password: str = Form(default=""), next: Optional[str] = Form(default=None),
):
    try:
        student_row, client_ip, safe_next, _, access_token = await _perform_student_password_setup(
            request, setup_token, password, confirm_password, next,
        )
    except HTTPException as exc:
        if exc.status_code not in {400, 403, 404}:
            raise
        payload = decode_password_setup_token(setup_token)
        # Only a password-input error can retry this token. Expired, missing or
        # rejected account state returns to identity without retaining it.
        retry = bool(payload and payload.get("student_id")) and (
            password != confirm_password or bool(validate_student_password(password))
        )
        return await run_in_threadpool(_student_auth_flow_page,
            request, step="setup" if retry else "identity",
            next_url=next or (payload or {}).get("next"), error=str(exc.detail),
            status_code=exc.status_code, setup_token=setup_token if retry else "",
        )
    return await run_in_threadpool(_student_login_redirect, student_row, client_ip, safe_next,
                                   request=request, remember=False, access_token=access_token)


@router.get("/student/password/forgot", response_class=HTMLResponse)
def student_password_forgot_page(request: Request, next: Optional[str] = None):
    return _student_auth_flow_page(request, step="forgot", next_url=next)


@router.post("/student/password/forgot", response_class=HTMLResponse)
def handle_student_password_forgot(
    request: Request, name: str = Form(default=""), student_id_number: str = Form(default=""),
    class_name: str = Form(default=""), next: Optional[str] = Form(default=None),
):
    name, student_id_number, class_name = name.strip(), student_id_number.strip(), class_name.strip()
    try:
        if not name or not student_id_number or not class_name:
            raise HTTPException(status_code=400, detail="请填写姓名、学号和班级名称。")
        if len(class_name) > 100:
            raise HTTPException(status_code=400, detail="班级名称不能超过 100 个字符。")
        _perform_student_password_forgot(request, name, student_id_number, class_name)
    except HTTPException as exc:
        if exc.status_code not in {400, 403}:
            raise
        return _student_auth_flow_page(
            request, step="forgot", next_url=next, error=str(exc.detail), status_code=exc.status_code,
            name=name, student_id_number=student_id_number, class_name=class_name,
        )
    # A server-rendered confirmation avoids an unverified ?success= query or a
    # new flash/session store. A resubmission still uses the service's guard.
    return _student_auth_flow_page(request, step="submitted", next_url=next)


@router.get("/", response_class=HTMLResponse)
async def root(request: Request, user: Optional[dict] = Depends(get_current_user_optional)):
    """根目录，根据登录状态重定向到仪表盘或学生登录页。

    保留原始查询串，否则像 ``/?agent_task=123`` 这类深链会在跳转到 /dashboard 时
    丢掉参数，导致通知里的「查看详情」只跳到首页、打不开对应任务面板。
    """
    query = request.url.query
    if user:
        target = f"/dashboard?{query}" if query else "/dashboard"
        return RedirectResponse(url=target, status_code=status.HTTP_303_SEE_OTHER)
    return RedirectResponse(url="/student/login", status_code=status.HTTP_303_SEE_OTHER)


def _already_signed_in_redirect(user: Optional[dict], role: str, next_url: Optional[str]):
    """保持登录 makes a login page reachable while signed in; go on to ``next``."""
    if not user or str(user.get("role") or "") != role:
        return None
    return RedirectResponse(url=sanitize_next_path(next_url, fallback="/dashboard"),
                            status_code=status.HTTP_303_SEE_OTHER)


@router.get("/student/login", response_class=HTMLResponse)
async def student_login_page(request: Request, next: Optional[str] = None,
                             user: Optional[dict] = Depends(get_current_user_optional)):
    redirect = _already_signed_in_redirect(user, "student", next)
    if redirect is not None:
        return redirect
    # V4.0 不再需要 class_name 和 course_name
    return templates.TemplateResponse(
        request,
        "student_login_v4.html",
        _build_login_page_context(request, next),
    )


@router.get("/teacher/login", response_class=HTMLResponse)
async def teacher_login_page(request: Request, next: Optional[str] = None,
                             user: Optional[dict] = Depends(get_current_user_optional)):
    redirect = _already_signed_in_redirect(user, "teacher", next)
    if redirect is not None:
        return redirect
    return templates.TemplateResponse(
        request,
        "teacher_login_v4.html",
        _build_login_page_context(request, next),
    )


@router.get("/teacher/register", response_class=HTMLResponse)
async def teacher_register_page(request: Request):
    return templates.TemplateResponse(
        request,
        "status.html",
        {
            "request": request,
            "success": False,
            "message": "教师账号已改为由超管教师统一创建，请联系系统超管开通账号。",
            "back_url": "/teacher/login",
        },
        status_code=status.HTTP_403_FORBIDDEN,
        headers={"Cache-Control": "no-store"},
    )


@router.get("/auth/forbidden", response_class=HTMLResponse)
async def permission_warning_page(
    request: Request,
    next: Optional[str] = None,
    required_role: Optional[str] = None,
    user: Optional[dict] = Depends(get_current_user_optional),
):
    safe_next = sanitize_next_path(next, fallback="/dashboard")
    effective_required_role = required_role or infer_required_role_from_path(safe_next.split("?", 1)[0])
    if not user:
        login_path = "/teacher/login" if effective_required_role == "teacher" else "/student/login"
        response = RedirectResponse(
            url=build_login_url(login_path, safe_next),
            status_code=status.HTTP_303_SEE_OTHER,
        )
        clear_access_token_cookie(response)
        return response

    user_hint = user
    current_role = user_hint.get("role")

    return templates.TemplateResponse(request, "permission_denied.html", {
        "request": request,
        "next_url": safe_next,
        "current_user": user_hint,
        "current_role_label": get_role_label(current_role),
        "required_role": effective_required_role,
        "required_role_label": get_role_label(effective_required_role) if effective_required_role else "",
        "teacher_login_url": build_login_url("/teacher/login", safe_next),
        "student_login_url": build_login_url("/student/login", safe_next),
        "dashboard_url": "/dashboard" if user_hint else "/",
        "show_teacher_login": True,
        "permission_message": "当前账号已登录，但没有访问该页面或资源的权限。",
    })


@router.post("/api/student/login/password", response_class=JSONResponse)
async def api_student_password_login(
    request: Request,
    identifier: str = Form(),
    password: str = Form(),
    next: Optional[str] = Form(default=None),
    remember_me: Optional[str] = Form(default=None),
):
    """学生密码登录（姓名或学号 + 密码）。"""
    safe_next = sanitize_next_path(next, fallback="/dashboard")
    client_ip = get_client_ip(request)
    user_agent = request.headers.get("user-agent", "")

    student_row, login_count, access_token = await _perform_student_password_login(
        identifier=identifier.strip(), password=password, client_ip=client_ip, user_agent=user_agent,
    )
    return await run_in_threadpool(_build_student_login_json_response,
        student_row=student_row,
        client_ip=client_ip,
        safe_next=safe_next,
        login_count=login_count,
        request=request,
        remember=_wants_remember(remember_me),
        access_token=access_token,
    )


@router.post("/api/student/login/identity", response_class=JSONResponse)
def api_student_identity_login(
    request: Request,
    name: str = Form(),
    student_id_number: str = Form(),
    next: Optional[str] = Form(default=None),
):
    """学生首次登录/找回密码后重设密码前的身份核验。"""
    safe_next = sanitize_next_path(next, fallback="/dashboard")
    return _perform_student_identity_login(name, student_id_number, safe_next)


def _perform_student_identity_login(name, student_id_number, safe_next):
    """One identity check and setup-token contract for JSON and native forms."""

    with get_db_connection() as conn:
        student_row = get_student_auth_record_by_identity(conn, name, student_id_number)
        if not student_row:
            raise HTTPException(status_code=400, detail="登录失败：姓名或学号错误。")
        _ensure_student_can_login(student_row)
        if not can_student_use_identity_login(student_row):
            raise HTTPException(status_code=409, detail="该账号已设置密码，请使用密码登录。")

        flow_type = "first_login"
        approved_request = None
        if student_row["password_reset_required"]:
            flow_type = "password_reset"
            approved_request = conn.execute(
                """
                SELECT id
                FROM student_password_reset_requests
                WHERE student_id = ? AND status = 'approved'
                ORDER BY reviewed_at DESC, id DESC
                LIMIT 1
                """,
                (student_row["id"],),
            ).fetchone()

        setup_token = build_password_setup_token(
            student_id=student_row["id"],
            next_path=safe_next,
            flow_type=flow_type,
            reset_request_id=approved_request["id"] if approved_request else None,
        )

    return {
        "status": "success",
        "message": "身份核验通过，请先设置登录密码。",
        "setup_token": setup_token,
        "flow_type": flow_type,
        "password_policy_hint": PASSWORD_POLICY_HINT,
        "student": {
            "name": student_row["name"],
            "student_id_number": student_row["student_id_number"],
            "class_name": student_row["class_name"],
        },
    }


@router.post("/api/student/password/setup", response_class=JSONResponse)
async def api_student_password_setup(
    request: Request,
    setup_token: str = Form(),
    password: str = Form(),
    confirm_password: str = Form(),
    next: Optional[str] = Form(default=None),
):
    """完成学生首次设密或重置后设密，并自动登录。"""
    student_row, client_ip, safe_next, login_count, access_token = await _perform_student_password_setup(
        request, setup_token, password, confirm_password, next,
    )
    return await run_in_threadpool(_build_student_login_json_response,
        student_row=student_row, client_ip=client_ip,
        safe_next=safe_next, login_count=login_count,
        request=request, remember=False, access_token=access_token,
    )


async def _perform_student_password_setup(request, setup_token, password, confirm_password, next_url):
    """Keep credential locks, account recheck and writes shared by both adapters."""
    from ...services.account_credentials_service import credentials_changed, prepare_credentials_change
    from ...services.password_verification_service import hash_setup_password
    from ...dependencies import _begin_session_cache_write, _publish_committed_access_token
    if password != confirm_password:
        raise HTTPException(status_code=400, detail="两次输入的密码不一致。")

    password_error = validate_student_password(password)
    if password_error:
        raise HTTPException(status_code=400, detail=password_error)

    token_payload = decode_password_setup_token(setup_token)
    if not token_payload:
        raise HTTPException(status_code=400, detail="设密凭证已失效，请重新进行身份验证。")
    if not token_payload.get("student_id"):
        raise HTTPException(status_code=400, detail="设密凭证无效，请重新进行身份验证。")

    safe_next = sanitize_next_path(next_url or token_payload.get("next"), fallback="/dashboard")
    flow_type = str(token_payload.get("flow_type") or "first_login")
    client_ip = get_client_ip(request)
    user_agent = request.headers.get("user-agent", "")
    # Hashing can queue behind other CPU work; no connection/actor lock is held.
    encoded = await hash_setup_password(password)

    def finish_setup():
        with get_db_connection() as conn:
            prepare_credentials_change(conn, role="student", user_id=int(token_payload["student_id"]))
            if not decode_password_setup_token(setup_token):
                raise HTTPException(400, "设密凭证已失效，请重新进行身份验证。")
            student_row = get_student_auth_record_by_pk(conn, int(token_payload["student_id"]))
            if not student_row:
                raise HTTPException(status_code=404, detail="学生账号不存在。")
            from ...services.account_control_service import ensure_student_human_auth
            ensure_student_human_auth(conn, student_row)
            _ensure_student_can_login(student_row)

            if flow_type == "password_reset":
                if not student_row["password_reset_required"]:
                    raise HTTPException(status_code=400, detail="当前账号无需重置密码，请直接使用密码登录。")
                latest = conn.execute(
                    "SELECT id FROM student_password_reset_requests WHERE student_id = ? AND status = 'approved' "
                    "ORDER BY reviewed_at DESC, id DESC LIMIT 1", (student_row["id"],),
                ).fetchone()
                if token_payload.get("reset_request_id") != (latest["id"] if latest else None):
                    raise HTTPException(400, "找回密码申请已更新，请重新进行身份验证。")
            elif flow_type != "first_login" or student_row["hashed_password"] or student_row["password_reset_required"]:
                raise HTTPException(status_code=400, detail="该账号已更新设密状态，请重新进行身份验证或使用密码登录。")

            credentials_changed(conn, role="student", user_id=int(student_row["id"]), invalidate_sessions=True)
            conn.execute(
                """
                UPDATE students
                SET hashed_password = ?, password_reset_required = 0, password_updated_at = ?
                WHERE id = ?
                """,
                (encoded, datetime.now().isoformat(), student_row["id"]),
            )

            if flow_type == "password_reset":
                mark_latest_approved_reset_request_completed(
                    conn,
                    student_id=student_row["id"],
                    approved_request_id=token_payload.get("reset_request_id"),
                )

            login_count = record_student_login(
                conn,
                student_row=student_row,
                login_method="password_reset_setup" if flow_type == "password_reset" else "first_time_setup",
                identifier_type="name_and_student_id_number",
                identifier_value=f"{student_row['name']} / {student_row['student_id_number']}",
                client_ip=client_ip,
                user_agent=user_agent,
            )
            generation = _begin_session_cache_write(str(student_row["id"]), "student")
            access_token, _ = _build_student_login_token(student_row, client_ip, conn=conn, cache_generation=generation)
            conn.commit()
        _publish_committed_access_token(access_token, generation)
        return student_row, client_ip, safe_next, login_count, access_token

    return await run_in_threadpool(finish_setup)


@router.post("/api/student/password/forgot/class-hint", response_class=JSONResponse)
def api_student_password_forgot_class_hint(
    name: str = Form(max_length=100),
    student_id_number: str = Form(max_length=100),
):
    with get_db_connection() as conn:
        student_row = get_student_auth_record_by_identity(conn, name, student_id_number)
    hint = build_password_reset_class_hint(student_row["class_name"] if student_row else "")
    return JSONResponse(hint, headers={"Cache-Control": "no-store"})


@router.post("/api/student/password/forgot", response_class=JSONResponse)
def api_student_password_forgot(
    request: Request,
    name: str = Form(),
    student_id_number: str = Form(),
    class_name: str = Form(max_length=100),
):
    """学生提交忘记密码申请，等待教师审核。"""
    return _perform_student_password_forgot(request, name, student_id_number, class_name)


def _perform_student_password_forgot(request, name, student_id_number, class_name):
    """Use the existing request/notification transaction and duplicate guard."""
    with get_db_connection() as conn:
        student_row = get_student_auth_record_by_identity(conn, name, student_id_number)
        if not student_row or not matches_password_reset_class(
            class_name, student_row["class_name"], student_row["class_department"] or ""
        ):
            raise HTTPException(status_code=400, detail="提交失败：姓名、学号和班级名称不匹配。")
        _ensure_student_can_login(student_row)
        if not student_row["hashed_password"] and not student_row["password_reset_required"]:
            raise HTTPException(
                status_code=400,
                detail="该账号尚未设置密码，无需找回，请直接使用姓名和学号登录。",
            )

        try:
            request_id = create_password_reset_request(
                conn,
                student_row=student_row,
                requester_ip=get_client_ip(request),
                requester_user_agent=request.headers.get("user-agent", ""),
            )
            create_password_reset_request_notification(conn, request_id)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        conn.commit()

    return {
        "status": "success",
        "message": "找回密码申请已提交，请等待教师审核。",
        "request_id": request_id,
    }


@router.post("/api/student/password/change", response_class=JSONResponse)
async def api_student_password_change(
    request: Request,
    current_password: str = Form(),
    new_password: str = Form(),
    confirm_password: str = Form(),
    user: dict = Depends(get_current_student),
):
    """学生登录后主动修改密码。"""
    from ...services.self_password_change_service import change_own_password
    return await change_own_password(
        request, user, current_password, new_password, confirm_password,
        connection_factory=get_db_connection,
        success_message="密码修改成功。其他设备的保持登录已失效。",
    )


@router.post("/student/login")
async def handle_student_login(
    request: Request,
    identifier: Optional[str] = Form(default=None),
    password: Optional[str] = Form(default=None),
    name: Optional[str] = Form(default=None),
    student_id_number: Optional[str] = Form(default=None),
    next: Optional[str] = Form(default=None),
    remember_me: Optional[str] = Form(default=None),
):
    """兼容表单提交流程，优先支持密码登录。"""
    safe_next = sanitize_next_path(next, fallback="/dashboard")
    identifier = (identifier or "").strip()

    if identifier and password:
        client_ip = get_client_ip(request)
        try:
            student_row, _, access_token = await _perform_student_password_login(
                identifier=identifier, password=password, client_ip=client_ip,
                user_agent=request.headers.get("user-agent", ""),
            )
        except HTTPException as exc:
            if exc.status_code not in {400, 403, 409}:
                raise
            return _login_form_error(
                request, role="student", next_url=safe_next,
                message=str(exc.detail), identifier=identifier, status_code=exc.status_code,
            )

        return await run_in_threadpool(_student_login_redirect,
            student_row, client_ip, safe_next, request=request,
            remember=_wants_remember(remember_me), access_token=access_token,
        )

    if name and student_id_number:
        return _login_form_error(
            request, role="student", next_url=safe_next, identifier=identifier,
            message="首次登录需要先完成密码设置，请按页面提示操作。",
        )

    return _login_form_error(
        request, role="student", next_url=safe_next, identifier=identifier,
        message="登录失败：请填写完整的登录信息。",
    )


@router.post("/teacher/register")
def handle_teacher_register(request: Request):
    """教师账号只能由超管在管理中心创建。"""
    return templates.TemplateResponse(
        request,
        "status.html",
        {
            "request": request,
            "success": False,
            "message": "教师账号只能由超管教师创建，请联系系统超管开通账号。",
            "back_url": "/teacher/login",
        },
        status_code=status.HTTP_403_FORBIDDEN,
    )


@router.post("/teacher/login")
async def handle_teacher_login(
    request: Request,
    email: str = Form(default=""),
    password: str = Form(default=""),
    next: Optional[str] = Form(default=None),
    identifier: str = Form(default=""),
    school_name: str = Form(default=""),
    school_code: str = Form(default=""),
    remember_me: Optional[str] = Form(default=None),
):
    """Email or a school-scoped employee identity, followed by password."""
    from ...dependencies import get_client_ip
    client_ip = get_client_ip(request)
    safe_next = sanitize_next_path(next, fallback="/dashboard")
    email = str(identifier or email).strip()
    if not email or not password:
        return _login_form_error(
            request, role="teacher", next_url=safe_next, email=email, school_name=school_name,
            message="登录失败：请填写完整的登录信息。",
        )

    from ...services.teacher_identity_service import teacher_login_candidates

    def read_candidates():
        with get_db_connection() as conn:
            return [dict(row) for row in teacher_login_candidates(conn, email, school_name=school_name, school_code=school_code)]

    candidates = await run_in_threadpool(read_candidates)
    if len(candidates) > 1:
        return _login_form_error(
            request, role="teacher", next_url=safe_next, email=email, school_name=school_name,
            message=("该邮箱对应的账号信息存在冲突，请联系管理员核对。"
                     if "@" in email else "该职工号对应多个学校，请填写学校全称或改用邮箱登录。"),
            status_code=409,
        )
    teacher = candidates[0] if candidates else None

    # 修复：使用 verify_password 验证
    if not teacher or not await verify_login_password(password, teacher['hashed_password']):
        return _login_form_error(
            request, role="teacher", next_url=safe_next, email=email, school_name=school_name,
            message="登录失败：邮箱、职工号、学校或密码错误。",
        )

    def finish_login():
        with get_db_connection() as conn:
            lock_actor_authorization_transition(conn, role="teacher", user_id=int(teacher["id"]))
            fresh = teacher_login_candidates(conn, email, school_name=school_name, school_code=school_code)
            if (len(fresh) != 1 or fresh[0]["id"] != teacher["id"]
                    or fresh[0]["hashed_password"] != teacher["hashed_password"]):
                return None
            token_data = {
                "id": fresh[0]["id"], "name": fresh[0]["name"], "email": fresh[0]["email"],
                "role": "teacher", "login_time": datetime.now().isoformat(),
            }
            from ...dependencies import _begin_session_cache_write, _publish_committed_access_token
            generation = _begin_session_cache_write(str(teacher["id"]), "teacher")
            token = create_access_token(token_data, client_ip, conn=conn, cache_generation=generation)
            conn.commit()
        _publish_committed_access_token(token, generation)
        return token

    access_token = await run_in_threadpool(finish_login)
    if access_token is None:
        return _login_form_error(
            request, role="teacher", next_url=safe_next, email=email, school_name=school_name,
            message="登录期间账号信息已更新，请重新输入密码。", status_code=409,
        )

    response = RedirectResponse(
        url=safe_next,
        status_code=status.HTTP_303_SEE_OTHER,
    )
    apply_access_token_cookie(response, access_token)
    await run_in_threadpool(update_remember_after_login, request, response, access_token, _wants_remember(remember_me))
    # 教师登录后同样播放"人生一言"加载屏（教师池，无修为徽章）。
    response.set_cookie("cultivation_reveal", "1", max_age=60, httponly=False, samesite="lax")
    return response


def _is_deliberate_logout_navigation(request: Request) -> bool:
    """Only a top-level, same-site navigation may end the session.

    Browsers label every request: an <img>/<iframe> embedding "/logout" in user
    Markdown arrives as Sec-Fetch-Dest image/iframe, and a page on another site
    arrives as Sec-Fetch-Site cross-site. Neither is the user choosing to sign
    out. Older browsers without these headers keep the previous behaviour.
    """
    fetch_dest = str(request.headers.get("sec-fetch-dest") or "").strip().lower()
    fetch_site = str(request.headers.get("sec-fetch-site") or "").strip().lower()
    if fetch_dest and fetch_dest != "document":
        return False
    return fetch_site != "cross-site"


@router.get("/logout")
def logout(request: Request):
    from ...dependencies import get_active_user_from_request

    from ...services.login_attendance_access_service import record_logout

    if not _is_deliberate_logout_navigation(request):
        # Ignore silently: the session stays valid and nothing is redirected.
        return Response(status_code=status.HTTP_204_NO_CONTENT)

    # 获取当前用户并使其会话失效
    user = get_active_user_from_request(request)
    if user and user.get('id'):
        with get_db_connection() as conn:
            lock_actor_authorization_transition(conn, role=str(user['role']), user_id=int(user['id']))
            invalidate_session_for_user(str(user['id']), user.get('role'), conn=conn, revoke_remembered=False)
            forget_this_device(request, conn=conn)
            record_logout(conn, request, user)
            conn.commit()
        print(f"[SESSION] 用户 {user.get('name')} 主动注销")
    else:
        if _remember_selector(request):
            from ...services.remember_login_service import end_remembered_session_for_logout, REMEMBER_COOKIE
            with get_db_connection() as conn:
                user = end_remembered_session_for_logout(conn, request.cookies.get(REMEMBER_COOKIE))
                record_logout(conn, request, user)
                conn.commit()

    login_path = "/teacher/login" if (user or {}).get("role") == "teacher" else "/student/login"
    response = RedirectResponse(url=login_path, status_code=status.HTTP_303_SEE_OTHER)
    clear_access_token_cookie(response)
    clear_remember_cookie(response)
    return response
