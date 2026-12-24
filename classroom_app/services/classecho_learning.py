"""Classroom handoffs. No business submissions, transcript transport over the
bridge, or attendance writes. Every reference is scoped and checked on use.
"""

import secrets
from datetime import datetime

from fastapi import HTTPException

from .. import dependencies
from . import classecho_companion as comp
from . import classecho_evidence as ev
from . import classecho_identity as auth
from . import classecho_lan as lan
from . import classecho_runs as runs
from . import poll_service as polls

TABS = {
    "poll": "polls",
    "quiz": "interaction",
    "qna": "interaction",
    "discussion": "discussion",
}


def available():
    return comp.available() and auth.enabled("LEARNING")


def check(kind=None):
    if not available() or (
        kind in ("archive", "review") and not (auth.enabled("EVIDENCE") and auth.permitted("RECORDING_LINK"))
    ):
        raise HTTPException(404, "课堂协同未开放")


def stale():
    raise HTTPException(409, "课堂或实录已变化，请刷新")


def _budget(c, d):
    auth.limit(c, "lesson", [d["role"], d["actor"]], 90)
    if secrets.randbelow(32) == 0:
        c.execute("DELETE FROM ce_lesson_links WHERE expires<?", (auth.now() - 60,))
        # Keep request IDs while the original run can still accept a replay.
        now = auth.now()
        c.execute(
            """DELETE FROM ce_lesson_reminders WHERE expires<? AND NOT EXISTS (
               SELECT 1 FROM ce_runs r WHERE r.run_id=ce_lesson_reminders.run_id
               AND r.status<>'ended' AND r.expires>?)""", (now - 300, now)
        )


def _live(c, d, rid, epoch, version, *, write=False):
    r = runs.row(c, rid, write=True, shared=not write)
    if not auth.in_cohort(d["role"], r["offering"]):
        comp._reject()
    if (
        (r["epoch"], r["version"]) != (epoch, version)
        or r["status"] != "live"
        or r["expires"] <= auth.now()
    ):
        stale()
    if (
        not runs._member(c, d, rid)
        or (d["role"] == "teacher" and d["device_id"] != r["host"])
        or not runs._host_valid(c, r)
    ):
        comp._reject()
    runs._scope(c, d, r["offering"], r["lesson"])
    return r


def remind(token, rid, cmd):
    check()
    with auth.transaction() as c:
        d = auth.bearer(c, token, write=True)
        if d["role"] != "teacher":
            comp._reject()
        _budget(c, d)
        r = _live(c, d, rid, cmd.epoch, cmd.version, write=True)
        existing = c.execute(
            "SELECT * FROM ce_lesson_reminders WHERE request_id=?", (cmd.request_id,)
        ).fetchone()
        if existing and (
            existing["run_id"],
            existing["host"],
            existing["epoch"],
            existing["version"],
        ) != (rid, d["device_id"], cmd.epoch, cmd.version):
            stale()
        if cmd.kind == "stop":
            if not existing or cmd.target:
                stale()
            c.execute(
                "UPDATE ce_lesson_reminders SET stopped=COALESCE(stopped,?) WHERE request_id=?",
                (auth.now(), cmd.request_id),
            )
            return {"stopped": True}
        if (cmd.kind == "remind") != bool(cmd.target):
            stale()
        target = None
        if cmd.target:
            lan._check(c, d, rid, cmd, False)
            node = lan._nodes(c, r).get(cmd.target)
            if not node or node["role"] != "student":
                comp._reject()
            target = node["device_id"]
        if existing:
            if (
                existing["stopped"]
                or existing["expires"] <= auth.now()
                or (existing["kind"], existing["target"]) != (cmd.kind, target)
            ):
                stale()
            return {"expires": existing["expires"]}
        until = min(
            auth.now() + 180,
            r["expires"],
            r["policy_until"] if target else r["expires"],
        )
        c.execute(
            """UPDATE ce_lesson_reminders SET stopped=? WHERE run_id=? AND stopped IS NULL
            AND (target=? OR (target IS NULL AND kind=?))""",
            (auth.now(), rid, target, cmd.kind),
        )
        inserted = c.execute(
            """INSERT INTO ce_lesson_reminders(request_id,run_id,epoch,version,host,target,kind,expires)
          VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(request_id) DO NOTHING""",
            (
                cmd.request_id,
                rid,
                cmd.epoch,
                cmd.version,
                d["device_id"],
                target,
                cmd.kind,
                until,
            ),
        )
        if inserted.rowcount != 1:
            stale()
        return {"expires": until}


