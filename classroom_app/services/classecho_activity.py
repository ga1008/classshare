"""Map verified ClassEcho sessions onto the existing attendance and behavior ledgers."""

from datetime import datetime

from fastapi import HTTPException

from . import classecho_identity as auth
from . import classecho_runs as runs
from .behavior_inbox_service import BehaviorBatchConflict, behavior_batch_key
from .behavior_tracking_service import record_behavior_batch
from .login_attendance_access_service import record_access
from .student_auth_service import get_student_auth_record_by_pk, record_student_login

# No labels, keystrokes, filenames, screen contents or arbitrary payloads from the PC.
OPERATIONS = {
    "enter": "进入课堂",
    "refresh": "刷新课堂",
    "control": "课堂控制",
    "open_lan": "打开教室互联",
    "open_studio": "打开课堂实录",
    "lan_click": "教室互联操作",
    "studio_click": "实录操作",
}
MAX_AGE_MS = 240_000


def login(conn, issued, network, *, qr=False, web=False):
    if issued.get("role") == "student":
        # For QR login the desktop redeem request, not the approving phone, is the observation.
        actor = conn.execute("SELECT actor FROM ce_devices WHERE device_id=?", (issued["device_id"],)).fetchone()
        record_student_login(
            conn, student_row=get_student_auth_record_by_pk(conn, actor["actor"]),
            login_method="classecho_web" if web else ("classecho_qr" if qr else "classecho_password"),
            identifier_type="classecho", identifier_value="", client_ip=network["ip"],
            user_agent="ClassEcho/1 (Windows)",
        )
    return issued


def _events(samples, run, device):
    for sample in samples:
        data = {"source": "classecho", "run_id": run["run_id"], "lesson": run["lesson"],
                "epoch": run["epoch"], "observed_ms": sample.at}
        if sample.kind == "heartbeat":
            data.update(presence_version=2, visibility_state="visible", focused=True,
                        interval_start_ms=sample.at - sample.duration_ms, interval_end_ms=sample.at,
                        idle_seconds=sample.idle_seconds)
            yield {"action_type": "presence_heartbeat", "payload": data}
        else:
            if device["role"] != "teacher" and sample.kind in {"control", "open_studio", "studio_click"}:
                raise HTTPException(403, "不适用的终端操作")
            entry = sample.kind == "enter"
            data.update(page="classroom_main" if entry else "classecho", operation=sample.kind)
            yield {"action_type": "page_view" if entry else "page_click",
                   "summary_text": "课声 · " + OPERATIONS[sample.kind], "payload": data}


def receive(conn, device, rid, body, network):
    # The route holds the device lock. Join, leave, revoke and duplicate delivery
    # for that device cannot race the receipt and its single network observation.
    run = runs.row(conn, rid, write=True, shared=True)
    if run["status"] == "ended" or run["expires"] <= auth.now():
        raise HTTPException(410, "场次已结束")
    participant = conn.execute(
        """SELECT joined FROM ce_participants WHERE run_id=? AND device_id=?
        AND role=? AND actor=? AND departed IS NULL""",
        (rid, device["device_id"], device["role"], device["actor"]),
    ).fetchone()
    if not participant:
        raise HTTPException(403, "设备未加入")
    runs._scope(conn, device, run["offering"], run["lesson"])
    if run["status"] != "live" or run["epoch"] != body.epoch or not runs._host_valid(conn, run):
        raise HTTPException(409, "场次已改变")
    auth.limit(conn, "activity", device["device_id"], 24)
    epoch_start = conn.execute("SELECT MIN(issued) AS started FROM ce_events WHERE run_id=? AND epoch=?",
                               (rid, run["epoch"])).fetchone()["started"]
    since = max(device["created"], run["created"], participant["joined"], epoch_start or 0)
    received = datetime.now()
    now_ms = int(received.timestamp() * 1000)
    previous = 0
    for event in body.events:
        if (event.at < previous or event.at - event.duration_ms < since * 1000
                or not now_ms - MAX_AGE_MS <= event.at <= now_ms + 5000):
            raise HTTPException(422, "终端记录不在有效时段内")
        previous = event.at

    role, actor, offering = device["role"], device["actor"], run["offering"]
    events = list(_events(body.events, run, device))
    # Same b1 retention/cleanup contract as the Web client, separate device/run namespace.
    suffix = auth.digest(auth.canonical([device["device_id"], rid, body.batch_id]))
    batch = f"b1_{device['created'] * 1000}_ce_{suffix}"
    key = behavior_batch_key(role, actor, offering, batch)
    prior = conn.execute("SELECT state FROM behavior_write_inbox WHERE batch_key=?", (key,)).fetchone()
    if prior and prior["state"] in {"quarantined", "discarded"}:
        raise HTTPException(409, "该批次已隔离")
    try:
        record_behavior_batch(
            conn=conn, class_offering_id=offering, user_pk=actor, user_role=role,
            display_name=device["user"]["name"], page_key="classecho", events=events,
            session_started_at=datetime.fromtimestamp(device["created"]).isoformat(), batch_id=batch,
            received_at=received.isoformat(), wait=False, require_durable=True,
        )
    except BehaviorBatchConflict as exc:
        raise HTTPException(409, "终端批次冲突") from exc
    if not prior and role == "student":
        # Client-reported clicks are learning actions, not a verified business operation IP.
        record_access(conn, student_id=actor, ip_address=network["ip"], network_source=network["source"],
                      source="authenticated_request", auth_channel="classecho", class_offering_hint=offering,
                      session_hash=auth.digest(device["device_id"])[:24], observed_at_ms=now_ms)
    return {"batch_id": body.batch_id, "saved": True, "count": len(events)}
