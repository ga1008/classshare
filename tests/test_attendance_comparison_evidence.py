"""Independent leave decisions and corroboration from synthetic school archives."""
import json

from classroom_app.services import attendance_comparison_evidence as evidence
from classroom_app.services import login_attendance_service as local
from classroom_app.services import smart_classroom_checkin_sync_service as school
from classroom_app.services.approval_workflow_schema import ensure_approval_workflow_schema
from tests.test_smart_classroom_workflow_router import WorkflowRouterFixture


class DecisionEvidenceTests(WorkflowRouterFixture):
    def setUp(self):
        super().setUp()
        self.seed_round()
        ensure_approval_workflow_schema(self.conn, engine="sqlite", force=True)
        self.offering = local.require_teacher(self.conn, 10, self.user)
        self.lesson = local._session(self.conn, 10, 21)
        self.window = {k:local.rules.to_ms(v) for k,v in (
            ("starts_at_ms","2026-11-09T08:00:00"), ("ends_at_ms","2026-11-09T09:30:00"))}
        self.records = local._records(self.conn, 31)
        self.source = {"id":"schedule","courseId":"E1","claId":"class","course":"Synthetic course",
                       "claName":"Synthetic class","year":"2026-2027","semester":1,"sections":"2-3","xqj":1}

    def inspect(self, mode="normal"):
        return evidence.lesson_evidence(self.conn,self.offering,self.lesson,self.records,self.window,{"mode":mode})

    def archive(self, remote="remote", rows=None, **changes):
        offering = school._load_offering_candidates(self.conn, 7)[0]
        schedule = school._upsert_schedule_item(self.conn, teacher_id=7,schedule=self.source,
                                               offering=offering,match_message="matched",synced_at="2026-11-10")
        record = {**self.record,"id":remote, **changes}
        roster = rows if rows is not None else [{"no":"S1","status":"CHECKED"},{"no":"S2","status":"SICK_LEAVE"}]
        school.store_school_checkin(self.conn,teacher_id=7,offering=offering,session={"id":21},schedule_item_id=schedule,
            schedule=self.source, record=record,detail={"stuList":roster},match_message="slot",synced_at="2026-11-10")

    def test_unique_historical_archive_is_a_corroborator_and_a_scoped_leave(self):
        self.archive(isStop=None,stopTime="2026-11-09 09:30:00")
        self.assertEqual(("school_checked","archive"),tuple(self.inspect()[1][k] for k in ("source","school_evidence")))
        self.assertEqual("SICK_LEAVE",self.inspect("strict")[2]["status"])
        self.assertNotIn(1,self.inspect("strict"))
        self.archive("another-roll")
        self.assertEqual({},self.inspect())
        self.conn.execute("""INSERT INTO attendance_comparison_schedule(session_id,next_check_ms,observed_teacher_id,
            observed_checkin_id,observed_at) VALUES(21,0,7,'remote','2026-11-12')""")
        self.assertEqual("observed",self.inspect()[1]["school_evidence"])
        self.conn.execute("UPDATE attendance_comparison_schedule SET observed_checkin_id=NULL WHERE session_id=21")
        self.assertEqual({},self.inspect())

    def test_archive_requires_unique_student_exact_group_and_actual_slot(self):
        self.archive(week=10)
        self.assertEqual({},self.inspect())
        self.archive(claId="another-group")
        self.assertEqual({},self.inspect())
        self.archive(rows=[{"no":"S1","status":"UNCHECKED"},{"no":"S2","status":"UNCHECKED"}])
        self.assertEqual({},self.inspect())
        self.archive(isStop=False)
        self.assertEqual({},self.inspect())
        self.archive()
        self.conn.execute("UPDATE smart_classroom_checkin_students SET synced_at='stale' WHERE student_number='S1'")
        self.assertNotIn(1,self.inspect())
        self.archive()
        self.conn.execute("UPDATE smart_classroom_checkin_students SET student_id=2 WHERE student_number='S1'")
        self.assertNotIn(1,self.inspect())

    def test_orphaned_start_single_person_submit_and_archived_created_round_are_excluded(self):
        self.archive()
        self.conn.execute("""INSERT INTO smart_attendance_auto_sync(local_round_id,owner_teacher_id,class_offering_id,
            session_id,external_account_key,credential_generation,source_json,slot_json,request_key,intent_json,created_at,updated_at)
            VALUES('31',7,10,21,'a','g','{}','{}','pending-start','{"operation":"start"}','now','now')""")
        self.assertEqual({},self.inspect())
        self.conn.execute("UPDATE smart_attendance_auto_sync SET intent_json='{}'")
        self.conn.execute("""INSERT INTO smart_attendance_write_bindings(id,owner_teacher_id,class_offering_id,session_id,
            local_round_id,external_account_key,credential_id,credential_generation,source_json,remote_checkin_id,
            remote_snapshot_json,created_at,updated_at) VALUES('b',7,10,21,'31','a',1,'g','{}','remote',
            '{"local_origin":"already_open"}','now','now')""")
        self.conn.execute("""INSERT INTO smart_attendance_sync_runs(id,binding_id,owner_teacher_id,local_round_id,
            local_revision,context_fingerprint,credential_generation,binding_revision,target_json,baseline_json,state,created_at,
            updated_at) VALUES('r','b',7,'31',1,'f','g',1,'[]','{}','confirmed','now','now')""")
        self.conn.execute("""INSERT INTO smart_attendance_sync_events(id,run_id,event_type,detail_json,created_at)
            VALUES('intent','r','student_submit_intent','{"student_id":1,"target_status":"CHECKED"}','now')""")
        self.assertEqual([2],list(self.inspect()))
        self.conn.execute("""UPDATE smart_attendance_write_bindings SET state='released',
            remote_snapshot_json='{"local_origin":"created_here"}'""")
        self.assertEqual({},self.inspect())

    def test_registered_leave_has_priority_and_uses_confirmed_window(self):
        self.archive()
        for actor, aid, sid in (("teacher",7,1),("student",2,2)):
            self.conn.execute("""INSERT INTO attendance_leaves(actor_role,actor_id,request_key,fingerprint,student_id,
                student_name,student_number,class_name,leave_type,reason,starts_at_ms,ends_at_ms,scope_offering_id,
                scope_session_id,evidence_json,created_at_ms) VALUES(?,?,?,'f',?,'p','n','class','PERSONAL_LEAVE',
                'private',?,?,10,21,'{}',1)""",(actor,aid,actor,sid,self.window["starts_at_ms"],self.window["ends_at_ms"]))
        result = self.inspect()
        self.assertEqual(["leave_teacher","leave_student"],[result[i]["source"] for i in (1,2)])
        self.assertNotIn("private",json.dumps(result))
        self.window = {k:v+86400000 for k,v in self.window.items()}
        self.assertNotIn("leave_teacher", {r["source"] for r in self.inspect().values()})

    def test_confirmed_teacher_appeal_requires_original_student_scope_and_latest_audit(self):
        record = self.records[0]
        row_id, student_id = record["id"],record["student_id"]
        data = {"session_id":21,"round_id":31,"student_id":student_id}
        self.conn.execute("""INSERT INTO approval_requests(id,request_type,status,applicant_role,applicant_user_pk,
            subject_type,subject_id,class_offering_id,payload_json,decision_payload_json,decided_by_role,decided_by_user_pk)
            VALUES(101,'login_attendance_appeal','approved','student',?,'login_attendance_record',?,10,?,
            '{"status":"PRESENT","record_revision":2}','teacher',7)""",(student_id,str(row_id),json.dumps(data)))
        self.assertEqual({},self.inspect())
        local._audit(self.conn,31,"manual_decision",self.user,record_id=row_id,after={"revision":2,"status":"PRESENT"})
        self.assertEqual("approval:101",self.inspect()[student_id]["reference"])
        self.conn.execute("UPDATE approval_requests SET status='cancelled'")
        self.assertEqual({},self.inspect())
        self.conn.execute("UPDATE approval_requests SET status='approved'")
        local._audit(self.conn,31,"manual_decision",self.user,record_id=row_id,after={"revision":3,"status":"ABSENT"})
        self.assertEqual({},self.inspect())

    def test_school_appeal_only_restores_the_fingerprint_the_teacher_reviewed(self):
        from classroom_app.services.attendance_dashboard_service import _fact_rows
        self.archive(rows=[{"no":"S1","status":"UNCHECKED"},{"no":"S2","status":"UNCHECKED"}])
        _, candidates = _fact_rows(self.conn, self.offering, None, 21, lessons=[self.lesson])
        fact = candidates[(21,1)]["smart_synced"]
        self.conn.execute("""INSERT INTO approval_requests(id,request_type,status,applicant_role,applicant_user_pk,
            subject_type,subject_id,class_offering_id,payload_json,decision_payload_json,decided_by_role,decided_by_user_pk,decided_at)
            VALUES(102,'smart_attendance_appeal','approved','student',1,'smart_attendance_source',?,10,?,
            ?,'teacher',7,'2026-11-12')""", (fact["source_key"],json.dumps({"session_id":21,"student_id":1}),
            json.dumps({"status":"PRESENT","source_fingerprint":fact["source_fingerprint"]})))
        self.assertEqual("approval:102", self.inspect()[1]["reference"])
        self.conn.execute("UPDATE smart_classroom_checkin_students SET status='CHECKED' WHERE student_number='S1'")
        self.assertEqual("school_checked", self.inspect()[1]["source"])
        self.conn.execute("UPDATE smart_classroom_checkin_students SET status='SICK_LEAVE' WHERE student_number='S1'")
        self.assertNotIn(1, self.inspect())
