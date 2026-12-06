"""Bind a normal classroom roll call to the durable school writer."""
from datetime import datetime

from fastapi import HTTPException

from ..database import get_db_connection
from . import login_attendance_service as local
from . import smart_classroom_auto_sync_service as auto
from . import smart_classroom_workflow_service as workflow
from . import smart_classroom_write_service as ledger
from .scheduled_task_service import schedule_task

TASK_KIND = 'attendance_school_dispatch'
LEAVE = {'SICK_LEAVE', 'PERSONAL_LEAVE'}


def _target_epoch(conn, round_id):
    from .login_attendance_settlement_guard import _exists
    if not _exists(conn, 'login_attendance_audit'):
        return 0
    return conn.execute("SELECT COALESCE(MAX(id),0) AS epoch FROM login_attendance_audit "
                        "WHERE round_id=? AND action='school_target_reconciled'", (round_id,)).fetchone()['epoch']


def _enqueue(conn, row, phase, *, ids=None, location=None, trigger=''):
    selection = sorted(set(ids or []))
    owner = conn.execute("SELECT teacher_id FROM class_offerings WHERE id=?", (row['class_offering_id'],)).fetchone()
    if not owner or not owner['teacher_id']:
        return
    teacher_id = int(owner['teacher_id'])
    key = f"attendance-school:{row['id']}:{phase}:{row['revision']}:{ledger._hash([teacher_id,selection,trigger])[:12]}"
    schedule_task(conn, task_kind=TASK_KIND, run_at=datetime.now(), dedupe_key=key, replace=False,
                  payload={'round_id':row['id'], 'teacher_id':teacher_id, 'phase':phase,
                           'student_ids':selection, 'location':location, 'target_epoch':_target_epoch(conn, row['id'])},
                  max_attempts=8, owner_role='teacher', owner_user_pk=teacher_id,
                  title='课堂点名自动推送与回读')


def schedule_start(conn, round_id, location):
    if location:
        try:
            location = auto._location(location)
        except HTTPException:
            return  # Local recording remains available when device location is stale.
        _enqueue(conn, local.load_round(conn, round_id), 'start', location=location)


def schedule_publication(conn, round_id, student_ids):
    row = local.load_round(conn, round_id)
    if row['state'] == 'published' and row['is_current'] and row['class_offering_id']:
        _enqueue(conn, row, 'published', ids=student_ids)


def resume_for_alignment(conn, user, offering_id, *, session_id=None):
    """A newly verified link wakes the exact blocked publication and leave scope."""
    from .login_attendance_settlement_guard import _exists
    if not _exists(conn, 'login_attendance_audit'):
        return
    where_session = ' AND r.session_id=?' if session_id is not None else ''
    params = (offering_id, user['id'], session_id) if session_id is not None else (offering_id, user['id'])
    rows = conn.execute("""SELECT r.*, l.revision AS binding_revision, a.after_json, a.id AS notice_id
        FROM login_attendance_rounds r JOIN smart_attendance_session_links l ON l.session_id=r.session_id
        JOIN login_attendance_audit a ON a.id=(SELECT MAX(latest.id) FROM login_attendance_audit latest
            WHERE latest.round_id=r.id AND latest.action IN ('school_dispatch_attention','school_dispatch_resumed','school_target_reconciled'))
        WHERE r.class_offering_id=? AND r.is_current=1 AND r.state='published'
          AND l.owner_teacher_id=? AND l.state='matched' AND a.action='school_dispatch_attention'""" + where_session,
        params).fetchall()
    for row in rows:
        _enqueue(conn, row, 'published', ids=local._load(row['after_json']).get('student_ids', []),
                 trigger=f"{row['notice_id']}:{row['binding_revision']}")


def target_ids(ctx, intent):
    """Existing historical rounds only receive explicitly changed leave decisions."""
    scoped = intent.get('leave_only')
    disputed = any(r.get('disputed') for r in ctx['students'])
    if scoped is not None or disputed:
        return {r['student_id'] for r in ctx['students'] if r.get('manual_confirmed') and
                r['status'] in LEAVE and (scoped is None or r['student_id'] in scoped)}
    return None


def registered_leaves(conn, round_id):
    return {r['student_id'] for r in conn.execute("""SELECT DISTINCT s.student_id
        FROM login_attendance_records s JOIN login_attendance_audit a ON a.record_id=s.id AND a.round_id=s.round_id
        WHERE s.round_id=? AND s.manual_confirmed=1 AND s.status IN ('SICK_LEAVE','PERSONAL_LEAVE')
          AND a.action='manual_decision' AND a.after_json LIKE '%"leave_id":%'""", (round_id,))}


