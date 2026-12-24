"""Opt-in ClassEcho v1. This bearer type is never accepted by normal platform APIs."""

import hashlib
import hmac
from datetime import date
from typing import Literal

import anyio
from anyio.lowlevel import RunVar
from fastapi import APIRouter, HTTPException, Query, Request, WebSocket
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, PlainTextResponse, RedirectResponse
from fastapi.routing import APIRoute
from starlette.concurrency import run_in_threadpool

from .. import config
from ..dependencies import get_client_ip
from ..schemas import classecho as model
from ..services import classecho_browser as browser
from ..services import classecho_activity as activity
from ..services import classecho_assistant as assistant
from ..services import classecho_companion as companion
from ..services import classecho_surface as surface
from ..services import classecho_actions as actions
from ..services import classecho_draw as draw
from ..services import classecho_quiz as quiz
from ..services import classecho_remote as remote
from ..services import classecho_evidence as evidence
from ..services import classecho_identity as auth
from ..services import classecho_instant as instant
from ..services import classecho_insights as insights
from ..services import classecho_station as station
from ..services import classecho_runs as runs
from ..services import classecho_resources as resources
from ..services import classecho_lan as lan
from ..services import classecho_learning as learning
from ..services.account_credentials_service import lock_actor_authorization_transition
from ..services.classecho_identity import enabled
from ..services.password_verification_service import verify_login_password
from ..services.login_attendance_access_service import record_login_observation
from ..services.trusted_network_service import client_network
from .mp.deps import extract_bearer_token


class PrivateRoute(APIRoute):
    def get_route_handler(self):
        original = super().get_route_handler()

        async def handle(request):
            if not enabled("ENABLED"):
                raise HTTPException(404, "课堂终端未启用")
            if request.method not in ("GET","HEAD"):
                if (
                    request.headers.get("content-type", "")
                    .split(";")[0]
                    .strip()
                    .lower()
                    != "application/json"
                ):
                    raise HTTPException(415, "只支持 JSON")
                size = request.headers.get("content-length", "")
                ceiling = 131072 if "/recordings/" in request.url.path else 4096
                if request.url.path == "/api/classecho/v1/browser/analyze":
                    ceiling = browser.MAX_BYTES
                if "/assistant-drafts" in request.url.path or "/assistant/drafts" in request.url.path or request.url.path.endswith("/assistant/review-items"):
                    ceiling = 16384
                if request.url.path.endswith("/assistant/ask"):
                    ceiling = 393216
                if not size.isdecimal() or len(size) > 7 or int(size) > ceiling:
                    raise HTTPException(413, "请减小批次", headers={"Cache-Control": "no-store"})
            try:
                result = await original(request)
            except HTTPException as error:
                # A 404 during a restricted pilot or an expired lease must not
                # be cached for the next account sharing this workstation.
                error.headers = {**(error.headers or {}), "Cache-Control": "no-store"}
                raise
            except (RequestValidationError, UnicodeError):
                # Never return request inputs (passwords, proofs or rejected transcript fields).
                result = JSONResponse(
                    {"detail": "参数不符合课堂终端协议"}, status_code=422
                )
            result.headers["Cache-Control"] = "no-store"
            return result

        return handle


router = APIRouter(
    prefix="/api/classecho/v1", tags=["ClassEcho"], route_class=PrivateRoute
)


def token(request):
    return extract_bearer_token(request) or ""


def check_qr():
    if not enabled("MP"):
        raise HTTPException(403, "扫码登录未开放")


def check_archive():
    if not enabled("EVIDENCE"):
        raise HTTPException(403, "实录同步未开放")


@router.get("/capabilities")
def capabilities():
    return {
        **({"companion": {**companion.CAPABILITIES, **({"surface": 2} if surface.enabled() else {}), **({"actions": 1} if actions.available() else {})}}
           if companion.available() else {}),
        "version": 1,
        "activity": 1,
        **({"draw": 1} if draw.enabled() else {}),
        **({"assistant": 1} if assistant.available() else {}),
        **({"browser_ai": 1} if browser.available() else {}),
        **({"station": 1} if enabled("STATION") else {}),
        **({"resources": 1} if resources.available() else {}),
        **({"compact": 1} if enabled("COMPACT") else {}),
        "mp": enabled("MP"),
        **({"learning": True, "invitation_delta": 1} if learning.available() else {}),
        "evidence": enabled("EVIDENCE"),
        **({"instant": 1} if instant.available() else {}),
        "lan": lan.available(),
        "server_time": auth.now(),
    }


