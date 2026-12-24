"""Private teacher drafts. Only the web confirmation can create a classroom activity."""

import hmac
import re
import secrets
import unicodedata
from contextlib import contextmanager
from types import SimpleNamespace

from fastapi import HTTPException

from .. import dependencies
from ..schemas import classecho as model
from . import classecho_assistant as assistant
from . import classecho_companion as companion
from . import classecho_identity as auth
from . import classecho_insights as insights
from . import classecho_lesson_sources as sources
from . import classecho_pilot as pilot
from . import classecho_quiz_store as store
from . import classecho_surface as surface
from . import classroom_interaction_service as live
from .account_control_service import table_exists
from .account_credentials_service import lock_actor_authorization_transition
from .classecho_draw import ORAL_PENDING_SQL
from .offering_membership_service import offering_student_where
from .trusted_network_service import require_same_origin

DAY = 86400
# Superseded by a one-day tombstone when the real activity is deleted.
ACTIVITY_LIFETIME = 253402300799
TASK = "classecho_quiz_generation"
FRAME = ("run_id", "offering", "lesson", "epoch", "version")
TERMINAL = ("published", "discarded", "covered")


def reject(message="草稿或课次已变化，请重新核对", status=409):
    raise HTTPException(status, message)


def has_entry(c, user, offering):
    if user["role"] != "teacher" or not auth.enabled("ENABLED") or not auth.in_cohort("teacher", offering):
        return False
    return bool(
        (flags() and pilot.profile(offering))
        or (
            table_exists(c, "ce_assistant_drafts")
            and c.execute(
                "SELECT 1 FROM ce_assistant_drafts WHERE teacher=? AND offering=? AND expires>? LIMIT 1",
                (user["id"], offering, auth.now()),
            ).fetchone()
        )
    )


def flags():
    if not store.ready():
        return {}
    drafts = auth.enabled("QUIZ_DRAFTS")
    return {
        k: True
        for k, ok in (
            ("drafts", drafts),
            ("generation", drafts and auth.enabled("QUIZ_GENERATION")),
            ("review", auth.enabled("LESSON_REVIEW")),
        )
        if ok
    }


def require(kind):
    if kind not in flags():
        reject("本项功能暂未开放", 404)


def normal(c, run):
    if c.execute("SELECT 1 FROM ce_instant_runs WHERE run_id=?", (run["run_id"],)).fetchone():
        reject("临时课堂仅可本机预览", 403)


@contextmanager
def teacher(request, intent="quiz-v1"):
    require_same_origin(request)
    if (
        request.headers.get("x-classecho-intent") != intent
        or request.headers.get("authorization")
        or request.headers.get("sec-fetch-site", "same-origin") not in ("same-origin", "none")
        or (request.method != "GET" and not request.headers.get("origin"))
    ):
        companion._reject()
    web = dependencies.verify_token(request.cookies.get("access_token"))
    if not web or web.get("role") != "teacher" or not web.get("session_id"):
        companion._reject()
    uid = int(web["id"])
    with auth.transaction() as c:
        lock_actor_authorization_transition(c, role="teacher", user_id=uid)
        session = companion._session(c, {"role": "teacher", "actor": uid}, auth.digest(web["session_id"]))
        if not hmac.compare_digest(session, auth.digest(web["session_id"])):
            companion._reject()
        user, _ = auth.active_account(c, "teacher", uid)
        auth.limit(c, "quiz-web" if intent=="quiz-v1" else intent, uid, 180)
        yield c, user, session


def scope(c, uid, offering):
    if (
        not auth.in_cohort("teacher", offering)
        or not c.execute(
            "SELECT 1 FROM class_offerings WHERE id=? AND teacher_id=?", (offering, uid)
        ).fetchone()
    ):
        companion._reject()
    if assistant.exam_running(c, offering):
        reject("考试期间暂停助教", 403)


def authorize(c, row):
    # Same active device, membership, pilot, lesson, exam and one-way stop fences as the web bridge.
    r = surface._web_target(
        c,
        dict(row, device_id=row["host"], actor=row["teacher"]),
        SimpleNamespace(offering=row["offering"], lesson=row["lesson"]),
        "openAssistant",
    )
    normal(c, r)
    return r


def active(c, uid, offering, rid=None):
    row = c.execute(
        """SELECT * FROM ce_runs WHERE teacher=? AND offering=? AND status='live' AND expires>?"""
        + (" AND run_id=?" if rid else "")
        + " ORDER BY created DESC LIMIT 2",
        (uid, offering, auth.now(), *((rid,) if rid else ())),
    ).fetchall()
    if len(row) != 1:
        if rid:
            reject()
        return None
    return authorize(c, dict(row[0]))


