"""Local lesson attendance: immutable inputs, positive-only inference, teacher decisions."""
from __future__ import annotations

from collections import Counter
from datetime import datetime, timedelta
import hashlib
import json
import re
import time

from fastapi import HTTPException

from ..db.connection import begin_immediate_transaction, execute_insert_returning_id, get_configured_db_engine
from . import login_attendance_rules as rules
from .course_planning_service import session_display_title
from .classroom_activity_evidence_service import build_classroom_activity_evidence, _roster, _window_clause
from .login_attendance_access_service import collection_health, enabled

ALGORITHM_VERSION = rules.VERSION
REASON_LABELS = {
    "cohort_matched": "课堂网络接入与多数同学相符", "teacher_reference_matched": "符合教师确认的时间参考",
    "baseline_insufficient": "班级时间基准尚不足", "network_unconfirmed": "有接入记录，网络需核对",
    "no_access_evidence": "暂未收到可信接入记录", "outside_cohort_tolerance": "时间偏离需教师核对",
    "boundary_sensitive": "群体边界需教师核对", "collection_pending": "采集记录仍在处理",
    "later_access_cohort_matched": "后续课堂网络接入与全班活动时间相符",
    'server_access_observed':'实际记录时段内已收到服务器认证接入',
    'server_learning_received':'实际记录时段内已收到并处理本课堂学习记录',
    'no_class_evidence':'点名时段内没有登录、课堂操作或学习记录',
    'brief_activity':'仅有登录或短时活动，未能确认至少一分钟的课堂参与',
    'sparse_activity':'课堂操作记录过少，需教师核实',
    'sustained_class_activity':'教室网段接入与持续课堂活动相符',
    'sealed_evidence_incomplete':'原轮次保存的证据不完整，请教师核实',
    'collection_incomplete':'存在采集异常，无法从现有证据确认出勤',
}


def now_ms():
    return int(time.time() * 1000)


def _json(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True)


def _load(value, fallback=None):
    try:
        return json.loads(value) if value else ({} if fallback is None else fallback)
    except (ValueError, TypeError):
        return {} if fallback is None else fallback


def _begin(conn):
    if get_configured_db_engine() == "sqlite" and not getattr(conn, "in_transaction", False):
        begin_immediate_transaction(conn)


def require_teacher(conn, offering_id, user, *, lock=False):
    if user.get("role") != "teacher":
        raise HTTPException(403, "只有任课教师可以管理点名。")
    if lock:
        _begin(conn)
    # Serialize attendance decisions and ownership changes without blocking
    # recorder/FK FOR KEY SHARE readers of the same classroom.
    suffix = " FOR NO KEY UPDATE" if lock and get_configured_db_engine() == "postgres" else ""
    row = conn.execute("SELECT * FROM class_offerings WHERE id=?" + suffix, (int(offering_id),)).fetchone()
    if not row or int(row["teacher_id"]) != int(user["id"]):
        raise HTTPException(403, "无权管理此课堂的点名。")
    return dict(row)


def _session(conn, offering_id, session_id):
    row = conn.execute("SELECT * FROM class_offering_sessions WHERE id=? AND class_offering_id=?",
                       (int(session_id), int(offering_id))).fetchone()
    if not row:
        raise HTTPException(404, "课次不存在。")
    return dict(row)


def load_policy(conn, offering_id):
    row = conn.execute("SELECT * FROM login_attendance_policies WHERE class_offering_id=?", (offering_id,)).fetchone()
    result = dict(row) if row else {"class_offering_id": offering_id, "revision": 0, "closed_at_ms": None,
                                  "before_minutes": 10, "after_minutes": 10, "appeal_days": 7,
                                  "teacher_reference_ms": None, "networks_json": "[]", "enforce_network": False}
    result.setdefault("mode", "normal")
    result.setdefault("teacher_network", None)
    result["networks"] = _load(result.pop("networks_json"), [])
    result['enforce_network'] = bool(result.get('enforce_network', False))
    return result


def save_policy(conn, offering_id, user, payload):
    require_teacher(conn, offering_id, user, lock=True)
    old = load_policy(conn, offering_id)
    if int(payload.get("revision", -1)) != old["revision"]:
        raise HTTPException(409, "设置已变化，请刷新后重试。")
    try:
        enforce_network = payload.get('enforce_network', old['enforce_network'])
        if not isinstance(enforce_network, bool):
            raise ValueError('请选择是否限定教室 IP 网段。')
        supplied = payload.get('networks', old['networks'])
        networks = rules.normalize_networks(supplied) if supplied or enforce_network else []
        before, after = int(payload.get("before_minutes", old["before_minutes"])), int(payload.get("after_minutes", old["after_minutes"]))
        appeal_days = int(payload.get("appeal_days", old["appeal_days"]))
        if not 0 <= before <= 20 or not 0 <= after <= 20 or not 1 <= appeal_days <= 30:
            raise ValueError("宽容时间须在 0—20 分钟，申诉期限须在 1—30 天。")
    except (TypeError, ValueError) as exc:
        raise HTTPException(422, str(exc)) from exc
    conn.execute("INSERT INTO login_attendance_policies(class_offering_id,revision,networks_json,enforce_network,before_minutes,after_minutes,"
                 "appeal_days,updated_by,updated_at_ms) VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT(class_offering_id) DO UPDATE SET "
                 "revision=excluded.revision,networks_json=excluded.networks_json,enforce_network=excluded.enforce_network,before_minutes=excluded.before_minutes,"
                 "after_minutes=excluded.after_minutes,appeal_days=excluded.appeal_days,updated_by=excluded.updated_by,updated_at_ms=excluded.updated_at_ms",
                 (offering_id, old["revision"] + 1, _json(networks), int(enforce_network), before, after, appeal_days, user["id"], now_ms()))
    return load_policy(conn, offering_id)


def _context(conn, offering, session):
    course = conn.execute("SELECT name FROM courses WHERE id=?", (offering["course_id"],)).fetchone()
    semester = str(offering.get("semester") or "")
    if offering.get("semester_id"):
        sem = conn.execute("SELECT name FROM academic_semesters WHERE id=?", (offering["semester_id"],)).fetchone()
        if sem:
            semester = str(sem["name"])
    year = re.search(r"(20\d{2})\s*[-—]\s*(20\d{2})", semester)
    term = re.search(r"(?:第|[-_])\s*([12一二])(?:学期|$)", semester)
    return {"class_offering_id": offering["id"], "session_id": session["id"],
            "course_name": course["name"] if course else "", "session_title": session_display_title(session),
            "order_index": session.get("order_index"),
            "session_date": session["session_date"], "weekday": session["weekday"], "week_index": session.get("week_index"),
            "section_text": session.get("academic_section_text") or "", "course_code": session.get("academic_course_code") or "",
            "semester": semester, "year": f"{year[1]}-{year[2]}" if year else "",
            "term": {"一":1,"二":2,"1":1,"2":2}.get(term[1]) if term else None}


def _display_contexts(conn, offering_id, rounds):
    """Use stable session IDs for current titles, leaving historical snapshots intact."""
    contexts = [_load(row["context_json"]) for row in rounds]
    ids = sorted({row["session_id"] for row, context in zip(rounds, contexts)
                  if row["session_id"] and not (context.get("history_only") or context.get("merged_from"))})
    if not ids or not offering_id:
        return contexts
    marks = ",".join("?" for _ in ids)
    sessions = {row["id"]: dict(row) for row in conn.execute(
        f"SELECT id,title,content,schedule_source,order_index FROM class_offering_sessions "
        f"WHERE class_offering_id=? AND id IN ({marks})", (offering_id, *ids))}
    for row, context in zip(rounds, contexts):
        session = sessions.get(row["session_id"])
        if session and not (context.get("history_only") or context.get("merged_from")):
            context.update(detail_title=session_display_title(session), order_index=session["order_index"])
    return contexts


def _audit(conn, round_id, action, user=None, *, record_id=None, before=None, after=None, reason=""):
    conn.execute("INSERT INTO login_attendance_audit(round_id,record_id,actor_id,action,before_json,after_json,reason,created_at_ms) "
                 "VALUES(?,?,?,?,?,?,?,?)", (round_id, record_id, user.get("id") if user else None, action,
                                             _json(before or {}), _json(after or {}), str(reason)[:1000], now_ms()))