_page_slots = RunVar("classecho_page_slots")


@router.post("/browser/analyze")
async def analyze_page(request: Request, body: browser.PageQuestion):
    slots = _page_slots.get(None)
    if slots is None:
        slots = anyio.CapacityLimiter(6)
        _page_slots.set(slots)
    try:
        slots.acquire_nowait()
    except anyio.WouldBlock:
        raise HTTPException(429, "助手繁忙，请稍后重试", headers={"Retry-After": "3"}) from None
    try:
        return await browser.analyze(request, token(request), body)
    finally:
        slots.release()


@router.post("/resource-intents")
def resource_intent(request: Request, body: model.ResourceIntent):
    return resources.reserve(request, body)


@router.post("/resource-grants")
def resource_grant(request: Request, body: model.ResourceGrant):
    return resources.grant(token(request), body)


@router.post("/resource-actions")
def resource_action(request: Request, body: model.ResourceAction):
    return resources.action(token(request), body)


@router.get("/resource-stream/{key}")
@router.head("/resource-stream/{key}")
def resource_stream(request: Request, key: model.Key):
    return resources.stream(request, token(request), key)


@router.post("/companion/lesson")
def lesson_intent(request: Request, body: model.LessonRequest):
    return learning.prepare(request, body)


@router.post("/companion/lesson/claim")
def lesson_claim(request: Request, body: model.LessonClaim):
    return learning.claim(token(request), body)


@router.post("/companion/lesson/archive")
def lesson_archive(request: Request, body: model.LessonArchive):
    return learning.archive(request, body)


@router.post("/runs/{rid}/reminders")
def lesson_reminder(request: Request, rid: model.Key, body: model.LessonReminder):
    return learning.remind(token(request), rid, body)


@router.post("/runs/{rid}/visit")
def lesson_visit(request: Request, rid: model.Key, body: model.LessonVisit):
    return learning.visit(token(request), rid, body)


@router.get("/visit/{key}")
def lesson_follow(request: Request, key: model.Key):
    headers = {"Referrer-Policy": "no-referrer"}
    try:
        target = learning.follow(request, key)
    except HTTPException as exc:
        # A top-level browser navigation should never display a JSON error.
        if exc.status_code not in (401, 403, 404, 409, 410):
            raise
        message = ("请在默认浏览器登录与课声相同的学生账号，再从课堂打开。"
                   if exc.status_code in (401, 403) else "邀请已失效，请返回课声刷新课堂。")
        return PlainTextResponse(message, status_code=exc.status_code, headers=headers)
    return RedirectResponse(target, status_code=303, headers=headers)


@router.post("/companion/surface/prepare")
def surface_prepare(request: Request, body: model.SurfaceHello):
    return surface.prepare(token(request), body)


@router.post("/companion/surface/features")
def surface_features(request: Request, body: model.SurfaceHello):
    return surface.web_features(request, body)


@router.post("/companion/surface/search")
def surface_search(request: Request, body: model.SurfaceSearch):
    return surface.search(request, body)


@router.post("/companion/surface/quote")
def surface_quote(request: Request, body: model.SurfaceQuote):
    return surface.reserve(request, body)


@router.post("/companion/surface/reserve")
def surface_reserve(request: Request, body: model.SurfaceReserve):
    return surface.reserve(request, body)


@router.post("/companion/surface/redeem")
def surface_redeem(request: Request, body: model.SurfaceRedeem):
    return surface.redeem(token(request), body)


@router.post("/companion/surface/return")
def surface_return(request: Request, body: model.SurfaceReturn):
    return surface.request_return(token(request), body)


@router.post("/companion/surface/pending")
def surface_pending(request: Request, body: model.SurfacePage):
    return surface.pending(request, body)


