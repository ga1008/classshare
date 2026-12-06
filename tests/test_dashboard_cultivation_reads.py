from __future__ import annotations

import json
import sys
import unittest
from collections import Counter
from unittest.mock import patch

from fastapi.testclient import TestClient

from classroom_app import database, dependencies
from classroom_app.app import app
from classroom_app.db.connection import LanShareSQLiteConnection
from classroom_app.routers.ui_parts import dashboard as dashboard_route
from classroom_app.services import dashboard_service, learning_progress_service
from tests.sqlite_database_fixture import isolated_sqlite_database


_STATE_QUERY_NAMES = frozenset({"_load_learning_progress_snapshot", "_load_certificates", "_load_latest_attempts"})


class DashboardCultivationReadTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(isolated_sqlite_database())
        for name in ("active_sessions", "_session_cache_versions", "_identity_validation_cache"):
            self.enterContext(patch.object(dependencies, name, {}))

        with database.get_db_connection() as conn:
            teacher = conn.execute("INSERT INTO teachers(name,email,hashed_password) VALUES('SSR Teacher','ssr-teacher@example.invalid','fixture') RETURNING id").fetchone()[0]
            own_class = self._class(conn, teacher, "SSR Primary")
            linked_class = self._class(conn, teacher, "SSR Linked Primary")
            outside_class = self._class(conn, teacher, "SSR Outside")
            self.student = self._student(conn, own_class, "SSR Student")
            self.peer = self._student(conn, own_class, "SSR Classmate")
            self.ready = self._offering(conn, teacher, own_class, "SSR Ready Course")
            self.stale = self._offering(conn, teacher, linked_class, "SSR Linked Stale Course")
            self.building = self._offering(conn, teacher, own_class, "SSR Building Course")
            self.outside = self._offering(conn, teacher, outside_class, "SSR Private Course")
            conn.execute("INSERT INTO class_offering_class_links(offering_id,class_id,teacher_id) VALUES(?,?,?)", (self.stale, own_class, teacher))
            self._snapshot(conn, self.ready, self.student, 52.49)
            self._snapshot(conn, self.stale, self.student, 66.25, dirty=1)
            self._snapshot(conn, self.outside, self.student, 99.83)
            self._snapshot(conn, self.ready, self.peer, 11.25)
            first_stage, second_stage, *_ = learning_progress_service.get_learning_stage_options()
            conn.execute("""
                INSERT INTO learning_certificates(class_offering_id, student_id, stage_key, level_key, level_name,
                    tier, title, certificate_code, issued_at, metadata_json)
                VALUES(?,?,?,?,?,?,?,'SSR-CERTIFICATE-UNREVEALED','2026-09-01T14:00:00',?)
            """, (self.stale, self.student, first_stage["key"], first_stage["key"], first_stage["name"],
                  first_stage["tier"], first_stage["title"], '{"private":"SSR-CERT-PRIVATE"}'))
            conn.execute("""
                INSERT INTO learning_stage_exam_attempts(class_offering_id,student_id,stage_key,status)
                VALUES(?,?,?,'generating')
            """, (self.stale, self.student, second_stage["key"]))
            conn.commit()

        self.client = TestClient(app)
        self.addCleanup(self.client.close)

    @staticmethod
    def _class(conn, teacher, name):
        return conn.execute("INSERT INTO classes(name,created_by_teacher_id) VALUES(?,?) RETURNING id", (name, teacher)).fetchone()[0]

    @staticmethod
    def _student(conn, class_id, name):
        return conn.execute("INSERT INTO students(name,student_id_number,class_id) VALUES(?,?,?) RETURNING id", (name, name, class_id)).fetchone()[0]

    @staticmethod
    def _offering(conn, teacher, class_id, name):
        course_id = conn.execute("INSERT INTO courses(name,created_by_teacher_id) VALUES(?,?) RETURNING id", (name, teacher)).fetchone()[0]
        return conn.execute("INSERT INTO class_offerings(class_id,course_id,teacher_id) VALUES(?,?,?) RETURNING id",
                            (class_id, course_id, teacher)).fetchone()[0]

    @staticmethod
    def _snapshot(conn, offering, student, score, *, dirty=0):
        metrics = {"score": score, "components": {}, "material": {}, "assignments": {}, "interactions": {}}
        conn.execute("""
            INSERT INTO learning_progress_snapshots(class_offering_id,student_id,score,progress_percent,
                metrics_json,calculated_at,dirty,rank_basis)
            VALUES(?,?,?,50,?,'2026-09-01T12:00:00',?,'fixture')
        """, (offering, student, score, json.dumps(metrics), dirty))

    def render_dashboard(self, student):
        name = "SSR Student" if student == self.student else "SSR Classmate"
        token = dependencies.create_access_token({"id": student, "role": "student", "name": name}, "127.0.0.1")
        self.client.cookies.set("access_token", token)
        execute = LanShareSQLiteConnection.execute
        build = dashboard_route.build_dashboard_context
        queries = Counter()
        context = {}

        def count(connection, query, parameters=()):
            caller = sys._getframe(1).f_code.co_name
            if caller in _STATE_QUERY_NAMES:
                queries[(caller, *parameters)] += 1
            return execute(connection, query, parameters)

        def capture(*args, **kwargs):
            result = build(*args, **kwargs)
            context.update(result)
            return result

        with (patch.object(LanShareSQLiteConnection, "execute", count),
              patch.object(dashboard_route, "build_dashboard_context", capture)):
            response = self.client.get("/dashboard")
        self.assertEqual(200, response.status_code)
        return response, context, queries

    def test_actual_student_dashboard_reads_one_state_group_per_authorized_course(self):
        response, context, queries = self.render_dashboard(self.student)
        authorized = {self.ready, self.stale, self.building}
        self.assertEqual(authorized, {item["id"] for item in context["class_offerings"]})
        self.assertNotIn("SSR Private Course", response.text)
        self.assertEqual(Counter({(name, offering, self.student): 1 for name in _STATE_QUERY_NAMES for offering in authorized}), queries)

    def test_rendered_course_cards_match_legacy_projection_and_preserve_student_scope(self):
        response, context, _ = self.render_dashboard(self.student)
        cards = {item["id"]: item["cultivation"] for item in context["class_offerings"]}
        with database.get_db_connection() as conn:
            for offering, card in cards.items():
                with self.subTest(offering=offering):
                    state = learning_progress_service.serialize_student_learning_progress(conn, offering, self.student, include_details=False)
                    level = state.get("current_level") or {}
                    self.assertEqual({"score": state["score"], "progress_percent": state["progress_percent"],
                                      "snapshot_status": state["snapshot_status"], "calculated_at": state["calculated_at"],
                                      "level_name": level["level_name"], "short_name": level["short_name"],
                                      "theme": level["theme"], "next_stage_name": (state.get("next_stage") or {}).get("name")}, card)
            self.assertEqual(3, conn.execute("SELECT COUNT(*) FROM learning_progress_snapshots WHERE student_id=?", (self.student,)).fetchone()[0])
            self.assertIsNone(conn.execute("SELECT revealed_at FROM learning_certificates WHERE student_id=?", (self.student,)).fetchone()[0])
        self.assertEqual((52.49, "ready"), (cards[self.ready]["score"], cards[self.ready]["snapshot_status"]))
        self.assertEqual((66.25, "stale"), (cards[self.stale]["score"], cards[self.stale]["snapshot_status"]))
        self.assertEqual((None, "building"), (cards[self.building]["score"], cards[self.building]["snapshot_status"]))
        profile = context["cultivation_profile"]
        self.assertTrue(profile["generating_stage_exam"])
        self.assertEqual("SSR-CERTIFICATE-UNREVEALED", profile["latest_unrevealed_certificate"]["certificate_code"])
        self.assertIn("SSR-CERTIFICATE-UNREVEALED", response.text)
        self.assertNotIn("SSR-CERT-PRIVATE", response.text)

        peer_response, peer_context, queries = self.render_dashboard(self.peer)
        peer_cards = {item["id"]: item["cultivation"] for item in peer_context["class_offerings"]}
        self.assertEqual(11.25, peer_cards[self.ready]["score"])
        self.assertIsNone(peer_cards[self.stale]["score"])
        self.assertNotIn("SSR-CERTIFICATE-UNREVEALED", peer_response.text)
        self.assertTrue(all(key[2] == self.peer for key in queries))

    def test_card_uses_authorized_legacy_read_when_global_profile_lacks_offering(self):
        build = dashboard_service.build_student_global_cultivation_profile

        def omit_linked_course(conn, student_id):
            result = build(conn, student_id)
            result["courses"] = [course for course in result["courses"] if course["class_offering_id"] != self.stale]
            return result

        with patch.object(dashboard_service, "build_student_global_cultivation_profile", omit_linked_course):
            _, context, queries = self.render_dashboard(self.student)
        cards = {item["id"]: item["cultivation"] for item in context["class_offerings"]}
        self.assertEqual((66.25, "stale"), (cards[self.stale]["score"], cards[self.stale]["snapshot_status"]))
        self.assertNotIn(self.outside, cards)
        self.assertEqual(2, queries[("_load_learning_progress_snapshot", self.stale, self.student)])