def invitations(c, d, r):
    # Invoked only after live membership + current exam/scope checks. No names,
    # voter identities, choices, counts, question text or stable business IDs.
    if not auth.in_cohort(d["role"], r["offering"]):
        return []
    actor = d["actor"]
    items = []

    def add(kind, key, expires=None):
        ref = auth.digest(
            auth.canonical(
                [r["run_id"], r["epoch"], r["version"], d["device_id"], kind, key]
            )
        )[:32]
        items.append(
            {
                "ref": ref,
                "kind": kind,
                "expires": min(expires or r["expires"], r["expires"]),
            }
        )

    # Fetch the bounded candidates together. Each branch applies its original
    # audience filter before LIMIT. No cross-student cache or per-poll reads.
    rows = c.execute(
        """WITH notices AS (
            SELECT kind, request_id, expires FROM ce_lesson_reminders
            WHERE run_id=? AND epoch=? AND version=? AND host=? AND stopped IS NULL
            AND expires>? AND (target IS NULL OR target=?) ORDER BY expires DESC LIMIT 2
        ), activity AS (
            SELECT a.id,a.kind,a.updated_at FROM classroom_live_activities a
            WHERE a.class_offering_id=? AND a.status='active' AND a.kind IN ('quiz','qna')
            AND NOT EXISTS (SELECT 1 FROM classroom_live_responses b WHERE b.activity_id=a.id AND b.student_id=?)
            ORDER BY a.updated_at DESC,a.id DESC LIMIT 1
        ), eligible AS (
            SELECT p.id,p.updated_at,p.deadline_at,p.audience_scope FROM polls p
            JOIN poll_assignments a ON p.id=a.poll_id AND a.class_offering_id=?
            WHERE p.status='active' AND (p.audience_scope='class' OR (p.audience_scope='custom' AND EXISTS
              (SELECT 1 FROM poll_participants m WHERE m.poll_id=p.id AND m.student_id=?)))
            AND NOT EXISTS (SELECT 1 FROM poll_ballots b WHERE b.poll_id=p.id AND b.voter_id=?)
            ORDER BY p.updated_at DESC,p.id DESC LIMIT 12
        )
        SELECT 0 AS bucket,kind,request_id,expires,NULL AS id,NULL AS updated_at,
               CAST(NULL AS TEXT) AS deadline_at,NULL AS audience_scope FROM notices
        UNION ALL SELECT 1,kind,NULL,NULL,id,updated_at,NULL,NULL FROM activity
        UNION ALL SELECT 2,'poll',NULL,NULL,id,updated_at,deadline_at,audience_scope FROM eligible
        ORDER BY bucket,expires DESC,updated_at DESC,id DESC""",
        (
            r["run_id"], r["epoch"], r["version"], r["host"], auth.now(), d["device_id"],
            r["offering"], actor, r["offering"], actor, actor,
        ),
    ).fetchall()
    excluded = polls.confirmed_retake_polls(
        c, [row["id"] for row in rows if row["audience_scope"] == "class"], actor
    )
    for row in rows:
        kind = row["kind"]
        if row["bucket"] == 0:
            add(kind, row["request_id"], row["expires"])
            continue
        key = [row["id"], str(row["updated_at"])]
        if kind != "poll":
            add(kind, key)
            continue
        raw = row["deadline_at"]
        if row["id"] in excluded or polls._deadline_passed(raw):
            continue
        try:
            deadline = int(datetime.fromisoformat(str(raw).strip()).timestamp()) if raw else None
        except (ValueError, OverflowError, OSError):
            continue
        add(kind, key, deadline)
        break
    return items


def _candidate(c, d, r, kind, ref):
    if (
        d["role"] != "student"
        or kind not in TABS
        or not any(i["kind"] == kind and i["ref"] == ref for i in invitations(c, d, r))
    ):
        stale()