@router.post("/companion/surface/{operation}")
def surface_check(request: Request, operation: Literal["cancel", "status"], body: model.SurfaceReceipt):
    return surface.receipt(request, body, cancel=operation == "cancel")


@router.post("/companion/prepare")
def prepare_locator(request: Request, body: model.Prepare):
    return companion.prepare(token(request), body)


@router.post("/companion/approve")
def approve_locator(request: Request, body: model.Approve):
    return companion.approve(request, body)


@router.post("/companion/redeem")
def redeem_locator(request: Request, body: model.Redeem):
    return companion.redeem(token(request), body)


@router.post("/companion/actions/reserve")
async def reserve_action(request: Request, body: model.ReserveAction):
    verified = None
    if body.action == "login":
        verified = await run_in_threadpool(actions.password_hash, request)
        if not await verify_login_password(body.password.get_secret_value(), verified[1]):
            raise HTTPException(403, "请核对平台密码")
    return await run_in_threadpool(actions.reserve, request, body, verified)


@router.post("/companion/actions/stage")
def stage_action(request: Request, body: model.StageAction):
    return actions.stage(token(request), body, client_network(request))


@router.post("/companion/actions/approve")
def approve_action(request: Request, body: model.ConfirmAction):
    return actions.approve(request, body)


@router.post("/companion/actions/apply")
def apply_action(request: Request, body: model.ApplyAction):
    return actions.apply(token(request), body, client_network(request))


@router.post("/companion/actions/ack")
def acknowledge_action(request: Request, body: model.ApplyAction):
    return actions.acknowledge(token(request), body, client_network(request))


@router.post("/companion/actions/reconcile")
def reconcile_action(body: model.ApplyAction):
    return actions.reconcile(body)


@router.post("/companion/actions/{operation}")
def read_action(request: Request, operation: Literal["status","cancel"], body: model.ActionRef):
    return actions.status(request, body, cancel=operation == "cancel")


def _desktop_unlock(request: Request, result: dict):
    """Only the native login response. Never included in web grants, tokens or activity."""
    if (
        request.headers.get("x-classecho-local-unlock") != "1"
        or result.get("role") != "teacher"
        or not result.get("token")
        or not result.get("owner_key")
        or not auth.permitted("LOCAL_UNLOCK")
        or not config.SECRET_KEY
        or config.SECRET_KEY == "DEFAULT_WEAK_SECRET_KEY_REPLACE_ME"
    ):
        return result
    purpose = b"classecho/desktop/windows-local-unlock/v1\x00"
    scope = hmac.new(
        config.SECRET_KEY.encode(), purpose + result["owner_key"].encode("ascii"), hashlib.sha256
    ).hexdigest()
    return {**result, "local_unlock_v1": scope}


@router.post("/station/password")
async def station_password(request: Request, body: model.StationPassword):
    station.ensure()
    return _desktop_unlock(request, station.publish(await _password(request, body, paired=True)))


@router.post("/station/pin")
def station_pin(request: Request, body: model.StationPin):
    return _desktop_unlock(request, station.authenticate(body, client_network(request)))


@router.post("/station/unlock")
def station_unlock(request: Request, body: model.StationPin):
    return station.authenticate(body, client_network(request), bearer=token(request))


@router.post("/station/setup")
def station_setup(request: Request, body: model.StationSetup):
    return station.configure(body, token(request))


@router.post("/device-login/password")
async def password(request: Request, body: model.Password):
    return _desktop_unlock(request, await _password(request, body))


async def _password(request, body, paired=False):
    def read():
        with auth.transaction() as c:
            auth.limit(c, "login_ip", get_client_ip(request), 400)
            auth.limit(
                c,
                "password",
                body.role + ":" + body.identifier.strip().casefold(),
                8,
                300,
            )
        with auth.transaction(False) as c:
            return auth.candidate(c, body.role, body.identifier)

    actor, encoded = await run_in_threadpool(read)
    if not await verify_login_password(body.password.get_secret_value(), encoded):
        raise HTTPException(403, "账号或密码有误，请使用邮箱或学号")

    def finish():
        with auth.transaction() as c:
            if paired:
                station.lock_login(c, body, actor["role"], actor["actor"])
            else:
                lock_actor_authorization_transition(c, role=actor["role"], user_id=actor["actor"])
            if auth.candidate(c, body.role, body.identifier)[0] != actor:
                raise HTTPException(409, "账号已改变")
            if paired:
                return station.password_login(c, body, actor, client_network(request))
            issued = auth.issue(c, actor, body.label, body.public_device)
            return activity.login(c, issued, client_network(request))

    return await run_in_threadpool(finish)