def load_round(conn, round_id, user=None, *, lock=False):
    if lock and get_configured_db_engine() == 'sqlite':
        _begin(conn)
    row = conn.execute("SELECT * FROM login_attendance_rounds WHERE id=?", (int(round_id),)).fetchone()
    if not row:
        raise HTTPException(404, "点名轮次不存在。")
    result = dict(row)
    if user is not None:
        if not result["class_offering_id"]:
            if user.get("role") != "teacher" or int(user["id"]) != result["teacher_id"] or lock:
                raise HTTPException(403, "历史课堂已归档，不能执行此操作。")
        else:
            require_teacher(conn, result["class_offering_id"], user, lock=lock)
    if lock and get_configured_db_engine() == "postgres":
        result = dict(conn.execute("SELECT * FROM login_attendance_rounds WHERE id=? FOR UPDATE", (int(round_id),)).fetchone())
    return result


def _revision(round_row, payload):
    try:
        matches = int(payload.get("revision", -1)) == round_row["revision"]
    except (ValueError, TypeError):
        matches = False
    if not matches:
        raise HTTPException(409, "点名已被更新，请刷新后重试；当前选择会保留。")


def create_round(conn, offering_id, session_id, user, payload, *, timestamp=None):
    if not enabled():
        raise HTTPException(503, "自动点名暂未启用。")
    now = now_ms() if timestamp is None else timestamp
    offering = require_teacher(conn, offering_id, user, lock=True)
    request_key = str(payload.get("request_key") or "").strip()
    if not 8 <= len(request_key) <= 100:
        raise HTTPException(422, "请提供有效的操作幂等标识。")
    old_request = conn.execute("SELECT id,session_id FROM login_attendance_rounds WHERE class_offering_id=? AND request_key=?",
                               (offering_id, request_key)).fetchone()
    if old_request:
        if old_request["session_id"] != session_id:
            raise HTTPException(409,"操作标识已用于其他课次，请重新打开本课次。")
        return round_view(conn, old_request["id"], user)
    session = _session(conn, offering_id, session_id)
    if session.get("schedule_status") in {"cancelled", "canceled", "suspended"}:
        raise HTTPException(409, "此课次已停课，不能开启点名。")
    policy = load_policy(conn, offering_id)
    if policy.get("closed_at_ms"):
        raise HTTPException(409, "课程已结课，仅可更正历史考勤。")
    policy_revision = payload.get("policy_revision")
    if policy_revision is not None and policy_revision != policy["revision"]:
        raise HTTPException(409, "教室网络设置已被更新，请核对最新设置后开始记录。")
    try:
        period = rules.actual_session_window(session, timestamp=now, duration_minutes=payload.get('duration_minutes'),
            explicit_start=payload.get('starts_at'), explicit_end=payload.get('ends_at'))
        enforce_network = payload.get('enforce_network', policy['enforce_network'])
        if not isinstance(enforce_network, bool):
            raise ValueError('请选择是否限定教室 IP 网段。')
        supplied = payload.get('networks', policy['networks'])
        networks = rules.normalize_networks(supplied) if supplied or enforce_network else []
    except (ValueError, TypeError) as exc:
        raise HTTPException(422, str(exc)) from exc
    window_start, window_end = period['starts_at_ms'], period['ends_at_ms']
    previous = conn.execute("SELECT * FROM login_attendance_rounds WHERE session_id=? AND is_current=1 AND state<>'void'",
                            (session_id,)).fetchone()
    if previous:
        if previous["state"] in {"scheduled", "running"}:
            raise HTTPException(409, "此课次已有进行中的点名。")
        if int(payload.get("supersedes_id") or 0) != previous["id"]:
            raise HTTPException(409, "此课次已有点名，请明确选择重新开启并保留历史。")
        from .login_attendance_settlement_service import stop_settlement
        stop_settlement(conn,previous['id'],'本轮已被新记录替代，旧结算不再发布；历史记录保留。')
        conn.execute("UPDATE login_attendance_rounds SET is_current=0,revision=revision+1 WHERE id=?", (previous["id"],))
        _cancel_appeals(conn, previous["id"], None, user, "本轮点名已被重新开启的轮次替代，历史申请与处理记录保留。")
    roster = _roster(conn, offering_id)
    if not roster:
        raise HTTPException(409, "课堂暂无有效学生名单。")
    # Starting confirms this network for subsequent lessons. Keep this in the
    # same classroom-locked transaction as the round; retries return above.
    # Legacy clients may seed an empty policy, but cannot overwrite a newer one.
    if (networks != policy['networks'] or enforce_network != policy['enforce_network']) and (policy_revision is not None or not policy['networks']):
        policy = save_policy(conn, offering_id, user, {**policy, 'networks':networks, 'enforce_network':enforce_network})
    policy.update({'networks':networks, 'enforce_network':enforce_network, 'teacher_reference_ms':None,
                   'decision_policy':rules.FINAL_DECISION_VERSION, 'teacher_network':payload.get('teacher_network'),
                   'algorithm_version':rules.ACTUAL_WINDOW_VERSION, 'time_source':'server_actual'})
    context = {**_context(conn, offering, session), **period}
    round_id = execute_insert_returning_id(conn,
        "INSERT INTO login_attendance_rounds(class_offering_id,session_id,teacher_id,request_key,state,starts_at_ms,ends_at_ms,"
        "window_start_ms,window_end_ms,settle_at_ms,created_at_ms,next_evaluation_ms,policy_json,context_json,supersedes_id) "
        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (offering_id, session_id, user["id"], request_key, "scheduled" if now < window_start else "running",
         period["starts_at_ms"], period["ends_at_ms"], window_start, window_end, window_end + 120_000,
         now, now, _json(policy), _json(context), previous["id"] if previous else None))
    previous_manual = {}
    if previous:
        previous_manual = {r["student_id"]: dict(r) for r in conn.execute(
            "SELECT * FROM login_attendance_records WHERE round_id=? AND manual_confirmed=1", (previous["id"],)).fetchall()}
    seed_records(conn, round_id, roster, now, previous_manual)
    _audit(conn, round_id, "created", user, after={"context": context, "policy": policy, "students": len(roster)})
    evaluate_round(conn, round_id, timestamp=now)
    from .attendance_school_dispatch_service import schedule_start
    schedule_start(conn, round_id, payload.get('location'))
    return round_view(conn, round_id, user)


def seed_records(conn, round_id, roster, now, previous_manual=None):
    previous_manual = previous_manual or {}
    rows = []
    for row in roster:
        inherited = previous_manual.get(row["id"], {})
        rows.append((round_id, row["id"], row["student_id_number"] or "", row["name"], row["class_name"],
                     int(row["confirmed_retake"]), int(row.get("expected", not row["confirmed_retake"])),
                     inherited.get("status", "PENDING"), int(bool(inherited)), inherited.get("reason", ""),
                     inherited.get("decided_by"), inherited.get("decided_at_ms"), now))
    conn.executemany("""INSERT INTO login_attendance_records
        (round_id,student_id,student_number,name,class_name,confirmed_retake,expected,status,manual_confirmed,
         reason,decided_by,decided_at_ms,updated_at_ms) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""", rows)
    from .attendance_leave_service import seed_round
    seed_round(conn, round_id, now, [row["id"] for row in roster])


def _records(conn, round_id):
    return [dict(r) for r in conn.execute("SELECT r.* FROM login_attendance_records r JOIN students s ON s.id=r.student_id WHERE r.round_id=? ORDER BY r.student_number,r.student_id", (round_id,)).fetchall()]