def roster(c, offering):
    columns = {x[0] for x in c.execute("SELECT * FROM students WHERE 1=0").description}
    human = "AND LOWER(COALESCE(s.control_mode,'human'))<>'ai'" if "control_mode" in columns else ""
    exclude = (
        "AND NOT EXISTS(SELECT 1 FROM wanderer_agents w WHERE w.student_id=s.id)"
        if table_exists(c, "wanderer_agents")
        else ""
    )
    members = [
        x["id"]
        for x in c.execute(
            f"""SELECT s.id FROM class_offerings o JOIN students s ON {offering_student_where()}
        WHERE o.id=? AND COALESCE(s.enrollment_status,'active')='active' {human} {exclude} ORDER BY s.id""",
            (offering,),
        )
    ]
    return len(members), auth.digest(auth.canonical(members))


def checked(quiz):
    if not quiz:
        reject("请补全题干和选项", 422)
    prompt = quiz.prompt.strip()
    options = [s.strip() for s in quiz.options]
    if not prompt or not all(options) or quiz.correct >= len(options):
        reject("请填完整题干、选项并选择一个正确项", 422)
    if len({unicodedata.normalize("NFKC", s).casefold() for s in options}) != len(options):
        reject("选项内容不能重复", 422)
    if re.search(
        r"(?:正确答案|答案为|正确选项|参考答案)\s*[:：是为]?\s*[A-H]|(?:学生姓名|学号)[:：]|\x00",
        prompt,
        re.IGNORECASE,
    ):
        reject("请移除题干中的答案或身份信息", 422)
    return {
        "title": quiz.title.strip() or "随堂测",
        "prompt": prompt,
        "options": options,
        "correct": quiz.correct,
        "show_results": quiz.show_results,
    }


def note(raw):
    value = sources.clean(raw)
    if not value or value != raw.strip():
        reject("请核对文字，移除姓名、学号和敏感信息", 422)
    return value


def item(c, uid, key, *, lock=False):
    r = c.execute(
        "SELECT * FROM ce_assistant_drafts WHERE draft_id=? AND teacher=? AND expires>?"
        + (auth.lock(c) if lock else ""),
        (key, uid, auth.now()),
    ).fetchone()
    if not r:
        reject("草稿不存在或已过期", 404)
    return dict(r)


def view(row, *, detail=True):
    out = {
        k: row[k]
        for k in (
            *FRAME,
            "draft_id",
            "revision",
            "kind",
            "state",
            "activity_id",
            "parent_activity",
            "updated",
            "expires",
        )
    }
    if detail:
        out.update(store.read(row))
        out["source"] = row["source"]
    return out


def read_owned(c, uid, key):
    row = item(c, uid, key)
    scope(c, uid, row["offering"])
    if not c.execute(
        "SELECT 1 FROM class_offering_sessions WHERE id=? AND class_offering_id=?",
        (row["lesson"], row["offering"]),
    ).fetchone():
        companion._reject()
    # Recheck restored drafts against current grants.
    if row["kind"] == "quiz" and row["state"] not in TERMINAL and not valid_run(c, row):
        reject("本场草稿已失效", 404)
    return row


def valid_run(c, row):
    return c.execute(
        """SELECT 1 FROM ce_runs r JOIN ce_devices d ON d.device_id=r.host
        WHERE r.run_id=? AND r.status<>'ended' AND r.expires>? AND r.teacher=? AND r.host=?
        AND d.revoked IS NULL AND d.expires>? AND r.offering=? AND r.lesson=?""",
        (row["run_id"], auth.now(), row["teacher"], row["host"], auth.now(), row["offering"], row["lesson"]),
    ).fetchone() and not pilot.stopped(c, row["run_id"])


