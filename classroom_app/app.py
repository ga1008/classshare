import json
import os
import re
from pathlib import Path
from urllib.parse import urlsplit
import anyio.to_thread
from dataclasses import asdict
from fastapi import FastAPI, Request, HTTPException
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
import sys
import uuid
from fastapi.staticfiles import StaticFiles
from fastapi.responses import JSONResponse, RedirectResponse, Response
from starlette.datastructures import Headers, QueryParams
from starlette.staticfiles import NotModifiedResponse
from starlette.responses import FileResponse as StaticFileResponse
from starlette.middleware.gzip import GZipMiddleware, GZipResponder, IdentityResponder

# 修复：导入 templates 以便在错误处理程序中使用
from .core import app, ai_client, templates
# 修复：移除 CONFIG_FILE 和 CHAT_LOG_DIR (后者在 V4.0 services/chat_handler.py 中管理)
from .config import (
    AI_ASSISTANT_URL,
    AI_GRADING_STALE_MINUTES,
    BASE_DIR,
    DB_PATH,
    EXAM_GENERATION_STALE_MINUTES,
    MAIN_THREADPOOL_TOKENS,
    MATERIAL_EXPORT_WORKER_EXTERNAL,
    HTTP_GZIP_COMPRESSION_LEVEL,
    STATIC_DIR,
    ensure_runtime_directories,
)
from .database import init_database
from .db.connection import database_backend_state
from .db.errors import DatabaseBusyError, DatabaseConnectionError
from .db.postgres import close_connection_pool, get_pool_stats
from .dependencies import build_login_redirect_url, build_permission_warning_url
from .dependencies import clear_access_token_cookie, get_active_user_from_request
from .dependencies import infer_required_role_from_path
from .dependencies import build_login_url, get_auth_redirect_target, sanitize_next_path
from .lq_migration import lq_family_enabled
from .schemas.api_common import (
    ApiErrorCode,
    api_error_code_for_status,
    build_error_payload,
    error_message_from_detail,
)
from .services.behavior_tracking_service import (
    get_behavior_write_pipeline_stats,
    start_behavior_profile_scheduler,
    start_behavior_write_pipeline,
    stop_behavior_profile_scheduler,
    stop_behavior_write_pipeline,
)
from .services.background_task_ledger_service import build_background_task_health_summary
from .services.login_attendance_access_service import completed_operation, observe_authenticated_request
from .services.discussion_mood_service import stop_discussion_mood_refresh_tasks
from .services.document_render_service import document_render_service
from .services.deployment_cache_service import (
    apply_deployment_cache_headers,
    get_deployment_release_id,
    static_asset_cache_control,
)
from .services.static_encoding import accepted_encodings, encoding_quality, prefers_coding, select_precompressed
from .services.conditional_response import matches_etag
from .services.ai_durable_job_service import cleanup_terminal_ai_job_files
from .services.durable_process_job_worker import (
    start_durable_process_job_workers,
    stop_durable_process_job_workers,
)
from .services.student_career_job_worker import (
    start_student_career_job_workers,
    stop_student_career_job_workers,
    student_career_worker_snapshot,
)
from .services.email_notification_service import email_worker_health_snapshot
from .services.message_center_service import schedule_pending_private_ai_reply_jobs
from .services.runtime_metrics_service import begin_http_request, finish_http_request, get_runtime_metrics_snapshot
from .services.runtime_health_service import RuntimeHealthSnapshots
from .services.smart_attendance_advice_service import (
    start_smart_attendance_advice_worker,
    stop_smart_attendance_advice_worker,
)
from .services.submission_file_alignment import repair_stale_stored_paths
from .services.assignment_lifecycle_service import close_overdue_assignments
from .services.ai_grading_service import expire_stale_ai_grading_submissions
from .services.exam_generation_recovery_service import expire_stale_exam_generation_tasks, repair_completed_exam_generation_tasks
from .services.cultivation_alert_service import ensure_cultivation_alert_task
from .services.signature_workflow_service import ensure_signature_reminder_task
from .services.learning_progress_service import (
    ensure_cultivation_score_event_archive_task,
    ensure_cultivation_snapshot_refresh_task,
    ensure_cultivation_weekly_report_task,
    ensure_cultivation_weekly_snapshot_task,
)
from .services.wrong_question_summary_service import expire_interrupted_wrong_summary_jobs
from .time_utils import app_timezone_name, local_iso
from .database import get_db_connection