@router.post("/device-login/challenges")
def challenge(request: Request, body: model.Challenge):
    check_qr()
    return auth.start(body.label, get_client_ip(request))


@router.post("/device-login/inspect")
def inspect(request: Request, body: model.Ticket):
    check_qr()
    with auth.transaction() as c:
        return auth.inspect_mobile(c, token(request), body.ticket)[1]


@router.post("/device-login/confirm")
async def confirm(request: Request, body: model.Approval):
    check_qr()
    key = token(request)

    def read():
        with auth.transaction() as c:
            actor, _ = auth.inspect_mobile(c, key, body.ticket)
            encoded = None
            if actor["role"] == "student" and body.allow:
                auth.limit(c, "mp_student", actor["actor"], 8, 300)
                encoded = c.execute(
                    "SELECT hashed_password FROM students WHERE id=?", (actor["actor"],)
                ).fetchone()[0]
            return actor, encoded

    actor, encoded = await run_in_threadpool(read)
    if (
        actor["role"] == "student"
        and body.allow
        and (
            not body.password
            or not encoded
            or not await verify_login_password(
                body.password.get_secret_value(), encoded
            )
        )
    ):
        raise HTTPException(403, "请核对平台密码")
    return await run_in_threadpool(auth.confirm, key, body, actor)


@router.post("/device-login/{action}")
def exchange(request: Request, action: Literal["redeem", "cancel"], body: model.Proof):
    if action == "redeem":
        check_qr()
    with auth.transaction() as c:
        result = auth.redeem(c, body, cancel=action == "cancel")
        return _desktop_unlock(request, activity.login(c, result, client_network(request), qr=True))


@router.get("/mobile/devices")
def devices(request: Request):
    with auth.transaction() as c:
        return {"items": auth.devices(c, auth.mobile(c, token(request)))}


@router.post("/mobile/revoke")
def revoke(request: Request, body: model.Revoke):
    with auth.transaction() as c:
        return auth.revoke(c, auth.mobile(c, token(request)), body.device_id)


@router.post("/device/logout")
def logout(request: Request, body: model.Payload):
    with auth.transaction() as c:
        link = station.lock_web_link(c, token(request))
        try:
            device = auth.bearer(c, token(request), write=True)
        except HTTPException:
            device = None
        c.execute(
            "UPDATE ce_devices SET revoked=? WHERE digest=? AND revoked IS NULL",
            (auth.now(), auth.digest(token(request))),
        )
        if device and device["role"]=="teacher":
            auth.revoke(c,device,device["device_id"])
        station.end_web(c, link)
        if device and device["role"] == "student":
            record_login_observation(c, student_id=device["actor"], client_ip=client_network(request)["ip"],
                                     login_method="classecho", logout=True)
    return {"revoked": True}


@router.post("/instant/create")
def create_instant(request: Request, body: model.InstantCreate):
    with auth.transaction() as c:
        return instant.create(c, auth.bearer(c, token(request), write=True), body)


@router.get("/instant")
def instant_history(request: Request, page: int = Query(0, ge=0, le=100000)):
    with auth.transaction(False) as c:
        return instant.history(c, auth.bearer(c, token(request)), page)


@router.post("/instant/{rid}/delete")
def delete_instant(request: Request, rid: model.Key, body: model.InstantDelete):
    with auth.transaction() as c:
        return instant.delete(c, auth.bearer(c, token(request), write=True, end_receipt=rid), rid, body)


@router.get("/lessons")
def lessons(request: Request, day: date):
    with auth.transaction(False) as c:
        device = auth.bearer(c, token(request))
        catalog = runs.catalog(c, device, day.isoformat())
        expired = (
            device["role"] == "teacher"
            and c.execute(
                "SELECT 1 FROM ce_runs WHERE status<>'ended' AND expires<=? LIMIT 1",
                (auth.now(),),
            ).fetchone()
        )
    if expired:
        with auth.transaction() as c:
            runs.reap_expired(c)
    return catalog