def _new(c, run, body):
    rid = run["run_id"]
    uid = run["teacher"]
    now = auth.now()
    sig = auth.digest(auth.canonical(body.model_dump()))
    old = c.execute(
        "SELECT * FROM ce_assistant_drafts WHERE run_id=? AND teacher=? AND command_id=?",
        (rid, uid, body.command_id),
    ).fetchone()
    if old:
        if old["fingerprint"] != sig or old["host"] != run["host"] or old["expires"] <= now:
            reject()
        return view(old)
    review = isinstance(body, model.ReviewNew)
    require("review" if review else "drafts")
    normal(c, run)
    if not review and roster(c, run["offering"])[0] == 0:
        reject("本班暂无在籍学生，可继续本机预览")
    key = secrets.token_hex(16)
    parent = oral = None
    source = "manual"
    data = {}
    state = "draft"
    if review:
        oral = body.oral_id
        if oral:
            if (
                not pilot.allowed(c, run, "draw")
                or not c.execute("SELECT 1" + ORAL_PENDING_SQL + " AND r.result_id=?", (rid, oral)).fetchone()
            ):
                reject("口答记录已变化")
            source = "oral"
        if body.decision == "keep":
            data["note"] = note(body.note)
        elif not oral or body.note:
            reject("只可单独处理本场口答", 422)
        else:
            state = "covered" if body.decision == "covered" else "discarded"
    else:
        parent = body.parent
        if (
            parent
            and not c.execute(
                """SELECT 1 FROM ce_activity_links WHERE run_id=? AND teacher=? AND activity_id=?""",
                (rid, uid, parent),
            ).fetchone()
        ):
            reject("只能关联本场已发布的检验题")
        if body.excerpt:
            if body.quiz is not None:
                reject("出题仅需核对后的节选", 422)
            require("generation")
            from . import classecho_quiz_jobs as jobs

            jobs.ready(c)
            auth.limit(c, "quiz-generation", uid, 4)
            if (
                c.execute(
                    "SELECT count(*) n FROM ce_assistant_drafts WHERE run_id=? AND source='ai'", (rid,)
                ).fetchone()["n"]
                >= 15
            ):
                reject("本场出题次数已用完，可继续手工出题", 429)
            state = "generating"
            source = "ai"
            data["excerpt"] = note(body.excerpt)
        else:
            data["quiz"] = checked(body.quiz)
            source = body.origin
    ttl = 7 * DAY if review and state == "draft" else DAY
    if not c.execute(
        """INSERT INTO ce_assistant_drafts
        (draft_id,run_id,offering,lesson,teacher,host,epoch,version,command_id,fingerprint,revision,kind,
         state,content,source,parent_activity,oral_id,created,updated,expires)
        VALUES(?,?,?,?,?,?,?,?,?,?,1,?,?,?,?,?,?,?,?,?) ON CONFLICT DO NOTHING RETURNING draft_id""",
        (
            key,
            rid,
            run["offering"],
            run["lesson"],
            uid,
            run["host"],
            run["epoch"],
            run["version"],
            body.command_id,
            sig,
            "review" if review else "quiz",
            state,
            store.seal(key, uid, data),
            source,
            parent,
            oral,
            now,
            now,
            now + ttl,
        ),
    ).fetchone():
        reject()
    if state == "generating":
        jobs.enqueue(c, key, uid, run["offering"])
    return view(item(c, uid, key))


def submit(token, rid, body):
    with assistant.host_frame(token, rid, body.epoch, body.version, "quiz-new") as (c, _, run, _):
        return _new(c, run, body)


def web_submit(request, offering, body):
    with teacher(request) as (c, user, _):
        r = active(c, int(user["id"]), offering, body.run_id)
        if (r["epoch"], r["version"]) != (body.epoch, body.version):
            reject()
        return _new(c, r, body)


def _update(c, uid, key, change, run=None):
    row = item(c, uid, key, lock=True)
    if row["state"] in TERMINAL or row["revision"] != change.revision:
        reject("草稿已由其他窗口更新，当前输入已保留")
    if run and any(row[k] != run[k] for k in FRAME):
        reject()
    review = row["kind"] == "review"
    data = {}
    state = "draft"
    if change.action == "discard":
        state = "discarded"
    elif change.action == "covered" and review:
        state = "covered"
    elif change.action == "cancel" and row["state"] == "generating":
        state = "failed"
    elif change.action == "save":
        require("review" if review else "drafts")
        if review and change.quiz is None:
            data["note"] = note(change.note)
        elif not review and not change.note:
            data["quiz"] = checked(change.quiz)
            previous = store.read(row)
            if "quote" in previous:
                data["quote"] = previous["quote"]
        else:
            reject()
    else:
        reject()
    if row["job_id"]:
        from .classecho_quiz_jobs import cancel

        cancel(c, row["job_id"])
    c.execute(
        """UPDATE ce_assistant_drafts SET content=?,revision=revision+1,state=?,updated=?,preview=NULL,
        expires=?,job_id=NULL WHERE draft_id=? AND revision=?""",
        (
            store.seal(key, uid, data),
            state,
            auth.now(),
            auth.now() + (7 * DAY if review and data else DAY),
            key,
            change.revision,
        ),
    )
    return view(item(c, uid, key))