# 导入所有 V4.0 路由
from .routers import ui, files, homework, ai, materials, emoji, behavior, message_center, profile, learning, review, learning_path, collaboration, classroom_interactions, agent_tasks, agent_bridge, smart_classroom, signatures, project_topics
from .routers import user_ui_preferences
from .routers import approval_workflow as approval_workflow_router
from .services import approval_request_types  # noqa: F401  registers approval request types
from .services.approval_workflow_service import ensure_approval_reminder_task
from .routers import manage_redirects
from .routers import material_hub
from .routers import work_inbox as work_inbox_router
from .routers import archive_pipeline as archive_pipeline_router
from .routers import lessondoc as lessondoc_router
from .routers import lessondoc_editor as lessondoc_editor_router
from .routers import mp as mp_router
from .routers import manage as manage_router  # 避免命名冲突
from .routers import session as session_router
from .routers import blog, blog_comments, blog_moderation, blog_studio, feedback
from .routers import career_path
from .routers import calendar_feed
from .routers import wrong_book
from .routers import report_card
from .routers import achievements
from .routers import points_shop
from .routers import global_search
from .routers import material_knowledge_search
from .routers import chat_actions
from .routers import cultivation_display
from .routers import polls
from .routers import material_whiteboards
from .routers import classroom_closeout
from .routers import attendance_comparison_jobs, login_attendance, smart_classroom_write, smart_attendance_appeals
from .routers import classroom_group_qr
from .routers import classroom_retake
from .routers import lesson_plans
from .routers import assessment_plans
from .routers import teacher_evaluations
from .routers import session_knowledge_trees
from .routers import document_renderer
from .routers import resume_console
from .routers import prompt_pool
from .routers import academic_evaluations
from .routers import wanderer_internal
from .routers import social as social_router
from .routers import social_ws as social_ws_router
from .services import social_push_service, presence_service


def _probe_database():
    with get_db_connection() as conn:
        conn.execute("SELECT 1").fetchone()
    return {"ok": True}


_health_snapshots = RuntimeHealthSnapshots({
    "database_probe": _probe_database,
    "background_tasks": build_background_task_health_summary,
    "email_worker": email_worker_health_snapshot,
    "document_renderer": document_render_service.cache_stats,
    "career_worker": student_career_worker_snapshot,
})


class CacheControlStaticFiles(StaticFiles):
    def is_not_modified(self, response_headers, request_headers):
        validators = request_headers.getlist("if-none-match")
        if validators:
            return matches_etag(",".join(validators), response_headers["etag"])
        return super().is_not_modified(response_headers, request_headers)

    async def get_response(self, path: str, scope):
        # Validate the selected representation, even when the caller has the
        # identity file's validator. Starlette owns path checks and file I/O.
        headers = Headers(scope=scope)
        unconditional = {**scope, "headers": [(k, v) for k, v in scope["headers"]
                         if k.lower() not in {b"if-none-match", b"if-modified-since"}]}
        original = await super().get_response(path, unconditional)
        if not isinstance(original, StaticFileResponse) or original.status_code != 200:
            return original
        raw = ",".join(headers.getlist("accept-encoding"))
        preferences = accepted_encodings(raw)
        legacy = (headers.get("x-lsc-mode", "").strip().lower() == "legacy"
                  or QueryParams(scope.get("query_string", b"")).get("lsc_mode") == "legacy")
        selected = None
        if not legacy and "range" not in headers and any(prefers_coding(preferences, c) for c in ("br", "gzip")):
            selected = await anyio.to_thread.run_sync(
                select_precompressed, str(original.path), original.stat_result.st_size, raw
            )
        if selected:
            encoding, sidecar, info = selected
            response = self.file_response(sidecar, info, scope)
            response.headers["Content-Type"] = original.headers["Content-Type"]
            response.headers["Content-Encoding"] = encoding
            response.headers["X-LSC-Static-Precompressed"] = encoding
        elif not encoding_quality(preferences, "identity"):
            return Response(status_code=406, headers={"Vary": "Accept-Encoding, X-LSC-Mode", "Cache-Control": "no-store"})
        elif self.is_not_modified(original.headers, headers):
            response = NotModifiedResponse(original.headers)
        else:
            response = original
        response.headers["Vary"] = "Accept-Encoding, X-LSC-Mode"
        response.headers["Cache-Control"] = static_asset_cache_control(path)
        response.headers["X-LanShare-Release"] = get_deployment_release_id()
        return response


class StreamingAwareGZipMiddleware(GZipMiddleware):
    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope.get("path") == "/api/ai/chat":
            await self.app(scope, receive, send)
            return
        headers = Headers(scope=scope)
        if "range" in headers:
            await self.app(scope, receive, send)
            return
        preferences = accepted_encodings(",".join(headers.getlist("accept-encoding")))
        if prefers_coding(preferences, "gzip"):
            responder = GZipResponder(self.app, self.minimum_size, compresslevel=self.compresslevel)
        else:
            responder = IdentityResponder(self.app, self.minimum_size)
        await responder(scope, receive, send)


app.add_middleware(StreamingAwareGZipMiddleware, minimum_size=1024, compresslevel=HTTP_GZIP_COMPRESSION_LEVEL)
from .services.trusted_network_service import TrustedProxySchemeMiddleware


@app.middleware("http")
async def deployment_cache_middleware(request: Request, call_next):
    response = await call_next(request)
    if request.url.path.startswith("/api/games/v1/"):
        response.headers["Cache-Control"] = "private, no-store"
        response.headers["Referrer-Policy"] = "no-referrer"
    apply_deployment_cache_headers(request, response)
    return response


# 保持登录：会话过期后用设备凭据静默续登（docs/remember-login-2026-10-26.md）。
from .services.remember_login_middleware import remember_login_middleware  # noqa: E402

app.middleware("http")(remember_login_middleware)


