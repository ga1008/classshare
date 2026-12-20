"""Candidate eligibility is independent of grades, attendance and participation scores."""

import secrets
import unicodedata
from collections import Counter
from datetime import date, datetime, timedelta, timezone

from ..dependencies import build_session_user_key
from . import classecho_identity as auth
from .academic_service import CHINA_TZ
from .account_control_service import row_allows_human_auth, table_exists
from .ai_workspace_policy import students_with_active_exam
from .offering_membership_service import offering_student_where

LEASE_MS = 5000


def choose(eligible, previously_drawn):
    # Preserve one chance per actor, even when the student has several devices.
    return secrets.choice(sorted(eligible - previously_drawn or eligible)) if eligible else None


def _term(c, run, now):
    """The explicit feature grant also requires a known end of retention."""
    if not auth.enabled("DRAW_SEMESTER") or not table_exists(c, "academic_semesters"):
        return "", 0
    if "semester_id" not in {x[0] for x in c.execute("SELECT * FROM class_offerings WHERE 1=0").description}:
        return "", 0
    term = c.execute(
        """SELECT s.id,s.start_date,s.end_date FROM academic_semesters s
           JOIN class_offerings o ON o.semester_id=s.id AND o.teacher_id=s.teacher_id
           WHERE o.id=? AND o.teacher_id=?""", (run["offering"], run["teacher"])
    ).fetchone()
    if not term:
        return "", 0
    try:
        start = date.fromisoformat(str(term["start_date"]))
        end = date.fromisoformat(str(term["end_date"]))
        if not start <= datetime.fromtimestamp(now / 1000, CHINA_TZ).date() <= end:
            return "", 0
        cutoff = datetime.combine(end + timedelta(days=1), datetime.min.time(), tzinfo=CHINA_TZ)
    except (OverflowError, ValueError):
        return "", 0
    # A partial ledger is not evidence of zero previous draws.
    if c.execute("SELECT 1 FROM ce_draw_results WHERE offering=? AND semester='' LIMIT 1",
                 (run["offering"],)).fetchone():
        return "", 0
    return str(term["id"]), max(run["expires"] * 1000, int(cutoff.timestamp()) * 1000)


def _students(c, offering):
    # Legacy installations may lack control_mode and/or the registry.
    exclude = ("AND NOT EXISTS (SELECT 1 FROM wanderer_agents w WHERE w.student_id=s.id)"
               if table_exists(c, "wanderer_agents") else "")
    columns = {column[0] for column in c.execute("SELECT * FROM students WHERE 1=0").description}
    control = ",s.control_mode" if "control_mode" in columns else ""
    rows = c.execute(
        f"""SELECT s.id,s.name,s.student_id_number,s.hashed_password,s.password_reset_required,
                   s.enrollment_status{control} FROM class_offerings o JOIN students s ON {offering_student_where()}
            WHERE o.id=? AND COALESCE(s.enrollment_status,'active')='active' {exclude}""", (offering,)
    )
    members = {row["id"]: row for row in rows if row_allows_human_auth(row)}
    ids = list(members)
    for start in range(0, len(ids), 500):
        for blocked in students_with_active_exam(c, ids[start:start + 500]):
            members.pop(blocked, None)
    return members


def _names(members):
    # Only the current teacher sees this label. Don't persist names or expose
    # full login identifiers. Use stable numbering if suffixes also collide.
    labels = {actor: "".join(ch for ch in row["name"] or ""
                             if not unicodedata.category(ch).startswith("C")).strip()[:64] or "同学"
              for actor, row in members.items()}
    repeated = Counter(labels.values())
    marked = {}
    for actor, name in labels.items():
        digits = str(members[actor]["student_id_number"] or "")
        tail = digits[-4:]
        if repeated[name] > 1 and len(digits) > 4 and tail.isascii() and tail.isdigit():
            name += " · " + tail
        marked[actor] = name
    collisions = Counter(marked.values())
    order = Counter()
    for actor in sorted(marked):
        label = marked[actor]
        if collisions[label] > 1:
            order[label] += 1
            marked[actor] = f"{label} ({order[label]})"
    return marked


def _web_devices(c, run):
    from . import classecho_actions

    if not classecho_actions.available() or not classecho_actions.allowed("login"):
        return set()
    # Do not take a user's Web lock while holding the classroom writer lock.
    # The recipient's own authenticated fetch validates the session again.
    rows = c.execute(
        """SELECT h.actor,h.issued_device,h.web_digest,s.session_id,s.session_user_key
            FROM ce_handoffs h
            JOIN ce_draw_presence p ON p.device_id=h.issued_device AND p.run_id=?
            JOIN user_sessions s ON s.user_id=CAST(h.actor AS TEXT) AND s.role=h.role
            WHERE h.state='done' AND h.action='login' AND h.role='student' AND h.offering=? AND h.lesson=?
            AND s.expires_at>?""",
        (run["run_id"], run["offering"], run["lesson"], datetime.now(timezone.utc).isoformat()),
    )
    return {row["issued_device"] for row in rows
            if row["session_id"] and row["web_digest"] == auth.digest(row["session_id"])
            and row["session_user_key"] == build_session_user_key(row["actor"], "student")}