@router.post("/classroom-runs")
def create(request: Request, body: model.Create):
    with auth.transaction() as c:
        return runs.create(c, auth.bearer(c, token(request), write=True), body)


@router.get("/runs/{rid}")
def snapshot(
    request: Request, rid: model.Key, after: int = Query(0, ge=0, le=2**53 - 1),
    compact: bool = False, projection: model.Key | None = None, invitations: bool = False, i: bool = False,
):
    with auth.transaction(False) as c:
        d = auth.bearer(c, token(request))
        return runs.snapshot(
            c, d, rid, after, compact=compact, projection=projection,
            invite_delta=i,
            invitation_reader=learning.invitations if (i or invitations) and learning.available() else None,
        )


@router.post("/runs/{rid}/draw")
def manual_draw(request: Request, rid: model.Key, body: model.DrawCommand):
    if not draw.enabled():
        raise HTTPException(404, "课堂抽答未开放")
    return draw.execute(token(request), rid, body.model_dump(exclude_unset=True))


@router.websocket("/runs/{rid}/draw/hints")
async def private_draw_hints(websocket: WebSocket, rid: model.Key):
    from ..services.classecho_invitation_stream import serve

    await serve(websocket, rid)


@router.post("/runs/{rid}/assistant/stop")
def stop_assistant(request: Request, rid: model.Key, body: model.Command):
    from ..services import classecho_pilot

    return classecho_pilot.stop(token(request), rid, body)


@router.get("/runs/{rid}/assistant/features")
def assistant_features(request: Request, rid: model.Key, epoch: model.Positive, version: model.Positive):
    if sorted(request.query_params.multi_items()) != [("epoch", str(epoch)), ("version", str(version))]:
        raise HTTPException(422, "参数不符合课堂终端协议")
    return surface.device_features(token(request), rid, epoch, version)


@router.post("/runs/{rid}/assistant/search")
def lesson_search(request: Request, rid: model.Key, body: model.LessonSearch):
    from ..services import classecho_lesson_sources
    return classecho_lesson_sources.lookup(token(request), rid, body)


@router.post("/runs/{rid}/assistant/ask")
async def ask_lesson(request: Request, rid: model.Key, body: model.LessonAsk):
    from ..services import classecho_reasoning
    if request.query_params:
        raise HTTPException(422, "参数不符合课堂终端协议")
    return await classecho_reasoning.ask(request, token(request), rid, body)


@router.get("/runs/{rid}/assistant/requests/{key}")
def lesson_status(request: Request, rid: model.Key, key: model.Key, epoch: model.Positive, version: model.Positive):
    from ..services import classecho_reasoning
    if sorted(request.query_params.multi_items()) != [("epoch", str(epoch)), ("version", str(version))]:
        raise HTTPException(422, "参数不符合课堂终端协议")
    return classecho_reasoning.status(token(request), rid, key, epoch, version)


@router.post("/runs/{rid}/assistant/requests/{key}/cancel")
def cancel_lesson(request: Request, rid: model.Key, key: model.Key, body: model.LessonFrame):
    from ..services import classecho_reasoning
    return classecho_reasoning.status(token(request), rid, key, body.epoch, body.version, cancel=True)


@router.get("/runs/{rid}/assistant/context")
def assistant_context(request: Request, rid: model.Key, epoch: model.Positive, version: model.Positive):
    # One authoritative frame only. Ignore neither repeated scope keys nor
    # caller-provided selectors such as teacher, lesson, path or material id.
    params = request.query_params
    if len(params.multi_items()) != 2 or str(epoch) != params["epoch"] or str(version) != params["version"]:
        raise HTTPException(422, "参数不符合课堂终端协议")
    return assistant.context(token(request), rid, epoch, version)


_insight_slots = RunVar("classecho_insight_slots")