_FAVICON_SVG = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64">
<rect width="64" height="64" rx="14" fill="#0f766e"/>
<path fill="#fff" d="M18 16h20a8 8 0 0 1 8 8v24H26a8 8 0 0 1-8-8V16Zm8 8v16h12V24H26Z"/>
<path fill="#a7f3d0" d="M42 18h4a8 8 0 0 1 0 16h-4v-6h4a2 2 0 0 0 0-4h-4v-6Z"/>
</svg>"""


@app.get("/favicon.ico", include_in_schema=False)
async def favicon():
    return Response(
        content=_FAVICON_SVG,
        media_type="image/svg+xml",
        headers={"Cache-Control": "public, max-age=86400"},
    )


# -----------------
# 生命周期事件
# -----------------

def _seed_wanderers_best_effort() -> None:
    """Ensure the 20 散修 rows once per startup; never blocks or fails startup."""
    from .services.wanderer_persona_seeds import seed_wanderers

    try:
        with get_db_connection() as wanderer_conn:
            report = seed_wanderers(wanderer_conn)
            wanderer_conn.commit()
        if report.get("created"):
            print(f"[WANDERER] seeded {len(report['created'])} wanderer(s)")
    except Exception as exc:  # noqa: BLE001 - seeding is optional (e.g. no teacher yet); retried next startup
        print(f"[WANDERER] seeding skipped: {exc}")
    from .services.wanderer_behavior_service import ensure_wanderer_scheduled_tasks

    try:
        # The tick / daily review tasks exist even while disabled; their handlers no-op until enabled.
        with get_db_connection() as wanderer_conn:
            ensure_wanderer_scheduled_tasks(wanderer_conn)
            wanderer_conn.commit()
    except Exception as exc:  # noqa: BLE001 - arming is retried on the next startup
        print(f"[WANDERER] scheduler arming skipped: {exc}")


@app.on_event("startup")
async def startup_event():
    """应用启动时执行"""
    print("[SERVER] FastAPI 应用启动...")
    # V4.0: 启动时不再读取 config.json。
    # 数据库初始化已移至 main.py 启动器，但在这里再执行一次以确保 worker 进程也能访问
    # （尽管 uvicorn reload 模式下可能不需要，但这是个好习惯）
    ensure_runtime_directories()
    init_database()
    from .services.minigame_platform import start_minigames
    await start_minigames(app)
    from .services.interaction_expression_refresh import arm_expression_timer
    try:
        arm_expression_timer()
    except Exception as exc:
        print(f"[RADAR] Expression timer registration deferred: {type(exc).__name__}")
    presence_service.start_presence_runtime()
    from .services.login_attendance_jobs import ensure_tasks as ensure_login_attendance_tasks
    from .services.academic_exam_jobs import ensure_daily as ensure_academic_exam_daily
    from .services.smart_classroom_alignment_jobs import ensure_tasks as ensure_smart_classroom_alignment_tasks
    with get_db_connection() as attendance_conn:
        ensure_login_attendance_tasks(attendance_conn)
        ensure_academic_exam_daily(attendance_conn)
        ensure_smart_classroom_alignment_tasks(attendance_conn)
        attendance_conn.commit()
    from .services.life_tip_service import warm_life_tip_runtime

    try:
        await anyio.to_thread.run_sync(warm_life_tip_runtime, abandon_on_cancel=False,
                                       limiter=anyio.CapacityLimiter(1))
    except Exception as exc:
        print(f"[LIFE_TIP] Startup warmup deferred: {type(exc).__name__}")
    from .services.system_review_signature_service import ensure_standard_review_signatures

    with get_db_connection() as signature_conn:
        ensure_standard_review_signatures(signature_conn)
        signature_conn.commit()
    from .services.agent_runtime_schema import ensure_agent_runtime_schema

    with get_db_connection() as agent_conn:
        # Created once here so concurrent first requests never race the DDL.
        ensure_agent_runtime_schema(agent_conn)
        agent_conn.commit()
    from .services.material_search_schema import ensure_material_search_schema

    with get_db_connection() as search_conn:
        # Knowledge-index tables are runtime-owned (derived data, rebuilt by the scheduler).
        ensure_material_search_schema(search_conn)
        from .services.chat_action_schema import ensure_chat_action_schema

        ensure_chat_action_schema(search_conn)
        search_conn.commit()
    _seed_wanderers_best_effort()

    # 确保静态目录存在
    STATIC_DIR.mkdir(exist_ok=True)
    thread_limiter = anyio.to_thread.current_default_thread_limiter()
    thread_limiter.total_tokens = MAIN_THREADPOOL_TOKENS
    print(f"[SERVER] 默认线程池容量: {thread_limiter.total_tokens}")
    await ai_client.__aenter__()  # 启动 HTTP 客户端
    resumed_private_ai_jobs = schedule_pending_private_ai_reply_jobs()
    if resumed_private_ai_jobs:
        print(f"[MESSAGE_CENTER] 恢复 {resumed_private_ai_jobs} 个待处理的 AI 私信任务")
    resumed_attendance_advice_jobs = start_smart_attendance_advice_worker()
    if resumed_attendance_advice_jobs:
        print(f"[SMART_ATTENDANCE_ADVICE] 恢复 {resumed_attendance_advice_jobs} 个待处理的学生出勤建议任务")
    durable_process_workers = start_durable_process_job_workers()
    if durable_process_workers:
        print(f"[DURABLE PROCESS WORKER] 启动 {durable_process_workers} 个本地持久任务 worker")
    career_workers = start_student_career_job_workers()
    if career_workers:
        print(f"[CAREER WORKER] 启动 {career_workers} 个职业与简历持久任务 worker")
    try:
        cleaned_ai_job_files = cleanup_terminal_ai_job_files(
            retention_days=int(os.getenv("AI_JOB_FILE_RETENTION_DAYS", "7"))
        )
        if cleaned_ai_job_files:
            print(f"[AI JOB STORAGE] 清理 {cleaned_ai_job_files} 个过期任务文件")
    except Exception as exc:
        print(f"[AI JOB STORAGE] cleanup failed (non-fatal): {exc}")
    try:
        from .services.software_uploads import expire as expire_software_uploads

        expire_software_uploads()
    except Exception as exc:
        print(f"[SOFTWARE] upload cleanup failed (non-fatal): {exc}")
    start_behavior_write_pipeline()
    start_behavior_profile_scheduler()
    _health_snapshots.start()

    # Auto-repair stale stored_path entries (e.g. wrong drive letter after migration)
    try:
        with get_db_connection() as align_conn:
            repair_report = repair_stale_stored_paths(align_conn)
            closed_count = close_overdue_assignments(align_conn)
            completed_exam_gen_count = repair_completed_exam_generation_tasks(align_conn)
            stale_exam_gen_count = expire_stale_exam_generation_tasks(
                align_conn,
                stale_minutes=EXAM_GENERATION_STALE_MINUTES,
            )
            stale_grading_count = expire_stale_ai_grading_submissions(
                align_conn,
                stale_minutes=AI_GRADING_STALE_MINUTES,
            )
            cultivation_refresh_task_id = ensure_cultivation_snapshot_refresh_task(align_conn)
            cultivation_weekly_task_id = ensure_cultivation_weekly_snapshot_task(align_conn)
            cultivation_report_task_id = ensure_cultivation_weekly_report_task(align_conn)
            cultivation_archive_task_id = ensure_cultivation_score_event_archive_task(align_conn)
            cultivation_alert_task_id = ensure_cultivation_alert_task(align_conn)
            signature_reminder_task_id = ensure_signature_reminder_task(align_conn)
            ensure_approval_reminder_task(align_conn)
            from .services.assignment_lifecycle_service import ensure_assignment_close_sweep_task

            ensure_assignment_close_sweep_task(align_conn)
            from .services.material_workflow_storage_service import ensure_material_workflow_cleanup_task

            ensure_material_workflow_cleanup_task(align_conn)
            from .services.ai_search_quota_service import ensure_ai_search_cleanup_task

            ensure_ai_search_cleanup_task(align_conn)
            from .services.material_search_index_service import ensure_material_search_index_task

            ensure_material_search_index_task(align_conn)
            from .services.wechat_mp_subscribe_service import ensure_deadline_scan_task

            mp_deadline_scan_task_id = ensure_deadline_scan_task(align_conn)
            from .services.wechat_mp_subscribe_dispatch_service import ensure_dispatch_task

            # 同时在启动期建好订阅任务表，避免首次业务事务里跑 DDL。
            ensure_dispatch_task(align_conn)
            from .services.national_holiday_service import ensure_national_holiday_refresh_task

            ensure_national_holiday_refresh_task(align_conn)
            from .services.blog_author_stats import ensure_rollup_task as ensure_blog_author_stats_task

            ensure_blog_author_stats_task(align_conn)
            from .services.social_media_retention_service import ensure_social_media_tasks

            ensure_social_media_tasks(align_conn)
            from .services.social_recommendation_service import ensure_social_recommendation_task

            ensure_social_recommendation_task(align_conn)
            align_conn.commit()
        interrupted_wrong_summary_jobs = expire_interrupted_wrong_summary_jobs()
        if repair_report.paths_repaired > 0 or repair_report.paths_still_missing > 0:
            print(
                f"[ALIGNMENT] stored_path repair: "
                f"{repair_report.paths_repaired} repaired, "
                f"{repair_report.paths_already_valid} valid, "
                f"{repair_report.paths_still_missing} still missing"
            )
        if closed_count > 0:
            print(f"[ASSIGNMENT] startup auto-close completed: {closed_count} assignment(s) closed")
        if stale_exam_gen_count > 0:
            print(f"[AI_GEN] reclaimed {stale_exam_gen_count} stale exam generation task(s)")
        if completed_exam_gen_count > 0:
            print(f"[AI_GEN] restored {completed_exam_gen_count} completed exam paper(s) to ready")
        if stale_grading_count > 0:
            print(f"[AI_GRADING] reclaimed {stale_grading_count} stale grading submission(s)")
        if cultivation_refresh_task_id:
            print(f"[LEARNING_PROGRESS] cultivation snapshot refresh task ready: {cultivation_refresh_task_id}")
        if cultivation_weekly_task_id:
            print(f"[LEARNING_PROGRESS] cultivation weekly snapshot task ready: {cultivation_weekly_task_id}")
        if cultivation_report_task_id:
            print(f"[LEARNING_PROGRESS] cultivation weekly report task ready: {cultivation_report_task_id}")
        if cultivation_archive_task_id:
            print(f"[LEARNING_PROGRESS] cultivation score-event archive task ready: {cultivation_archive_task_id}")
        if cultivation_alert_task_id:
            print(f"[LEARNING_PROGRESS] cultivation alert scan task ready: {cultivation_alert_task_id}")
        if interrupted_wrong_summary_jobs > 0:
            print(f"[WRONG_SUMMARY] reclaimed {interrupted_wrong_summary_jobs} interrupted AI summary job(s)")
    except Exception as exc:
        print(f"[ALIGNMENT] stored_path auto-repair failed (non-fatal): {exc}")


@app.on_event("shutdown")
async def shutdown_event():
    """应用关闭时执行"""
    await anyio.to_thread.run_sync(_health_snapshots.stop)
    from .services.minigame_platform import stop_minigames
    await stop_minigames(app)
    from .services.password_verification_service import stop_password_verifier
    await anyio.to_thread.run_sync(stop_password_verifier)
    await social_push_service.stop_outbound_writers()
    presence_shutdown = await presence_service.stop_presence_runtime()
    await stop_discussion_mood_refresh_tasks()
    await stop_smart_attendance_advice_worker()
    await stop_durable_process_job_workers()
    await stop_student_career_job_workers()
    await stop_behavior_profile_scheduler()
    stop_behavior_write_pipeline()
    await ai_client.__aexit__(None, None, None)  # 关闭 HTTP 客户端
    if not presence_shutdown["clean"]:
        # A timed-out waiter does not terminate its DB thread. Keep its pool
        # alive and fail shutdown explicitly; process supervision owns the
        # ultimate stop deadline if a driver never returns.
        raise RuntimeError("Presence shutdown incomplete; PostgreSQL pool was not closed")
    close_connection_pool()  # 归还并关闭 PostgreSQL 连接池
    print("[SERVER] FastAPI 应用已关闭。")


# -----------------
# 新增：全局异常处理器
# -----------------


def _resolve_request_route_template(request: Request) -> str:
    route = request.scope.get("route")
    route_path = getattr(route, "path", None)
    return str(route_path or "<unmatched>")


@app.middleware("http")
async def runtime_metrics_middleware(request: Request, call_next):
    incoming_id = request.headers.get("x-request-id", "")
    request.state.request_id = incoming_id if re.fullmatch(r"[a-f0-9]{32}", incoming_id) else uuid.uuid4().hex
    started_at = begin_http_request()
    try:
        response = await call_next(request)
    except Exception as exc:
        finish_http_request(
            started_at=started_at,
            method=request.method,
            route_path=_resolve_request_route_template(request),
            fallback_path=request.url.path,
            status_code=500,
            error_message=str(exc),
        )
        raise

    finish_http_request(
        started_at=started_at,
        method=request.method,
        route_path=_resolve_request_route_template(request),
        fallback_path=request.url.path,
        status_code=response.status_code,
    )
    actor = completed_operation(request, response)
    if actor is not None:
        from functools import partial
        await anyio.to_thread.run_sync(partial(observe_authenticated_request, request, actor, operation=True))
    response.headers["X-Request-ID"] = request.state.request_id
    return response

app.add_middleware(TrustedProxySchemeMiddleware)

@app.get("/api/internal/health")
async def internal_health():
    behavior_stats = get_behavior_write_pipeline_stats()
    snapshot = _health_snapshots.snapshot()
    diagnostics = snapshot["diagnostics"]
    presence_stats = presence_service.runtime_snapshot()
    degraded = (not behavior_stats["alive"] or bool(behavior_stats.get("last_error"))
                or bool(behavior_stats.get("quarantined_count")) or bool(diagnostics["errors"])
                or bool(diagnostics["stale"]) or bool(diagnostics["pending"])
                or bool(presence_stats["degraded"]))
    thread_limiter = anyio.to_thread.current_default_thread_limiter()
    return {
        "status": "degraded" if degraded else "ok",
        "service": "main",
        "release_id": get_deployment_release_id(),
        "ai_assistant_url": AI_ASSISTANT_URL,
        "database_path": str(DB_PATH),
        "database_backend": asdict(database_backend_state()),
        "timezone": app_timezone_name(),
        "server_local_time": local_iso(),
        "threadpool_tokens": int(thread_limiter.total_tokens),
        "db_pool": get_pool_stats(),
        "material_export_consumer": "external" if MATERIAL_EXPORT_WORKER_EXTERNAL else "embedded",
        "behavior_write_worker_alive": behavior_stats["alive"],
        "behavior_write_queue_depth": behavior_stats["queue_depth"],
        "behavior_write_queue_capacity": behavior_stats["queue_capacity"],
        "behavior_write_pipeline": behavior_stats,
        "social_outbound": social_push_service.outbound_snapshot(),
        "presence_runtime": presence_stats,
        "email_worker": snapshot.get("email_worker"),
        "background_tasks": snapshot.get("background_tasks"),
        "document_renderer": snapshot.get("document_renderer"),
        "career_worker": snapshot.get("career_worker"),
        "diagnostics": diagnostics,
    }


@app.get("/api/internal/live")
async def internal_liveness():
    return {"status": "ok", "service": "main", "release_id": get_deployment_release_id()}


@app.get("/api/internal/ready")
async def internal_readiness():
    snapshot = _health_snapshots.snapshot()
    diagnostic = snapshot["diagnostics"]
    ready = (snapshot.get("database_probe", {}).get("ok") is True
             and "database_probe" not in diagnostic["errors"]
             and diagnostic["age_seconds"].get("database_probe", float("inf")) <= 90)
    return JSONResponse({"status": "ok" if ready else "unavailable",
                         "release_id": get_deployment_release_id(), "diagnostics": diagnostic},
                        status_code=200 if ready else 503,
                        headers={"Cache-Control": "no-store"})


@app.get("/api/internal/metrics")
async def internal_metrics():
    from .services.chat_handler import manager

    room_connection_total = sum(len(room_connections) for room_connections in manager.rooms.values())
    room_participant_total = sum(len(participants) for participants in manager.room_participants.values())

    return {
        "status": "ok",
        "service": "main",
        "database_path": str(DB_PATH),
        "database_backend": asdict(database_backend_state()),
        "runtime": get_runtime_metrics_snapshot(),
        "social_outbound": social_push_service.outbound_snapshot(),
        "presence_runtime": presence_service.runtime_snapshot(),
        "background_tasks": _health_snapshots.snapshot().get("background_tasks"),
        "discussion_runtime": {
            "room_count": len(manager.rooms),
            "active_socket_count": int(room_connection_total),
            "active_participant_count": int(room_participant_total),
            "rooms": {
                str(room_id): {
                    "socket_count": len(room_connections),
                    "participant_count": len(manager.room_participants.get(room_id, {})),
                }
                for room_id, room_connections in manager.rooms.items()
            },
        },
    }


@app.get("/api/internal/background-tasks")
async def internal_background_tasks():
    return {
        "status": "ok",
        "background_tasks": _health_snapshots.snapshot().get("background_tasks"),
        "diagnostics": _health_snapshots.snapshot()["diagnostics"],
    }


def _is_api_request(request: Request) -> bool:
    return request.url.path.startswith("/api")


def _request_id_from_request(request: Request) -> str | None:
    if value := getattr(request.state, "request_id", None):
        return value
    for header_name in ("x-request-id", "x-correlation-id"):
        value = request.headers.get(header_name)
        if value and value.strip():
            return value.strip()
    return None


def _api_error_response(
    request: Request,
    *,
    status_code: int,
    detail,
    code: ApiErrorCode | None = None,
    message: str | None = None,
    details: dict | None = None,
    legacy_fields: dict | None = None,
    headers: dict | None = None,
) -> JSONResponse:
    message = message or error_message_from_detail(detail, f"Request failed ({status_code})")
    payload = build_error_payload(
        detail=detail,
        message=message,
        code=code or api_error_code_for_status(status_code),
        details=details,
        request_id=_request_id_from_request(request),
        legacy_fields=legacy_fields,
    )
    return JSONResponse(payload, status_code=status_code, headers=headers)


def _is_html_navigation(request: Request) -> bool:
    if (request.method not in {"GET", "HEAD"}
            or request.headers.get("sec-fetch-dest", "document") != "document"
            or request.headers.get("x-requested-with", "").lower() == "xmlhttprequest"):
        return False
    for media_range in request.headers.get("accept", "").split(","):
        media_type, *parameters = media_range.split(";")
        if media_type.strip().lower() != "text/html":
            continue
        quality = "1"
        for parameter in parameters:
            name, _, value = parameter.partition("=")
            if name.strip().lower() == "q":
                quality = value.strip()
        try:
            if 0 < float(quality) <= 1:
                return True
        except ValueError:
            pass
    return False


@app.exception_handler(401)
async def unauthorized_exception_handler(request: Request, exc: HTTPException):
    login_url = build_login_redirect_url(request)
    detail = exc.detail if isinstance(exc.detail, str) else "登录状态已失效，请重新登录。"

    if _is_api_request(request):
        # A provider/internal credential failure is not a browser-session loss.
        browser_auth = (not request.url.path.startswith("/api/internal/")
                        and ((exc.headers or {}).get("X-Auth-Error") == "login_required"
                             or not getattr(request.state, "auth_user", None)))
        return _api_error_response(
            request,
            status_code=401,
            detail=detail,
            code=ApiErrorCode.LOGIN_REQUIRED if browser_auth else ApiErrorCode.UPSTREAM_ERROR,
            details={"redirect_to": login_url} if browser_auth else None,
            legacy_fields={"redirect_to": login_url} if browser_auth else None,
        )

    # A missing cookie still goes straight to login. Only an unusable browser
    # session gets this recovery page; never invalidate another device's session.
    if (_is_html_navigation(request)
            and "access_token" in request.cookies and lq_family_enabled("centered")
            and not getattr(request.state, "auth_user", None)):
        next_path = sanitize_next_path(get_auth_redirect_target(request))
        required_role = (infer_required_role_from_path(urlsplit(next_path).path)
                         or infer_required_role_from_path(request.url.path))
        response = templates.TemplateResponse(request, "session_expired.html", {
            "request": request, "user_info": None,
            "session_login_url": login_url,
            "session_login_label": "教师重新登录" if login_url.startswith("/teacher/login?") else "学生重新登录",
            "session_alternate_login_url": (
                build_login_url("/student/login" if login_url.startswith("/teacher/login?") else "/teacher/login", next_path)
                if required_role is None else None
            ),
            "session_alternate_login_label": "学生重新登录" if login_url.startswith("/teacher/login?") else "教师重新登录",
            "session_auto_redirect": required_role is not None,
        }, status_code=401, headers={"Cache-Control": "no-store"})
        clear_access_token_cookie(response)
        return response

    response = RedirectResponse(url=login_url, status_code=303)
    clear_access_token_cookie(response)
    return response


@app.exception_handler(403)
async def forbidden_exception_handler(request: Request, exc: HTTPException):
    headers = exc.headers or {}
    invalidated = headers.get("X-Auth-Session-Invalidated") == "1"
    if _is_api_request(request):
        if invalidated:
            return await unauthorized_exception_handler(request, HTTPException(
                401, "登录状态已失效，请重新登录。", headers={"X-Auth-Error": "login_required"}))
        required_role = headers.get("X-Required-Role") or infer_required_role_from_path(request.url.path)
        return _api_error_response(
            request, status_code=403, detail=exc.detail,
            code=ApiErrorCode.PERMISSION_DENIED,
            details={"required_role": required_role},
            legacy_fields={"required_role": required_role},
        )
    user_hint = getattr(request.state, "auth_user", None)
    if user_hint is None and not invalidated:
        user_hint = await anyio.to_thread.run_sync(get_active_user_from_request, request)
    required_role = None
    if exc.headers:
        required_role = exc.headers.get("X-Required-Role")
    required_role = required_role or infer_required_role_from_path(request.url.path)

    if invalidated or not user_hint:
        login_url = build_login_redirect_url(request)
        response = RedirectResponse(url=login_url, status_code=303)
        clear_access_token_cookie(response)
        return response

    warning_url = build_permission_warning_url(request, required_role=required_role)
    detail = exc.detail if isinstance(exc.detail, str) else "当前账号没有访问该页面或资源的权限。"

    return RedirectResponse(url=warning_url, status_code=303)


@app.exception_handler(404)
async def not_found_exception_handler(request: Request, exc: HTTPException):
    """
    捕获所有 404 (Not Found) 错误，并返回一个友好的 HTML 页面。
    """
    if request.url.path.startswith("/api"):
        # Business handlers raise 404 with meaningful details ("课堂不存在…",
        # "所选考试不存在…"); only bare routing misses carry the default "Not Found".
        raw_detail = str(getattr(exc, "detail", "") or "").strip()
        detail = raw_detail if raw_detail and raw_detail != "Not Found" else "接口不存在"
        return _api_error_response(
            request,
            status_code=404,
            detail=detail,
            code=ApiErrorCode.NOT_FOUND,
        )

    return templates.TemplateResponse(request, "error.html", {
        "request": request,
        "error_code": 404,
        "error_title": "页面未找到",
        "error_message": "抱歉，您要查找的页面不存在。请检查URL或返回仪表盘。",
        "back_url": "/"
    }, status_code=404)


@app.exception_handler(RequestValidationError)
async def request_validation_exception_handler(request: Request, exc: RequestValidationError):
    errors = jsonable_encoder(exc.errors())
    if _is_api_request(request):
        return _api_error_response(
            request,
            status_code=422,
            detail=errors,
            code=ApiErrorCode.VALIDATION_ERROR,
            message="Request validation failed",
            details={"errors": errors},
        )

    return JSONResponse({"detail": errors}, status_code=422)


@app.exception_handler(HTTPException)
async def http_exception_handler(request: Request, exc: HTTPException):
    if _is_api_request(request):
        legacy_fields = dict(exc.detail) if isinstance(exc.detail, dict) else None
        details = dict(exc.detail) if isinstance(exc.detail, dict) else None
        return _api_error_response(
            request,
            status_code=exc.status_code,
            detail=exc.detail,
            code=api_error_code_for_status(exc.status_code),
            details=details,
            legacy_fields=legacy_fields,
            headers=exc.headers,
        )

    return JSONResponse({"detail": exc.detail}, status_code=exc.status_code, headers=exc.headers)


@app.exception_handler(DatabaseBusyError)
@app.exception_handler(DatabaseConnectionError)
async def database_busy_exception_handler(request: Request, exc: DatabaseBusyError | DatabaseConnectionError):
    """连接池在高峰被占满（PoolTimeout）时，优雅返回 503 + Retry-After，而非 500。

    这是高并发下的优雅降级：客户端/浏览器可据 Retry-After 退避重试，体验远好于直接报错。
    """
    headers = {"Retry-After": "3"}
    logout_pending = request.url.path == "/logout"
    detail = "退出尚未完成，服务器暂时繁忙，请稍后重试。" if logout_pending else "服务器繁忙，请稍候重试。"
    if _is_api_request(request):
        return _api_error_response(
            request,
            status_code=503,
            detail=detail,
            code=ApiErrorCode.SERVICE_UNAVAILABLE,
            headers=headers,
        )

    return templates.TemplateResponse(request, "error.html", {
        "request": request,
        "error_code": 503,
        "error_title": "退出尚未完成" if logout_pending else "服务器繁忙",
        "error_message": detail if logout_pending else "当前访问人数较多，请稍候几秒后刷新重试。",
        "back_url": "/",
    }, status_code=503, headers=headers)


# Keep native PostgreSQL lock/statement failures recoverable without hiding
# schema/programming errors. Callers still decide whether a write is replayable.
try:
    from psycopg import errors as _pg_errors
except ImportError:  # SQLite-only installations do not need the PG driver.
    pass
else:
    for _transient_error in (_pg_errors.QueryCanceled, _pg_errors.LockNotAvailable,
                             _pg_errors.DeadlockDetected, _pg_errors.SerializationFailure,
                             _pg_errors.ConnectionException):
        app.add_exception_handler(_transient_error, database_busy_exception_handler)


@app.exception_handler(Exception)
async def general_exception_handler(request: Request, exc: Exception):
    """
    捕获所有 500 (Internal Server Error) 错误，返回友好页面。
    """
    # 也在控制台打印详细错误，方便调试
    print(f"[ERROR] 发生未捕获的异常: {exc}", file=sys.stderr)
    import traceback
    traceback.print_exc()

    if request.url.path.startswith("/api"):
        return _api_error_response(
            request,
            status_code=500,
            detail="服务器内部错误，请稍后重试",
            code=ApiErrorCode.INTERNAL_ERROR,
        )

    return templates.TemplateResponse(request, "error.html", {
        "request": request,
        "error_code": 500,
        "error_title": "服务器内部错误",
        "error_message": "抱歉，服务器遇到了一些问题，我们正在处理。",
        "back_url": "/"
    }, status_code=500)


# -----------------
# 挂载静态文件
# -----------------
# 允许模板访问 /static/style.css 等
app.mount("/static", CacheControlStaticFiles(directory=STATIC_DIR), name="static")

# -----------------
# 组装路由
# -----------------
from .routers import minigame_admin, minigame_moderation, minigame_runtime, minigames
app.include_router(minigames.pages)
app.include_router(minigames.router)
app.include_router(minigame_admin.router)
app.include_router(minigame_moderation.router)
app.include_router(minigame_runtime.router)
app.include_router(manage_redirects.router)
app.include_router(ui.router)
# /ws/social must precede files.router's /ws/{class_offering_id}, which would otherwise capture it.
app.include_router(social_ws_router.router)
if os.getenv("LANSHARE_LSC_EXPERIMENT_ENABLED", "").strip().lower() in {"1", "true", "yes", "on"}:
    from .routers import lsc_experiment as _lsc_experiment_router
    app.include_router(_lsc_experiment_router.router)
app.include_router(files.router)
app.include_router(homework.router)
app.include_router(ai.router)
app.include_router(agent_tasks.router)
app.include_router(agent_bridge.router)
from .routers import agent_model_gateway
app.include_router(agent_model_gateway.router)
app.include_router(material_hub.router)
app.include_router(work_inbox_router.router)
app.include_router(archive_pipeline_router.router)
app.include_router(lessondoc_router.router)
app.include_router(lessondoc_editor_router.router)
app.include_router(lessondoc_editor_router.page_router)
app.include_router(materials.router)
app.include_router(emoji.router)
app.include_router(behavior.router)
app.include_router(message_center.router)
app.include_router(profile.router)
app.include_router(user_ui_preferences.router)
app.include_router(learning.router)
app.include_router(review.router)
app.include_router(learning_path.router)
app.include_router(collaboration.router)
app.include_router(project_topics.router)
app.include_router(career_path.router)
app.include_router(calendar_feed.router)
app.include_router(wrong_book.router)
app.include_router(report_card.router)
app.include_router(achievements.router)
app.include_router(points_shop.router)
app.include_router(global_search.router)
app.include_router(material_knowledge_search.router)
app.include_router(chat_actions.router)
app.include_router(cultivation_display.router)
app.include_router(resume_console.router)
app.include_router(classroom_interactions.router)
from .routers import classecho
app.include_router(classecho.router)
from .routers import software_tools
app.include_router(software_tools.router)
app.include_router(polls.router)
app.include_router(material_whiteboards.router)
app.include_router(classroom_closeout.router)
app.include_router(classroom_group_qr.router)
app.include_router(classroom_retake.router)
app.include_router(lesson_plans.router)
app.include_router(assessment_plans.router)
app.include_router(teacher_evaluations.router)
app.include_router(session_knowledge_trees.router)
app.include_router(document_renderer.router)
app.include_router(prompt_pool.router)
app.include_router(academic_evaluations.router)
app.include_router(smart_classroom.router)
app.include_router(login_attendance.router)
from .routers import attendance_leave
app.include_router(attendance_leave.router)
app.include_router(login_attendance.attention_router)
app.include_router(login_attendance.archive_router)
app.include_router(smart_attendance_appeals.router)
app.include_router(attendance_comparison_jobs.router)
app.include_router(smart_classroom_write.router)
app.include_router(smart_classroom_write.session_router)
app.include_router(smart_classroom_write.calendar_router)
from .routers import attendance_reports
app.include_router(attendance_reports.router)
app.include_router(signatures.router)
app.include_router(approval_workflow_router.router)
app.include_router(manage_router.router)
app.include_router(blog.router)
app.include_router(blog_moderation.router)
app.include_router(blog_comments.router)
app.include_router(blog_studio.router)
app.include_router(feedback.router)

app.include_router(session_router.router)
app.include_router(mp_router.router)
app.include_router(wanderer_internal.router)
# 好友、群组与统一在线 (docs/social-friends-groups-2026-10-27.md). Single app worker:
# this process owns every /ws/social socket, so social pushes are delivered in-process here.
app.include_router(social_router.router)
app.include_router(social_router.internal_router)
social_push_service.mark_app_process()

