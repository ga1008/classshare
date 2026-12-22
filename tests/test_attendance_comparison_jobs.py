"""Exact directional actions against a synthetic school, including scheduler resumption."""
import asyncio
import json
import time
from unittest.mock import AsyncMock, patch

import httpx

from classroom_app.db import schema_polls, schema_scheduler, schema_study_group_scheme
from classroom_app.routers import attendance_comparison_jobs as routes
from classroom_app.routers import login_attendance as read_routes
from classroom_app.services import attendance_comparison_jobs as jobs
from classroom_app.services import login_attendance_service as local
from classroom_app.services import smart_classroom_auto_sync_service as auto
from classroom_app.services import smart_classroom_alignment_service as alignment
from classroom_app.services import smart_classroom_calendar_sync_service as calendar
from classroom_app.services import smart_classroom_miniapp_adapter as mini
from classroom_app.services.smart_classroom_miniapp_adapter import read_alignment_slot, read_slot
from tests.test_smart_classroom_workflow_router import WorkflowRouterFixture


class ComparisonJobTests(WorkflowRouterFixture):
    def test_push_recounts_changed_timetable_before_using_school_or_sending_anyone(self):
        from classroom_app.db.schema_behavior_collection_health import ensure_behavior_collection_health_schema
        from classroom_app.db.schema_behavior_inbox import ensure_behavior_inbox_schema
        ensure_behavior_inbox_schema(self.conn)
        ensure_behavior_collection_health_schema(self.conn)
        self.seed_round()
        row = self.conn.execute("SELECT context_json FROM login_attendance_rounds WHERE id=31").fetchone()
        context = {**json.loads(row["context_json"]), "time_source":"comparison_register"}
        self.conn.execute("UPDATE login_attendance_rounds SET policy_json=?,context_json=? WHERE id=31",
                          (json.dumps({"time_source":"comparison_register"}),json.dumps(context)))
        self.conn.execute("""UPDATE login_attendance_records SET manual_confirmed=0, evidence_json='{"comparison":true}'
                          WHERE round_id=31 AND student_id=1""")
        self.conn.commit()
        lesson = local._session(self.conn,10,21)
        expected = local.rules.resolve_session_window(lesson)
        clock = self.enterContext(patch.object(local,"now_ms",return_value=expected["starts_at_ms"]-1))
        first = self.step(self.job("push","before-new-window",session_id=21))
        self.assertEqual("conflict",first["problems"][0]["state"])
        self.assertIn("尚未开始",first["problems"][0]["message"])
        clock.return_value = expected["ends_at_ms"]+1
        updated = self.step(self.job("push","check-recomputed-first",session_id=21,student_id=1))
        self.assertEqual("conflict",updated["problems"][0]["state"])
        self.assertIn("按新时段重新统计",updated["problems"][0]["message"])
        self.assertEqual(expected["starts_at_ms"],self.conn.execute("SELECT starts_at_ms FROM login_attendance_rounds WHERE id=31").fetchone()[0])
        facts = local._records(self.conn,31)
        self.assertEqual("PENDING",next(r["status"] for r in facts if r["student_id"]==1))
        self.assertEqual("ABSENT",next(r["status"] for r in facts if r["student_id"]==2))
        # The periodic recalculation may win the race after the teacher submits the old table.
        from classroom_app.services.attendance_comparison_local import refresh_local
        self.conn.execute("UPDATE login_attendance_rounds SET starts_at_ms=1,ends_at_ms=2 WHERE id=31")
        self.conn.commit()
        queued = self.job("push","background-recounts-first",session_id=21)
        refresh_local(self.conn,10,21,self.user)
        self.conn.commit()
        held = self.step(queued)
        self.assertIn("核对最新本地结果",held["problems"][0]["message"])
        mini.change_student.assert_not_awaited()
        self.assertFalse(self.conn.execute("SELECT 1 FROM smart_attendance_workflow_requests").fetchone())

    def test_makeup_round_misfiled_under_creation_date_moves_only_that_projection(self):
        self.two_matched_lessons()
        self.record.update(createTime='2026-11-16 08:30:00')
        self.assertEqual('completed', self.step(self.job('refresh', 'first-snapshot', session_id=21))['state'])
        self.conn.execute("UPDATE smart_classroom_checkin_sessions SET session_id=22 WHERE remote_checkin_id='remote'")
        self.conn.execute("UPDATE smart_classroom_checkin_students SET session_id=22")
        self.conn.commit()
        old_ids = [r[0] for r in self.conn.execute('SELECT id FROM smart_classroom_checkin_students ORDER BY id')]
        self.assertEqual('completed', self.step(self.job('refresh', 'repair-import', session_id=21))['state'])
        restored = self.conn.execute('SELECT id,session_id FROM smart_classroom_checkin_students ORDER BY id').fetchall()
        self.assertEqual([(i, 21) for i in old_ids], [tuple(r) for r in restored])
        self.assertEqual('ABSENT', self.read_person(1)['online_status'])
        mini.change_student.assert_not_awaited()

    def test_new_official_round_archives_old_authority_and_preserves_confirmed_receipt(self):
        self.seed_round()
        job = self.job('push', 'initial-round', student_id=1, session_id=21)
        self.assertEqual('running', self.step(job)['state'])
        self.assertEqual('confirmed', asyncio.run(auto.process_auto_sync(7,31))['state'])
        self.step(job)
        original = dict(self.conn.execute('SELECT * FROM smart_attendance_auto_sync').fetchone())
        self.record['id'] = 'other-current'
        self.remote['S1'] = 'UNCHECKED'
        matched = self.client.post(self.base+'/match', headers=self.headers, json={})
        self.assertEqual('matched', matched.json()['binding']['state'], matched.text)
        self.assertEqual('released', self.conn.execute('SELECT state FROM smart_attendance_write_bindings WHERE id=?',
                                                       (original['binding_id'],)).fetchone()[0])
        self.assertEqual('confirmed', self.conn.execute('SELECT state FROM smart_attendance_sync_operations WHERE run_id=?',
                                                        (original['last_run_id'],)).fetchone()[0])
        self.assertEqual(1, mini.change_student.await_count)
        mini.change_student.side_effect = lambda client, remote_id, number, status: self.remote.update({number:status})
        replacement = self.job('push', 'second-target', student_id=1, session_id=21)
        self.assertEqual('running', self.step(replacement)['state'])
        self.assertEqual('confirmed', asyncio.run(auto.process_auto_sync(7,31))['state'])
        self.assertEqual(['remote','other-current'],[c.args[1] for c in mini.change_student.await_args_list])
        self.assertEqual('PRESENT', self.read_person(1)['online_status'])
        from classroom_app.services import attendance_school_dispatch_service as dispatch
        self.assertEqual('superseded', dispatch._arm(self.conn, self.user, {'id':31}, {}, {'phase':'published'}))

    def test_rescheduled_lesson_with_no_school_roll_releases_only_completed_binding(self):
        self.seed_round()
        job = self.job('push', 'before-move', student_id=1, session_id=21)
        self.assertEqual('running', self.step(job)['state'])
        self.assertEqual('confirmed', asyncio.run(auto.process_auto_sync(7,31))['state'])
        self.step(job)
        self.conn.execute("""UPDATE class_offering_sessions SET academic_section_text='4-5' WHERE id=21""")
        self.conn.commit()
        schedule = {**mini.list_schedules.return_value['items'][0], 'sections':'4-5', 'year':'2026-2027', 'semester':1}
        mini.list_schedules.return_value['items'] = [schedule]
        empty = {'record':None, 'students':dict(self.remote), 'schedule':schedule, 'can_checkin':True}
        incomplete = {**empty, 'schedule':{**schedule, 'weeks':[]}}
        with patch.object(mini, 'read_alignment_slot', AsyncMock(return_value=incomplete)):
            held = asyncio.run(alignment.align_offering(self.user,10,session_id=21,resume_authorized=False))
        self.assertEqual('review',held['binding']['state'])
        self.assertNotEqual('released',self.conn.execute('SELECT state FROM smart_attendance_write_bindings').fetchone()[0])
        with patch.object(mini, 'read_alignment_slot', AsyncMock(return_value=empty)):
            result = asyncio.run(alignment.align_offering(self.user,10,session_id=21,resume_authorized=False))
        self.assertEqual('matched',result['binding']['state'],result['binding'])
        self.assertEqual('released',self.conn.execute('SELECT state FROM smart_attendance_write_bindings').fetchone()[0])
        self.assertEqual('confirmed',self.conn.execute('SELECT state FROM smart_attendance_sync_operations').fetchone()[0])
        self.assertEqual(1, mini.change_student.await_count)

    def test_original_unknown_round_is_read_by_id_after_replacement_and_never_resent(self):
        self.seed_round()
        job = self.job('push', 'lost-on-original', student_id=1, session_id=21)
        self.assertEqual('running', self.step(job)['state'])
        mini.change_student.side_effect = TimeoutError()
        self.assertEqual('outcome_unknown', asyncio.run(auto.process_auto_sync(7,31))['state'])
        original = dict(self.record)
        self.record['id'] = 'replacement'
        with patch.object(mini,'read_slot', AsyncMock(side_effect=mini.AttendanceSourceError('round_replaced','changed'))), \
                patch.object(mini,'read_history',AsyncMock(return_value=[self.record, original])), \
                patch.object(mini,'read_records',AsyncMock(return_value={'S1':'CHECKED','S2':'CHECKED'})) as read:
            self.step(job)
            self.assertEqual('remote', read.await_args.args[-1])
        self.assertEqual(1, mini.change_student.await_count)
        self.assertEqual(('confirmed','CHECKED'), tuple(self.conn.execute(
            'SELECT state,remote_status FROM smart_attendance_sync_operations').fetchone()))
        self.assertEqual('remote', self.conn.execute('SELECT remote_checkin_id FROM smart_attendance_write_bindings').fetchone()[0])

    def test_retired_schedule_id_with_two_rolls_is_repaired_through_new_schedule_only(self):
        self.seed_round()
        job = self.job('push','prior-schedule',session_id=21,student_id=1)
        self.assertEqual('running', self.step(job)['state'])
        self.assertEqual('confirmed', asyncio.run(auto.process_auto_sync(7,31))['state'])
        self.step(job)
        mini.list_schedules.return_value['items'][0]['id'] = 'current-schedule'
        rows = [{'no': no, 'status':status} for no,status in self.remote.items()]
        async def school(_client, operation, body):
            if operation == 'view':
                self.assertEqual('current-schedule', body['id'])
                return {'data':{'id':'current-schedule','courseCode':'E1','sections':'2-3'},
                        'year':'2026-2027','semester':1,'checkinCourse':self.record,'stuList':rows}
            if operation == 'viewCheckinCoursesCount':
                self.assertEqual('current-schedule', body['teacherScheduleId'])
                return [self.record, {**self.record, 'id':'another-roll'}]
            self.assertEqual(('viewCheckinCoursesRecords', {'checkinCourseId':'remote'}), (operation, body))
            return rows
        with patch.object(mini,'_post',AsyncMock(side_effect=school)), patch.object(mini,'read_slot',read_slot), \
                patch.object(mini,'read_alignment_slot', read_alignment_slot):
            result = asyncio.run(alignment.align_offering(self.user, 10, session_id=21, resume_authorized=False))
            self.assertEqual('matched',result['binding']['state'],result['binding'])
            self.assertEqual('completed', self.step(self.job('refresh','new-schedule',session_id=21))['state'])
        saved = json.loads(self.conn.execute('SELECT slot_json FROM smart_attendance_session_links WHERE session_id=21').fetchone()[0])
        self.assertEqual(('current-schedule', 'remote'), (saved['schedule_id'], saved['remote_checkin_id']))
        self.assertEqual(1, mini.change_student.await_count)

    def setUp(self):
        super().setUp()
        self.enterContext(patch.object(schema_polls, "_SCHEMA_READY", False))
        self.enterContext(patch.object(schema_study_group_scheme, "_SCHEMA_READY", False))
        schema_polls.ensure_poll_schema(self.conn)
        schema_study_group_scheme.ensure_study_group_scheme_schema(self.conn)
        self.client.app.include_router(routes.router)
        self.client.app.include_router(read_routes.router)
        for module in (jobs, calendar, routes, read_routes):
            self.enterContext(patch.object(module, "get_db_connection", self.database))
        self.enterContext(patch.object(schema_scheduler, "_SCHEMA_READY", False))
        schema_scheduler.ensure_scheduler_schema(self.conn)
        self.conn.commit()
        self.url = "/api/classrooms/10/login-attendance/comparison/jobs"

    def submit(self, action, key="comparison-key", **scope):
        return self.client.post(self.url, json={"action": action, "idempotency_key": key, **scope}, headers=self.headers)

    def step(self, job_id):
        self.conn.execute("UPDATE scheduled_tasks SET status='running',locked_by='fixture',locked_at='now' WHERE id=?", (job_id,))
        self.conn.commit()
        task = dict(self.conn.execute("SELECT * FROM scheduled_tasks WHERE id=?", (job_id,)).fetchone())
        asyncio.run(jobs.process({**task, "payload": json.loads(task["payload_json"])}))
        return self.client.get(f"{self.url}/{job_id}").json()

    def job(self, action, key="comparison-key", **scope):
        request = self.submit(action, key, **scope)
        self.assertEqual(202, request.status_code, request.text)
        return request.json()["job_id"]

    def read_person(self, student_id):
        response = self.client.get(f"/api/classrooms/10/login-attendance/comparison/students/{student_id}")
        self.assertEqual(200, response.status_code, response.text)
        return response.json()["rows"][0]

    def two_matched_lessons(self):
        self.conn.execute("""INSERT INTO class_offering_sessions(id,class_offering_id,order_index,title,session_date,
            weekday,week_index,academic_section_text,academic_course_code)
            VALUES(22,10,2,'Second lesson','2026-11-16',0,12,'2-3','E1')""")
        self.conn.commit()
        mini.list_schedules.return_value["items"][0]["weeks"] = [11, 12]
        matched = self.client.post(self.base + "/match", headers=self.headers, json={})
        self.assertEqual("matched", matched.json()["binding"]["state"], matched.text)

    def retired_manual_slot(self, size=2):
        self.record = None
        self.conn.execute("""UPDATE class_offering_sessions SET session_date='2026-12-08',week_index=15,
            weekday=1,academic_section_text='8-9',schedule_source='academic_sync' WHERE id=21""")
        for sid in range(3, size + 1):
            self.conn.execute("""INSERT INTO students(id,student_id_number,name,class_id,enrollment_status)
                VALUES(?,?,?,1,'active')""", (sid, f'S{sid}', f'Synthetic {sid}'))
        self.remote = {f'S{sid}': 'UNCHECKED' for sid in range(1, size + 1)}
        self.conn.commit()
        self.seed_round()
        self.conn.execute("UPDATE login_attendance_records SET status='PRESENT' WHERE round_id=31")
        self.conn.executemany("""INSERT INTO login_attendance_records(round_id,student_id,student_number,name,
            status,manual_confirmed,decided_at_ms,updated_at_ms) VALUES(31,?,?,?,'PRESENT',1,2,2)""",
            [(i, f'S{i}', f'Synthetic {i}') for i in range(3, size + 1)])
        self.conn.commit()
        old = dict(id='retired', courseCode='E1', year='2026-2027', semester=1, weeks=[15], xqj=6, sections='6-7')
        mini.list_schedules.return_value['items'] = [old]
        review = self.client.post(self.base + '/match', headers=self.headers, json={}).json()
        self.assertEqual('review', review['binding']['state'])
        confirmed = self.client.post(self.base + '/confirm', headers=self.headers, json={
            'scope': 'session', 'candidate_id': review['alignment']['session']['candidates'][0]['id'],
            'expected_course_revision': review['alignment']['course']['revision'],
            'expected_binding_revision': review['binding']['revision'], 'idempotency_key': 'manual-rescheduled'})
        self.assertEqual('matched', confirmed.json()['binding']['state'], confirmed.text)
        self.original = dict(self.conn.execute("SELECT * FROM smart_attendance_session_links").fetchone())
        self.assertEqual('manual', json.loads(self.original['slot_json'])['alignment_method'])
        self.new_schedule = {**old, 'id': 'moved', 'xqj': 2, 'sections': '8-9'}
        mini.list_schedules.return_value['items'] = [self.new_schedule]
        mini.list_schedules.reset_mock()
        self.groups.reset_mock()
        self.enterContext(patch.object(alignment, '_include_official_periods',
            side_effect=lambda conn, user, offering, ctx: ctx.update(academic_slot_ids={21})))
        self.history = self.enterContext(patch.object(mini, 'read_history', AsyncMock(return_value=[])))
        self.views = []

        async def view(client, slot, source, expected=None):
            self.views.append(slot['schedule_id'])
            if slot['schedule_id'] == 'retired':
                raise mini.ScheduleViewUnavailable('source_unavailable', '模拟旧排课失效')
            return {**await self.read_slot(), 'schedule': self.new_schedule}
        mini.read_slot.side_effect = view

    def test_failed_manual_view_repairs_only_verified_empty_lesson_then_syncs_61_once(self):
        self.retired_manual_slot(size=61)
        course = dict(self.conn.execute("SELECT * FROM smart_attendance_course_links").fetchone())
        def create(client, slot, location):
            self.assertEqual(('moved', 15, 2, [8, 9]), tuple(slot[k] for k in ('schedule_id','week','day_of_week','sections')))
            self.record = dict(id='created', teacherScheduleId='moved', year='2026-2027', semester=1,
                               courseId='E1', claId='class', week=15, dayOfWeek=2, section=8, isStop=False)
            return self.record
        self.history.side_effect = lambda *_: [self.record.copy()] if self.record else []
        started = self.enterContext(patch.object(mini, 'start_checkin', AsyncMock(side_effect=create)))
        stopped = self.enterContext(patch.object(mini, 'stop_checkin', AsyncMock(side_effect=lambda *_: self.record.update(isStop=True))))
        first = self.step(self.job('push', 'before-location', session_id=21))
        self.assertEqual('location_required', first['problems'][0]['state'], first)
        self.assertEqual(['retired', 'moved'], self.views)
        self.assertFalse(self.conn.execute('SELECT 1 FROM smart_attendance_auto_sync').fetchone())
        started.assert_not_awaited()
        mini.change_student.assert_not_awaited()
        self.assertEqual(course, dict(self.conn.execute("SELECT * FROM smart_attendance_course_links").fetchone()))
        updated = self.conn.execute("SELECT * FROM smart_attendance_session_links").fetchone()
        self.assertEqual(self.original['revision'] + 1, updated['revision'])
        self.assertEqual('exact_slot', json.loads(updated['slot_json'])['alignment_method'])
        location = dict(latitude=1.25, longitude=2.8, captured_at_ms=int(time.time() * 1000))
        job = self.job('push', 'with-location', session_id=21, location=location)
        self.assertEqual('running', self.step(job)['state'])
        for expected in ('running', 'running', 'running', 'confirmed'):
            state = asyncio.run(auto.process_auto_sync(7, 31))
            self.assertEqual(expected, state['state'], state)
        self.assertEqual({'confirmed': 61}, self.step(job)['counts'])
        self.assertEqual({'CHECKED'}, set(self.remote.values()))
        self.assertEqual(61, mini.change_student.await_count)
        started.assert_awaited_once()
        stopped.assert_awaited_once()
        mini.list_schedules.assert_awaited_once()
        self.groups.assert_awaited_once()

    def test_failed_view_of_still_listed_schedule_does_not_override_manual_choice(self):
        self.retired_manual_slot()
        mini.list_schedules.return_value['items'].append({**self.new_schedule, 'id':'retired', 'xqj':6, 'sections':'6-7'})
        result = self.step(self.job('refresh', session_id=21))
        self.assertEqual('source_unavailable', result['problems'][0]['state'])
        self.assertEqual(['retired'], self.views)
        self.groups.assert_not_awaited()
        self.assertEqual(self.original, dict(self.conn.execute("SELECT * FROM smart_attendance_session_links").fetchone()))

    def test_retired_manual_slot_requires_unique_empty_target_and_unchanged_roster(self):
        self.retired_manual_slot()
        for reason in ('duplicate', 'other-group', 'other-pc-group', 'old-history', 'missing-history-scope',
                       'new-roll', 'roster', 'unverified'):
            with self.subTest(reason=reason):
                mini.list_schedules.return_value['items'] = [self.new_schedule]
                self.history.return_value = []
                self.groups.return_value = self.groups.return_value[:1]
                self.record = None
                self.remote.pop('extra', None)
                if reason == 'duplicate':
                    mini.list_schedules.return_value['items'].append({**self.new_schedule, 'id':'second'})
                if reason == 'other-group':
                    mini.list_schedules.return_value['items'] = [{**self.new_schedule, 'claId':'other'}]
                if reason == 'other-pc-group':
                    self.groups.return_value.append({**self.groups.return_value[0], 'claId':'other', 'id':'pc-other'})
                if reason == 'old-history':
                    self.history.return_value = [dict(id='old', week=15, dayOfWeek=6, section=6)]
                if reason == 'missing-history-scope':
                    self.history.return_value = [dict(id='unknown')]
                if reason == 'new-roll':
                    self.record = {'id':'independent'}
                if reason == 'roster':
                    self.remote['extra'] = 'UNCHECKED'
                if reason == 'unverified':
                    alignment._include_official_periods.side_effect = None
                result = self.step(self.job('refresh', 'refuse-' + reason, session_id=21))
                self.assertEqual('alignment_changed', result['problems'][0]['state'], result)
                self.assertEqual(self.original, dict(self.conn.execute("SELECT * FROM smart_attendance_session_links").fetchone()))
        mini.change_student.assert_not_awaited()

    def test_previous_school_observation_never_replaced_with_an_empty_schedule(self):
        self.retired_manual_slot()
        self.conn.execute("""INSERT INTO attendance_comparison_schedule(session_id,next_check_ms,observed_teacher_id,
            observed_checkin_id,observed_at) VALUES(21,0,7,'observed','now')""")
        self.conn.commit()
        result = self.step(self.job('push', session_id=21))
        self.assertEqual('alignment_changed', result['problems'][0]['state'])
        self.assertEqual('observed', self.conn.execute('SELECT observed_checkin_id FROM attendance_comparison_schedule').fetchone()[0])
        self.assertEqual(self.original, dict(self.conn.execute("SELECT * FROM smart_attendance_session_links").fetchone()))
        self.assertFalse(self.conn.execute('SELECT 1 FROM smart_attendance_auto_sync').fetchone())

    def test_failed_view_of_pinned_roll_does_not_discover_another_target(self):
        self.seed_round()
        self.assertEqual('matched', self.client.post(self.base + '/match', headers=self.headers, json={}).json()['binding']['state'])
        mini.list_schedules.reset_mock()
        mini.read_slot.side_effect = mini.ScheduleViewUnavailable('source_unavailable', '模拟排课读取失败')
        result = self.step(self.job('push', session_id=21))
        self.assertEqual('source_unavailable', result['problems'][0]['state'])
        mini.list_schedules.assert_not_awaited()
        mini.change_student.assert_not_awaited()
        self.assertFalse(self.conn.execute('SELECT 1 FROM smart_attendance_auto_sync').fetchone())

    def rotate_existing_schedule(self, *, with_plan=True):
        self.seed_round()
        job = self.job('push' if with_plan else 'refresh', 'before-rotation', session_id=21, student_id=1)
        if with_plan:
            self.assertEqual('running', self.step(job)['state'])
            self.assertEqual('confirmed', asyncio.run(auto.process_auto_sync(7,31))['state'])
        self.assertEqual('completed', self.step(job)['state'])
        # Created after linking: the pin is held by the observation and/or ledger.
        row = self.conn.execute('SELECT slot_json FROM smart_attendance_session_links').fetchone()
        self.conn.execute('UPDATE smart_attendance_session_links SET slot_json=?',
                          (json.dumps({**json.loads(row[0]), 'remote_checkin_id':None}),))
        self.conn.commit()
        self.original = dict(self.conn.execute('SELECT * FROM smart_attendance_session_links').fetchone())
        self.new_schedule = {**mini.list_schedules.return_value['items'][0], 'id':'replacement'}
        mini.list_schedules.return_value['items'] = [self.new_schedule]
        mini.list_schedules.reset_mock()
        mini.change_student.reset_mock()
        self.history = self.enterContext(patch.object(mini, 'read_history', AsyncMock(return_value=[dict(self.record)])))
        self.started = self.enterContext(patch.object(mini, 'start_checkin', AsyncMock()))
        self.stopped = self.enterContext(patch.object(mini, 'stop_checkin', AsyncMock()))
        self.views = []

        async def view(client, slot, source, expected=None):
            self.views.append((slot['schedule_id'],expected))
            if slot['schedule_id'] == 'schedule':
                raise mini.ScheduleViewUnavailable('source_unavailable', '模拟旧编号失效')
            return {**await self.read_slot(), 'schedule':self.new_schedule}
        mini.read_slot.side_effect = view

    def test_rotated_schedule_refresh_preserves_original_binding_and_receipts(self):
        self.rotate_existing_schedule()
        tables = ('smart_attendance_sync_runs','smart_attendance_sync_operations',
                  'smart_attendance_write_bindings','login_attendance_records')
        def facts():
            return [[dict(r) for r in self.conn.execute('SELECT * FROM '+table)] for table in tables]
        original = facts()
        self.assertEqual('completed', self.step(self.job('refresh','new-view',session_id=21))['state'])
        self.assertEqual([('schedule',None), ('replacement','remote')], self.views)
        self.assertEqual('completed', self.step(self.job('refresh','next-view',session_id=21))['state'])
        mini.list_schedules.assert_awaited_once()
        self.assertEqual(original, facts())
        for table in ('smart_attendance_session_links','smart_attendance_auto_sync'):
            slot = json.loads(self.conn.execute('SELECT slot_json FROM '+table).fetchone()[0])
            self.assertEqual(('replacement','remote',False), (slot['schedule_id'],slot['remote_checkin_id'],slot['can_create']))
        self.assertEqual(1,self.conn.execute("SELECT count(*) FROM login_attendance_audit WHERE action='school_target_reconciled'").fetchone()[0])
        self.started.assert_not_awaited()
        self.stopped.assert_not_awaited()
        mini.change_student.assert_not_awaited()

    def test_rotated_schedule_observation_alone_can_push_only_selected_student(self):
        self.rotate_existing_schedule(with_plan=False)
        job = self.job('push','one-student-only',session_id=21,student_id=1)
        self.assertEqual('running', self.step(job)['state'])
        self.assertEqual('confirmed', asyncio.run(auto.process_auto_sync(7,31))['state'])
        self.assertEqual({'confirmed':1}, self.step(job)['counts'])
        self.assertEqual([('remote','S1','CHECKED')],[c.args[1:] for c in mini.change_student.await_args_list])
        self.assertEqual('CHECKED',self.remote['S2'])
        self.started.assert_not_awaited()
        self.stopped.assert_not_awaited()

    def test_rotated_bound_schedule_pushes_one_leave_without_replaying_prior_grant(self):
        self.rotate_existing_schedule()
        before = self.conn.execute('SELECT * FROM smart_attendance_auto_sync').fetchone()
        self.remote['S1'] = 'UNCHECKED'
        self.conn.execute("UPDATE login_attendance_records SET status='PERSONAL_LEAVE', revision=revision+1 "
                          "WHERE round_id=31 AND student_id=1")
        self.conn.execute("UPDATE login_attendance_rounds SET revision=revision+1 WHERE id=31")
        self.conn.execute("UPDATE smart_attendance_auto_sync SET enabled=0,state='awaiting_push'")
        self.conn.commit()
        job = self.job('push','one-leave',session_id=21,student_id=1)
        self.assertEqual('running',self.step(job)['state'])
        self.assertEqual('confirmed',asyncio.run(auto.process_auto_sync(7,31))['state'])
        self.assertEqual({'confirmed':1},self.step(job)['counts'])
        after = self.conn.execute('SELECT * FROM smart_attendance_auto_sync').fetchone()
        self.assertEqual(before['binding_id'],after['binding_id'])
        self.assertNotEqual(before['last_run_id'],after['last_run_id'])
        self.assertEqual('confirmed',self.conn.execute("SELECT state FROM smart_attendance_sync_runs WHERE id=?",
                                                        (before['last_run_id'],)).fetchone()[0])
        self.assertEqual([('remote','S1','PERSONAL_LEAVE')],[c.args[1:] for c in mini.change_student.await_args_list])
        self.started.assert_not_awaited()
        self.stopped.assert_not_awaited()

    def test_rotated_schedule_fails_closed_on_ambiguous_or_changed_evidence(self):
        self.rotate_existing_schedule()
        record = dict(self.record)
        for case in ('missing','duplicate','scope','open','empty','changed','roster','other-observer','unknown'):
            with self.subTest(case=case):
                self.history.return_value = [record]
                self.record = dict(record)
                self.remote.pop('extra',None)
                self.conn.execute("UPDATE attendance_comparison_schedule SET observed_checkin_id='remote'")
                if case == 'missing':
                    self.history.return_value = []
                if case == 'duplicate':
                    self.history.return_value = [record, dict(record,id='other')]
                if case == 'scope':
                    self.history.return_value = [dict(record,claId='another')]
                if case == 'open':
                    self.record['isStop'] = False
                if case == 'empty':
                    self.record = None
                if case == 'changed':
                    self.record['id'] = 'new-round'
                if case == 'roster':
                    self.remote['extra'] = 'CHECKED'
                if case == 'other-observer':
                    self.conn.execute("UPDATE attendance_comparison_schedule SET observed_checkin_id='other'")
                if case == 'unknown':
                    self.conn.execute("UPDATE smart_attendance_sync_operations SET state='outcome_unknown'")
                self.conn.commit()
                result = self.step(self.job('push','blocked-'+case,session_id=21))
                self.assertEqual('alignment_changed',result['problems'][0]['state'],result)
                self.assertEqual(self.original,dict(self.conn.execute('SELECT * FROM smart_attendance_session_links').fetchone()))
        self.started.assert_not_awaited()
        mini.change_student.assert_not_awaited()

    def test_rotated_schedule_never_reauthorizes_a_concurrent_plan(self):
        self.rotate_existing_schedule()
        def changed(*args):
            self.conn.execute("UPDATE smart_attendance_auto_sync SET revision=revision+1")
            self.conn.commit()
            return [self.record]
        self.history.side_effect = changed
        job = self.step(self.job('push','changed-during-read',session_id=21))
        self.assertEqual('conflict',job['problems'][0]['state'],job)
        self.assertEqual(self.original,dict(self.conn.execute('SELECT * FROM smart_attendance_session_links').fetchone()))
        mini.change_student.assert_not_awaited()

    def test_manual_move_keeps_original_stopped_roll_through_import_and_rematch(self):
        from classroom_app.services import smart_classroom_checkin_sync_service as imports
        self.seed_round()
        self.conn.execute("""INSERT INTO class_offering_sessions(id,class_offering_id,order_index,title,session_date,
            weekday,week_index,academic_section_text,academic_course_code)
            VALUES(22,10,2,'Another lesson','2026-11-21',5,12,'2-3','E1')""")
        self.conn.commit()
        old = mini.list_schedules.return_value['items'][0]
        old.update(weeks=[11,12], xqj=6)
        self.record.update(dayOfWeek=6)
        review = self.client.post(self.base+'/match',headers=self.headers,json={}).json()
        self.assertEqual('review',review['binding']['state'])
        manual = self.client.post(self.base+'/confirm',headers=self.headers,json={
            'scope':'session','candidate_id':review['alignment']['session']['candidates'][0]['id'],
            'expected_course_revision':review['alignment']['course']['revision'],
            'expected_binding_revision':review['binding']['revision'],'idempotency_key':'own-historical-roll'})
        self.assertEqual('matched',manual.json()['binding']['state'],manual.text)
        job = self.job('push','original-saturday',session_id=21,student_id=1)
        self.assertEqual('running',self.step(job)['state'])
        self.assertEqual('confirmed',asyncio.run(auto.process_auto_sync(7,31))['state'])
        self.assertEqual('completed',self.step(job)['state'])

        monday = dict(old,id='new-monday',weeks=[11],xqj=1)
        saturday = dict(old,id='new-saturday',weeks=[12])
        mini.list_schedules.return_value['items'] = [monday,saturday]
        self.enterContext(patch.object(alignment,'_include_official_periods',
            side_effect=lambda conn,user,offering,context: context.update(academic_slot_ids={21})))
        self.enterContext(patch.object(mini,'read_history',AsyncMock(return_value=[self.record])))
        mini.change_student.reset_mock()
        competing = True
        async def view(client,slot,source,expected=None):
            if slot['schedule_id']=='schedule':
                raise mini.ScheduleViewUnavailable('source_unavailable','旧排课已失效')
            if slot['schedule_id']=='new-monday':
                return {**await self.read_slot(),'schedule':monday,'record':{'id':'other'} if competing else None}
            self.assertEqual(('new-saturday',11,6,'remote'),(slot['schedule_id'],slot['week'],slot['day_of_week'],expected))
            return {**await self.read_slot(),'schedule':saturday}
        mini.read_slot.side_effect = view
        blocked = self.step(self.job('refresh','another-roll',session_id=21))
        self.assertEqual('alignment_changed',blocked['problems'][0]['state'],blocked)
        competing = False
        result = self.step(self.job('refresh','historical-only',session_id=21))
        self.assertEqual('completed',result['state'],result)
        saved = self.conn.execute('SELECT * FROM smart_attendance_session_links WHERE session_id=21').fetchone()
        slot, source = json.loads(saved['slot_json']), json.loads(saved['source_json'])
        self.assertEqual(('new-saturday','manual','remote',False),
            (slot['schedule_id'],slot['alignment_method'],slot['historical_checkin_id'],slot['can_create']))
        self.assertEqual(1,slot['local_session_identity']['day_of_week'])
        detail = {'checkinCourse':self.record}
        self.assertEqual({'id':21},imports._historical_session(self.conn,7,10,self.record,detail))
        self.assertIsNone(imports._historical_session(self.conn,7,10,dict(self.record,claId='other'),detail))
        self.assertIsNone(imports._historical_session(self.conn,8,10,self.record,detail))
        self.assertIsNone(imports._historical_session(self.conn,7,10,self.record,
                          {'checkinCourse':dict(self.record,isStop=False)}))
        with patch.object(mini,'_post',AsyncMock(return_value={'checkinCourse':None,'isCanCheckin':True})):
            with self.assertRaises(mini.AttendanceSourceError) as refused:
                asyncio.run(read_slot(None,slot,source))
            self.assertEqual('round_replaced',refused.exception.code)
        rematch = asyncio.run(alignment.align_offering(self.user,10,session_id=21,resume_authorized=False))
        self.assertEqual('matched',rematch['binding']['state'])
        self.assertEqual(dict(saved),dict(self.conn.execute('SELECT * FROM smart_attendance_session_links WHERE session_id=21').fetchone()))
        mini.change_student.assert_not_awaited()

    def test_lost_binding_revision_during_repair_preserves_concurrent_edit(self):
        self.retired_manual_slot()
        def concurrent_edit(*args):
            self.conn.execute("UPDATE smart_attendance_session_links SET revision=revision+1,message='new choice'")
            self.conn.commit()
            return []
        self.history.side_effect = concurrent_edit
        result = self.step(self.job('push', session_id=21))
        self.assertEqual('conflict', result['problems'][0]['state'])
        self.assertEqual(('new choice', self.original['slot_json']), tuple(self.conn.execute(
            "SELECT message,slot_json FROM smart_attendance_session_links").fetchone()))
        self.assertFalse(self.conn.execute('SELECT 1 FROM smart_attendance_auto_sync').fetchone())

    def test_only_view_http_failures_signal_a_possible_retired_schedule(self):
        self.enterContext(patch.object(mini, 'REQUEST_INTERVAL', 0))
        for operation, status in [('view', 404), ('view', 410), ('view', 500), ('view', 429), ('view', 503),
                                  ('view', 403), ('viewCheckinCoursesCount', 500), ('startCheckin', 500)]:
            with self.subTest(operation=operation, status=status):
                client = AsyncMock()
                client.post.return_value = httpx.Response(status, text='private body')
                with self.assertRaises(mini.AttendanceSourceError) as raised:
                    asyncio.run(mini._post(client, operation, {}))
                self.assertEqual(operation == 'view' and status in (404, 410, 500),
                                 isinstance(raised.exception, mini.ScheduleViewUnavailable))
                self.assertNotIn('private body', str(raised.exception))
                client.post.assert_awaited_once()

    def test_stale_lesson_revision_can_be_verified_while_another_lesson_is_pushing(self):
        self.two_matched_lessons()
        self.seed_round()
        course = dict(self.conn.execute("SELECT * FROM smart_attendance_course_links").fetchone())
        first_link = dict(self.conn.execute("SELECT * FROM smart_attendance_session_links WHERE session_id=21").fetchone())
        request = self.client.post("/api/classrooms/10/login-attendance/rounds/31/external/sync", headers=self.headers,
                                   json={"idempotency_key": "unrelated-push", "expected_binding_revision": first_link["revision"]})
        self.assertEqual(202, request.status_code, request.text)
        first_link = dict(self.conn.execute("SELECT * FROM smart_attendance_session_links WHERE session_id=21").fetchone())
        stale_source = {**json.loads(course["source_json"]), "course_link_revision": 0, "remote_schedule_id": "old-pc-id"}
        self.conn.execute("UPDATE smart_attendance_session_links SET course_link_revision=0,source_json=? WHERE session_id=22",
                          (json.dumps(stale_source),))
        self.conn.commit()
        self.record = None
        with patch("classroom_app.services.attendance_school_dispatch_service.resume_for_alignment") as resume:
            result = self.step(self.job("push", student_id=2, session_id=22))
            resume.assert_not_called()
        problem = result["problems"][0]
        self.assertEqual(("school_missing", 22, "Second lesson", "2026-11-16"),
                         tuple(problem[k] for k in ("state", "session_id", "session_title", "session_date")))
        self.assertTrue(problem["requires_full_roster"])
        self.assertEqual({"school_missing": 1}, result["counts"])
        self.assertEqual(course, dict(self.conn.execute("SELECT * FROM smart_attendance_course_links").fetchone()))
        self.assertEqual(first_link, dict(self.conn.execute("SELECT * FROM smart_attendance_session_links WHERE session_id=21").fetchone()))
        refreshed = self.conn.execute("SELECT source_json,course_link_revision FROM smart_attendance_session_links WHERE session_id=22").fetchone()
        self.assertEqual((course["source_json"], course["revision"]), tuple(refreshed))
        self.assertGreaterEqual(self.groups.await_count, 2)
        mini.change_student.assert_not_awaited()
        with self.assertRaises(jobs.HTTPException):
            asyncio.run(alignment.align_offering(self.user, 10))
        with self.assertRaises(jobs.HTTPException):
            asyncio.run(alignment.align_offering(self.user, 10, session_id=21))

    def test_single_lesson_match_that_changes_course_keeps_offering_wide_write_fence(self):
        self.two_matched_lessons()
        self.seed_round()
        first_link = self.conn.execute("SELECT revision FROM smart_attendance_session_links WHERE session_id=21").fetchone()
        queued = self.client.post("/api/classrooms/10/login-attendance/rounds/31/external/sync", headers=self.headers,
                                  json={"idempotency_key": "in-flight", "expected_binding_revision": first_link["revision"]})
        self.assertEqual(202, queued.status_code, queued.text)
        old_course = dict(self.conn.execute("SELECT * FROM smart_attendance_course_links").fetchone())
        self.remote.update({f"EXTRA{i}": "CHECKED" for i in range(5)})
        with self.assertRaises(jobs.HTTPException) as error:
            asyncio.run(alignment.align_offering(self.user, 10, session_id=22))
        self.assertEqual("alignment_busy", error.exception.detail["code"])
        self.assertEqual(old_course, dict(self.conn.execute("SELECT * FROM smart_attendance_course_links").fetchone()))

    def test_lease_held_worker_unknown_is_polled_then_reads_back_once(self):
        self.seed_round()
        job = self.job("push", student_id=1, session_id=21)
        self.assertEqual("running", self.step(job)["state"])
        def lost_response(_client, _checkin, number, desired):
            self.remote[number] = desired
            raise TimeoutError()
        mini.change_student.side_effect = lost_response
        self.assertEqual("outcome_unknown", asyncio.run(auto.process_auto_sync(7, 31))["state"])
        worker = jobs.schedule_task(self.conn, task_kind=auto.TASK_KIND, run_at=jobs.datetime.now(),
                                    payload={}, dedupe_key="smart-auto:31:99")
        self.conn.execute("UPDATE scheduled_tasks SET status='running' WHERE id=?", (worker,))
        self.conn.commit()
        with patch.object(calendar, "readback", AsyncMock(side_effect=AssertionError("overlapping recovery"))):
            progress = self.step(job)
            self.assertEqual(("running", 0, {"waiting_readback": 1}), (progress["state"], progress["done"], progress["counts"]))
        self.conn.execute("UPDATE scheduled_tasks SET status='done' WHERE id=?", (worker,))
        self.conn.commit()
        self.assertEqual({"confirmed": 1}, self.step(job)["counts"])
        self.assertEqual(1, mini.change_student.await_count)

    def test_refresh_without_local_round_and_failed_refresh_preserves_snapshot(self):
        job = self.job("refresh", session_id=21)
        self.assertEqual(job, self.job("refresh", "duplicate-key", session_id=21))
        self.assertEqual(409, self.submit("pull", "other-key", session_id=21).status_code)
        self.assertEqual(job, self.client.get(self.url + "/active").json()["job"]["job_id"])
        self.assertEqual("completed", self.step(job)["state"])
        self.assertFalse(self.conn.execute("SELECT 1 FROM login_attendance_rounds").fetchone())
        self.assertEqual(2, self.conn.execute("SELECT COUNT(*) FROM smart_classroom_checkin_students").fetchone()[0])
        self.assertEqual((None, "ABSENT"), tuple(self.read_person(1)[k] for k in ("local_status", "online_status")))
        mini.read_slot.side_effect = TimeoutError()
        failed = self.step(self.job("pull", "newer-key", session_id=21, student_id=2))
        self.assertEqual(("failed", 1), (failed["state"], failed["done"]))
        self.assertFalse(self.conn.execute("SELECT 1 FROM login_attendance_rounds").fetchone())
        self.assertEqual(2, self.conn.execute("SELECT COUNT(*) FROM smart_classroom_checkin_students").fetchone()[0])
        self.assertIsNone(self.client.get(self.url + "/active").json()["job"])

    def test_mixed_semester_refresh_keeps_counts_and_links_empty_school_lesson(self):
        self.two_matched_lessons()
        job = self.job("refresh", student_id=1)
        self.assertEqual({"confirmed": 1}, self.step(job)["counts"])
        self.record = None
        final = self.step(job)
        self.assertEqual(("completed", 2, 2), (final["state"], final["done"], final["total"]))
        self.assertEqual({"confirmed": 1, "school_missing": 1}, final["counts"])
        self.assertEqual({"completed": 2}, final["lesson_counts"])
        self.assertEqual([("school_missing", 22, True)],
                         [(p["state"], p["session_id"], p["notice"]) for p in final["problems"]])

    def test_first_read_only_alignment_does_not_link_or_dispatch_other_lessons(self):
        self.two_matched_lessons()
        self.conn.execute("DELETE FROM smart_attendance_session_links")
        self.conn.execute("DELETE FROM smart_attendance_course_links")
        self.conn.commit()
        with patch("classroom_app.services.attendance_school_dispatch_service.resume_for_alignment") as resume:
            self.assertEqual("completed", self.step(self.job("refresh", session_id=21))["state"])
            resume.assert_not_called()
        self.assertEqual([21], [r[0] for r in self.conn.execute("SELECT session_id FROM smart_attendance_session_links")])

    def test_unknown_write_with_repeated_read_timeout_is_bounded_and_never_resent(self):
        self.seed_round()
        job = self.job("push", student_id=1, session_id=21)
        self.assertEqual("running", self.step(job)["state"])
        mini.change_student.side_effect = TimeoutError()
        self.assertEqual("outcome_unknown", asyncio.run(auto.process_auto_sync(7, 31))["state"])
        with patch.object(calendar, "readback", AsyncMock(side_effect=TimeoutError())) as read:
            result = self.step(job)
            self.assertEqual(2, read.await_count)
        self.assertEqual("outcome_unknown", result["problems"][0]["state"])
        self.assertEqual({"outcome_unknown": 1}, result["counts"])
        self.assertEqual(1, mini.change_student.await_count)

    def test_orphaned_authorization_is_rearmed_once_then_released_for_a_new_request(self):
        self.seed_round()
        job = self.job("push", student_id=1, session_id=21)
        self.assertEqual("running", self.step(job)["state"])
        auto.schedule_due_auto_sync.reset_mock()
        self.assertEqual("running", self.step(job)["state"])
        auto.schedule_due_auto_sync.assert_called_once()
        final = self.step(job)
        self.assertEqual("interrupted", final["problems"][0]["state"])
        self.assertEqual({"blocked": 1}, final["counts"])
        self.assertEqual((0, "failed"), tuple(self.conn.execute("SELECT enabled,state FROM smart_attendance_auto_sync").fetchone()))
        self.assertEqual("running", self.step(self.job("push", "fresh-action", student_id=1, session_id=21))["state"])
        mini.change_student.assert_not_awaited()

    def test_bulk_comparison_cannot_replace_course_if_representative_changed_again(self):
        self.two_matched_lessons()
        saved = dict(self.conn.execute("SELECT * FROM smart_attendance_course_links").fetchone())
        self.conn.execute("UPDATE smart_attendance_session_links SET course_link_revision=0 WHERE session_id=22")
        self.conn.commit()
        self.groups.return_value[0]["id"] = "new-pc-row"
        failed = self.step(self.job("refresh", session_id=22))
        self.assertEqual("alignment_required", failed["problems"][0]["state"])
        self.assertEqual(saved, dict(self.conn.execute("SELECT * FROM smart_attendance_course_links").fetchone()))

    def test_pull_overrides_newer_local_for_one_student_only(self):
        self.seed_round()
        self.conn.execute("UPDATE login_attendance_records SET decided_at_ms=2300000000000")
        self.conn.commit()
        result = self.step(self.job("pull", student_id=1, session_id=21))
        self.assertEqual("completed", result["state"], result)
        self.assertEqual([("ABSENT", 0), ("ABSENT", 1)], [tuple(r) for r in self.conn.execute(
            "SELECT status,manual_confirmed FROM login_attendance_records ORDER BY student_id")])
        mini.change_student.assert_not_awaited()

    def test_push_resumes_through_pinned_worker_and_preserves_other_students(self):
        self.seed_round()
        self.remote["S2"] = "SICK_LEAVE"
        mini.change_student.side_effect = lambda _, rid, number, state: self.remote.update({number: state})
        job = self.job("push", student_id=2)
        first = self.step(job)
        self.assertEqual(("running", 0), (first["state"], first["done"]), first)
        self.assertEqual("confirmed", asyncio.run(auto.process_auto_sync(7, 31))["state"])
        self.assertEqual({"S1": "UNCHECKED", "S2": "UNCHECKED"}, self.remote)
        self.assertEqual("completed", self.step(job)["state"])
        target = self.read_person(2)
        self.assertEqual(("ABSENT", "ABSENT", False), (target["local_status"], target["online_status"], target["different"]))
        lesson = self.client.get("/api/classrooms/10/login-attendance/comparison/sessions/21")
        self.assertEqual(200, lesson.status_code, lesson.text)
        self.assertEqual(["ABSENT", "ABSENT"], [r["online_status"] for r in lesson.json()["rows"]])
        self.assertEqual(1, mini.change_student.await_count)
        self.assertEqual(1, self.conn.execute("SELECT COUNT(*) FROM smart_attendance_sync_operations").fetchone()[0])
        self.assertEqual(job, self.job("push", student_id=2))
        self.assertEqual(409, self.submit("pull", student_id=2).status_code)

    def test_scope_authorization_and_failed_school_alignment(self):
        self.assertEqual(404, self.submit("refresh", session_id=99).status_code)
        self.assertEqual(404, self.submit("refresh", student_id=99).status_code)
        job = self.job("refresh", session_id=21)
        self.user = {"role": "teacher", "id": 8}
        self.assertEqual(403, self.client.get(f"{self.url}/{job}").status_code)
        self.assertEqual(403, self.submit("refresh", session_id=21).status_code)
        self.user = {"role": "teacher", "id": 7}
        self.access = None
        failed = self.step(job)
        self.assertEqual("failed", failed["state"])
        self.assertEqual("alignment_required", failed["problems"][0]["state"])
        self.assertEqual(0, self.conn.execute("SELECT COUNT(*) FROM login_attendance_rounds").fetchone()[0])

    def test_semester_refresh_resumes_at_next_lesson_after_partial_source_failure(self):
        self.conn.execute("""INSERT INTO class_offering_sessions(id,class_offering_id,order_index,title,session_date,
            weekday,week_index,academic_section_text,academic_course_code)
            VALUES(22,10,2,'Second','2026-11-09',0,11,'4-5','E1')""")
        self.conn.commit()
        mini.list_schedules.return_value["items"].append({"id": "second", "courseCode": "E1", "sections": "4-5",
                                                         "xqj": 1, "weeks": [11]})
        job = self.job("refresh")
        first = self.step(job)
        self.assertEqual(("running", 1, 2, 22), (first["state"], first["done"], first["total"], first["current_session_id"]))
        mini.read_slot.side_effect = TimeoutError()
        final = self.step(job)
        self.assertEqual(("partial", 2, 22), (final["state"], final["done"], final["problems"][0]["session_id"]))
        self.assertEqual([21], [r[0] for r in self.conn.execute("SELECT session_id FROM smart_classroom_checkin_sessions")])
        mini.change_student.assert_not_awaited()

    def test_verified_empty_slot_removes_superseded_cache_without_changing_local(self):
        self.seed_round()
        self.assertEqual("completed", self.step(self.job("refresh", session_id=21))["state"])
        self.conn.execute("UPDATE attendance_comparison_schedule SET next_check_ms=123456789 WHERE session_id=21")
        self.conn.commit()
        self.record = None
        self.assertEqual("completed", self.step(self.job("refresh", "second-key", session_id=21))["state"])
        self.assertEqual("matched", self.conn.execute("SELECT match_status FROM smart_classroom_checkin_sessions").fetchone()[0])
        self.assertEqual((123456789, None), tuple(self.conn.execute(
            "SELECT next_check_ms,observed_checkin_id FROM attendance_comparison_schedule WHERE session_id=21").fetchone()))
        self.assertIsNone(self.read_person(1)["online_status"])
        self.assertEqual(["PRESENT", "ABSENT"], [r[0] for r in self.conn.execute(
            "SELECT status FROM login_attendance_records ORDER BY student_id")])

    def test_refresh_of_same_school_round_wakes_pending_local_review(self):
        self.seed_round()
        self.step(self.job("refresh", session_id=21))
        self.conn.execute("""UPDATE login_attendance_records SET status='PENDING',manual_confirmed=0
            WHERE round_id=31 AND student_id=1""")
        self.conn.execute("UPDATE attendance_comparison_schedule SET next_check_ms=123456789 WHERE session_id=21")
        self.conn.commit()
        result = self.step(self.job("refresh", "recheck-pending", session_id=21))
        self.assertEqual("completed", result["state"])
        self.assertEqual(0, self.conn.execute(
            "SELECT next_check_ms FROM attendance_comparison_schedule WHERE session_id=21").fetchone()[0])
        mini.change_student.assert_not_awaited()

    def test_running_school_absence_does_not_replace_confirmed_local_attendance(self):
        self.seed_round()
        self.record["isStop"] = False
        result = self.step(self.job("pull", student_id=1, session_id=21))
        self.assertEqual("partial", result["state"])
        self.assertEqual(("PRESENT", 1), tuple(self.conn.execute(
            "SELECT status,manual_confirmed FROM login_attendance_records WHERE student_id=1").fetchone()))
        mini.change_student.assert_not_awaited()

    def test_lost_school_acknowledgement_is_read_back_before_a_new_push(self):
        self.seed_round()
        job = self.job("push", session_id=21, student_id=1)
        self.assertEqual("running", self.step(job)["state"])

        def accepted_without_reply(_client, _checkin, number, desired):
            self.remote[number] = desired
            raise TimeoutError()

        mini.change_student.side_effect = accepted_without_reply
        self.assertEqual("outcome_unknown", asyncio.run(auto.process_auto_sync(7, 31))["state"])
        result = self.step(job)
        self.assertEqual(("completed", {"confirmed": 1}), (result["state"], result["counts"]))
        replay = self.step(self.job("push", "recover-key", session_id=21, student_id=1))
        self.assertEqual("completed", replay["state"], replay)
        self.assertEqual(1, mini.change_student.await_count)

    def test_person_pull_without_register_never_confirms_other_students(self):
        result = self.step(self.job("pull", session_id=21, student_id=2))
        self.assertEqual("completed", result["state"], result)
        other, target = self.read_person(1), self.read_person(2)
        self.assertEqual(("PRESENT", "PRESENT"), (target["local_status"], target["online_status"]))
        self.assertEqual(("PENDING", "ABSENT"), (other["local_status"], other["online_status"]))
        self.assertEqual(("PENDING", 0, None), tuple(self.conn.execute("""SELECT status,manual_confirmed,decided_at_ms
            FROM login_attendance_records WHERE student_id=1""").fetchone()))
        self.assertFalse(self.conn.execute("SELECT 1 FROM login_attendance_records WHERE student_id=1 AND school_decision_json<>'' AND school_decision_json<>'{}'").fetchone())
        mini.change_student.assert_not_awaited()

    def test_first_person_pull_preserves_classmate_leave_without_scheduling_school_writes(self):
        self.conn.execute("""INSERT INTO attendance_leaves(actor_role,actor_id,request_key,fingerprint,student_id,
            student_name,student_number,class_name,leave_type,reason,starts_at_ms,ends_at_ms,
            scope_offering_id,scope_session_id,evidence_json,created_at_ms)
            VALUES('teacher',7,'leave-key','leave',1,'One','S1','Class','SICK_LEAVE','synthetic',?,?,10,21,'{}',1)""",
            (local.rules.to_ms("2026-11-09T00:00"), local.rules.to_ms("2026-11-10T00:00")))
        self.conn.commit()
        schedule = self.enterContext(patch.object(local, "schedule_published_decisions"))
        result = self.step(self.job("pull", session_id=21, student_id=2))
        self.assertEqual("completed", result["state"], result)
        self.assertEqual("SICK_LEAVE", self.read_person(1)["local_status"])
        self.assertEqual("PRESENT", self.read_person(2)["local_status"])
        schedule.assert_not_called()
        mini.change_student.assert_not_awaited()

    def test_person_restore_replaces_imported_value_using_local_evidence_while_offline(self):
        from classroom_app.db.schema_behavior_collection_health import ensure_behavior_collection_health_schema
        from classroom_app.db.schema_behavior_inbox import ensure_behavior_inbox_schema
        from classroom_app.services.login_attendance_access_service import record_access

        self.assertEqual("completed", self.step(self.job("pull", session_id=21, student_id=1))["state"])
        ensure_behavior_inbox_schema(self.conn, engine="sqlite")
        ensure_behavior_collection_health_schema(self.conn, engine="sqlite")
        record_access(self.conn, student_id=1, ip_address="10.1.1.8", source="authenticated_request",
                      class_offering_hint=10, action_kind="operation", observed_at_ms=local.rules.to_ms("2026-11-09T08:40"))
        self.conn.commit()
        self.access = None
        mini.read_slot.reset_mock()
        result = self.step(self.job("restore", "restore-key", session_id=21, student_id=1))
        self.assertEqual("completed", result["state"], result)
        person = self.read_person(1)
        self.assertEqual(("PRESENT", "ABSENT", True), (person["local_status"], person["online_status"], person["different"]))
        self.assertEqual("PENDING", self.read_person(2)["local_status"])
        mini.read_slot.assert_not_awaited()
        mini.change_student.assert_not_awaited()

    def test_verified_new_school_roll_updates_empty_slot_pointer_and_comparison(self):
        template, self.record = self.record, None
        self.conn.executemany("""INSERT INTO students(id,student_id_number,name,class_id,enrollment_status)
            VALUES(?,?,?,1,'active')""", [(3, "S3", "Three"), (4, "S4", "Four")])
        self.remote.update(S3="UNCHECKED", S4="UNCHECKED")
        self.seed_round()
        self.conn.executemany("""INSERT INTO login_attendance_records(round_id,student_id,student_number,name,
            status,manual_confirmed,decided_at_ms,updated_at_ms) VALUES(31,?,?,?, ?,1,2,2)""",
            [(3, "S3", "Three", "SICK_LEAVE"), (4, "S4", "Four", "LATE")])
        self.conn.commit()

        def start(*args):
            self.record = {**template, "id": "created", "isStop": False}
            self.remote = {"S1": "UNCHECKED", "S2": "CHECKED", "S3": "UNCHECKED", "S4": "UNCHECKED"}
            return self.record

        self.enterContext(patch.object(mini, "read_history", AsyncMock(side_effect=lambda *_: [self.record.copy()] if self.record else [])))
        started = self.enterContext(patch.object(mini, "start_checkin", AsyncMock(side_effect=start)))
        stopped = self.enterContext(patch.object(mini, "stop_checkin", AsyncMock(side_effect=lambda *_: self.record.update(isStop=True))))
        mini.change_student.side_effect = lambda _client, _checkin, no, status: self.remote.update({no: status})
        location = {"latitude": 1.25, "longitude": 2.8, "captured_at_ms": int(time.time() * 1000)}
        job = self.job("push", session_id=21, location=location)
        self.assertEqual("running", self.step(job)["state"])
        self.assertIsNone(self.read_person(1)["online_status"])
        self.assertEqual("confirmed", asyncio.run(auto.process_auto_sync(7, 31))["state"])
        self.assertEqual("completed", self.step(job)["state"])
        self.assertEqual("created", self.conn.execute("SELECT observed_checkin_id FROM attendance_comparison_schedule").fetchone()[0])
        self.assertEqual("PRESENT", self.read_person(1)["online_status"])
        started.assert_awaited_once()
        stopped.assert_awaited_once()
        self.assertEqual({"S1": "CHECKED", "S2": "UNCHECKED", "S3": "SICK_LEAVE", "S4": "LATE_OR_EARLY"}, self.remote)
        self.assertEqual(4, mini.change_student.await_count)

    def test_person_push_on_active_school_roll_changes_only_that_person_without_stopping(self):
        self.seed_round()
        self.record["isStop"] = False
        start = self.enterContext(patch.object(mini, "start_checkin", AsyncMock()))
        stop = self.enterContext(patch.object(mini, "stop_checkin", AsyncMock()))
        job = self.job("push", session_id=21, student_id=1)
        self.assertEqual("running", self.step(job)["state"])
        self.assertEqual("confirmed", asyncio.run(auto.process_auto_sync(7, 31))["state"])
        self.assertEqual("completed", self.step(job)["state"])
        self.assertFalse(self.record["isStop"])
        self.assertEqual(("S1", "CHECKED"), mini.change_student.await_args.args[2:])
        self.assertEqual(1, mini.change_student.await_count)
        self.assertEqual("PRESENT", self.read_person(1)["online_status"])
        self.assertEqual({"S1": "CHECKED", "S2": "CHECKED"}, self.remote)
        start.assert_not_awaited()
        stop.assert_not_awaited()

    def test_person_and_term_scopes_cannot_create_even_when_location_was_provided(self):
        self.record = None
        start = self.enterContext(patch.object(mini, "start_checkin", AsyncMock()))
        location = {"latitude": 1.25, "longitude": 2.8, "captured_at_ms": int(time.time() * 1000)}
        for key, scope in (("individual-key", {"student_id": 1, "session_id": 21}), ("semester-key", {})):
            result = self.step(self.job("push", key, **scope, location=location))
            self.assertEqual("school_missing", result["problems"][0]["state"], result)
            self.assertEqual(21, result["problems"][0]["session_id"])
        start.assert_not_awaited()
        self.assertFalse(self.conn.execute("SELECT 1 FROM smart_attendance_auto_sync").fetchone())

    def test_independent_school_roll_started_after_creation_authorization_stays_untouched(self):
        template, self.record = self.record, None
        self.seed_round()
        start = self.enterContext(patch.object(mini, "start_checkin", AsyncMock()))
        stop = self.enterContext(patch.object(mini, "stop_checkin", AsyncMock()))
        location = {"latitude": 1.25, "longitude": 2.8, "captured_at_ms": int(time.time() * 1000)}
        job = self.job("push", session_id=21, location=location)
        self.assertEqual("running", self.step(job)["state"])
        self.record = {**template, "id": "started-by-another-teacher", "isStop": False}
        self.assertEqual("conflict", asyncio.run(auto.process_auto_sync(7, 31))["state"])
        self.assertEqual("conflict", self.step(job)["problems"][0]["state"])
        start.assert_not_awaited()
        stop.assert_not_awaited()
        mini.change_student.assert_not_awaited()

    def test_whole_historical_lesson_can_prepare_missing_local_register_then_continue_creation(self):
        from classroom_app.db.schema_behavior_collection_health import ensure_behavior_collection_health_schema
        from classroom_app.db.schema_behavior_inbox import ensure_behavior_inbox_schema
        from classroom_app.services.login_attendance_access_service import record_access

        ensure_behavior_inbox_schema(self.conn, engine="sqlite")
        ensure_behavior_collection_health_schema(self.conn, engine="sqlite")
        record_access(self.conn, student_id=1, ip_address="10.1.1.8", source="authenticated_request",
                      class_offering_hint=10, action_kind="operation", observed_at_ms=local.rules.to_ms("2026-11-09T08:40"))
        self.conn.commit()
        self.record = None
        first = self.step(self.job("push", session_id=21))
        self.assertEqual({"unconfirmed": 1}, first["counts"], first)
        self.assertEqual(["PRESENT", "PENDING"], [r[0] for r in self.conn.execute(
            "SELECT status FROM login_attendance_records ORDER BY student_id")])
        self.assertFalse(self.conn.execute("SELECT 1 FROM smart_attendance_workflow_requests").fetchone())
        from classroom_app.services.attendance_comparison_local import manual_local
        revision = self.conn.execute("SELECT revision FROM login_attendance_records WHERE student_id=2").fetchone()[0]
        manual_local(self.conn, 10, 21, self.user, changes=[{"student_id":2,"status":"ABSENT","revision":revision}])
        self.conn.commit()
        located = self.step(self.job("push", "confirmed-roster", session_id=21))
        self.assertEqual("location_required", located["problems"][0]["state"], located)
        location = {"latitude": 1.25, "longitude": 2.8, "captured_at_ms": int(time.time() * 1000)}
        second = self.step(self.job("push", "located-key", session_id=21, location=location))
        self.assertEqual("running", second["state"], second)
        self.assertEqual(1, self.conn.execute("SELECT COUNT(*) FROM smart_attendance_workflow_requests").fetchone()[0])

    def test_each_batch_publishes_verified_school_rows_before_group_job_finishes(self):
        self.seed_round()
        self.enterContext(patch.object(auto, "BATCH_SIZE", 1))
        mini.change_student.side_effect = lambda _client, _checkin, no, status: self.remote.update({no: status})
        job = self.job("push", session_id=21)
        self.assertEqual("running", self.step(job)["state"])
        self.assertEqual("running", asyncio.run(auto.process_auto_sync(7, 31))["state"])
        self.assertEqual("PRESENT", self.read_person(1)["online_status"])
        self.assertEqual("PRESENT", self.read_person(2)["online_status"])
        self.assertEqual("confirmed", asyncio.run(auto.process_auto_sync(7, 31))["state"])
        self.assertEqual("ABSENT", self.read_person(2)["online_status"])
        self.assertEqual("completed", self.step(job)["state"])

    def test_mid_batch_disconnect_keeps_last_verified_rows_on_right(self):
        self.seed_round()

        def send(_client, _checkin, number, desired):
            if number == "S2":
                raise TimeoutError()
            self.remote[number] = desired

        mini.change_student.side_effect = send
        self.assertEqual("running", self.step(self.job("push", session_id=21))["state"])
        self.assertEqual("outcome_unknown", asyncio.run(auto.process_auto_sync(7, 31))["state"])
        self.assertEqual("PRESENT", self.read_person(1)["online_status"])
        self.assertEqual("PRESENT", self.read_person(2)["online_status"])
        self.assertEqual(2, mini.change_student.await_count)

    def test_future_lesson_with_old_published_register_cannot_create_before_or_after_enqueue(self):
        self.record = None
        self.seed_round()
        clock = self.enterContext(patch.object(local, "now_ms", return_value=local.rules.to_ms("2026-11-09T06:00")))
        start = self.enterContext(patch.object(mini, "start_checkin", AsyncMock()))
        self.enterContext(patch.object(mini, "read_history", AsyncMock(return_value=[])))
        location = {"latitude": 1.25, "longitude": 2.8, "captured_at_ms": int(time.time() * 1000)}
        early = self.step(self.job("push", "future-lesson-key", session_id=21, location=location))
        self.assertEqual("blocked", early["problems"][0]["state"], early)
        self.assertFalse(self.conn.execute("SELECT 1 FROM smart_attendance_workflow_requests").fetchone())
        clock.return_value = local.rules.to_ms("2026-11-09T10:00")
        job = self.job("push", "queued-lesson-key", session_id=21, location=location)
        self.assertEqual("running", self.step(job)["state"])
        # A timetable edit can change only its explicit start time while the
        # ordinary date, week, period IDs, local round and school slot agree.
        self.conn.execute("UPDATE class_offering_sessions SET academic_time_text='15:00-16:30' WHERE id=21")
        self.conn.commit()
        self.assertEqual("conflict", asyncio.run(auto.process_auto_sync(7, 31))["state"])
        self.assertEqual("conflict", self.step(job)["problems"][0]["state"])
        start.assert_not_awaited()

    def test_filtered_session_ids_scope_only_processes_selected_sessions(self):
        self.two_matched_lessons()
        mini.read_slot.reset_mock()
        job = self.job("refresh", "filtered-sessions", student_id=1, session_ids=[21])
        first = self.client.get(f"{self.url}/{job}").json()
        self.assertEqual(([21], 1), (first["session_ids"], first["total"]))
        done = self.step(job)
        self.assertEqual(("completed", 1, 1, {"confirmed": 1}), (done["state"], done["done"], done["total"], done["counts"]))
        self.assertEqual(1, mini.read_slot.await_count)
        self.assertEqual([21], [r[0] for r in self.conn.execute("SELECT session_id FROM smart_classroom_checkin_sessions")])
        # Unselected session 22 must remain untouched
        rows = {r["session_id"]: r for r in self.client.get("/api/classrooms/10/login-attendance/comparison/students/1").json()["rows"]}
        self.assertEqual("ABSENT", rows[21]["online_status"])
        self.assertIsNone(rows[22]["online_status"])

    def test_filtered_student_ids_scope_only_updates_selected_students_and_blocks_create(self):
        self.conn.execute("""INSERT INTO students(id,student_id_number,name,class_id,enrollment_status)
            VALUES(3,'S3','Three',1,'active')""")
        self.remote["S3"] = "UNCHECKED"
        self.seed_round()
        self.conn.execute("""INSERT INTO login_attendance_records(round_id,student_id,student_number,name,
            status,manual_confirmed,decided_at_ms,updated_at_ms) VALUES(31,3,'S3','Three','PRESENT',1,2,2)""")
        self.conn.commit()
        mini.change_student.side_effect = lambda _client, _checkin, no, status: self.remote.update({no: status})
        # Push only filtered subset [1, 3]; student 2 must stay untouched on school side
        job = self.job("push", "filtered-push", session_id=21, student_ids=[3, 1, 1])
        self.assertEqual([1, 3], self.client.get(f"{self.url}/{job}").json()["student_ids"])
        self.assertEqual("running", self.step(job)["state"])
        self.assertEqual("confirmed", asyncio.run(auto.process_auto_sync(7, 31))["state"])
        self.assertEqual(("completed", {"confirmed": 2}), tuple(self.step(job)[k] for k in ("state", "counts")))
        self.assertEqual({"S1": "CHECKED", "S2": "CHECKED", "S3": "CHECKED"}, self.remote)
        self.assertEqual({"S1", "S3"}, {call.args[2] for call in mini.change_student.await_args_list})
        # Pull only filtered student [2]; students 1 and 3 remain untouched
        self.remote["S1"] = "UNCHECKED"
        pull = self.step(self.job("pull", "filtered-pull", session_id=21, student_ids=[2]))
        self.assertEqual(("completed", {"confirmed": 1}), (pull["state"], pull["counts"]))
        statuses = {r["student_id"]: r["status"] for r in self.conn.execute("SELECT student_id,status FROM login_attendance_records")}
        self.assertEqual({1: "PRESENT", 2: "PRESENT", 3: "PRESENT"}, statuses)
        # Filtered student subset push must never create a new school roll even with location
        self.record = None
        start = self.enterContext(patch.object(mini, "start_checkin", AsyncMock()))
        location = {"latitude": 1.25, "longitude": 2.8, "captured_at_ms": int(time.time() * 1000)}
        blocked = self.step(self.job("push", "filtered-no-create", session_id=21, student_ids=[1, 3], location=location))
        self.assertEqual("school_missing", blocked["problems"][0]["state"], blocked)
        start.assert_not_awaited()

    def test_filtered_scope_validation_and_idempotency(self):
        self.two_matched_lessons()
        self.assertEqual(422, self.submit("refresh", "both-sessions", session_id=21, session_ids=[21]).status_code)
        self.assertEqual(422, self.submit("refresh", "both-students", student_id=1, student_ids=[1]).status_code)
        self.assertEqual(404, self.submit("refresh", "bad-session", student_id=1, session_ids=[21, 999]).status_code)
        self.assertEqual(404, self.submit("refresh", "bad-student", session_id=21, student_ids=[1, 999]).status_code)
        first = self.job("refresh", "idempotent-filtered", student_id=1, session_ids=[21])
        self.assertEqual(first, self.job("refresh", "idempotent-filtered", student_id=1, session_ids=[21, 21]))
        self.assertEqual(409, self.submit("refresh", "idempotent-filtered", student_id=1, session_ids=[22]).status_code)