def evaluate_round(conn, round_id, *, timestamp=None):
    now = now_ms() if timestamp is None else timestamp
    row = load_round(conn, round_id)
    if (row["state"] == "void" or not row["is_current"] or not row["class_offering_id"]
            or _load(row["context_json"]).get("time_source") in {"manual_register", "school_register", "comparison_register"}):
        return
    # All attendance writers use parent -> round -> record order.
    owner = conn.execute("SELECT teacher_id FROM class_offerings WHERE id=?",(row["class_offering_id"],)).fetchone()
    if not owner:
        return
    require_teacher(conn, row["class_offering_id"], {"role":"teacher","id":owner["teacher_id"]}, lock=True)
    row = load_round(conn, round_id, lock=True)
    if row["state"] == "void" or not row["is_current"]:
        return
    from .login_attendance_settlement_service import has_unpublished_settlement
    if has_unpublished_settlement(conn, round_id):
        return
    # A scan may have captured its timestamp before a teacher's immediate
    # settlement committed. Do not regress its cutoff, evidence or publication.
    now = max(now, row.get('evaluated_at_ms') or 0)
    if row["state"] == "published" and now > row["window_end_ms"] + 7 * 86400_000:
        # Browser replay evidence has a bounded retention horizon. Historical
        # decisions remain editable, but expired raw coverage cannot erase a
        # previously sealed lesson's evidence.
        return
    policy = _load(row['policy_json'])
    if (row['state'] != 'published' and now >= row['settle_at_ms']
            and _load(row['context_json']).get('time_source') == 'server_actual'
            and policy.get('algorithm_version') == rules.ACTUAL_WINDOW_VERSION
            and not policy.get('decision_policy')):
        policy['decision_policy'] = rules.FINAL_DECISION_VERSION
        row['policy_json'] = _json(policy)
        conn.execute('UPDATE login_attendance_rounds SET policy_json=? WHERE id=?', (row['policy_json'], round_id))
        _audit(conn, round_id, 'open_round_decisions_upgraded', after={'decision_policy':rules.FINAL_DECISION_VERSION})
    prepared = collect_evaluation(conn, row, timestamp=now)
    if prepared is None:
        if now+1 <= row['window_start_ms']:
            conn.execute('UPDATE login_attendance_rounds SET next_evaluation_ms=? WHERE id=?', (row['window_start_ms'],round_id))
        return
    apply_evaluation(conn, row, compute_evaluation(prepared))


def collect_evaluation(conn, row, *, timestamp):
    """Read a conservative input snapshot; caller controls transaction scope."""
    now = timestamp
    round_id = row['id']
    policy = _load(row["policy_json"])
    records = _records(conn, round_id)
    if not records:
        return None
    end_ms = min(row["window_end_ms"], now + 1)
    if end_ms <= row["window_start_ms"]:
        return None
    ids = [r["student_id"] for r in records]
    placeholders = ",".join("?" for _ in ids)
    observation_clock = 'received_at_ms' if policy.get('algorithm_version') == rules.ACTUAL_WINDOW_VERSION else 'observed_at_ms'
    observations = [dict(x) for x in conn.execute(
        f"SELECT * FROM login_attendance_access WHERE student_id IN ({placeholders}) AND {observation_clock}>=? AND {observation_clock}<? ORDER BY {observation_clock},event_key",
        (*ids, row["window_start_ms"], end_ms)).fetchall()]
    roster = [{"id":r["student_id"],"name":r["name"],"student_id_number":r["student_number"],"class_name":r["class_name"],
               "confirmed_retake":r["confirmed_retake"]} for r in records]
    # Observe receipts before reading derived facts. A batch applied midway
    # through this transaction stays conservatively pending in this snapshot.
    # Include the settlement tail; a delayed ACK after class is not true zero.
    receipt_clause, receipt_args = _window_clause("received_at",
        datetime.fromtimestamp(row["window_start_ms"]/1000,rules.SHANGHAI),
        datetime.fromtimestamp(min(now+1,row["settle_at_ms"]+1,row["window_end_ms"]+120_001)/1000,rules.SHANGHAI))
    receipt_rows = conn.execute(f"SELECT user_pk,state,COUNT(*) AS n,MAX(received_at) AS last_received_at "
        f"FROM behavior_write_inbox WHERE class_offering_id=? AND user_role='student' "
        f"AND user_pk IN ({placeholders}) AND {receipt_clause} GROUP BY user_pk,state",
        (row["class_offering_id"],*ids,*receipt_args)).fetchall()
    receipt_counts = {int(sid):{} for sid in ids}
    for receipt in receipt_rows:
        receipt_counts[int(receipt["user_pk"])][receipt["state"]]=int(receipt["n"])
    activity = build_classroom_activity_evidence(conn, row["class_offering_id"],
        datetime.fromtimestamp(row['window_start_ms']/1000,rules.SHANGHAI),
        datetime.fromtimestamp(end_ms/1000,rules.SHANGHAI), roster_rows=roster)
    applied_receipts = {}
    if policy.get('algorithm_version') == rules.ACTUAL_WINDOW_VERSION and not policy.get('enforce_network', True):
        # Only the authenticated server receipt time authorizes attendance.
        # Browser coverage may describe learning duration, never move a visit
        # into this window; pending/quarantined/replayed-outside receipts do not vote.
        clause, args = _window_clause('received_at', datetime.fromtimestamp(row['window_start_ms']/1000,rules.SHANGHAI),
                                     datetime.fromtimestamp(end_ms/1000,rules.SHANGHAI))
        applied_receipts = {int(r['user_pk']):rules.to_ms(r['received_at']) for r in conn.execute(
            f"SELECT user_pk,MAX(REPLACE(received_at,' ','T')) AS received_at FROM behavior_write_inbox "
            f"WHERE class_offering_id=? AND user_role='student' AND state='applied' AND user_pk IN ({placeholders}) AND {clause} GROUP BY user_pk",
            (row['class_offering_id'],*ids,*args)).fetchall()}
    return {'round':dict(row), 'timestamp':now, 'end_ms':end_ms, 'policy':policy, 'records':records,
            'observations':observations, 'receipt_rows':[dict(r) for r in receipt_rows],
            'receipt_counts':receipt_counts, 'activity':activity, 'applied_receipts':applied_receipts}


def compute_evaluation(prepared):
    """Pure calculation shared by ordinary scans and durable settlement jobs."""
    row, now, end_ms = prepared['round'], prepared['timestamp'], prepared['end_ms']
    policy, records, observations = prepared['policy'], prepared['records'], prepared['observations']
    receipt_rows, receipt_counts, activity = prepared['receipt_rows'], prepared['receipt_counts'], prepared['activity']
    if policy.get('algorithm_version') == rules.ACTUAL_WINDOW_VERSION:
        calculation = rules.evaluate_actual_roster(records, observations, start_ms=row['window_start_ms'], end_ms=end_ms,
            networks=policy['networks'], enforce_network=policy.get('enforce_network',True), applied_receipts=prepared.get('applied_receipts'))
    else:
        calculation = rules.evaluate_roster(records, observations, start_ms=row['window_start_ms'], end_ms=end_ms,
            networks=policy['networks'], teacher_reference_ms=policy.get('teacher_reference_ms'))
    network_evidence = {}
    decision_networks = rules.decision_networks(policy)
    finalized = now >= row["settle_at_ms"]
    classify = finalized and policy.get('decision_policy') == rules.FINAL_DECISION_VERSION and calculation['version'] == rules.ACTUAL_WINDOW_VERSION
    matched_ips = {}
    for event in observations:
        sid=event['student_id']
        item=network_evidence.setdefault(sid,{'first_ip':event['ip_address'],'last_ip':event['ip_address'],
            'distinct_ips':[],'source_types':[],'observation_count':0})
        item['last_ip']=event['ip_address']
        item['observation_count']+=1
        ip = event['ip_address']
        if classify and ip not in matched_ips:
            matched_ips[ip] = rules.matches_network(ip, decision_networks)
        if matched_ips.get(ip):
            stamp = event['received_at_ms']
            item['matching_count'] = item.get('matching_count', 0) + 1
            item['matching_first_ms'] = min(stamp, item.get('matching_first_ms', stamp))
            item['matching_last_ms'] = max(stamp, item.get('matching_last_ms', stamp))
        if event['ip_address'] not in item['distinct_ips'] and len(item['distinct_ips'])<16:
            item['distinct_ips'].append(event['ip_address'])
        if event['source'] not in item['source_types']:
            item['source_types'].append(event['source'])
    by_student = {int(x["id"]):x for x in activity["students"]}
    for sid, counts in receipt_counts.items():
        collection = by_student[sid]["collection"]
        collection["settlement_receipts"] = counts
        collection["pending_batch_count"] = max(collection["pending_batch_count"], counts.get("pending",0))
        collection["quarantined_batch_count"] = max(collection["quarantined_batch_count"], counts.get("quarantined",0))
        if collection["quarantined_batch_count"]:
            collection["status"]="error"
        elif collection["pending_batch_count"]:
            collection["status"]="pending"
    if classify:
        for record in records:
            sid = record['student_id']
            status, reason, disputed = rules.final_decision(by_student[sid], network_evidence.get(sid, {}),
                reference_networks=decision_networks)
            calculation['results'][sid].update(suggestion=status, reason_code=reason, disputed=disputed,
                                               final_decision=True)
    state = "published" if finalized else "settling" if now >= row["ends_at_ms"] or row["ended_at_ms"] else "running"
    pending = sum(int(x["collection"]["pending_batch_count"]) for x in by_student.values())
    isolated = sum(int(x["collection"]["quarantined_batch_count"]) for x in by_student.values())
    watermark = {"observed_through_ms": end_ms, "receipt_cutoff_ms": min(now, row["settle_at_ms"]),
                 "access_event_count":len(observations),"access_last_received_ms":max((x["received_at_ms"] for x in observations),default=None),
                 "receipt_counts":dict(Counter({state:sum(counts.get(state,0) for counts in receipt_counts.values())
                                                for state in ("pending","applied","quarantined","discarded")})),
                 "receipt_last_received_at":max((x["last_received_at"] for x in receipt_rows),default=None),
                 "pending_batch_count": pending, "quarantined_batch_count": isolated,
                 "complete": not (pending or isolated)}
    return {'round':row, 'timestamp':now, 'records':records, 'calculation':calculation,
            'network_evidence':network_evidence, 'by_student':by_student, 'finalized':finalized,
            'state':state, 'watermark':watermark}


