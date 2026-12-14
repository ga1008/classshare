"""Additive schema shared by SQLite and PostgreSQL. Blobs live in the global store."""


def ensure_software_tools_schema(conn):
    for sql in (
        """CREATE TABLE IF NOT EXISTS software_tools (
            id TEXT PRIMARY KEY,
            teacher_id BIGINT NOT NULL REFERENCES teachers(id) ON DELETE CASCADE,
            file_hash TEXT NOT NULL CHECK(length(file_hash)=64),
            file_size BIGINT NOT NULL CHECK(file_size>0),
            filename TEXT NOT NULL, name TEXT NOT NULL, version TEXT NOT NULL,
            platform TEXT NOT NULL, introduction TEXT NOT NULL, instructions TEXT NOT NULL,
            scope_level TEXT NOT NULL DEFAULT 'private'
                CHECK(scope_level IN ('private','class','department','college','school','public')),
            school_code TEXT NOT NULL, school_name TEXT NOT NULL,
            college TEXT NOT NULL, department TEXT NOT NULL,
            created_at BIGINT NOT NULL, updated_at BIGINT NOT NULL,
            revision BIGINT NOT NULL DEFAULT 1,
            UNIQUE(teacher_id,file_hash))""",
        "CREATE INDEX IF NOT EXISTS software_content ON software_tools(file_hash)",
        "CREATE INDEX IF NOT EXISTS software_scope ON software_tools(scope_level,school_code,updated_at)",
        "CREATE INDEX IF NOT EXISTS software_recent ON software_tools(updated_at,id)",
        """CREATE TABLE IF NOT EXISTS software_tool_classes (
            tool_id TEXT NOT NULL REFERENCES software_tools(id) ON DELETE CASCADE,
            class_id BIGINT NOT NULL REFERENCES classes(id) ON DELETE CASCADE,
            PRIMARY KEY(tool_id,class_id))""",
        "CREATE INDEX IF NOT EXISTS software_class ON software_tool_classes(class_id,tool_id)",
        # Only a verified upload holds a global blob reference. The claimed digest
        # of an unfinished upload must never pin an arbitrary private object.
        """CREATE TABLE IF NOT EXISTS software_uploads (
            id TEXT PRIMARY KEY, teacher_id BIGINT NOT NULL REFERENCES teachers(id) ON DELETE CASCADE,
            digest TEXT NOT NULL, file_size BIGINT NOT NULL CHECK(file_size>0),
            filename TEXT NOT NULL, received BIGINT NOT NULL DEFAULT 0,
            file_hash TEXT, expires BIGINT NOT NULL,
            CHECK(received BETWEEN 0 AND file_size),
            CHECK(file_hash IS NULL OR (file_hash=digest AND received=file_size)),
            UNIQUE(teacher_id,digest))""",
        "CREATE INDEX IF NOT EXISTS software_pending ON software_uploads(expires)",
        "CREATE INDEX IF NOT EXISTS software_pending_blob ON software_uploads(file_hash)",
    ):
        conn.execute(sql)