def _arm(conn, user, row, link, payload):
    ctx, old = auto._plan(conn, user, row['id'], lock=True)
    if payload.get('target_epoch', 0) != _target_epoch(conn, row['id']):
        return 'superseded'
    if not ctx.get('is_current') or ctx.get('closed') or ctx['state'] == 'void':
        return 'inactive'
    if payload['phase'] == 'published' and ctx['state'] != 'published':
        return 'superseded'
    if not old and conn.execute("SELECT 1 FROM smart_attendance_auto_sync WHERE local_round_id=?",
                                (str(row['id']),)).fetchone():
        raise HTTPException(409, '本次学校点名已有其他教师的绑定，请核对原课次和账号。')
    from .smart_classroom_student_push_service import assert_no_active_push
    from .login_attendance_settlement_service import assert_no_unpublished_settlement
    assert_no_active_push(conn, row['id'])
    assert_no_unpublished_settlement(conn, row['id'])
    if old and old['state'] == 'paused':
        return 'paused'
    if old and (auto._lifecycle_unknown(old) or (old['last_run_id'] and conn.execute(
            "SELECT 1 FROM smart_attendance_sync_operations WHERE run_id=? AND state='outcome_unknown' LIMIT 1",
            (old['last_run_id'],)).fetchone())):
        raise RuntimeError('Waiting for previous school readback')
    source, slot = local._load(link['source_json']), local._load(link['slot_json'])
    workflow.assert_current_alignment(conn, user, row['class_offering_id'], row['session_id'], source, slot, link['revision'])
    slot['local_round_id'] = str(row['id'])
    auto._validate_slot_context(ctx, source, slot)
    access = ledger._account_access(conn, user['id'], source['external_account_key'])
    previous = local._load(old['intent_json']) if old else {}
    workflow.assert_same_bound_lesson(old, source, slot)
    if old and not previous.get('automatic_decisions') and old['enabled'] and old['state'] in {
            'pending', 'running', 'reading', 'comparing'}:
        raise RuntimeError('Waiting for active school synchronization')
    intent = previous.copy() if previous.get('automatic_decisions') else {}
    location = payload.get('location') or intent.get('location')
    intent.update(automatic_decisions=True, binding_revision=link['revision'], allow_create=bool(location), location=location)
    normal = local._load(row['policy_json']).get('decision_policy') == local.rules.FINAL_DECISION_VERSION
    if not normal:
        registered = registered_leaves(conn, row['id'])
        intent['leave_only'] = sorted(registered | set(intent.get('leave_only', [])) | set(payload['student_ids']))
    if ctx['state'] == 'published' and target_ids(ctx, intent) == set():
        return 'waiting_disputes'
    if old and previous == intent and old['enabled'] and old['state'] not in auto.HOLD_STATES:
        auto.schedule_due_auto_sync(conn, row['id'])
        return old['state']
    now = ledger._now()
    conn.execute("""INSERT INTO smart_attendance_auto_sync(local_round_id,owner_teacher_id,class_offering_id,session_id,
        external_account_key,credential_generation,source_json,slot_json,remote_checkin_id,enabled,state,request_key,
        intent_json,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,1,'pending',?,?,?,?)
        ON CONFLICT(local_round_id) DO UPDATE SET enabled=1,state='pending',message='',revision=smart_attendance_auto_sync.revision+1,
        credential_generation=excluded.credential_generation,source_json=excluded.source_json,slot_json=excluded.slot_json,
        external_account_key=excluded.external_account_key,intent_json=excluded.intent_json,updated_at=excluded.updated_at""",
        (str(row['id']),user['id'],row['class_offering_id'],row['session_id'],source['external_account_key'],
         access['credential_generation'],ledger._json(source),ledger._json(slot),slot.get('remote_checkin_id'),
         'attendance-auto:'+str(row['id']),ledger._json(intent),now,now))
    if old and old['binding_id']:
        binding = conn.execute("SELECT credential_generation,state FROM smart_attendance_write_bindings WHERE id=?",
                               (old['binding_id'],)).fetchone()
        if not binding or binding['state'] != 'active' or binding['credential_generation'] != access['credential_generation']:
            raise HTTPException(409, '原学校点名绑定或凭据已变化，请重新验证。')
    auto._grant(conn, access, row['id'])
    auto.schedule_due_auto_sync(conn, row['id'], force=True)
    return 'pending'


async def process(task):
    payload = task['payload']
    user = {'role':'teacher', 'id':int(payload['teacher_id'])}
    try:
        with get_db_connection() as conn:
            row = local.load_round(conn, payload['round_id'], user)
            if not row['is_current'] or row['state'] == 'void' or not row['class_offering_id']:
                return {'state':'inactive'}
            link = workflow._link(conn, user, row['session_id'])
        if not link:
            from .smart_classroom_alignment_service import align_offering
            await align_offering(user, row['class_offering_id'], background=True, session_id=row['session_id'])
        with get_db_connection() as conn:
            row = local.load_round(conn, payload['round_id'], user, lock=True)
            link = workflow._link(conn, user, row['session_id'])
            if not link or link['state'] != 'matched':
                raise HTTPException(409, '请检查智慧课堂账号和本课的课程、课次对应关系。')
            pending = conn.execute('SELECT * FROM smart_attendance_auto_sync WHERE local_round_id=? AND owner_teacher_id=?',
                                   (str(row['id']),user['id'])).fetchone()
            if pending and (auto._lifecycle_unknown(pending) or pending['state']=='outcome_unknown'):
                active = conn.execute("SELECT 1 FROM scheduled_tasks WHERE task_kind=? AND dedupe_key LIKE ? "
                    "AND status IN ('pending','running') LIMIT 1", (auto.TASK_KIND,f"smart-auto:{row['id']}:%")).fetchone()
                if not active:
                    auto.schedule_due_auto_sync(conn, row['id'], force=True)
                conn.commit()
                raise RuntimeError('Waiting for previous school readback')
            state = _arm(conn, user, row, link, payload)
            if state not in {'inactive','paused','superseded'}:
                local._audit(conn, row['id'], 'school_dispatch_resumed', after={'state':state})
            conn.commit()
            return {'state':state}
    except HTTPException as exc:
        detail = exc.detail
        code = detail.get('code') if isinstance(detail, dict) else ''
        if code in {'student_push_busy','settlement_pending','session_busy'} or exc.status_code >= 500:
            raise RuntimeError('Waiting to retry school synchronization') from None
        message = str(detail.get('message', '请核对智慧课堂绑定。') if isinstance(detail, dict) else detail)
        with get_db_connection() as conn:
            local._audit(conn, payload['round_id'], 'school_dispatch_attention',
                         after={'student_ids':payload['student_ids']}, reason=message)
            conn.commit()
        return {'state':'needs_attention', 'message':message}