def evaluate_sealed_summary(conn, row, *, timestamp):
    """Upgrade a published round using its original archived evidence."""
    policy = _load(row['policy_json'])
    networks = rules.decision_networks(policy)
    extended_window = row['window_start_ms'] < row['starts_at_ms'] or row['window_end_ms'] > row['ends_at_ms']
    records = _records(conn, row['id'])
    if not records:
        return None
    students, network_evidence, candidates = {}, {}, {}
    for record in records:
        sid = record['student_id']
        facts = _load(record['evidence_json'])
        net = facts.get('network_access') or {}
        first, last = record['first_seen_ms'], record['last_seen_ms']
        addresses = net.get('distinct_ips', [])
        # v3 timestamp bounds belong exclusively to matching IPs when its
        # teacher enabled filtering. For unfiltered historical windows, only
        # trust a span when every recorded IP belongs to the frozen network.
        if (first is not None and last is not None and addresses and networks
                and (policy.get('enforce_network') or
                     (len(addresses)<16 and all(rules.matches_network(ip, networks) for ip in addresses)))):
            net.update(matching_first_ms=first, matching_last_ms=last,
                       matching_count=net.get('observation_count', 0) if all(rules.matches_network(ip, networks) for ip in addresses) else 1)
        network_evidence[sid] = net
        try:
            status, reason, disputed = rules.final_decision(facts, net, reference_networks=networks)
            if ((reason == 'no_class_evidence' and first is not None) or
                    (extended_window and reason != 'no_class_evidence')):
                # Old timetable rounds aggregated class and grace-period facts.
                # The archive alone cannot separate activities at those edges.
                status, reason, disputed = 'ABSENT', 'sealed_evidence_incomplete', True
        except (KeyError, TypeError):
            status, reason, disputed = 'ABSENT', 'sealed_evidence_incomplete', True
        students[sid] = {k:facts.get(k) or {} for k in ('login','classroom_access','learning','collection')}
        students[sid]['collection'].setdefault('status', 'unknown')
        candidates[sid] = {'suggestion':status, 'reason_code':reason, 'disputed':disputed, 'final_decision':True,
                           'first_seen_ms':first, 'last_seen_ms':last, 'matching_seen_ms':facts.get('matching_seen_ms'),
                           'deviation_ms':record['deviation_ms'], 'quality':record['quality']}
    return {'timestamp':timestamp, 'records':records, 'finalized':True, 'state':'published',
            'network_evidence':network_evidence, 'by_student':students,
            'watermark':{**_load(row['watermark_json']), 'decision_evidence_source':'sealed_summary'},
            'calculation':{'version':rules.ACTUAL_WINDOW_VERSION, 'results':candidates, 'baseline':_load(row['baseline_json'])}}


def apply_evaluation(conn, row, result):
    """Atomically publish evidence while retaining the latest teacher decisions.

    The caller must hold parent then round locks and fence its generation. No
    caller can publish a stale snapshot of manual status or decision metadata.
    """
    round_id, now = row['id'], result['timestamp']
    calculation, by_student = result['calculation'], result['by_student']
    network_evidence, finalized = result['network_evidence'], result['finalized']
    state, watermark = result['state'], result['watermark']
    records = _records(conn, round_id)
    identity = lambda rows: [(r['student_id'],r['student_number'],r['expected'],r['confirmed_retake']) for r in rows]
    if identity(records) != identity(result['records']):
        raise HTTPException(409, '本轮学生名单或免考勤范围已变化，请重新结算。')
    outputs, newly_present = [], set()
    decisions_changed = False
    for record in records:
        if _load(record["evidence_json"]).get("comparison"):
            continue  # A teacher explicitly restored this row with the timetable rule.
        candidate = calculation["results"][record["student_id"]]
        facts = by_student[record["student_id"]]
        evidence = {"login":facts["login"], "classroom_access":facts["classroom_access"], "learning":facts["learning"],
                    "collection":facts["collection"], "network_source":"teacher_confirmed_network" if _load(row['policy_json']).get('enforce_network',True) else 'not_required', "reason_code":candidate["reason_code"],
                    "network_access":network_evidence.get(record["student_id"],{"distinct_ips":[],"source_types":[],"observation_count":0}),
                    "matching_seen_ms":candidate["matching_seen_ms"]}
        status = record["status"]
        decided = bool(record["manual_confirmed"] or school_status(record))
        if candidate.get('final_decision'):
            evidence['final_decision'] = True
            evidence['disputed'] = bool(candidate['disputed'] and record['expected'])
            if not decided:
                status = candidate['suggestion'] if record['expected'] else 'PENDING'
            previous_evidence = _load(record['evidence_json'])
            decisions_changed |= not decided and (status != record['status'] or
                evidence['disputed'] != bool(previous_evidence.get('disputed')))
        elif not decided and (finalized or calculation['version'] == rules.ACTUAL_WINDOW_VERSION):
            # Preserve published positive facts; later uncertainty creates a
            # visible suggestion, never an automatic absence or downgrade.
            status = "PRESENT" if candidate["suggestion"] == "PRESENT" or status == "PRESENT" else "PENDING"
        quality = facts["collection"]["status"]
        reason = record["reason"] if decided else REASON_LABELS.get(candidate["reason_code"], "待教师核对")
        changed = any((record[k] != value) for k,value in {
            "status":status,"suggestion":candidate["suggestion"],"quality":quality,"first_seen_ms":candidate["first_seen_ms"],
            "last_seen_ms":candidate["last_seen_ms"],"deviation_ms":candidate["deviation_ms"],"evidence_json":_json(evidence),"reason":reason}.items())
        if changed:
            conn.execute("UPDATE login_attendance_records SET status=?,suggestion=?,quality=?,first_seen_ms=?,last_seen_ms=?,deviation_ms=?,"
                         "evidence_json=?,reason=?,revision=revision+1,updated_at_ms=? WHERE id=?",
                         (status,candidate["suggestion"],quality,candidate["first_seen_ms"],candidate["last_seen_ms"],candidate["deviation_ms"],
                          _json(evidence),reason,max(now,record['updated_at_ms']),record["id"]))
        if status=="PRESENT" and record["status"]!="PRESENT":
            newly_present.add(record["student_id"])
        outputs.append({"student_id":record["student_id"],"status":record_status(record) if decided else status,"manual":bool(record["manual_confirmed"]),**candidate,
                        "collection":facts["collection"],"learning":facts["learning"]})
    baseline = calculation["baseline"]
    fingerprint = hashlib.sha256(_json({"results":outputs,"baseline":baseline,"state":state,"watermark":watermark}).encode()).hexdigest()
    # Live polling updates one projection, not a full roster archive every 15s.
    # Persist initial, state-transition and final/revised settlement evidence.
    if not row["evaluated_at_ms"] or row["state"]!=state or finalized:
        conn.execute("INSERT INTO login_attendance_evaluations(round_id,evaluated_at_ms,algorithm_version,input_hash,baseline_json,watermark_json,results_json) "
                     "VALUES(?,?,?,?,?,?,?) ON CONFLICT(round_id,input_hash) DO NOTHING",
                     (round_id,now,calculation['version'],fingerprint,_json(baseline),_json(watermark),_json(outputs)))
    next_evaluation = now + (120_000 if finalized else 15_000)
    if finalized and watermark.get('complete') and _load(row['policy_json']).get('decision_policy') == rules.FINAL_DECISION_VERSION:
        # All server-window receipts have settled. Teacher decisions and leave
        # registration enqueue their own updates without replaying a week of rosters.
        next_evaluation = max(next_evaluation, row['window_end_ms'] + 7*86400_000 + 1)
    conn.execute("UPDATE login_attendance_rounds SET state=?,baseline_json=?,watermark_json=?,evaluated_at_ms=?,next_evaluation_ms=?,"
                 "revision=revision+?,ended_at_ms=COALESCE(ended_at_ms,?) WHERE id=?",
                 (state,_json(baseline),_json(watermark),now,next_evaluation,int(state!=row["state"] or bool(newly_present) or decisions_changed),
                  row["ends_at_ms"] if now>=row["ends_at_ms"] else None,round_id))
    if newly_present:
        _cancel_appeals(conn,round_id,newly_present,None,"新采集证据已确认出勤，申诉已自动纠正并保留处理记录。")

    if finalized and _load(row['policy_json']).get('decision_policy') == rules.FINAL_DECISION_VERSION:
        if row['state'] != 'published' or decisions_changed:
            schedule_published_decisions(conn, round_id)
    elif finalized and row['state'] != 'published':
        from .attendance_school_dispatch_service import registered_leaves
        leaves = registered_leaves(conn, round_id)
        if leaves:
            schedule_published_decisions(conn, round_id, student_ids=leaves)
    _schedule_school_sync(conn, round_id)


