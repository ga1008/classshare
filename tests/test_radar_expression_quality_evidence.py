import sqlite3
import unittest
from unittest.mock import Mock

from tools.radar_expression_quality_evidence import (
    ai_overlap, course_sources, equivalent_text, extract, redactor, snippets,
)


class QualityEvidenceTests(unittest.TestCase):
    def test_redaction_keeps_role_content_and_masks_distinct_lab_devices(self):
        clean = redactor(['合成甲同学'], b'x'*32)
        raw = '合成甲同学 测试口令：L04-15-20 B413-20 L04_16_ 10.1.2.3 10.1.2.3 10.1.2.4 01:22:33:44:55:66'
        text = clean(raw)
        for value in ('合成甲同学', 'B413', 'L04', '10.1.2.', '22:33'):
            self.assertNotIn(value, text)
        self.assertIn('测试口令', text)
        self.assertEqual(clean('10.1.2.3'), clean('10.1.2.3'))
        self.assertNotEqual(clean('10.1.2.3'), clean('10.1.2.4'))
        self.assertNotEqual(equivalent_text('i < N'), equivalent_text('i > N'))
        self.assertNotEqual(equivalent_text('A'), equivalent_text('a'))

    def test_repeated_messages_curated_question_and_learner_addition(self):
        stem = '比较不同网络分层模型之间的对应关系并给出依据'
        conn = Mock()
        conn.execute.return_value = [{'created_at':'2026-11-01','question':stem},
                                     {'created_at':'2026-11-30','question':'将来考试内容不可用作已发布题干重合'}]
        def work(author, texts):
            return {'kind':'legacy_ai','occasion':['legacy_ai',author,'2026-11-08'],'author':author,'texts':texts}
        rows = ai_overlap(conn, 1, [work(1,[stem,stem,stem+'。但是我不理解传输层的边界。']),
                                   work(2,[stem,'将来考试内容不可用作已发布题干重合'])], lambda v:v, b't'*32)
        self.assertEqual(len(rows),3)
        self.assertEqual(sum('same_message_other_learner' in r['matches'] for r in rows),2)
        self.assertEqual(sum('same_offering_assigned_question_stem' in r['matches'] for r in rows),3)
        self.assertEqual(sorted(r['student_turn'] for r in rows),[1,1,2])
        self.assertNotIn(stem, str(rows))
        self.assertTrue(snippets(['x'*1000])[1])

    def test_readonly_bound_and_rights(self):
        conn = Mock()
        conn.execute.return_value.fetchone.return_value = {'ro':'off','iso':'repeatable read'}
        with self.assertRaisesRegex(RuntimeError, 'read-only'):
            extract(conn,b'x'*32)
        self.assertEqual(conn.execute.call_count,1)

    def test_context_does_not_promote_chat_or_recalled_ai_material(self):
        db=sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        db.row_factory=sqlite3.Row
        db.executescript("""
            CREATE TABLE students(id INTEGER PRIMARY KEY,control_mode TEXT,enrollment_status TEXT);
            CREATE TABLE teachers(id INTEGER PRIMARY KEY);
            CREATE TABLE wanderer_agents(student_id INTEGER PRIMARY KEY);
            INSERT INTO students VALUES (1,'human','active'),(2,'human','active'),(3,'ai','active');
            CREATE TABLE study_groups(id INTEGER,class_offering_id INTEGER,assignment_id TEXT,updated_at TEXT);
            INSERT INTO study_groups VALUES(5,9,NULL,'2026-01-01'),(6,9,NULL,'2026-01-01');
            CREATE TABLE group_chat_messages(id INTEGER,group_id INTEGER,sender_role TEXT,sender_user_pk INTEGER,
                created_at TEXT,content TEXT,message_type TEXT,recalled_at TEXT);
            INSERT INTO group_chat_messages VALUES
                (1,5,'student',2,'2026-09-11T09:01','同伴提议','text',NULL),
                (2,5,'student',1,'2026-09-11T09:02','本人提议','text',NULL),
                (3,5,'student',1,'2026-09-11T09:03','本人解释','text',NULL),
                (4,6,'student',1,'2026-09-11T09:01','只有本人','text',NULL),
                (5,6,'student',3,'2026-09-11T09:02','代理回复','text',NULL),
                (6,6,'student',2,'2026-09-11T09:03','已撤回','text','2026-09-12');
            CREATE TABLE ai_chat_sessions(id INTEGER,class_offering_id INTEGER,user_role TEXT,user_pk INTEGER);
            INSERT INTO ai_chat_sessions VALUES(11,9,'student',1);
            CREATE TABLE ai_chat_messages(id INTEGER,session_id INTEGER,timestamp TEXT,message TEXT,role TEXT);
            INSERT INTO ai_chat_messages VALUES(8,11,'2026-09-11','自主问题','user'),
                (9,11,'2026-09-11','机器解答','assistant'),
                (10,11,'2026-09-11','请结合我上传的附件内容帮我分析或回答。','user');
            CREATE TABLE ai_workspace_sessions(id INTEGER,user_role TEXT,user_pk INTEGER);
            CREATE TABLE ai_workspace_messages(id INTEGER,session_id INTEGER,created_at TEXT,message TEXT,role TEXT,request_id TEXT);
            CREATE TABLE ai_workspace_course_questions(student_id INTEGER,message_id INTEGER,class_offering_id INTEGER);
            CREATE TABLE chat_logs(id INTEGER,user_id TEXT,user_role TEXT,class_offering_id INTEGER,logged_at TEXT,
                message_type TEXT,message TEXT,quote_message_id INTEGER);
            INSERT INTO chat_logs VALUES(21,'2','student',9,'2026-09-10','text','原发言',NULL),
                (22,'1','student',9,'2026-09-11','text','本人的回应',21),
                (23,'1','student',9,'2026-09-11','text','引用自己',22);
        """)
        db.execute('PRAGMA query_only=ON')
        work={w['kind']:w for w in course_sources(db,9,[1])}
        self.assertEqual(set(work),{'group_exchange','discussion_reply','legacy_ai'})
        self.assertEqual(work['group_exchange']['texts'],['本人提议','本人解释'])
        self.assertEqual(set(work['group_exchange']['context']),{'同伴提议'})
        self.assertEqual(work['discussion_reply']['context'],['原发言'])
        self.assertEqual(work['legacy_ai']['texts'],['自主问题'])