@router.get("/runs/{rid}/assistant/insights")
async def assistant_insights(request: Request, rid: model.Key, epoch: model.Positive, version: model.Positive,
                             activity: model.Positive | None = None, compare: model.Positive | None = None,
                             qna: model.Positive | None = None):
    # Reject ambiguous bindings, aliases and all caller-provided scope keys.
    expected = dict(epoch=epoch, version=version, activity=activity, compare=compare, qna=qna)
    params = request.query_params
    if (len(params.multi_items()) != len(params)
            or dict(params) != {k: str(v) for k, v in expected.items() if v is not None}
            or compare is not None and (activity is None or compare == activity)):
        raise HTTPException(422, "参数不符合课堂终端协议")
    bearer = token(request)
    # Defer optional teacher analytics before taking a thread or database
    # connection. Authentication and the run lease are checked after waiting.
    slots = _insight_slots.get(None)
    if slots is None:
        slots = anyio.CapacityLimiter(2)
        _insight_slots.set(slots)
    with anyio.move_on_after(1.0) as wait:
        await slots.acquire()
    if wait.cancelled_caught:
        raise HTTPException(429, "学情查询繁忙，请稍后重试", headers={"Retry-After": "2"})
    try:
        return await run_in_threadpool(insights.read, bearer, rid, epoch, version, activity, compare, qna)
    finally:
        slots.release()


def control(request, rid, kind, body):
    with auth.transaction() as c:
        device = auth.bearer(
            c, token(request), write=True, end_receipt=rid if kind == "end" else None
        )
        return runs.execute(c, device, rid, kind, body, join_network=client_network(request) if kind == "join" else None)


@router.patch("/runs/{rid}/policy")
def policy(request: Request, rid: model.Key, body: model.Policy):
    return control(request, rid, "policy", body)


@router.post("/runs/{rid}/transfer")
def transfer(request: Request, rid: model.Key, body: model.Transfer):
    return control(request, rid, "transfer", body)


@router.post("/runs/{rid}/admission")
def admission(request: Request, rid: model.Key, body: model.Admission):
    return control(request, rid, "admission", body)


@router.websocket("/runs/{rid}/lan/hints")
async def lan_hints(websocket: WebSocket, rid: model.Key):
    from ..services.classecho_hints import serve
    await serve(websocket, rid)


@router.post("/runs/{rid}/lan/pulse")
def lan_pulse(request: Request, rid: model.Key, body: model.LanPulse):
    with auth.transaction() as c:
        return lan.pulse(c, auth.bearer(c, token(request), write=True), rid, body)


@router.post("/runs/{rid}/lan/command")
def lan_command(request: Request, rid: model.Key, body: model.LanCommand):
    with auth.transaction() as c:
        return lan.command(c, auth.bearer(c, token(request), write=True), rid, body)


@router.post("/runs/{rid}/activity")
def terminal_activity(request: Request, rid: model.Key, body: model.ActivityBatch):
    with auth.transaction() as c:
        device = auth.bearer(c, token(request), write=True)
        return activity.receive(c, device, rid, body, client_network(request))


@router.post("/runs/{rid}/{action}")
def action(
    request: Request,
    rid: model.Key,
    action: Literal["join", "leave", "end", "pause", "resume", "recover"],
    body: model.Command,
):
    return control(request, rid, action, body)


def _instant_recording(request, rid, rec, kind=None, body=None, rev=None):
    from ..services.classecho_minutes import upload
    check_archive()
    with auth.transaction(bool(kind)) as c:
        device = auth.bearer(c, token(request), write=bool(kind))
        return upload(c, device, rid, rec, kind, body, rev)


@router.post("/instant/{rid}/recordings/{rec}/register")
def instant_register(request: Request, rid: model.Key, rec: model.Key, body: model.Registration):
    return _instant_recording(request, rid, rec, "register", body)


@router.post("/instant/{rid}/recordings/{rec}/batches")
def instant_batches(request: Request, rid: model.Key, rec: model.Key, body: model.Batch):
    return _instant_recording(request, rid, rec, "batches", body)


@router.post("/instant/{rid}/recordings/{rec}/seal")
def instant_seal(request: Request, rid: model.Key, rec: model.Key, body: model.Seal):
    return _instant_recording(request, rid, rec, "seal", body)


