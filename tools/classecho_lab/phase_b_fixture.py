"""Synthetic users and a minimal version of the legacy schema. No DSN or runtime selection."""


def seed(c, encoded):
    from classroom_app.db.schema_classecho import ensure_classecho_schema
    from classroom_app.services import wechat_mp_service as mp

    for sql in (
        "CREATE TABLE teachers(id INTEGER PRIMARY KEY,name TEXT,email TEXT,is_active INTEGER,hashed_password TEXT)",
        "CREATE TABLE classes(id INTEGER PRIMARY KEY,name TEXT,created_by_teacher_id INTEGER)",
        """CREATE TABLE students(id INTEGER PRIMARY KEY,name TEXT,student_id_number TEXT,class_id INTEGER,
        hashed_password TEXT,password_reset_required INTEGER DEFAULT 0,school_code TEXT DEFAULT '',
        department TEXT DEFAULT '', enrollment_status TEXT DEFAULT 'active')""",
        """CREATE TABLE student_login_audit_logs(student_id INTEGER,class_id INTEGER,class_name_snapshot TEXT,
        login_sequence INTEGER,login_method TEXT,identifier_type TEXT,identifier_value TEXT,ip_address TEXT,
        user_agent TEXT,device_type TEXT,os_name TEXT,browser_name TEXT,device_label TEXT,logged_at TEXT)""",
        """CREATE TABLE login_attendance_access(event_key TEXT PRIMARY KEY,student_id INTEGER,observed_at_ms BIGINT,
        ip_address TEXT,network_source TEXT,auth_channel TEXT,session_hash TEXT,source TEXT,
        class_offering_hint INTEGER,received_at_ms BIGINT,action_kind TEXT)""",
        "CREATE TABLE courses(id INTEGER PRIMARY KEY,name TEXT)",
        "CREATE TABLE class_offerings(id INTEGER PRIMARY KEY,teacher_id INTEGER,class_id INTEGER,course_id INTEGER,semester TEXT)",
        "CREATE TABLE class_offering_class_links(offering_id INTEGER,class_id INTEGER)",
        """CREATE TABLE class_offering_sessions(id INTEGER PRIMARY KEY,class_offering_id INTEGER,
           order_index INTEGER,title TEXT,session_date TEXT,schedule_status TEXT DEFAULT 'scheduled')""",
        """CREATE TABLE assignments(id INTEGER PRIMARY KEY,class_offering_id INTEGER,exam_paper_id TEXT,
           availability_mode TEXT,status TEXT,assessment_kind TEXT,due_at TEXT)""",
        """CREATE TABLE submissions(assignment_id INTEGER,student_pk_id INTEGER,status TEXT,is_absence_score INTEGER,
           resubmission_allowed INTEGER,resubmission_due_at TEXT)""",
        "CREATE TABLE assignment_student_windows(assignment_id TEXT,student_pk_id INTEGER,status TEXT,due_at TEXT)",
        "CREATE TABLE learning_stage_exam_attempts(assignment_id INTEGER,student_id INTEGER)",
        "INSERT INTO classes VALUES (1,'Alpha',1),(2,'Beta',2),(3,'Gamma',1)",
        "INSERT INTO courses VALUES(1,'Networking')",
        "INSERT INTO class_offerings VALUES(11,1,1,1,'Fall'),(12,2,2,1,'Fall')",
        "INSERT INTO class_offering_class_links VALUES(11,3)",
        """INSERT INTO class_offering_sessions(id,class_offering_id,order_index,title,session_date)
           VALUES(51,11,1,'First','2026-12-14'),(52,12,1,'Other','2026-12-14'),(53,11,2,'Next','2026-12-14')""",
    ):
        c.execute(sql)
    for i in (1, 2):
        c.execute("INSERT INTO teachers VALUES(?,?,?,1,?)", (i, f"T{i}", f"t{i}@example.invalid", encoded))
    c.executemany(
        "INSERT INTO students(id,name,student_id_number,class_id,hashed_password) VALUES(?,?,?,?,?)",
        [(i, f"S{i}", f"n{i}", 2 if i == 201 else 3 if i == 200 else 1, encoded) for i in range(1, 202)],
    )
    ensure_classecho_schema(c)
    ensure_classecho_schema(c)
    mp.ensure_wechat_mp_runtime(c)
    for role in ("teacher", "student"):
        mp.create_binding(c, user_role=role, user_pk=1, openid=role)