def schedule_published_decisions(conn, round_id, *, student_ids=None):
    from .attendance_school_dispatch_service import schedule_publication
    schedule_publication(conn, round_id, student_ids)


def _schedule_school_sync(conn, round_id):
    # Scheduling shares the local transaction; no network IO or remote mutation here.
    from .smart_classroom_auto_sync_service import schedule_due_auto_sync
    schedule_due_auto_sync(conn, round_id)


def end_round(conn, round_id, user, payload, *, timestamp=None):
    row = load_round(conn, round_id, user, lock=True)
    if row["state"] not in {"running", "scheduled"}:
        return round_view(conn, round_id, user)
    _revision(row, payload)
    now = now_ms() if timestamp is None else timestamp
    if now < row["starts_at_ms"]:
        raise HTTPException(409, "尚未到上课时间，可作废预约。")
    early = now < row["ends_at_ms"]
    conn.execute("UPDATE login_attendance_rounds SET state='settling',ended_at_ms=?,window_end_ms=?,settle_at_ms=?,revision=revision+1,next_evaluation_ms=? WHERE id=?",
                 (now,now if early else row["window_end_ms"],now+120_000 if early else row["settle_at_ms"],now,round_id))
    _audit(conn, round_id, "ended", user, after={"ended_at_ms":now,"early":early})
    evaluate_round(conn, round_id, timestamp=now)
    return round_view(conn, round_id, user)


def void_round(conn, round_id, user, payload):
    row = load_round(conn, round_id, user, lock=True)
    if row["state"] == "void":
        return round_view(conn, round_id, user)
    _revision(row, payload)
    reason = str(payload.get("reason") or "").strip()
    if not reason or len(reason) > 1000:
        raise HTTPException(422, "请填写 1—1000 字作废原因。")
    from .login_attendance_settlement_service import stop_settlement
    stop_settlement(conn, round_id, '本轮点名已作废，结算任务停止。')
    conn.execute("UPDATE login_attendance_rounds SET state='void',is_current=0,void_reason=?,revision=revision+1 WHERE id=?", (reason,round_id))
    _audit(conn, round_id, "void", user, before={"state":row["state"]}, reason=reason)
    _cancel_appeals(conn, round_id, None, user, "本次点名已作废，原记录保留供查询。")
    _schedule_school_sync(conn, round_id)
    return round_view(conn, round_id, user)


def _cancel_appeals(conn, round_id, student_ids, user, reason):
    from .approval_workflow_service import auto_cancel_requests
    rows = conn.execute("SELECT id,student_id FROM login_attendance_records WHERE round_id=?", (round_id,)).fetchall()
    subjects = [str(r["id"]) for r in rows if student_ids is None or r["student_id"] in student_ids]
    if subjects:
        auto_cancel_requests(conn, request_type="login_attendance_appeal", subject_ids=subjects, actor=user, note=reason)
    clause, args = ("", ()) if student_ids is None else (" AND student_id IN ("+",".join("?" for _ in student_ids)+")",tuple(student_ids))
    if student_ids is None or student_ids:
        conn.execute("UPDATE login_attendance_attention SET resolved_at_ms=? WHERE round_id=? AND resolved_at_ms IS NULL"+clause,
                     (now_ms(),round_id,*args))


def change_records(conn, round_id, user, payload, *, resolve_appeals=True, include_round=True, automatic_sync=True):
    row = load_round(conn, round_id, user, lock=True)
    if not _can_edit(row):
        raise HTTPException(409, "此轮已作废，请更正有效轮次。")
    changes = payload.get("records")
    reason = str(payload.get("reason") or "").strip()
    category = payload.get("dispute_category")
    if category is not None:
        if not isinstance(category, str) or category not in rules.DISPUTE_CATEGORIES:
            raise HTTPException(422, "请选择有效的争议类别。")
        if row["state"] != "published":
            raise HTTPException(409, "本轮状态已变化，请在点名结算后重新核对争议。")
    if not isinstance(changes,list) or not 1<=len(changes)<=500 or not reason or len(reason)>1000:
        raise HTTPException(422, "请选择学生并填写 1—1000 字更正原因。")
    current = {r["student_id"]:r for r in _records(conn,round_id)}
    seen = set()
    for entry in changes:
        sid = entry.get("student_id") if isinstance(entry,dict) else None
        if type(sid) is not int or sid not in current or sid in seen:
            raise HTTPException(422, "名单包含重复或不属于本次点名的学生。")
        if entry.get("status") not in rules.STATUS_LABELS or entry.get("status")=="PENDING":
            raise HTTPException(422, "请选择有效的正式考勤状态。")
        if category is not None and (entry["status"] not in {"PRESENT","ABSENT"} or entry["status"] != changes[0]["status"]):
            raise HTTPException(422, "同一次争议裁决请选择一个统一的出勤或缺勤状态。")
        seen.add(sid)
    results, settled = [], set()
    for entry in changes:
        record = current[entry["student_id"]]
        if (type(entry.get("revision")) is not int or record["revision"] != entry["revision"]
                or (category is not None and _dispute_category(record, _load(record["evidence_json"])) != category)):
            results.append({"student_id":entry["student_id"],"result":"conflict","revision":record["revision"]})
            continue
        saved = conn.execute("UPDATE login_attendance_records SET status=?,manual_confirmed=1,reason=?,decided_by=?,decided_at_ms=?,"
                     "revision=revision+1,updated_at_ms=? WHERE id=? AND revision=?",
                     (entry["status"],reason,user["id"],now_ms(),now_ms(),record["id"],record["revision"]))
        if saved.rowcount != 1:
            latest = conn.execute("SELECT revision FROM login_attendance_records WHERE id=?", (record["id"],)).fetchone()
            results.append({"student_id":entry["student_id"], "result":"conflict", "revision":latest["revision"] if latest else None})
            continue
        decision = {"status":entry["status"], "revision":record["revision"]+1}
        if category is not None:
            decision["dispute_category"] = category
        _audit(conn,round_id,"manual_decision",user,record_id=record["id"],before={"status":record_status(record),"revision":record["revision"]},
               after=decision,reason=reason)
        settled.add(entry["student_id"])
        results.append({"student_id":entry["student_id"],"result":"updated","revision":record["revision"]+1})
    if settled:
        conn.execute("UPDATE login_attendance_rounds SET revision=revision+1 WHERE id=?",(round_id,))
        if resolve_appeals:
            _cancel_appeals(conn,round_id,settled,user,"教师已更正本次考勤，请查看当前结果。")
        if automatic_sync and row['state'] == 'published' and _load(row['policy_json']).get('decision_policy') == rules.FINAL_DECISION_VERSION:
            schedule_published_decisions(conn, round_id)
        if automatic_sync:
            _schedule_school_sync(conn, round_id)
    result = {"results": results}
    if include_round:
        result["round"] = round_view(conn,round_id,user)
    return result


def school_status(record):
    decision = _load(record.get("school_decision_json"))
    if decision.get("applied") and not record["manual_confirmed"]:
        return decision.get("status")
    return None