@router.get("/instant/{rid}/recordings/{rec}")
def instant_receipt(request: Request, rid: model.Key, rec: model.Key, rev: int = Query(0, ge=0, le=10000)):
    return _instant_recording(request, rid, rec, rev=rev)


def sync(request, rec, kind, body):
    check_archive()
    with auth.transaction() as c:
        return evidence.mutate(
            c, auth.bearer(c, token(request), write=True), rec, kind, body
        )


@router.post("/recordings/{rec}/register")
def register(request: Request, rec: model.Key, body: model.Registration):
    return sync(request, rec, "register", body)


@router.post("/recordings/{rec}/batches")
def batches(request: Request, rec: model.Key, body: model.Batch):
    return sync(request, rec, "batches", body)


@router.post("/recordings/{rec}/seal")
def seal(request: Request, rec: model.Key, body: model.Seal):
    return sync(request, rec, "seal", body)


@router.get("/recordings/{rec}")
def timeline(
    request: Request,
    rec: model.Key,
    rev: int = Query(0, ge=0, le=10000),
    after: int = Query(0, ge=0, le=20000),
):
    check_archive()
    with auth.transaction(False) as c:
        return evidence.timeline(c, auth.bearer(c, token(request)), rec, after, rev)


@router.get("/runs/{rid}/recordings")
def recordings(request: Request, rid: model.Key):
    check_archive()
    with auth.transaction(False) as c:
        return evidence.inventory(c, auth.bearer(c, token(request)), rid)


@router.get("/recordings/{rec}/evidence/{rev}/{seq}")
def resolve(request: Request, rec: model.Key, rev: model.Positive, seq: model.Positive):
    check_archive()
    with auth.transaction(False) as c:
        return evidence.resolve(c, auth.bearer(c, token(request)), rec, rev, seq)


@router.post("/recordings/{rec}/revoke-model")
def revoke_model(request: Request, rec: model.Key, body: model.Payload):
    with auth.transaction() as c:
        return evidence.revoke_model(c, auth.bearer(c, token(request), write=True), rec)


@router.post("/recordings/{rec}/withdraw")
def withdraw(request: Request, rec: model.Key, body: model.Payload):
    with auth.transaction() as c:
        return evidence.withdraw(c, auth.bearer(c, token(request), write=True), rec)


@router.get("/archive")
def archive(request: Request, page: int = Query(0, ge=0, le=5000)):
    check_archive()
    with auth.transaction(False) as c:
        return evidence.archive(c, auth.bearer(c, token(request)), page)


@router.post("/recordings/{rec}/grant-model")
def grant_model(request: Request, rec: model.Key, body: model.GrantEvidence):
    check_archive()
    with auth.transaction() as c:
        return evidence.grant_model(
            c, auth.bearer(c, token(request), write=True), rec, body
        )


@router.post("/runs/{rid}/assistant/drafts")
def submit_quiz(request: Request, rid: model.Key, body: model.QuizNew):
    return quiz.submit(token(request), rid, body)


@router.post("/runs/{rid}/assistant/review-items")
def submit_review(request: Request, rid: model.Key, body: model.ReviewNew):
    return quiz.submit(token(request), rid, body)


@router.get("/runs/{rid}/assistant/drafts/{key}")
def device_draft(request: Request, rid: model.Key, key: model.Key, epoch: model.Positive, version: model.Positive):
    return quiz.device_edit(token(request), rid, key, model.LessonFrame(epoch=epoch, version=version))


@router.patch("/runs/{rid}/assistant/drafts/{key}")
def device_change(request: Request, rid: model.Key, key: model.Key, epoch: model.Positive, version: model.Positive, body: model.DraftUpdate):
    return quiz.device_edit(token(request), rid, key, model.LessonFrame(epoch=epoch, version=version), body)


@router.get("/runs/{rid}/assistant/comparison")
def quiz_comparison(request: Request, rid: model.Key, activity: model.Positive, epoch: model.Positive, version: model.Positive):
    return quiz.comparison(token(request), rid, model.LessonFrame(epoch=epoch, version=version), activity)


@router.get("/classrooms/{offering}/assistant-drafts")
def quiz_inbox(request: Request, offering: model.Positive):
    return quiz.list_owned(request, offering)


