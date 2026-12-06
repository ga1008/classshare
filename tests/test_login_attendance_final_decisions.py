"""Server-window settlement, dispute review and automatic outbox scope."""
from unittest import TestCase

import test_login_attendance_service as fixtures
from classroom_app.services import attendance_school_dispatch_service as dispatch
from classroom_app.services import login_attendance_service as local
from classroom_app.services import smart_classroom_write_service as school
from classroom_app.services.login_attendance_access_service import record_access


class FinalDecisionTests(TestCase):
    def setUp(self):
        fixtures.LoginAttendanceServiceTests.setUp(self)

    def test_heartbeat_alone_and_duplicate_page_telemetry_are_sparse(self):
        facts = {'login':{'successful_count':1}, 'learning':{'measured_seconds':300},
                 'collection':{'status':'measured','pending_batch_count':0,'quarantined_batch_count':0},
                 'classroom_access':{'operation_record_count':0,'first_at':'present','authenticated_batch_count':12,
                                     'action_counts':{'page_enter':1,'page_view':1,'presence_heartbeat':12}}}
        net = {'observation_count':6, 'matching_count':6, 'matching_first_ms':0,'matching_last_ms':300_000}
        self.assertEqual(('ABSENT','sparse_activity',True), local.rules.final_decision(facts, net, reference_networks=['192.0.2.0/24']))
        facts['classroom_access']['action_counts']['page_view'] = 2
        self.assertEqual(('PRESENT','sustained_class_activity',False), local.rules.final_decision(facts, net, reference_networks=['192.0.2.0/24']))

    def test_network_duration_activity_leave_and_replay_after_resolution(self):
        rnd = fixtures.LoginAttendanceServiceTests.create(self, teacher_network='192.0.2.0/24')
        start = rnd['window_start_ms']
        for sid, ip, duration, operations in ((1,'192.0.2.1',60,2), (2,'198.51.100.2',90,3),
                (3,'192.0.2.3',59,2), (4,'192.0.2.4',90,1)):
            for stamp in (start, start+duration*1000):
                record_access(self.conn, student_id=sid, ip_address=ip, source='authenticated_request', observed_at_ms=stamp)
            for index in range(operations):
                time = local.rules.display_time(start+1000*index).replace('+08:00', '')
                self.conn.execute("INSERT INTO classroom_behavior_events(class_offering_id,user_pk,user_role,action_type,created_at) VALUES(10,?,'student','assignment_submit',?)",
                                  (sid, time))
        self.conn.commit()
        final = fixtures.LoginAttendanceServiceTests.evaluate(self,rnd,True)
        self.assertEqual([2,3,4], [r['student_id'] for r in final['records'][:3]])
        by_id = {r['student_id']:r for r in final['records']}
        self.assertEqual(['PRESENT','ABSENT','ABSENT','ABSENT','ABSENT','EXEMPT'],
                         [by_id[i]['status'] for i in range(1,7)])
        self.assertEqual(['network_unconfirmed','brief_activity','sparse_activity'],
                         [by_id[i]['evidence']['reason_code'] for i in (2,3,4)])
        self.assertFalse(by_id[5]['disputed'])
        context = local.load_attendance_sync_context(self.conn,self.user,rnd['id'])
        self.assertEqual(set(), dispatch.target_ids(context, {}))
        self.assertEqual([None,None,None,'UNCHECKED'], [t['target_status'] for t in school._targets(context)[1:]])
        local.change_records(self.conn, rnd['id'], self.user, {'records':[
            {'student_id':3,'revision':by_id[3]['revision'],'status':'SICK_LEAVE'}], 'reason':'已核验请假'})
        context = local.load_attendance_sync_context(self.conn,self.user,rnd['id'])
        self.assertEqual({3}, dispatch.target_ids(context, {}))
        changes = [{'student_id':sid,'revision':by_id[sid]['revision'],'status':'PRESENT'} for sid in (2,4)]
        applied = local.change_records(self.conn,rnd['id'],self.user,{'records':changes, 'reason':'教师现场核实'})
        self.assertEqual(0,applied['round']['summary']['disputed'])
        self.assertEqual(4,applied['round']['summary']['expected'])
        self.assertEqual(1,applied['round']['summary']['leave'])
        repeated = local.change_records(self.conn,rnd['id'],self.user,{'records':changes, 'reason':'重复请求'})
        self.assertTrue(all(r['result']=='conflict' for r in repeated['results']))
        final = fixtures.LoginAttendanceServiceTests.evaluate(self,rnd,True)
        self.assertEqual(0,final['summary']['disputed'])
        context = local.load_attendance_sync_context(self.conn,self.user,rnd['id'])
        self.assertIsNone(dispatch.target_ids(context, {}))
        self.assertEqual(['CHECKED','CHECKED','SICK_LEAVE','CHECKED','UNCHECKED'],
                         [t['target_status'] for t in school._targets(context)])
        self.assertEqual(3,self.conn.execute("SELECT COUNT(*) FROM scheduled_tasks WHERE task_kind=?",
                                            (dispatch.TASK_KIND,)).fetchone()[0])