def automatic_comparison_record(record):
    return bool(record["expected"]) and not record["manual_confirmed"] and not school_status(record)


def comparison_evidence_window(round_row, lesson):
    """Use a confirmed actual lesson interval even when the timetable lists other minutes."""
    source = _load(round_row["context_json"]).get("time_source") if round_row else None
    if source in ("server_actual", "teacher_confirmed"):
        start, end = round_row["starts_at_ms"], round_row["ends_at_ms"]
        if isinstance(start, int) and isinstance(end, int) and start < end:
            return source, {"starts_at_ms": start, "ends_at_ms": end, "time_source": source}
    return source, rules.resolve_session_window(lesson)


def comparison_window_change(round_row, lesson):
    """Compare an automatic register to its current timetable without rewriting its evidence."""
    if _load(round_row["policy_json"]).get("time_source") != "comparison_register":
        return False, None
    try:
        _, window = comparison_evidence_window(round_row, lesson)
    except (TypeError, ValueError):
        return True, None
    changed = (round_row["starts_at_ms"], round_row["ends_at_ms"]) != (window["starts_at_ms"], window["ends_at_ms"])
    return changed, window


def backfill_inferred(record):
    return (not record["manual_confirmed"] and not school_status(record)
            and "backfill" in _load(record.get("evidence_json")))


def record_status(record):
    if not record["expected"] and not record["manual_confirmed"] and not school_status(record) and _load(record.get('evidence_json')).get('final_decision'):
        return "EXEMPT"
    return rules.SCHOOL_STATUS.get(school_status(record), record["status"])


def confirmed_record_status(record, state, *, final_decisions=False):
    if school_status(record):
        return record_status(record)
    if not record["manual_confirmed"]:
        if not record["expected"]:
            return "EXEMPT"
        if state == "published" and record.get("quality") == "timetable_observed":
            return record["status"]
        if state != "published" or (record["status"] != "PRESENT" and
                not (record["status"] == "ABSENT" and (final_decisions or _load(record.get('evidence_json')).get('final_decision')))):
            return "PENDING"
    return record["status"]


def _dispute_category(record, facts):
    if not facts.get("disputed") or not record["expected"] or record["manual_confirmed"] or school_status(record):
        return None
    code = facts.get("reason_code")
    return code if isinstance(code, str) and code in rules.DISPUTE_CATEGORIES else "other"


def _public_record(record, *, teacher=False):
    result = {k:record[k] for k in ("id","student_id","student_number","name","class_name","status","suggestion","expected","confirmed_retake",
                                   "quality","revision","manual_confirmed","first_seen_ms","last_seen_ms","deviation_ms","updated_at_ms")}
    result["status"] = record_status(record)
    result["school_status"] = school_status(record)
    result["status_label"] = rules.ALL_STATUS_LABELS[result["status"]]
    if not record["expected"] and result["status"]=="PENDING":
        result["status_label"]="免考勤"
    facts = _load(record["evidence_json"])
    if teacher:
        result['dispute_category'] = _dispute_category(record, facts)
        result['disputed'] = result['dispute_category'] is not None
        code = facts.get('reason_code')
        result['dispute_reason'] = REASON_LABELS.get(code, '') if result['disputed'] and isinstance(code, str) else ''
        result["reason"] = record["reason"]
        result["evidence"] = facts
        first, last = record.get('first_seen_ms'), record.get('last_seen_ms')
        result['metrics'] = {'access_span_seconds':max(0,last-first)//1000 if first is not None and last is not None else None,
            'learning_seconds':facts.get('learning',{}).get('measured_seconds'),
            'access_observation_count':facts.get('network_access',{}).get('observation_count',0)}
    else:
        result["message"] = ("已同步智慧课堂点名" if result["school_status"] else "教师已确认" if record["manual_confirmed"]
                             else "已确认到课" if record["status"]=="PRESENT" else
                             "缺勤记录有争议，教师将核对。" if facts.get('disputed') else
                             "点名时段内没有课堂参与记录，可在申诉期内提交说明。" if record['status'] == 'ABSENT' else "结束后可提交申诉，请等待教师核对")
        result["participation"] = {"measured_seconds": facts.get("learning",{}).get("measured_seconds"),
                                    "collection_status": facts.get("collection",{}).get("status","no_observation")}
        for key in ("deviation_ms","suggestion","quality"):
            result.pop(key,None)
    return result


def round_view(conn, round_id, user):
    row = load_round(conn,round_id,user)
    records = _records(conn,round_id)
    counts = Counter(record_status(r) for r in records)
    expected_counts = Counter(record_status(r) for r in records if r["expected"])
    school_exempt = expected_counts.pop("EXEMPT", 0)
    on_leave = sum(expected_counts.pop(s, 0) for s in ('SICK_LEAVE', 'PERSONAL_LEAVE'))
    public_records = sorted((_public_record(r,teacher=True) for r in records), key=lambda r: not r['disputed'])
    for activity in rules.SCHOOL_ACTIVITIES:
        expected_counts.pop(activity, None)
    result = {k:row[k] for k in ("id","class_offering_id","session_id","state","revision","is_current","starts_at_ms","ends_at_ms",
                                 "window_start_ms","window_end_ms","settle_at_ms","ended_at_ms","evaluated_at_ms","void_reason")}
    result.update({"can_edit":_can_edit(row),"history_only":bool(_load(row["context_json"]).get("history_only")),
                   "context":_display_contexts(conn,row["class_offering_id"],[row])[0],"policy":_load(row["policy_json"]),"baseline":_load(row["baseline_json"]),
                   "watermark":_load(row["watermark_json"]),"records":public_records,
                   "summary":{"total":len(records),"expected":sum(expected_counts.values()),"leave":on_leave,
                              "disputed":sum(r['disputed'] for r in public_records),
                              "exempt":sum(not r["expected"] for r in records) + school_exempt,
                              "counts":dict(counts),"expected_counts":dict(expected_counts),
                              "provisionally_present":sum(r["suggestion"]=="PRESENT" and r["expected"] and
                                  record_status(r) not in ('SICK_LEAVE','PERSONAL_LEAVE') for r in records)},
                   "collection_health":collection_health(), 'server_now_ms':now_ms(),
                   'actual_started_at_ms':row['starts_at_ms'] if _load(row['context_json']).get('time_source') == 'server_actual' else None,
                   'actual_ends_at_ms':row['ends_at_ms'] if _load(row['context_json']).get('time_source') == 'server_actual' else None})
    from .login_attendance_settlement_service import round_status
    settlement=round_status(conn,row)
    result.update(settlement=settlement['task'],settlement_gate=settlement['gate'],processing=settlement['processing'],
                  needs_rule_upgrade=settlement['needs_rule_upgrade'])
    return result


def _can_edit(row):
    return bool(row["class_offering_id"] and row["state"]!="void" and
                (row["is_current"] or (_load(row["context_json"]).get("merged_from") or {}).get("was_current")))


def history(conn,offering_id,user,*,before_id=None,limit=50):
    require_teacher(conn,offering_id,user)
    limit=max(1,min(int(limit),100))
    condition="class_offering_id=?";args=[offering_id]
    if before_id is not None:
        condition+=" AND id<?";args.append(int(before_id))
    rows=conn.execute("SELECT * FROM login_attendance_rounds WHERE "+condition+" ORDER BY id DESC LIMIT ?",(*args,limit+1)).fetchall()
    selected=[dict(r) for r in rows[:limit]]
    items=[{**{k:r[k] for k in ("id","session_id","state","is_current","revision","created_at_ms","starts_at_ms","ends_at_ms")},
            "context":context,"can_edit":_can_edit(r),
            "history_only":bool(context.get("history_only"))}
           for r, context in zip(selected, _display_contexts(conn, offering_id, selected))]
    return {"items":items,"next_before_id":items[-1]["id"] if len(rows)>limit else None}


def session_view(conn, offering_id, session_id, user):
    from .login_attendance_calendar_service import can_backfill
    offering = require_teacher(conn,offering_id,user)
    session = _session(conn,offering_id,session_id)
    current = conn.execute("SELECT id FROM login_attendance_rounds WHERE session_id=? ORDER BY is_current DESC,id DESC LIMIT 1",(session_id,)).fetchone()
    result = {"session":session,"policy":load_policy(conn,offering_id),"round":round_view(conn,current["id"],user) if current else None,
              'server_now_ms':now_ms(), 'default_duration_minutes':rules.default_duration_minutes(session)}
    result["context"] = _context(conn, offering, session)
    active = result["round"] or {}
    active = active if active.get("is_current") and active.get("state") != "void" else {}
    result["can_backfill"] = can_backfill(session, result["policy"], active.get("state"),
        (active.get("context") or {}).get("time_source"), result["server_now_ms"])
    try:
        result["window"] = rules.resolve_session_window(session)
        result["window_error"] = None
    except (ValueError, TypeError):
        result["window"] = None
        result["window_error"] = "课表尚无明确时长，已提供 90 分钟默认值，可按实际课堂调整。"
    return result