@router.post("/classrooms/{offering}/assistant-drafts")
def save_quiz(request: Request, offering: model.Positive, body: model.QuizWebNew):
    return quiz.web_submit(request, offering, body)


@router.post("/classrooms/{offering}/assistant-drafts/review")
def web_review(request: Request, offering: model.Positive, body: model.ReviewWebNew):
    return quiz.web_submit(request, offering, body)


@router.get("/assistant-drafts/{key}")
def read_quiz(request: Request, key: model.Key):
    return quiz.detail(request, key)


@router.patch("/assistant-drafts/{key}")
def edit_quiz(request: Request, key: model.Key, body: model.DraftUpdate):
    return quiz.update(request, key, body)


async def _teacher_step_up(password, encoded):
    try:
        return await verify_login_password(password.get_secret_value(), encoded)
    except (TypeError, ValueError):
        return False


@router.post("/assistant-drafts/{key}/verify")
async def verify_review(request: Request, key: model.Key, body: model.ReviewUnlock):
    verified = await run_in_threadpool(quiz.review_password, request, key)
    if not await _teacher_step_up(body.password, verified[1]):
        raise HTTPException(409, "密码未通过，请重试")
    return await run_in_threadpool(quiz.review_password, request, key, verified)


@router.post("/assistant-drafts/{key}/preview")
def preview_quiz(request: Request, key: model.Key, body: model.DraftPreview):
    return quiz.confirm(request, key, body)


@router.post("/assistant-drafts/{key}/publish")
async def publish_quiz(request: Request, key: model.Key, body: model.DraftPublish):
    from .classroom_interactions import notify_activity_created

    result, notification = await run_in_threadpool(quiz.confirm, request, key, body, publish=True)
    if notification:
        await notify_activity_created(*notification)
    return result


@router.get("/assistant-drafts/{key}/receipt")
def quiz_receipt(request: Request, key: model.Key):
    return quiz.detail(request, key, receipt=True)


@router.get("/assistant-drafts/{key}/comparison")
def quiz_summary(request: Request, key: model.Key):
    return quiz.web_comparison(request, key)


@router.get("/remote")
def phone_page(request: Request):
    from ..core import templates
    remote.gate()
    return templates.TemplateResponse(request,"classecho_remote.html",{},headers={
        "Referrer-Policy":"no-referrer","X-Frame-Options":"DENY","Permissions-Policy":"camera=(), microphone=(self)",
    })


@router.post("/remote/claim")
async def phone_claim(request: Request, body: model.RemoteClaim):
    if body.password is None:
        if not auth.split_teacher() or request.headers.get("x-classecho-remote") != "2":
            return await run_in_threadpool(remote.claim, request, body)
        info, cookie = await run_in_threadpool(remote.claim, request, body, detached=True)
    else:
        uid, encoded = await run_in_threadpool(remote.verify_target, request, body, get_client_ip(request))
        if not await _teacher_step_up(body.password, encoded):
            raise HTTPException(403, "请核对连接码与教师密码")
        info, cookie = await run_in_threadpool(remote.password_claim, body, uid, encoded)
    response = JSONResponse(info, headers={"Cache-Control": "no-store"})
    response.set_cookie("ce_phone", cookie, max_age=14400, secure=True, httponly=True, samesite="strict",
                        path="/api/classecho/v1/runs/" + info["run"] + "/remote")
    return response


@router.post("/runs/{rid}/remote/pairs")
def phone_pair(request: Request,rid: model.Key,body: model.LessonFrame):
    return remote.create(token(request),rid,body)


@router.post("/runs/{rid}/remote/pairs/{pair}/confirm")
def confirm_phone(request: Request,rid: model.Key,pair: model.Key,body:model.RemoteConfirm):
    return remote.change(token(request),rid,pair,body,True)


@router.delete("/runs/{rid}/remote/pairs/{pair}")
def unpair_phone(request: Request,rid: model.Key,pair: model.Key,body:model.LessonFrame):
    return remote.change(token(request),rid,pair,body,False)


@router.websocket("/runs/{rid}/remote")
async def phone_link(websocket: WebSocket,rid:model.Key):
    await remote.serve(websocket,rid)