def review_password(request, key, verified=None):
    with teacher(request) as (c,user,session):
        uid=int(user["id"])
        auth.require_personal_web(c,uid,session)
        row=read_owned(c,uid,key)
        if not auth.split_teacher() or row["kind"]!="review" or row["state"]!="draft" or valid_run(c,row):
            reject("复习范围已变化，请刷新",409)
        encoded=c.execute("SELECT hashed_password FROM teachers WHERE id=?", (uid,)).fetchone()[0]
        if verified is None:
            auth.limit(c,"review-reauth",uid,6)
            return session,encoded
        if verified!=(session,encoded):
            companion._reject()
        proof=secrets.token_hex(24)
        c.execute("""INSERT INTO ce_review_proofs(web_digest,actor,draft_id,proof,expires)
                  VALUES (?,?,?,?,?) ON CONFLICT(web_digest) DO UPDATE SET actor=excluded.actor,
                  draft_id=excluded.draft_id,proof=excluded.proof,expires=excluded.expires""",
                  (session,uid,key,auth.digest(auth.digest(encoded)+proof),auth.now()+300))
        return {"proof":proof}


def check_review_device(request, c, row, session):
    if row["kind"]!="review" or row["state"]!="draft" or valid_run(c,row):
        return
    uid=row["teacher"]
    auth.require_personal_web(c,uid,session)
    proof=request.headers.get("x-classecho-personal","")
    if auth.split_teacher():
        _, stamp=auth.active_account(c,"teacher",uid)
        if re.fullmatch("[a-f0-9]{48}",proof) and c.execute(
            """SELECT 1 FROM ce_review_proofs WHERE actor=? AND web_digest=? AND draft_id=?
            AND proof=? AND expires>?""",(uid,session,row["draft_id"],auth.digest(stamp+proof),auth.now())
        ).fetchone():
            return
    elif proof=="confirmed":
        return
    reject("请在本人设备重新核验教师身份",409)


def update(request, key, change):
    with teacher(request) as (c, user, session):
        uid = int(user["id"])
        row = read_owned(c, uid, key)
        check_review_device(request, c, row, session)
        run = authorize(c, row) if row["kind"] == "quiz" and change.action == "save" else None
        return _update(c, uid, key, change, run)


def device_edit(token, rid, key, frame, change=None):
    with assistant.host_frame(token, rid, frame.epoch, frame.version, "quiz-edit") as (c, d, run, _):
        row = item(c, d["actor"], key)
        if any(row[k] != run[k] for k in FRAME):
            reject()
        return _update(c, d["actor"], key, change, run) if change else view(row)


def pending(c, run):
    if not pilot.allowed(c, run, "draw") or not auth.enabled("LESSON_REVIEW"):
        return []
    return [
        dict(r)
        for r in c.execute(
            "SELECT r.result_id,r.ordinal"
            + ORAL_PENDING_SQL
            + """ AND NOT EXISTS (
            SELECT 1 FROM ce_assistant_drafts q WHERE q.run_id=r.run_id AND q.oral_id=r.result_id)
        ORDER BY r.ordinal DESC LIMIT 50""",
            (run["run_id"],),
        )
    ]


def list_owned(request, offering):
    with teacher(request) as (c, user, session):
        uid = int(user["id"])
        scope(c, uid, offering)
        run = None
        if flags() and pilot.profile(offering):
            try:
                run = active(c, uid, offering)
            except HTTPException as err:
                if err.status_code not in (401, 403, 404, 409, 410):
                    raise
        items = [
            dict(view(r, detail=False), lesson_name=r["lesson_name"] or "本课")
            for r in c.execute(
                """
            SELECT q.run_id,q.offering,q.lesson,q.epoch,q.version,q.draft_id,q.revision,q.kind,q.state,
                   q.activity_id,q.parent_activity,q.updated,q.expires,s.title AS lesson_name
            FROM ce_assistant_drafts q JOIN class_offering_sessions s ON s.id=q.lesson AND s.class_offering_id=q.offering
            WHERE q.teacher=? AND q.offering=? AND q.expires>? AND q.state NOT IN ('covered','discarded')
            ORDER BY q.updated DESC,q.draft_id LIMIT 100""",
                (uid, offering, auth.now()),
            )
        ]
        shared=auth.shared_teacher_web(c,uid,session)
        if shared:
            items=[item for item in items if item["kind"]!="review" or run and item["run_id"]==run["run_id"]]
        capabilities = flags() if run else {}
        if run and pilot.allowed(c, run, "insights"):
            capabilities["insights"] = True
        return {
            "teacher": uid,
            "items": items,
            "frame": {k: run[k] for k in FRAME} if run else None,
            "features": capabilities,
            "manage_review": "review" in flags(),
            "verify_review": auth.split_teacher(),
            "oral": pending(c, run) if run else [],
        }


