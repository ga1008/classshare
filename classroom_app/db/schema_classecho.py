"""Additive, engine-neutral classroom runtime. Never repurpose a Web or MP session."""


def ensure_classecho_schema(conn):
    # Concurrent PostgreSQL CREATE IF NOT EXISTS statements can still collide
    # in the system catalog on a new installation. Serialize only this migration.
    from .postgres import LanSharePostgresConnection
    if isinstance(conn, LanSharePostgresConnection):
        conn.execute("SELECT pg_advisory_xact_lock(?, ?)", (0x43454D36, 1))

    for sql in (
        """CREATE TABLE IF NOT EXISTS ce_stations (
            station TEXT PRIMARY KEY, failures INTEGER NOT NULL, blocked BIGINT NOT NULL)""",
        """CREATE TABLE IF NOT EXISTS ce_station_keys (
            station TEXT NOT NULL, role TEXT NOT NULL, actor BIGINT NOT NULL,
            verifier TEXT NOT NULL, stamp TEXT NOT NULL, expires BIGINT NOT NULL,
            PRIMARY KEY(station,role,actor), UNIQUE(station,verifier))""",
        """CREATE TABLE IF NOT EXISTS ce_station_links (
            device_id TEXT PRIMARY KEY, station TEXT NOT NULL, role TEXT NOT NULL, actor BIGINT NOT NULL,
            web_digest TEXT NOT NULL, setup TEXT, setup_until BIGINT NOT NULL, expires BIGINT NOT NULL)""",
        "CREATE INDEX IF NOT EXISTS ce_station_actor ON ce_station_links(role,actor,expires)",
        "CREATE INDEX IF NOT EXISTS ce_station_profile ON ce_station_links(station,role,expires)",
        "CREATE INDEX IF NOT EXISTS ce_station_expiry ON ce_station_links(expires)",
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
        """CREATE TABLE IF NOT EXISTS ce_shared_teacher_web (
            actor BIGINT PRIMARY KEY, web_digest TEXT NOT NULL)""",
        """CREATE TABLE IF NOT EXISTS ce_lesson_links (
            link_id TEXT PRIMARY KEY, actor BIGINT NOT NULL, role TEXT NOT NULL, web_digest TEXT NOT NULL,
            device_id TEXT, offering BIGINT NOT NULL, lesson BIGINT NOT NULL, run_id TEXT,
            kind TEXT NOT NULL, ref TEXT, rev INTEGER, seq INTEGER, epoch INTEGER, version INTEGER,
            expires BIGINT NOT NULL, claimed BIGINT)""",
        "CREATE INDEX IF NOT EXISTS ce_lesson_expiry ON ce_lesson_links(expires)",
        """CREATE TABLE IF NOT EXISTS ce_remote_pairs (
            pair_id TEXT PRIMARY KEY, run_id TEXT NOT NULL, offering BIGINT NOT NULL, lesson BIGINT NOT NULL,
            teacher BIGINT NOT NULL, host TEXT NOT NULL, epoch BIGINT NOT NULL, version BIGINT NOT NULL,
            ticket TEXT NOT NULL UNIQUE, web_digest TEXT, proof TEXT, state TEXT NOT NULL,
            expires BIGINT NOT NULL, revoked BIGINT, purge BIGINT NOT NULL,
            host_link TEXT, phone_link TEXT, host_until BIGINT DEFAULT 0, phone_until BIGINT DEFAULT 0,
            near_host TEXT DEFAULT '', revision BIGINT DEFAULT 0, seq BIGINT DEFAULT 0,
            slot TEXT DEFAULT '', deadline BIGINT DEFAULT 0)""",
        "CREATE UNIQUE INDEX IF NOT EXISTS ce_remote_active ON ce_remote_pairs(run_id) WHERE state='active'",
        "CREATE INDEX IF NOT EXISTS ce_remote_room ON ce_remote_pairs(run_id,state)",
        "CREATE INDEX IF NOT EXISTS ce_remote_teacher ON ce_remote_pairs(teacher,state)",
        "CREATE INDEX IF NOT EXISTS ce_remote_device ON ce_remote_pairs(host,state)",
        "CREATE INDEX IF NOT EXISTS ce_remote_purge ON ce_remote_pairs(purge)",
        "CREATE INDEX IF NOT EXISTS ce_remote_slot ON ce_remote_pairs(deadline) WHERE slot<>''",
        """CREATE TABLE IF NOT EXISTS ce_remote_controls (
            pair_id TEXT PRIMARY KEY REFERENCES ce_remote_pairs(pair_id) ON DELETE CASCADE,
            private_mode BIGINT NOT NULL, interrupt TEXT DEFAULT '', stopped TEXT DEFAULT '')""",
        """CREATE TABLE IF NOT EXISTS ce_teacher_boundaries (
            actor BIGINT NOT NULL, web_digest TEXT NOT NULL, expires BIGINT NOT NULL,
            PRIMARY KEY(actor,web_digest))""",
        "CREATE INDEX IF NOT EXISTS ce_boundary_expiry ON ce_teacher_boundaries(expires)",
        """CREATE TABLE IF NOT EXISTS ce_review_proofs (
            web_digest TEXT PRIMARY KEY, actor BIGINT NOT NULL, draft_id TEXT NOT NULL,
            proof TEXT NOT NULL, expires BIGINT NOT NULL)""",
        "CREATE INDEX IF NOT EXISTS ce_review_expiry ON ce_review_proofs(expires)",
        """CREATE TABLE IF NOT EXISTS ce_remote_commands (
            pair_id TEXT NOT NULL REFERENCES ce_remote_pairs(pair_id) ON DELETE CASCADE,
            command_id TEXT NOT NULL, sequence BIGINT NOT NULL, action TEXT NOT NULL, digest TEXT NOT NULL,
            state TEXT NOT NULL, receipt TEXT, expires BIGINT NOT NULL,
            PRIMARY KEY(pair_id,command_id), UNIQUE(pair_id,sequence))""",
        "CREATE INDEX IF NOT EXISTS ce_remote_expiry ON ce_remote_commands(expires)",
        """CREATE TABLE IF NOT EXISTS ce_assistant_drafts (
            draft_id TEXT PRIMARY KEY, run_id TEXT NOT NULL, offering BIGINT NOT NULL, lesson BIGINT NOT NULL,
            teacher BIGINT NOT NULL, host TEXT NOT NULL, epoch BIGINT NOT NULL, version BIGINT NOT NULL,
            command_id TEXT NOT NULL, fingerprint TEXT NOT NULL, revision INTEGER NOT NULL,
            kind TEXT NOT NULL, state TEXT NOT NULL, content TEXT NOT NULL, source TEXT NOT NULL,
            parent_activity BIGINT, activity_id BIGINT UNIQUE, oral_id TEXT, job_id BIGINT, dispatched INTEGER NOT NULL DEFAULT 0,
            preview TEXT, preview_until BIGINT, publish_command TEXT, created BIGINT NOT NULL, updated BIGINT NOT NULL,
            expires BIGINT NOT NULL, UNIQUE(run_id, teacher, command_id))""",
        "CREATE UNIQUE INDEX IF NOT EXISTS ce_quiz_publish ON ce_assistant_drafts(run_id,publish_command) WHERE publish_command IS NOT NULL",
        "CREATE INDEX IF NOT EXISTS ce_quiz_by_run ON ce_assistant_drafts(teacher,run_id,state,updated)",
        "CREATE INDEX IF NOT EXISTS ce_quiz_by_device ON ce_assistant_drafts(host,state)",
        "CREATE INDEX IF NOT EXISTS ce_quiz_private ON ce_assistant_drafts(run_id,host,teacher) WHERE content<>''",
        "CREATE INDEX IF NOT EXISTS ce_quiz_owner ON ce_assistant_drafts(teacher,offering,updated)",
        "CREATE INDEX IF NOT EXISTS ce_quiz_run ON ce_assistant_drafts(run_id,kind,state)",
        "CREATE INDEX IF NOT EXISTS ce_quiz_expiry ON ce_assistant_drafts(expires)",
        "CREATE UNIQUE INDEX IF NOT EXISTS ce_quiz_oral ON ce_assistant_drafts(run_id,oral_id) WHERE oral_id IS NOT NULL",
        """CREATE TABLE IF NOT EXISTS ce_assistant_requests (
            run_id TEXT NOT NULL, request_id TEXT NOT NULL, teacher BIGINT NOT NULL, device_id TEXT NOT NULL,
            fingerprint TEXT NOT NULL, kind TEXT NOT NULL, created_at_s BIGINT NOT NULL, deadline_s BIGINT NOT NULL,
            epoch BIGINT NOT NULL, version BIGINT NOT NULL, call_id TEXT NOT NULL, cancelled_at_s BIGINT,
            state TEXT NOT NULL, PRIMARY KEY(run_id,device_id,request_id), UNIQUE(run_id,request_id))""",
        "CREATE INDEX IF NOT EXISTS ce_assistant_expiry ON ce_assistant_requests(deadline_s)",
        "CREATE INDEX IF NOT EXISTS ce_assistant_waiting ON ce_assistant_requests(state,deadline_s)",
        """CREATE UNIQUE INDEX IF NOT EXISTS ce_assistant_inflight ON ce_assistant_requests(run_id)
           WHERE state='pending'""",
        "CREATE INDEX IF NOT EXISTS ce_assistant_budget ON ce_assistant_requests(teacher,created_at_s)",
        """CREATE TABLE IF NOT EXISTS ce_assistant_quotes (
            ticket TEXT PRIMARY KEY, material BIGINT NOT NULL, ordinal INTEGER NOT NULL,
            revision TEXT NOT NULL, expires BIGINT NOT NULL)""",
        "CREATE INDEX IF NOT EXISTS ce_assistant_quote_expiry ON ce_assistant_quotes(expires)",
        """CREATE TABLE IF NOT EXISTS ce_surface_tickets (
            ticket TEXT PRIMARY KEY, channel TEXT UNIQUE NOT NULL, page_digest TEXT,
            actor BIGINT NOT NULL, web_digest TEXT NOT NULL, device_id TEXT NOT NULL,
            offering BIGINT NOT NULL, lesson BIGINT NOT NULL, run_id TEXT NOT NULL,
            epoch INTEGER NOT NULL, version INTEGER NOT NULL, intent TEXT NOT NULL,
            expires BIGINT NOT NULL, consumed BIGINT, state TEXT NOT NULL)""",
        "CREATE INDEX IF NOT EXISTS ce_surface_expiry ON ce_surface_tickets(expires)",
        """CREATE INDEX IF NOT EXISTS ce_surface_return ON ce_surface_tickets(
            actor,web_digest,offering,lesson,intent,expires)""",
        """CREATE TABLE IF NOT EXISTS ce_locators (
            ticket TEXT PRIMARY KEY, device_id TEXT NOT NULL, web_digest TEXT NOT NULL,
            channel TEXT NOT NULL, proof TEXT NOT NULL, offering BIGINT NOT NULL,
            lesson BIGINT NOT NULL, expires BIGINT NOT NULL, approved INTEGER NOT NULL DEFAULT 0)""",
        "CREATE INDEX IF NOT EXISTS ce_locators_expiry ON ce_locators(expires)",
        """CREATE TABLE IF NOT EXISTS ce_handoffs (
            intent TEXT PRIMARY KEY, action TEXT NOT NULL, offering BIGINT NOT NULL, lesson BIGINT NOT NULL,
            role TEXT NOT NULL, actor BIGINT NOT NULL, stamp TEXT NOT NULL, web_digest TEXT NOT NULL,
            issued BIGINT NOT NULL, deadline BIGINT NOT NULL, state TEXT NOT NULL,
            target TEXT NOT NULL, channel TEXT, proof TEXT, ticket TEXT, device_id TEXT,
            issued_device TEXT UNIQUE, payload_digest TEXT, receipt TEXT)""",
        "CREATE INDEX IF NOT EXISTS ce_handoff_owner ON ce_handoffs(role,actor,action,issued)",
        "CREATE INDEX IF NOT EXISTS ce_handoff_age ON ce_handoffs(issued)",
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
        # Retain only identity snapshots and replay keys after deleting a private
        # lesson. These are not live references to the teaching roots.
        """CREATE TABLE IF NOT EXISTS ce_instant_runs (
            run_id TEXT PRIMARY KEY REFERENCES ce_runs(run_id), owner_id BIGINT NOT NULL,
            course_pk BIGINT NOT NULL, class_pk BIGINT NOT NULL, offering BIGINT NOT NULL,
            lesson BIGINT NOT NULL, title TEXT NOT NULL, create_key TEXT NOT NULL,
            created BIGINT NOT NULL, deleted_at BIGINT, delete_key TEXT,
            UNIQUE(owner_id,create_key))""",
        """CREATE UNIQUE INDEX IF NOT EXISTS ce_instant_lesson
            ON ce_instant_runs(offering,lesson) WHERE deleted_at IS NULL""",
        """CREATE INDEX IF NOT EXISTS ce_instant_history
            ON ce_instant_runs(owner_id,created DESC,lesson DESC) WHERE deleted_at IS NULL""",
        """CREATE TABLE IF NOT EXISTS ce_lesson_reminders (
            request_id TEXT PRIMARY KEY, run_id TEXT NOT NULL REFERENCES ce_runs(run_id),
            epoch INTEGER NOT NULL, version INTEGER NOT NULL, host TEXT NOT NULL, target TEXT,
            kind TEXT NOT NULL, expires BIGINT NOT NULL, stopped BIGINT)""",
        "CREATE INDEX IF NOT EXISTS ce_reminders_run ON ce_lesson_reminders(run_id,expires)",
        # Private oral questions never enter the lesson event stream. A new
        # incarnation of the same socket must not inherit a retired lease.
        """CREATE TABLE IF NOT EXISTS ce_draw_presence (
            run_id TEXT NOT NULL REFERENCES ce_runs(run_id), device_id TEXT NOT NULL REFERENCES ce_devices(device_id),
            epoch INTEGER NOT NULL, version INTEGER NOT NULL, seen_ms BIGINT NOT NULL,
            generation TEXT NOT NULL DEFAULT '', PRIMARY KEY(run_id,device_id))""",
        "CREATE INDEX IF NOT EXISTS ce_draw_recent ON ce_draw_presence(run_id,seen_ms)",
        """CREATE TABLE IF NOT EXISTS ce_draw_rounds (
            round_id TEXT PRIMARY KEY, run_id TEXT NOT NULL REFERENCES ce_runs(run_id), mode TEXT NOT NULL,
            active INTEGER NOT NULL, started_ms BIGINT NOT NULL)""",
        "CREATE UNIQUE INDEX IF NOT EXISTS ce_draw_active ON ce_draw_rounds(run_id) WHERE active=1",
        "CREATE INDEX IF NOT EXISTS ce_draw_run_rounds ON ce_draw_rounds(run_id)",
        """CREATE TABLE IF NOT EXISTS ce_draw_candidates (
            round_id TEXT NOT NULL REFERENCES ce_draw_rounds(round_id) ON DELETE CASCADE,
            actor BIGINT NOT NULL, PRIMARY KEY(round_id,actor))""",
        """CREATE TABLE IF NOT EXISTS ce_draw_results (
            result_id TEXT PRIMARY KEY, run_id TEXT NOT NULL REFERENCES ce_runs(run_id),
            round_id TEXT NOT NULL REFERENCES ce_draw_rounds(round_id) ON DELETE CASCADE,
            command_id TEXT NOT NULL, actor BIGINT NOT NULL, ordinal INTEGER NOT NULL,
            offering BIGINT NOT NULL, semester TEXT NOT NULL, created_ms BIGINT NOT NULL,
            confirmed INTEGER NOT NULL DEFAULT 0, confirmed_at_ms BIGINT,
            UNIQUE(run_id,command_id), UNIQUE(round_id,actor), UNIQUE(run_id,ordinal))""",
        "CREATE INDEX IF NOT EXISTS ce_draw_term ON ce_draw_results(offering,semester,actor)",
        """CREATE TABLE IF NOT EXISTS ce_draw_deliveries (
            result_id TEXT PRIMARY KEY REFERENCES ce_draw_results(result_id) ON DELETE CASCADE,
            run_id TEXT NOT NULL, device_id TEXT, epoch INTEGER NOT NULL, version INTEGER NOT NULL,
            state TEXT NOT NULL, revision INTEGER NOT NULL, expires_ms BIGINT NOT NULL,
            shown INTEGER NOT NULL DEFAULT 0, extended INTEGER NOT NULL DEFAULT 0, envelope TEXT)""",
        "CREATE INDEX IF NOT EXISTS ce_draw_private ON ce_draw_deliveries(run_id,device_id,expires_ms)",
        "CREATE INDEX IF NOT EXISTS ce_draw_pending ON ce_draw_deliveries(run_id,expires_ms)",
        """CREATE UNIQUE INDEX IF NOT EXISTS ce_draw_inflight ON ce_draw_deliveries(run_id)
            WHERE state IN ('pending','received','shown','more')""",
        """CREATE INDEX IF NOT EXISTS ce_draw_relay_expiry ON ce_draw_deliveries(expires_ms)
            WHERE envelope IS NOT NULL""",
        """CREATE TABLE IF NOT EXISTS ce_draw_commands (
            run_id TEXT NOT NULL, device_id TEXT NOT NULL, command_id TEXT NOT NULL, op TEXT NOT NULL,
            signature TEXT NOT NULL, result_id TEXT, target TEXT, denied INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY(run_id,device_id,command_id))""",
        """CREATE TABLE IF NOT EXISTS ce_draw_cancels (
            run_id TEXT NOT NULL, target TEXT NOT NULL, PRIMARY KEY(run_id,target))""",
        """CREATE TABLE IF NOT EXISTS ce_draw_retention (
            run_id TEXT PRIMARY KEY REFERENCES ce_runs(run_id), sweep_ms BIGINT NOT NULL,
            ledger_end_ms BIGINT NOT NULL DEFAULT 0)""",
        "CREATE INDEX IF NOT EXISTS ce_draw_sweep ON ce_draw_retention(sweep_ms)",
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
        """CREATE UNIQUE INDEX IF NOT EXISTS ce_assistant_stop_once ON ce_commands(run_id)
           WHERE action='assistant-stop'""",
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
        """CREATE TABLE IF NOT EXISTS ce_resource_grants (
            grant_id TEXT PRIMARY KEY, intent TEXT UNIQUE, role TEXT NOT NULL, actor BIGINT NOT NULL,
            web_digest TEXT, tool_id TEXT NOT NULL, revision BIGINT NOT NULL, digest TEXT NOT NULL,
            size_bytes BIGINT NOT NULL, purpose TEXT NOT NULL, device_id TEXT, run_id TEXT,
            epoch INTEGER, version INTEGER, node TEXT, offer TEXT, state TEXT NOT NULL, source TEXT,
            issued BIGINT NOT NULL, expires BIGINT NOT NULL, touched BIGINT NOT NULL, saved_at BIGINT)""",
        "CREATE INDEX IF NOT EXISTS ce_resource_history ON ce_resource_grants(role,actor,tool_id,revision,touched)",
        "CREATE INDEX IF NOT EXISTS ce_resource_age ON ce_resource_grants(expires)",
        "CREATE INDEX IF NOT EXISTS ce_resource_run ON ce_resource_grants(run_id, state, expires)",
        "CREATE INDEX IF NOT EXISTS ce_resource_queue ON ce_resource_grants(offer, state, touched)",
        """CREATE UNIQUE INDEX IF NOT EXISTS ce_resource_active ON ce_resource_grants(run_id)
            WHERE state='sharing'""",
        """CREATE TABLE IF NOT EXISTS ce_resource_slots (
            run_id TEXT PRIMARY KEY, grant_id TEXT NOT NULL, expires BIGINT NOT NULL,
            stream_id TEXT, stream_until BIGINT NOT NULL DEFAULT 0)""",
        """CREATE TABLE IF NOT EXISTS ce_recordings (
            recording_id TEXT PRIMARY KEY, run_id TEXT NOT NULL REFERENCES ce_runs(run_id),
            owner_id BIGINT NOT NULL, created BIGINT NOT NULL, current_rev INTEGER NOT NULL, withdrawn BIGINT)""",
        "CREATE INDEX IF NOT EXISTS ce_recordings_run ON ce_recordings(run_id,owner_id)",
        """CREATE TABLE IF NOT EXISTS ce_revisions (
            recording_id TEXT NOT NULL REFERENCES ce_recordings(recording_id), rev INTEGER NOT NULL,
            base_rev INTEGER NOT NULL, consent_at BIGINT NOT NULL, model_ok INTEGER NOT NULL,
            sealed BIGINT, total INTEGER, duration_ms INTEGER, digest TEXT, watermark INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY(recording_id,rev))""",
        """CREATE TABLE IF NOT EXISTS ce_instant_minutes (
            recording_id TEXT NOT NULL, rev INTEGER NOT NULL, content TEXT NOT NULL,
            PRIMARY KEY(recording_id,rev),
            FOREIGN KEY(recording_id,rev) REFERENCES ce_revisions(recording_id,rev))""",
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

    # Standalone client labs do not mount the live classroom. A full install
    # creates its activity table before this migration.
    from ..services.account_control_service import table_exists
    if table_exists(conn, "classroom_live_activities"):
        conn.execute("""CREATE TABLE IF NOT EXISTS ce_activity_links (
            activity_id BIGINT PRIMARY KEY REFERENCES classroom_live_activities(id) ON DELETE CASCADE,
            draft_id TEXT NOT NULL UNIQUE, run_id TEXT NOT NULL, lesson BIGINT NOT NULL,
            offering BIGINT NOT NULL, teacher BIGINT NOT NULL, parent_activity BIGINT
                REFERENCES classroom_live_activities(id) ON DELETE SET NULL, created BIGINT NOT NULL)""")
        conn.execute("CREATE INDEX IF NOT EXISTS ce_quiz_retest ON ce_activity_links(run_id,parent_activity)")