def _devices(c, run, members, now):
    rid = run["run_id"]
    rows = c.execute(
        """SELECT d.actor,d.device_id,d.stamp,d.binding_id,d.bound_at,p.seen_ms
           FROM ce_devices d JOIN ce_participants m ON m.device_id=d.device_id
           LEFT JOIN ce_draw_presence p ON p.run_id=m.run_id AND p.device_id=d.device_id
               AND p.epoch=? AND p.version=?
           WHERE m.run_id=? AND m.departed IS NULL AND m.role='student' AND d.role=m.role
               AND m.actor=d.actor AND d.revoked IS NULL AND d.expires>?
               AND (d.bound_run IS NULL OR d.bound_run=m.run_id)
           ORDER BY COALESCE(p.seen_ms,0) DESC,d.device_id""",
        (run["epoch"], run["version"], rid, now // 1000),
    ).fetchall()
    web = _web_devices(c, run) if any(d["stamp"].startswith("web1:") for d in rows) else set()
    linked = set()
    if any(d["binding_id"] is not None for d in rows):
        linked = {x["device_id"] for x in c.execute(
            """SELECT d.device_id FROM ce_participants p JOIN ce_devices d ON d.device_id=p.device_id
               JOIN wechat_bindings b ON b.id=d.binding_id AND b.bound_at=d.bound_at
               WHERE p.run_id=? AND b.user_role=d.role AND b.user_pk=d.actor AND b.status='active'""", (rid,)
        )}
    presenting_now = presenting(c, run, now)
    present, live, preferred = set(), set(), {}
    for d in rows:
        actor, device = d["actor"], d["device_id"]
        student = members.get(actor)
        if (student is None or not student["hashed_password"] or student["password_reset_required"]
                or d["binding_id"] is not None and device not in linked):
            continue
        stamp = auth.digest(student["hashed_password"])
        if d["stamp"] != stamp and not (d["stamp"] == "web1:" + stamp and device in web):
            continue
        present.add(actor)
        if (actor not in presenting_now and d["seen_ms"] is not None
                and 0 <= now - d["seen_ms"] < LEASE_MS):
            live.add(device)
            preferred.setdefault(actor, device)
    return present, live, preferred


def presenting(c, run, now):
    return {item["actor"] for item in c.execute(
        """SELECT d.actor FROM ce_lan_jobs j JOIN ce_lan_nodes n ON n.run_id=j.run_id AND n.node=j.source
           JOIN ce_devices d ON d.device_id=n.device_id
           WHERE j.run_id=? AND j.kind='present' AND j.phase IN ('ready','live')
             AND j.expires>? AND d.role='student'""", (run["run_id"], now // 1000)
    )}


class Pool:
    def __init__(self, c, run, now):
        rid = run["run_id"]
        members = _students(c, run["offering"])
        self.names = _names(members)
        self.present, self.live, self.device = _devices(c, run, members, now)
        if not auth.in_cohort("student", run["offering"]):
            self.device.clear()
            self.live.clear()
        self.semester, self.term_end_ms = _term(c, run, now)
        self.round = c.execute("SELECT * FROM ce_draw_rounds WHERE run_id=? AND active=1", (rid,)).fetchone()
        self.remaining = set()
        self.exhausted = False
        if self.round:
            frozen = c.execute(
                """SELECT a.actor,r.result_id FROM ce_draw_candidates a LEFT JOIN ce_draw_results r
                   ON r.round_id=a.round_id AND r.actor=a.actor WHERE a.round_id=?""",
                (self.round["round_id"],),
            ).fetchall()
            unused = {item["actor"] for item in frozen if item["result_id"] is None}
            self.exhausted = bool(frozen) and not unused
            self.remaining = self.eligible(self.round["mode"]) & unused
        where, args = (("offering=? AND semester=?", (run["offering"], self.semester))
                       if self.semester else ("run_id=?", (rid,)))
        self.totals = {r["actor"]: (r["n"], r["answers"]) for r in c.execute(
            f"SELECT actor,COUNT(*) AS n,SUM(confirmed) AS answers FROM ce_draw_results WHERE {where} GROUP BY actor",
            args,
        )}

    def eligible(self, mode):
        return set(self.device if mode == "online" else self.names)

    def pick(self):
        return choose(self.remaining, self.totals.keys() if self.semester else set())