def _issue(c, d, session, kind, offering, lesson, r, ref=None, rev=None, seq=None):
    key = secrets.token_hex(16)
    c.execute(
        """INSERT INTO ce_lesson_links(link_id,actor,role,web_digest,device_id,kind,
        offering,lesson,run_id,epoch,version,ref,rev,seq,expires) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (
            auth.digest(key),
            d["actor"],
            d["role"],
            session,
            d.get("device_id"),
            kind,
            offering,
            lesson,
            r.get("run_id"),
            r.get("epoch"),
            r.get("version"),
            ref,
            rev,
            seq,
            auth.now() + (30 if kind in TABS else 60),
        ),
    )
    return key


def _link(c, key, *, consume=True):
    item = c.execute(
        "SELECT * FROM ce_lesson_links WHERE link_id=?"
        + (auth.lock(c) if consume else ""),
        (auth.digest(key),),
    ).fetchone()
    if not item or item["expires"] <= auth.now():
        raise HTTPException(410, "入口已过期，请重新打开")
    if not auth.in_cohort(item["role"], item["offering"]):
        comp._reject()
    return item


def _match(c, d, item):
    if (
        (item["actor"], item["role"]) != (d["actor"], d["role"])
        or item["device_id"] not in (None, d["device_id"])
        or item["web_digest"] != comp._session(c, d)
    ):
        comp._reject()


def _bound(c, web, item):
    if (
        not web
        or not web.get("session_id")
        or auth.digest(web["session_id"]) != item["web_digest"]
        or (int(web["id"]), web["role"]) != (item["actor"], item["role"])
    ):
        comp._reject()
    row = c.execute(
        "SELECT * FROM ce_devices WHERE device_id=? AND revoked IS NULL AND expires>?"
        + auth.lock(c, True),
        (item["device_id"], auth.now()),
    ).fetchone()
    if not row:
        comp._reject()
    d = dict(row)
    _match(c, d, item)
    d["user"] = auth.validate(c, d)
    return d


def visit(token, rid, cmd):
    check()
    with auth.transaction() as c:
        d = auth.bearer(c, token, write=True)
        _budget(c, d)
        r = _live(c, d, rid, cmd.epoch, cmd.version)
        _candidate(c, d, r, cmd.kind, cmd.ref)
        return {
            "link": _issue(
                c,
                d,
                comp._session(c, d),
                cmd.kind,
                r["offering"],
                r["lesson"],
                r,
                cmd.ref,
            )
        }


def follow(request, key):
    check()
    web = dependencies.verify_token(request.cookies.get("access_token"))
    with auth.transaction() as c:
        item = _link(c, key)
        if item["kind"] not in TABS or item["claimed"]:
            stale()
        d = _bound(c, web, item)
        r = _live(c, d, item["run_id"], item["epoch"], item["version"])
        _candidate(c, d, r, item["kind"], item["ref"])
        c.execute(
            "UPDATE ce_lesson_links SET claimed=? WHERE link_id=?",
            (auth.now(), item["link_id"]),
        )
        return f"/classroom/{r['offering']}?tab={TABS[item['kind']]}"


def prepare(request, cmd):
    check(cmd.action)
    web = comp.web_identity(request, "lesson-v1")
    if web["role"] != "teacher" or not auth.in_cohort(web["role"], cmd.offering):
        comp._reject()
    with auth.transaction() as c:
        d = {"role": "teacher", "actor": int(web["id"])}
        d["user"], _ = auth.active_account(c, "teacher", d["actor"])
        _budget(c, d)
        session = comp._session(c, d, auth.digest(web["session_id"]))
        if session != auth.digest(web["session_id"]):
            comp._reject()
        historic = cmd.action in ("archive", "review")
        r = (
            runs._scope(
                c, d, cmd.offering, cmd.lesson, historic=historic, project=not historic
            )
            or {}
        )
        if not historic and r["status"] != "live":
            stale()
        return {
            "intent": _issue(
                c,
                d,
                session,
                cmd.action,
                cmd.offering,
                cmd.lesson,
                r,
                cmd.rec,
                cmd.rev,
                cmd.seq,
            )
        }


def _sealed(c, d, item, rec, rev):
    a = ev._get(c, d, rec)
    r = runs.row(c, a["run_id"])
    if a["current_rev"] != rev or (r["offering"], r["lesson"]) != (
        item["offering"],
        item["lesson"],
    ):
        stale()
    v = ev._version(c, rec, rev)
    if not v or not v["sealed"]:
        stale()
    return a["run_id"], v


def claim(token, cmd):
    check(cmd.action)
    with auth.transaction() as c:
        d = comp._device(c, token)
        _budget(c, d)
        item = _link(c, cmd.intent)
        if d["role"] != "teacher" or (
            item["kind"],
            item["offering"],
            item["lesson"],
        ) != (cmd.action, cmd.offering, cmd.lesson):
            comp._reject()
        _match(c, d, item)
        reply = {"run_id": item["run_id"]}
        if cmd.action in ("archive", "review"):
            if d["public_device"]:
                comp._reject()
            runs._scope(c, d, cmd.offering, cmd.lesson, historic=True)
            if cmd.action == "review":
                rec, rev, seq = item["ref"], item["rev"], item["seq"]
                rid, v = _sealed(c, d, item, rec, rev)
                segment = ev._page(c, rec, rev, seq - 1, 1)
                if not segment or segment[0]["seq"] != seq:
                    stale()
                reply.update(
                    run_id=rid,
                    rec=rec,
                    rev=rev,
                    seq=seq,
                    digest=v["digest"],
                    start_ms=segment[0]["start_ms"],
                    end_ms=segment[0]["end_ms"],
                )
        else:
            _live(c, d, item["run_id"], item["epoch"], item["version"])
        if cmd.preview:
            if cmd.action != "archive":
                stale()
            return {"ready": True}
        auth.mark_shared_web(c, d, item["web_digest"])
        if cmd.action == "archive" and not item["claimed"]:
            # A new explicit approval from the personal native client. Replays
            # must never remove a later public-device restriction. Station links remain authoritative.
            c.execute("DELETE FROM ce_teacher_boundaries WHERE actor=? AND web_digest=?",
                      (d["actor"], item["web_digest"]))
            c.execute(
                "DELETE FROM ce_shared_teacher_web WHERE actor=? AND web_digest=?",
                (d["actor"], item["web_digest"]),
            )
        if cmd.action == "bookmark":
            reply["replay"] = bool(item["claimed"])
        if not item["claimed"]:
            c.execute(
                "UPDATE ce_lesson_links SET device_id=?,claimed=?,expires=? WHERE link_id=?",
                (
                    d["device_id"],
                    auth.now(),
                    auth.now() + (180 if cmd.action == "archive" else 60),
                    item["link_id"],
                ),
            )
        return reply


def archive(request, cmd):
    check("archive")
    web = comp.web_identity(request, "lesson-v1")
    with auth.transaction() as c:
        # Read an immutable approved ticket without a write lock. A native
        # claim takes its device lock first, so do not reverse that order here.
        item = _link(c, cmd.intent, consume=False)
        if item["kind"] != "archive" or not item["claimed"]:
            comp._reject()
        d = _bound(c, web, item)
        if d["role"] != "teacher" or d["public_device"]:
            comp._reject()
        auth.require_personal_web(c, d["actor"], item["web_digest"])
        _budget(c, d)
        runs._scope(c, d, item["offering"], item["lesson"], historic=True)
        if not cmd.rec and not cmd.rev:
            result = ev.archive(
                c, d, cmd.after, scope=(item["offering"], item["lesson"])
            )
        else:
            if not cmd.rec or not cmd.rev:
                stale()
            _, v = _sealed(c, d, item, cmd.rec, cmd.rev)
            result = {
                "agent_ok": bool(
                    v["model_ok"] and ev._context(c, cmd.rec, cmd.rev)["agent_ok"]
                ),
                "total": v["total"],
                "digest": v["digest"],
                "segments": [
                    {
                        k: s[k]
                        for k in ("seq", "start_ms", "end_ms", "body", "uncertain")
                    }
                    for s in ev._page(c, cmd.rec, cmd.rev, cmd.after, 10)
                ],
            }
        return {**result, "remaining": max(0, item["expires"] - auth.now())}