def detail(request, key, receipt=False):
    with teacher(request) as (c, user, session):
        row = read_owned(c, int(user["id"]), key)
        check_review_device(request, c, row, session)
        out = view(row, detail=not receipt and (not row["activity_id"] or valid_run(c, row)))
        if row["activity_id"]:
            if c.execute(
                "SELECT 1 FROM ce_activity_links WHERE draft_id=? AND activity_id=?",
                (key, row["activity_id"]),
            ).fetchone():
                out["status"] = live.load_activity_detail(c, row["activity_id"], user)["status"]
            else:
                out.pop("quiz", None)
                out["status"] = "deleted"
        return out


def _proof(session, row, members, nonce):
    return (
        nonce
        + hmac.digest(
            session.encode(),
            auth.canonical(
                [
                    row[k]
                    for k in ("draft_id", "revision", "teacher", "host", *FRAME, "content", "parent_activity")
                ]
                + [members, nonce]
            ).encode(),
            "sha256",
        ).hex()[:24]
    )


def confirm(request, key, body, *, publish=False):
    with teacher(request) as (c, user, session):
        uid = int(user["id"])
        base = read_owned(c, uid, key)
        if base["kind"] != "quiz":
            reject("复习笔记不能发布为测验")
        if base["state"] == "published" and publish:
            if base["revision"] != body.revision or base["preview"] != body.confirmation:
                reject()
            return view(base, detail=False), None
        require("drafts")
        run = authorize(c, base)
        offering = run["offering"]
        live.lock_activity_offering(c, offering)
        row = item(c, uid, key, lock=True)
        if row["revision"] != body.revision:
            reject()
        if row["state"] == "published" and publish and row["preview"] == body.confirmation:
            return view(row, detail=False), None
        if row["state"] != "draft" or not pilot.allowed(c, run, "context"):
            reject()
        quiz = checked(model.QuizContent.model_validate(store.read(row)["quiz"]))
        size, members = roster(c, offering)
        if not size:
            reject("本班暂无可作答学生")
        nonce = body.confirmation[:8] if publish else secrets.token_hex(4)
        proof = _proof(session, row, members, nonce)
        if not publish:
            c.execute(
                "UPDATE ce_assistant_drafts SET preview=?,preview_until=? WHERE draft_id=?",
                (proof, auth.now() + 120, key),
            )
            return dict(view(row), confirmation=proof, eligible=size)
        if row["preview"] != proof or body.confirmation != proof or row["preview_until"] <= auth.now():
            reject("题目、名单或确认时间已变化，请重新预览")
        if c.execute(
            "SELECT 1 FROM ce_assistant_drafts WHERE run_id=? AND publish_command=?",
            (row["run_id"], body.command_id),
        ).fetchone():
            reject("发布命令已用于另一道题，请重新预览")
        payload = dict(
            quiz,
            kind="quiz",
            allow_anonymous=False,
            options=[
                {"label": label, "is_correct": i == quiz["correct"]}
                for i, label in enumerate(quiz["options"])
            ],
        )
        activity = live.create_activity(c, offering, user, payload)
        if not c.execute(
            """UPDATE ce_assistant_drafts SET state='published',activity_id=?,publish_command=?,updated=?,
            expires=? WHERE draft_id=? AND revision=? AND state='draft' RETURNING draft_id""",
            (activity["id"], body.command_id, auth.now(), ACTIVITY_LIFETIME, key, body.revision),
        ).fetchone():
            reject()
        c.execute(
            """INSERT INTO ce_activity_links
             (activity_id,draft_id,run_id,lesson,offering,teacher,parent_activity,created)
             VALUES(?,?,?,?,?,?,?,?)""",
            (
                activity["id"],
                key,
                row["run_id"],
                row["lesson"],
                offering,
                uid,
                row["parent_activity"],
                auth.now(),
            ),
        )
        snapshot = live.load_interaction_snapshot(c, offering, user)
        return dict(view(item(c, uid, key), detail=False), snapshot=snapshot), (offering, user, activity)