def student_view(conn, offering_id, session_id, user):
    if user.get("role") != "student":
        raise HTTPException(403,"仅学生本人可以读取此结果。")
    row = conn.execute("SELECT r.* FROM login_attendance_rounds r JOIN login_attendance_records s ON s.round_id=r.id "
                       "WHERE r.class_offering_id=? AND r.session_id=? AND s.student_id=? "
                       "AND r.is_current=1 AND r.state<>'void' LIMIT 1",
                       (offering_id,session_id,user["id"])).fetchone()
    record = None
    moved, stale, window, lesson = False, False, None, None
    if row:
        record = dict(conn.execute("SELECT * FROM login_attendance_records WHERE round_id=? AND student_id=?", (row["id"],user["id"])).fetchone())
        if _load(row["policy_json"]).get("time_source") == "comparison_register":
            lesson = _session(conn, offering_id, session_id)
            moved, window = comparison_window_change(row, lesson)
            stale = moved and automatic_comparison_record(record)
    if not row or stale:
        from .attendance_dashboard_service import _scope
        from .attendance_leave_service import planned_for_lessons
        offering, _ = _scope(conn, offering_id, user)
        lesson = lesson or _session(conn, offering_id, session_id)
        leave = planned_for_lessons(conn, offering, [lesson], [user["id"]]).get((session_id, user["id"]))
        if leave:
            status = leave["leave_type"]
            return {"round": None, "status": status, "status_label": rules.STATUS_LABELS[status],
                    "planned_leave": True, "can_appeal": False, "message": "本课已登记请假，点名时将自动带入。"}
        if stale and window and now_ms() >= window["starts_at_ms"]:
            return {"round":{"id":row["id"],"revision":row["revision"],"state":"recalculating",
                             "ends_at_ms":window["ends_at_ms"],"ended_at_ms":None},
                    "student_id":user["id"], "basis_available":True, "status":"PENDING","status_label":rules.STATUS_LABELS["PENDING"],
                    "can_appeal":False,"message":"课次时段已调整，正在等待重新统计。"}
        return {"round":None,"status":"NOT_STARTED","can_appeal":False}
    policy = _load(row["policy_json"])
    ended = row["ended_at_ms"] or row["ends_at_ms"]
    round_info = {k:row[k] for k in ("id","state","ends_at_ms","ended_at_ms","revision")}
    if moved and window:
        ended = window["ends_at_ms"]
        round_info.update(ends_at_ms=ended, ended_at_ms=ended)
    result = {"round":round_info,**_public_record(record),
              "basis_available":row["state"]=="published" or policy.get("time_source")=="comparison_register" or
                  _load(row["context_json"]).get("time_source") in {"server_actual","teacher_confirmed"},
              "can_appeal":bool(row["is_current"]) and row["state"] not in {"scheduled","running","void"} and now_ms()<=ended+policy["appeal_days"]*86400_000}
    pending = conn.execute("SELECT id,status FROM approval_requests WHERE request_type='login_attendance_appeal' "
                           "AND subject_id=? AND applicant_role='student' AND applicant_user_pk=? ORDER BY id DESC LIMIT 1",
                           (str(record["id"]),user["id"])).fetchone()
    result["appeal"] = dict(pending) if pending else None
    if (pending and pending["status"]=="pending") or (moved and not window) or (policy.get("time_source")=="comparison_register" and now_ms()<ended):
        result["can_appeal"]=False
    return result


def student_detail(conn, round_id, student_id, user):
    row = load_round(conn,round_id,user)
    record = conn.execute("""SELECT r.* FROM login_attendance_records r JOIN students s ON s.id=r.student_id
                             WHERE r.round_id=? AND r.student_id=?""", (round_id, student_id)).fetchone()
    if not record:
        raise HTTPException(404,"学生不在本次点名名单中。")
    history = conn.execute("SELECT s.*,r.session_id,r.context_json,r.created_at_ms FROM login_attendance_records s JOIN login_attendance_rounds r ON r.id=s.round_id "
                           "WHERE r.class_offering_id=? AND s.student_id=? AND r.starts_at_ms<? AND r.state<>'void' "
                           "AND (r.is_current=1 OR r.context_json LIKE ?) "
                           "ORDER BY r.starts_at_ms DESC LIMIT 5",(row["class_offering_id"],student_id,row["starts_at_ms"],'%"was_current":true%')).fetchall()
    appeal=conn.execute("SELECT id,status,reason,created_at FROM approval_requests WHERE request_type='login_attendance_appeal' "
                        "AND subject_id=? AND status='pending' ORDER BY id DESC LIMIT 1",(str(record["id"]),)).fetchone()
    return {"record":_public_record(dict(record),teacher=True),"pending_appeal":dict(appeal) if appeal else None,
            "history":[{**_public_record(dict(r),teacher=True),"context":context}
                       for r, context in zip(history, _display_contexts(conn,row["class_offering_id"],history))]}


def load_attendance_sync_context(conn, user, round_id):
    row = load_round(conn,round_id,user)
    if not row["is_current"] or row["state"]=="void":
        raise HTTPException(409,"只能同步当前有效点名轮次。")
    context = _load(row["context_json"])
    records = _records(conn,round_id)
    students, exempt = [], []
    for record in records:
        imported = school_status(record)
        if record["expected"] or record["manual_confirmed"] or imported:
            student = {k:record[k] for k in ("student_id","student_number","name","revision","manual_confirmed","expected","updated_at_ms","decided_at_ms")}
            student.update(status=rules.SCHOOL_STATUS.get(imported, record["status"]), school_status=imported,
                           school_baseline=_load(record.get("school_decision_json")))
            evidence = _load(record.get('evidence_json'))
            if evidence.get('final_decision'):
                student['automatic_final'] = True
                student['disputed'] = bool(evidence.get('disputed') and not record['manual_confirmed'] and not imported)
            if backfill_inferred(record):
                student["backfill_inferred"] = True
            students.append(student)
        else:
            exempt.append(record["student_id"])
    return {**context,"round_id":row["id"],"revision":row["revision"],"state":row["state"],
            "ended_at_ms":row["ended_at_ms"],"evaluated_at_ms":row["evaluated_at_ms"],
            "closed":bool(load_policy(conn,row["class_offering_id"]).get("closed_at_ms")),"voided":False,
            "students":students,
            "exempt_students":exempt}


def count_pending_appeals(conn, offering_id):
    from .login_attendance_lifecycle_service import _exists
    if not _exists(conn, "approval_requests"):
        return 0
    row = conn.execute(
        "SELECT COUNT(*) AS n FROM approval_requests WHERE class_offering_id=? "
        "AND request_type IN ('login_attendance_appeal','smart_attendance_appeal') AND status='pending'",
        (int(offering_id),),
    ).fetchone()
    return int((row["n"] if hasattr(row, "keys") else row[0]) or 0)


