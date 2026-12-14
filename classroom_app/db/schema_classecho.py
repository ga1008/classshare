"""Additive, engine-neutral classroom runtime. Never repurpose a Web or MP session."""


def ensure_classecho_schema(conn):
    for sql in (
        """CREATE TABLE IF NOT EXISTS ce_limits (
            bucket TEXT PRIMARY KEY, attempts INTEGER NOT NULL, until_ts BIGINT NOT NULL)""",
        "CREATE INDEX IF NOT EXISTS ce_limits_until ON ce_limits(until_ts)",
        """CREATE TABLE IF NOT EXISTS ce_challenges (
            ticket TEXT PRIMARY KEY, proof TEXT NOT NULL, pin TEXT NOT NULL, label TEXT NOT NULL,
            state TEXT NOT NULL, created BIGINT NOT NULL, expires BIGINT NOT NULL,
            role TEXT, actor BIGINT, stamp TEXT, binding_id BIGINT, bound_at TEXT,
            attempts INTEGER NOT NULL DEFAULT 0)""",
        "CREATE INDEX IF NOT EXISTS ce_challenge_time ON ce_challenges(expires)",
        "CREATE INDEX IF NOT EXISTS ce_challenge_owner ON ce_challenges(role,actor,state)",
        """CREATE TABLE IF NOT EXISTS ce_devices (
            device_id TEXT PRIMARY KEY, digest TEXT UNIQUE NOT NULL, label TEXT NOT NULL,
            role TEXT NOT NULL CHECK(role IN ('teacher','student')), actor BIGINT NOT NULL,
            stamp TEXT NOT NULL, binding_id BIGINT, bound_at TEXT,
            created BIGINT NOT NULL, expires BIGINT NOT NULL, revoked BIGINT,
            public_device INTEGER NOT NULL, bound_run TEXT)""",
        "CREATE INDEX IF NOT EXISTS ce_actor_devices ON ce_devices(role,actor,expires)",
        "CREATE INDEX IF NOT EXISTS ce_bound_devices ON ce_devices(bound_run)",
        """CREATE TABLE IF NOT EXISTS ce_runs (
            run_id TEXT PRIMARY KEY, offering BIGINT NOT NULL, lesson BIGINT NOT NULL,
            teacher BIGINT NOT NULL, host TEXT NOT NULL, created BIGINT NOT NULL, expires BIGINT NOT NULL,
            status TEXT NOT NULL CHECK(status IN ('live','paused','ended')), ended BIGINT,
            epoch INTEGER NOT NULL, version INTEGER NOT NULL, policy TEXT NOT NULL, policy_until BIGINT NOT NULL,
            cursor_no BIGINT NOT NULL, create_key TEXT NOT NULL, starter TEXT NOT NULL,
            allow_join INTEGER NOT NULL DEFAULT 1,
            UNIQUE(starter,create_key))""",
        """CREATE UNIQUE INDEX IF NOT EXISTS ce_one_active_lesson
           ON ce_runs(offering,lesson) WHERE status <> 'ended'""",
        "CREATE INDEX IF NOT EXISTS ce_teacher_runs ON ce_runs(teacher,status,expires)",
        "CREATE INDEX IF NOT EXISTS ce_due_runs ON ce_runs(expires) WHERE status <> 'ended'",
        """CREATE TABLE IF NOT EXISTS ce_members (
            run_id TEXT NOT NULL REFERENCES ce_runs(run_id), role TEXT NOT NULL, actor BIGINT NOT NULL,
            joined BIGINT NOT NULL, PRIMARY KEY(run_id,role,actor))""",
        """CREATE TABLE IF NOT EXISTS ce_participants (
            run_id TEXT NOT NULL, device_id TEXT NOT NULL REFERENCES ce_devices(device_id),
            role TEXT NOT NULL, actor BIGINT NOT NULL, joined BIGINT NOT NULL, departed BIGINT,
            PRIMARY KEY(run_id,device_id),
            FOREIGN KEY(run_id,role,actor) REFERENCES ce_members(run_id,role,actor))""",
        "CREATE INDEX IF NOT EXISTS ce_device_presence ON ce_participants(device_id,departed)",
        """CREATE TABLE IF NOT EXISTS ce_events (
            run_id TEXT NOT NULL REFERENCES ce_runs(run_id), seq BIGINT NOT NULL, kind TEXT NOT NULL,
            epoch INTEGER NOT NULL, version INTEGER NOT NULL, issued BIGINT NOT NULL,
            PRIMARY KEY(run_id,seq))""",
        """CREATE TABLE IF NOT EXISTS ce_commands (
            run_id TEXT NOT NULL REFERENCES ce_runs(run_id), device_id TEXT NOT NULL, command_id TEXT NOT NULL,
            digest TEXT NOT NULL, receipt TEXT NOT NULL, action TEXT NOT NULL,
            PRIMARY KEY(run_id,device_id,command_id))""",
        """CREATE TABLE IF NOT EXISTS ce_lan_nodes (
            node TEXT PRIMARY KEY, run_id TEXT NOT NULL REFERENCES ce_runs(run_id),
            device_id TEXT NOT NULL REFERENCES ce_devices(device_id),
            address TEXT NOT NULL, port INTEGER NOT NULL, pin TEXT NOT NULL,
            expires BIGINT NOT NULL, UNIQUE(run_id,device_id))""",
        "CREATE INDEX IF NOT EXISTS ce_lan_active ON ce_lan_nodes(run_id,expires)",
        "CREATE INDEX IF NOT EXISTS ce_lan_expiry ON ce_lan_nodes(expires)",
        """CREATE TABLE IF NOT EXISTS ce_lan_jobs (
            job TEXT PRIMARY KEY, run_id TEXT NOT NULL REFERENCES ce_runs(run_id),
            host TEXT NOT NULL, source TEXT NOT NULL, kind TEXT NOT NULL,
            phase TEXT NOT NULL, binding TEXT NOT NULL, issued BIGINT NOT NULL,
            expires BIGINT NOT NULL, epoch BIGINT NOT NULL, version BIGINT NOT NULL)""",
        "CREATE INDEX IF NOT EXISTS ce_lan_open ON ce_lan_jobs(run_id,phase,expires)",
        """CREATE TABLE IF NOT EXISTS ce_lan_edges (
            edge TEXT PRIMARY KEY, job TEXT NOT NULL REFERENCES ce_lan_jobs(job),
            sender TEXT NOT NULL, receiver TEXT NOT NULL, state TEXT NOT NULL,
            sent_by TEXT NOT NULL REFERENCES ce_devices(device_id),
            sent_to TEXT NOT NULL REFERENCES ce_devices(device_id),
            changed BIGINT NOT NULL, UNIQUE(job,sender,receiver))""",
        "CREATE INDEX IF NOT EXISTS ce_lan_from ON ce_lan_edges(sender,state)",
        "CREATE INDEX IF NOT EXISTS ce_lan_to ON ce_lan_edges(receiver,state)",
        """CREATE TABLE IF NOT EXISTS ce_recordings (
            recording_id TEXT PRIMARY KEY, run_id TEXT NOT NULL REFERENCES ce_runs(run_id),
            owner_id BIGINT NOT NULL, created BIGINT NOT NULL, current_rev INTEGER NOT NULL, withdrawn BIGINT)""",
        "CREATE INDEX IF NOT EXISTS ce_recordings_run ON ce_recordings(run_id,owner_id)",
        """CREATE TABLE IF NOT EXISTS ce_revisions (
            recording_id TEXT NOT NULL REFERENCES ce_recordings(recording_id), rev INTEGER NOT NULL,
            base_rev INTEGER NOT NULL, consent_at BIGINT NOT NULL, model_ok INTEGER NOT NULL,
            sealed BIGINT, total INTEGER, duration_ms INTEGER, digest TEXT, watermark INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY(recording_id,rev))""",
        """CREATE TABLE IF NOT EXISTS ce_segments (
            recording_id TEXT NOT NULL, rev INTEGER NOT NULL, seq INTEGER NOT NULL,
            start_ms INTEGER NOT NULL, end_ms INTEGER NOT NULL, origin TEXT NOT NULL,
            body TEXT NOT NULL, uncertain INTEGER NOT NULL, prior TEXT NOT NULL,
            PRIMARY KEY(recording_id,rev,seq),
            FOREIGN KEY(recording_id,rev) REFERENCES ce_revisions(recording_id,rev))""",
        "CREATE INDEX IF NOT EXISTS ce_owner_archive ON ce_recordings(owner_id,created,recording_id)",
        """CREATE TABLE IF NOT EXISTS ce_capture_context (
            recording_id TEXT NOT NULL, rev INTEGER NOT NULL, notes TEXT NOT NULL,
            grant_version INTEGER NOT NULL DEFAULT 0, granted BIGINT,
            PRIMARY KEY(recording_id,rev),
            FOREIGN KEY(recording_id,rev) REFERENCES ce_revisions(recording_id,rev))""",
        """CREATE TABLE IF NOT EXISTS ce_evidence_audit (
            id TEXT PRIMARY KEY, recording_id TEXT NOT NULL REFERENCES ce_recordings(recording_id),
            rev INTEGER NOT NULL, actor BIGINT NOT NULL, action TEXT NOT NULL, created BIGINT NOT NULL,
            task_id BIGINT, first_seq INTEGER, last_seq INTEGER)""",
        "CREATE INDEX IF NOT EXISTS ce_evidence_history ON ce_evidence_audit(recording_id,created)",
        """CREATE TABLE IF NOT EXISTS ce_sync_receipts (
            recording_id TEXT NOT NULL REFERENCES ce_recordings(recording_id), request_id TEXT NOT NULL,
            digest TEXT NOT NULL, receipt TEXT NOT NULL, PRIMARY KEY(recording_id,request_id))""",
    ):
        conn.execute(sql)
