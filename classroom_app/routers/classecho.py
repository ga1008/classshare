"""Opt-in ClassEcho v1. This bearer type is never accepted by normal platform APIs."""

from datetime import date
from typing import Literal

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from starlette.concurrency import run_in_threadpool

from ..dependencies import get_client_ip
from ..schemas import classecho as model
from ..services import classecho_activity as activity
from ..services import classecho_evidence as evidence
from ..services import classecho_identity as auth
from ..services import classecho_runs as runs
from ..services import classecho_lan as lan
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
            if request.method != "GET":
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
                if not size.isdecimal() or len(size) > 7 or int(size) > ceiling:
                    raise HTTPException(413, "请减小批次")
            try:
                result = await original(request)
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
        "version": 1,
        "activity": 1,
        "mp": enabled("MP"),
        "evidence": enabled("EVIDENCE"),
        "lan": lan.available(),
        "server_time": auth.now(),
    }


@router.post("/device-login/password")
async def password(request: Request, body: model.Password):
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
            lock_actor_authorization_transition(
                c, role=actor["role"], user_id=actor["actor"]
            )
            if auth.candidate(c, body.role, body.identifier)[0] != actor:
                raise HTTPException(409, "账号已改变")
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
        return activity.login(c, result, client_network(request), qr=True)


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
        try:
            device = auth.bearer(c, token(request), write=True)
        except HTTPException:
            device = None
        c.execute(
            "UPDATE ce_devices SET revoked=? WHERE digest=? AND revoked IS NULL",
            (auth.now(), auth.digest(token(request))),
        )
        if device and device["role"] == "student":
            record_login_observation(c, student_id=device["actor"], client_ip=client_network(request)["ip"],
                                     login_method="classecho", logout=True)
    return {"revoked": True}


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
    request: Request, rid: model.Key, after: int = Query(0, ge=0, le=2**53 - 1)
):
    with auth.transaction(False) as c:
        return runs.snapshot(c, auth.bearer(c, token(request)), rid, after)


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