def device(c, role="teacher", actor=1, public=False):
    from classroom_app.services import classecho_identity as auth

    _user, stamp = auth.active_account(c, role, actor)
    return auth.issue(
        c, {"role": role, "actor": actor, "binding_id": None, "bound_at": None, "stamp": stamp}, "Lab", public
    )


def seed_invitations(c):
    # Narrow legacy schema for the desktop and PostgreSQL concurrency labs.
    # The full SQLite schema (including real poll service) runs separately.
    for sql in (
        "CREATE TABLE classroom_live_activities(id INTEGER PRIMARY KEY,kind TEXT,class_offering_id INTEGER,status TEXT,updated_at TEXT)",
        "CREATE TABLE classroom_live_responses(activity_id INTEGER,student_id INTEGER,PRIMARY KEY(activity_id,student_id))",
        "CREATE TABLE polls(id INTEGER PRIMARY KEY,status TEXT,audience_scope TEXT,deadline_at TEXT,updated_at TEXT)",
        "CREATE TABLE poll_assignments(class_offering_id INTEGER,poll_id INTEGER,PRIMARY KEY(class_offering_id,poll_id))",
        "CREATE TABLE poll_participants(poll_id INTEGER,student_id INTEGER,PRIMARY KEY(poll_id,student_id))",
        "CREATE TABLE poll_ballots(poll_id INTEGER,voter_id INTEGER,PRIMARY KEY(poll_id,voter_id))",
        "INSERT INTO classroom_live_activities VALUES(1,'quiz',11,'active','1')",
        "INSERT INTO polls VALUES(2,'active','custom',NULL,'1')",
        "INSERT INTO poll_assignments VALUES(11,2)",
        "INSERT INTO poll_participants VALUES(2,1)",
    ):
        c.execute(sql)


def seed_groups(c):
    c.execute("CREATE TABLE study_groups(id INTEGER,class_offering_id INTEGER,status TEXT,scheme_id INTEGER)")
    c.execute("CREATE TABLE group_schemes(id INTEGER,class_offering_id INTEGER,status TEXT,expires_at TEXT)")
    c.execute("CREATE TABLE study_group_members(group_id INTEGER,student_id INTEGER,status TEXT,joined_at TEXT)")
    c.execute("INSERT INTO study_groups VALUES (12,11,'active',NULL)")
    c.execute("INSERT INTO study_group_members VALUES(12,1,'active','a'),(12,2,'active','b')")


def seed_activity(c, encoded):
    c.executescript("""
        INSERT INTO teachers (id,name,email,hashed_password) VALUES (101,'Test','t@example.invalid','x');
        INSERT INTO classes (id,name,created_by_teacher_id) VALUES (201,'Test',101);
        INSERT INTO courses (id,name,created_by_teacher_id) VALUES (301,'Lab',101);
        INSERT INTO class_offerings (id,class_id,course_id,teacher_id) VALUES (410,201,301,101);
        INSERT INTO class_offering_sessions (id,class_offering_id,order_index,title,session_date,weekday)
          VALUES (510,410,1,'First lesson','2026-12-15',1);
    """)
    c.executemany("""INSERT INTO students (id,student_id_number,name,class_id,hashed_password,password_reset_required)
        VALUES (?,?,?,201,?,0)""", [(i, "S"+str(i), "Test", encoded) for i in (501,502)])
