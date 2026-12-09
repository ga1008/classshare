"""Trusted AI billing provenance, independent of model JSON and human sessions."""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
import hashlib
import json
import threading
import uuid

from .ai_usage_budget_service import AIUsageBudgetError


@dataclass
class AIAttribution:
    wanderer_id: int
    student_id: int
    life_epoch: int
    authority_version: int
    operation_id: str
    conn_factory: object = field(repr=False)
    job_id: int | None = None
    job_kind: str = "ai_jobs"
    sequence: int = 0
    lock: object = field(default_factory=threading.Lock, repr=False)

    def next_call(self, endpoint, payload, logical_call_id=None):
        with self.lock:
            self.sequence += 1
            sequence = logical_call_id if logical_call_id is not None else self.sequence
        digest = hashlib.sha256(json.dumps([endpoint, payload], sort_keys=True, ensure_ascii=False, default=str).encode()).hexdigest()
        # Every new transport invocation may cause another model thought,
        # including native-job retries with the same logical call and input.
        # This token remains stable only inside this gateway invocation, so
        # reservation retries cannot double charge one dispatched attempt.
        attempt = uuid.uuid4().hex
        return f"platform:{self.operation_id}:job:{self.job_kind}:{self.job_id or 0}:call:{sequence}:{digest}:attempt:{attempt}"


_attribution: ContextVar[AIAttribution | None] = ContextVar("wanderer_ai_attribution", default=None)


def current_attribution():
    return _attribution.get()


def from_service_authority(source, actor):
    from ..database import get_db_connection
    return AIAttribution(source.wanderer_id, actor.id, source.life_epoch, actor.authority_version,
                         "", source.conn_factory or get_db_connection)


def validate_attribution(conn, attribution):
    from .wanderer_identity_service import load_wanderer, current_life
    wanderer = load_wanderer(conn, attribution.wanderer_id)
    if (not wanderer or str(wanderer.get("status")) != "active" or current_life(wanderer).get("expired")
            or int(wanderer.get("student_id") or 0) != attribution.student_id
            or int(wanderer.get("life_epoch") or 0) != attribution.life_epoch
            or int(wanderer.get("authority_version") or 0) != attribution.authority_version):
        raise AIUsageBudgetError("散修后台任务的生命或权限已失效，停止新的模型请求。")


def reserve_call(attribution, logical_call_id, *, payload=None, max_output_tokens: int | None = None, timeout_seconds: float = 60.0):
    from .wanderer_ai_service import reserve_attributed_call
    with attribution.conn_factory() as conn:
        validate_attribution(conn, attribution)
    kwargs = {}
    if payload is not None:
        kwargs["payload"] = payload
    if max_output_tokens is not None:
        kwargs["max_output_tokens"] = max_output_tokens
    if timeout_seconds is not None:
        kwargs["timeout_seconds"] = timeout_seconds
    if not reserve_attributed_call(attribution.conn_factory, attribution.wanderer_id, logical_call_id,
            life_epoch=attribution.life_epoch, authority_version=attribution.authority_version,
            source_operation_id=attribution.operation_id, **kwargs):
        raise AIUsageBudgetError("散修当日模型额度、平台预算或本次调用层数已达上限。")


def settle_call(attribution, logical_call_id, *, response_data=None, http_response=None, error=None, payload=None):
    from .wanderer_ai_service import settle_attributed_call
    settle_attributed_call(
        attribution.conn_factory,
        logical_call_id,
        response_data=response_data,
        http_response=http_response,
        error=error,
        payload=payload,
    )


def _job_table(job_kind):
    if job_kind not in {"ai_jobs", "private_message_ai_jobs"}:
        raise ValueError("Unknown trusted AI job kind")
    return "wanderer_platform_private_ai_jobs" if job_kind == "private_message_ai_jobs" else "wanderer_platform_ai_jobs"


def persist_job_attribution(conn, job_id, *, job_kind="ai_jobs"):
    attribution = current_attribution()
    if attribution is None:
        return
    validate_attribution(conn, attribution)
    table = _job_table(job_kind)
    conn.execute(f"""INSERT INTO {table}
        (job_id,wanderer_id,student_id,life_epoch,authority_version,operation_id)
        VALUES(?,?,?,?,?,?) ON CONFLICT(job_id) DO NOTHING""",
        (int(job_id), attribution.wanderer_id, attribution.student_id, attribution.life_epoch,
         attribution.authority_version, attribution.operation_id))


def _load_job_attribution(conn, job, conn_factory, job_kind):
    from .account_control_service import table_exists
    table = _job_table(job_kind)
    row = conn.execute(f"SELECT * FROM {table} WHERE job_id=?", (int(job["id"]),)).fetchone() if table_exists(conn, table) else None
    return AIAttribution(**dict(row), conn_factory=conn_factory, job_kind=job_kind) if row else None


def meter_native_job(budget, job, conn_factory):
    """The AI service executes some durable jobs directly, outside the HTTP gateway."""
    import asyncio
    with conn_factory() as conn:
        attribution = _load_job_attribution(conn, job, conn_factory, "ai_jobs")
    if attribution is None:
        return
    budget.single_attempt = True
    attempt_ops: dict[str, str] = {}

    async def charge_attempt(plan, attempt_id):
        logical_id = f"native-job:{job['id']}:{attempt_id}"
        max_out = int((plan or {}).get("max_output_tokens_total") or 6144) if isinstance(plan, dict) else 6144
        await asyncio.to_thread(
            reserve_call,
            attribution,
            logical_id,
            payload={"job_id": job.get("id"), "plan": plan},
            max_output_tokens=min(max_out, 6144),
        )
        attempt_ops[attempt_id] = logical_id

    orig_finish = budget.finish

    async def finish_and_settle(attempt_id, *args, **kwargs):
        try:
            return await orig_finish(attempt_id, *args, **kwargs)
        finally:
            logical_id = attempt_ops.pop(attempt_id, None)
            if logical_id:
                entry = next((a for a in budget.state.get("attempts", []) if a.get("attempt_id") == attempt_id), None)
                meta = {"execution_state": {"attempts": [entry]}} if isinstance(entry, dict) else None
                await asyncio.to_thread(
                    settle_call,
                    attribution,
                    logical_id,
                    response_data={"execution_metadata": meta} if meta else None,
                )

    budget.before_dispatch = charge_attempt
    budget.finish = finish_and_settle


@contextmanager
def restored_job_attribution(job, conn_factory, *, job_kind="ai_jobs"):
    with conn_factory() as conn:
        attribution = _load_job_attribution(conn, job, conn_factory, job_kind)
        if attribution is not None:
            validate_attribution(conn, attribution)
    marker = _attribution.set(attribution)
    try:
        yield attribution
    finally:
        _attribution.reset(marker)


def durable_attribution(function):
    """Restore trusted persisted provenance in workers outside the HTTP task."""
    from functools import wraps
    @wraps(function)
    async def wrapped(job):
        from ..database import get_db_connection
        from .ai_durable_job_service import reschedule_ai_job
        try:
            with restored_job_attribution(job, get_db_connection):
                return await function(job)
        except AIUsageBudgetError as exc:
            # No new model request may be made by a revoked incarnation.
            # Retain the ordinary durable job failure/reconciliation path.
            import asyncio
            from ..db.service_execution_guard import suspend_service_guard
            with suspend_service_guard():
                await asyncio.to_thread(reschedule_ai_job, job, error_code="wanderer_authority_or_budget",
                                        error_message=str(exc), terminal=True)
    return wrapped