def compare(c, run, aid):
    if not pilot.allowed(c, run, "insights"):
        companion._reject()
    row = c.execute(
        """SELECT parent_activity FROM ce_activity_links WHERE run_id=? AND teacher=? AND activity_id=?""",
        (run["run_id"], run["teacher"], aid),
    ).fetchone()
    if not row:
        reject()
    prior = row["parent_activity"]
    rows = insights._rows(c, run, aid, prior, None, linked=True)
    n = rows[0]["eligible"]

    def sample(key):
        if not key:
            return None
        data = insights._sample(key, rows, n)
        return dict(
            data,
            eligible=n,
            unanswered=n - data["answered"],
            title=next(r["title"] for r in rows if r["id"] == key),
        )

    return {"current": sample(aid), "previous": sample(prior)}


def web_comparison(request, key):
    with teacher(request) as (c, user, _):
        row = read_owned(c, int(user["id"]), key)
        return compare(c, authorize(c, row), row["activity_id"])


def comparison(token, rid, frame, aid):
    with assistant.host_frame(token, rid, frame.epoch, frame.version, "quiz-compare", feature="insights") as (
        c,
        _,
        run,
        _,
    ):
        return compare(c, run, aid)


def sweep(c, now):
    if not table_exists(c, "ce_assistant_drafts"):
        return
    c.execute("DELETE FROM ce_review_proofs WHERE expires<=?",(now,))
    c.execute("DELETE FROM ce_teacher_boundaries WHERE expires<=?",(now,))
    # Retain only the dedupe receipt for a short time after removal of a real activity.
    if table_exists(c, "class_offerings") and table_exists(c, "class_offering_sessions"):
        # Legacy course removal and offline device expiry may bypass the live transition.
        detached = c.execute(
            """SELECT q.draft_id,q.job_id FROM ce_assistant_drafts q
            LEFT JOIN class_offerings o ON o.id=q.offering AND o.teacher_id=q.teacher
            LEFT JOIN class_offering_sessions s ON s.id=q.lesson AND s.class_offering_id=q.offering
            LEFT JOIN ce_runs r ON r.run_id=q.run_id AND r.host=q.host AND r.teacher=q.teacher
            LEFT JOIN ce_devices d ON d.device_id=q.host
            WHERE q.content<>'' AND (o.id IS NULL OR s.id IS NULL OR (q.kind='quiz' AND
            (r.run_id IS NULL OR r.status='ended' OR r.expires<=? OR d.device_id IS NULL OR d.revoked IS NOT NULL OR d.expires<=?
             OR EXISTS (SELECT 1 FROM ce_commands cmd WHERE cmd.run_id=q.run_id AND cmd.action='assistant-stop'))))
            LIMIT 100"""
            + (" FOR UPDATE OF q SKIP LOCKED" if auth.lock(c) else ""),
            (now, now),
        ).fetchall()
        for lost in detached:
            if lost["job_id"]:
                from .classecho_quiz_jobs import cancel

                cancel(c, lost["job_id"])
            c.execute(
                """UPDATE ce_assistant_drafts SET content='',job_id=NULL,
                state=CASE WHEN state='published' THEN state ELSE 'discarded' END,
                expires=CASE WHEN state='published' THEN expires ELSE ? END WHERE draft_id=?""",
                (now + DAY, lost["draft_id"]),
            )
    if table_exists(c, "ce_activity_links"):
        c.execute(
            """UPDATE ce_assistant_drafts SET content='',expires=? WHERE draft_id IN (
            SELECT q.draft_id FROM ce_assistant_drafts q LEFT JOIN ce_activity_links l ON q.draft_id=l.draft_id
            WHERE q.state='published' AND l.draft_id IS NULL AND q.expires>?
            LIMIT 100)""",
            (now + DAY, now + DAY),
        )
    expired = c.execute(
        """SELECT draft_id,job_id FROM ce_assistant_drafts WHERE expires<=?
        ORDER BY expires LIMIT 100"""
        + (" FOR UPDATE SKIP LOCKED" if auth.lock(c) else ""),
        (now,),
    ).fetchall()
    for row in expired:
        if row["job_id"]:
            from .classecho_quiz_jobs import cancel

            cancel(c, row["job_id"])
        c.execute("DELETE FROM ce_assistant_drafts WHERE draft_id=? AND expires<=?", (row["draft_id"], now))
