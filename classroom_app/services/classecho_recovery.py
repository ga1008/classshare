"""Run in the offline restored database transaction before starting any workers."""

from . import classecho_identity as auth


def revoke_restored_grants(c):
    """Retain teaching records and receipts. Invalidate restored short-lived authority."""
    now = auth.now()
    counts = {}
    for table in (
        "ce_remote_controls",
        "ce_review_proofs",
        "ce_station_keys",
        "ce_locators",
        "ce_surface_tickets",
        "ce_lesson_links",
    ):
        counts[table] = c.execute("DELETE FROM " + table).rowcount
    counts["pairs"] = c.execute(
        """UPDATE ce_remote_pairs SET state='revoked',proof=NULL,near_host='',slot='',phone_link=NULL,
           host_link=NULL,revision=revision+1,revoked=?,purge=? WHERE state<>'revoked'""",
        (now, now + 86400),
    ).rowcount
    counts["devices"] = c.execute("UPDATE ce_devices SET revoked=? WHERE revoked IS NULL", (now,)).rowcount
    counts["codes"] = c.execute(
        "UPDATE ce_challenges SET state='cancelled' WHERE state NOT IN ('cancelled','redeemed')"
    ).rowcount
    counts["handoffs"] = c.execute(
        "UPDATE ce_handoffs SET deadline=0,proof=NULL,ticket=NULL WHERE deadline>0"
    ).rowcount
    # An independent ordinary login unrelated to any ClassEcho shared grant stays intact.
    count = 0
    for row in c.execute("SELECT * FROM user_sessions WHERE role='teacher'").fetchall():
        if row["session_user_key"].startswith("ce-station:") or auth.shared_teacher_web(
            c, int(row["user_id"]), auth.digest(row["session_id"])
        ):
            count += c.execute(
                "DELETE FROM user_sessions WHERE session_user_key=? AND session_id=?",
                (row["session_user_key"], row["session_id"]),
            ).rowcount
    counts["shared_web"] = count
    c.execute("UPDATE ce_station_links SET setup=NULL,setup_until=0,expires=0")
    return counts