def list_classroom_appeals(conn, offering_id, user, *, status="", limit=100, count_only=False):
    require_teacher(conn, offering_id, user)
    from .login_attendance_lifecycle_service import _exists
    if not _exists(conn, "approval_requests"):
        return {"pending_count": 0, "processed_count": 0, **({} if count_only else {"items": []})}
    count_rows = conn.execute(
        "SELECT status, COUNT(*) AS n FROM approval_requests WHERE class_offering_id=? "
        "AND request_type IN ('login_attendance_appeal','smart_attendance_appeal') GROUP BY status",
        (int(offering_id),),
    ).fetchall()
    pending_count = sum(int(r["n"]) for r in count_rows if r["status"] == "pending")
    processed_count = sum(int(r["n"]) for r in count_rows if r["status"] != "pending")
    if count_only:
        return {"pending_count": pending_count, "processed_count": processed_count}
    from .approval_workflow_service import STATUS_LABELS as APPROVAL_STATUS_LABELS
    limit = max(1, min(int(limit or 100), 200))
    where = ["class_offering_id=?", "request_type IN ('login_attendance_appeal','smart_attendance_appeal')"]
    params = [int(offering_id)]
    status_filter = str(status or "").strip().lower()
    if status_filter == "pending":
        where.append("status='pending'")
    elif status_filter == "processed":
        where.append("status<>'pending'")
    elif status_filter:
        where.append("status=?")
        params.append(status_filter)
    rows = [dict(r) for r in conn.execute(
        f"SELECT * FROM approval_requests WHERE {' AND '.join(where)} "
        "ORDER BY CASE WHEN status='pending' THEN 0 ELSE 1 END, created_at DESC, id DESC LIMIT ?",
        (*params, limit),
    ).fetchall()]
    if not rows:
        return {"pending_count": pending_count, "processed_count": processed_count, "items": []}

    record_ids = []
    session_ids = set()
    student_ids = set()
    parsed = []
    for row in rows:
        payload = _load(row.get("payload_json"))
        decision_payload = _load(row.get("decision_payload_json"))
        parsed.append((row, payload, decision_payload))
        if row["request_type"] == "login_attendance_appeal":
            try:
                record_ids.append(int(row["subject_id"]))
            except (TypeError, ValueError):
                pass
        if payload.get("session_id"):
            try:
                session_ids.add(int(payload["session_id"]))
            except (TypeError, ValueError):
                pass
        if row.get("applicant_user_pk"):
            try:
                student_ids.add(int(row["applicant_user_pk"]))
            except (TypeError, ValueError):
                pass

    records_by_id = {}
    rounds_by_id = {}
    if record_ids:
        unique_record_ids = sorted(set(record_ids))
        marks = ",".join("?" for _ in unique_record_ids)
        for rec in conn.execute(
            f"SELECT id,round_id,student_id,student_number,name,class_name,status,expected,manual_confirmed,"
            f"school_decision_json,evidence_json,revision FROM login_attendance_records WHERE id IN ({marks})",
            tuple(unique_record_ids),
        ).fetchall():
            rec_dict = dict(rec)
            records_by_id[int(rec_dict["id"])] = rec_dict
            rounds_by_id[int(rec_dict["round_id"])] = None
        if rounds_by_id:
            round_ids = sorted(rounds_by_id)
            rmarks = ",".join("?" for _ in round_ids)
            round_rows = [dict(r) for r in conn.execute(
                f"SELECT id,class_offering_id,session_id,state,is_current,context_json,starts_at_ms,ends_at_ms,ended_at_ms "
                f"FROM login_attendance_rounds WHERE id IN ({rmarks})",
                tuple(round_ids),
            ).fetchall()]
            contexts = _display_contexts(conn, int(offering_id), round_rows)
            for rnd, ctx in zip(round_rows, contexts):
                rnd["_context"] = ctx
                rounds_by_id[int(rnd["id"])] = rnd
                if rnd.get("session_id"):
                    session_ids.add(int(rnd["session_id"]))

    sessions_by_id = {}
    if session_ids and _exists(conn, "class_offering_sessions"):
        sids = sorted(session_ids)
        smarks = ",".join("?" for _ in sids)
        try:
            for lesson in conn.execute(
                f"SELECT id,title,content,schedule_source,order_index,session_date,academic_section_text "
                f"FROM class_offering_sessions WHERE class_offering_id=? AND id IN ({smarks})",
                (int(offering_id), *sids),
            ).fetchall():
                ld = dict(lesson)
                sessions_by_id[int(ld["id"])] = {
                    "title": session_display_title(ld),
                    "session_date": str(ld.get("session_date") or ""),
                    "section_text": str(ld.get("academic_section_text") or ""),
                }
        except Exception:
            sessions_by_id = {}

    students_by_id = {}
    if student_ids:
        stids = sorted(student_ids)
        stmarks = ",".join("?" for _ in stids)
        try:
            for stu in conn.execute(
                f"SELECT id,name,student_id_number FROM students WHERE id IN ({stmarks})",
                tuple(stids),
            ).fetchall():
                students_by_id[int(stu["id"])] = dict(stu)
        except Exception:
            students_by_id = {}

    items = []
    for row, payload, decision_payload in parsed:
        is_local = row["request_type"] == "login_attendance_appeal"
        rec = None
        rnd = None
        if is_local:
            try:
                rec = records_by_id.get(int(row["subject_id"]))
            except (TypeError, ValueError):
                rec = None
            if rec:
                rnd = rounds_by_id.get(int(rec["round_id"]))
        ctx = (rnd or {}).get("_context") or {}
        sid = (rnd or {}).get("session_id") or payload.get("session_id")
        try:
            sid_int = int(sid) if sid is not None else None
        except (TypeError, ValueError):
            sid_int = None
        lesson_info = sessions_by_id.get(sid_int) if sid_int else None
        snapshot = payload.get("source_snapshot") if isinstance(payload.get("source_snapshot"), dict) else {}
        stu = students_by_id.get(int(row["applicant_user_pk"] or 0)) or {}

        if is_local and rec:
            cur_status = record_status(rec)
            cur_label = rules.ALL_STATUS_LABELS.get(cur_status, cur_status)
            if not rec["expected"] and cur_status == "PENDING":
                cur_label = "免考勤"
        else:
            cur_status = str(snapshot.get("status") or payload.get("status") or "PENDING")
            cur_label = str(snapshot.get("status_label") or rules.ALL_STATUS_LABELS.get(cur_status, "待核对"))

        dec_status = str(decision_payload.get("status") or "") or None
        dec_label = rules.ALL_STATUS_LABELS.get(dec_status, dec_status) if dec_status else None

        can_decide = row["status"] == "pending"
        if is_local:
            can_decide = can_decide and bool(rnd and rnd.get("is_current") and rnd.get("state") != "void")

        session_title = (
            (lesson_info or {}).get("title")
            or ctx.get("detail_title")
            or ctx.get("session_title")
            or ctx.get("course_name")
            or snapshot.get("course_name")
            or ""
        )
        session_date = (lesson_info or {}).get("session_date") or str(ctx.get("session_date") or "")

        items.append({
            "id": int(row["id"]),
            "request_type": row["request_type"],
            "status": row["status"],
            "status_label": APPROVAL_STATUS_LABELS.get(row["status"], row["status"]),
            "applicant_name": (rec or {}).get("name") or row.get("applicant_name") or stu.get("name") or snapshot.get("name") or "",
            "applicant_user_pk": row.get("applicant_user_pk"),
            "student_number": (rec or {}).get("student_number") or snapshot.get("student_number") or stu.get("student_id_number") or "",
            "class_name": (rec or {}).get("class_name") or "",
            "session_id": sid_int,
            "round_id": (rnd or {}).get("id") or payload.get("round_id"),
            "session_title": session_title,
            "session_date": session_date,
            "current_status": cur_status,
            "current_status_label": cur_label,
            "decision_status": dec_status,
            "decision_status_label": dec_label,
            "reason": row.get("reason") or "",
            "decision_note": row.get("decision_note") or "",
            "decided_by_name": row.get("decided_by_name") or "",
            "decided_at": row.get("decided_at"),
            "created_at": row.get("created_at"),
            "can_decide": can_decide,
            "history_only": bool(payload.get("history_only") or ctx.get("history_only")),
        })
    return {"pending_count": pending_count, "processed_count": processed_count, "items": items}


def close_attendance_for_course(conn, offering_id, user):
    require_teacher(conn,offering_id,user,lock=True)
    stamp = now_ms()
    conn.execute("INSERT INTO login_attendance_policies(class_offering_id,closed_at_ms,updated_at_ms,updated_by) VALUES(?,?,?,?) "
                 "ON CONFLICT(class_offering_id) DO UPDATE SET closed_at_ms=excluded.closed_at_ms,updated_at_ms=excluded.updated_at_ms,"
                 "updated_by=excluded.updated_by,revision=login_attendance_policies.revision+1",(offering_id,stamp,stamp,user["id"]))
    rows = conn.execute("SELECT * FROM login_attendance_rounds WHERE class_offering_id=? AND state IN ('scheduled','running')",(offering_id,)).fetchall()
    for row in rows:
        if row["state"]=="scheduled" or stamp < row["starts_at_ms"]:
            void_round(conn,row["id"],user,{"revision":row["revision"],"reason":"课程结课，取消预约点名"})
        else:
            end_round(conn,row["id"],user,{"revision":row["revision"]},timestamp=stamp)
    return len(rows)
