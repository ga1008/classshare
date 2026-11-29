STUDENT_STATUS_ACTIVE = "active"
STUDENT_STATUS_SUSPENDED = "suspended"

STUDENT_STATUS_LABELS = {
    STUDENT_STATUS_ACTIVE: "在读",
    STUDENT_STATUS_SUSPENDED: "休学",
}


def normalize_student_enrollment_status(value) -> str:
    normalized = str(value or "").strip().lower()
    if normalized in {"suspended", "休学"}:
        return STUDENT_STATUS_SUSPENDED
    return STUDENT_STATUS_ACTIVE


def student_enrollment_status_label(value) -> str:
    return STUDENT_STATUS_LABELS.get(
        normalize_student_enrollment_status(value),
        STUDENT_STATUS_LABELS[STUDENT_STATUS_ACTIVE],
    )


def is_active_student_status(value) -> bool:
    return normalize_student_enrollment_status(value) == STUDENT_STATUS_ACTIVE


def lock_student_participation(conn, student_id: int) -> bool:
    """Hold a shared actor lock while writing participation without a student foreign key."""
    from ..db.connection import begin_immediate_transaction, get_configured_db_engine

    engine = get_configured_db_engine()
    if engine == "sqlite" and not conn.in_transaction:
        begin_immediate_transaction(conn)
    suffix = " FOR KEY SHARE" if engine == "postgres" else ""
    return conn.execute("SELECT id FROM students WHERE id=?" + suffix, (student_id,)).fetchone() is not None
