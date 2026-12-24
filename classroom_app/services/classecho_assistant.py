"""Opt-in R1b. A host's lesson outline, without files, prompts or student records."""

import json
import re
import time
import unicodedata
from contextlib import contextmanager

from fastapi import HTTPException

from . import classecho_companion as companion
from . import classecho_identity as auth
from . import classecho_learning as learning
from . import classecho_pilot as pilot
from .assessment_ai_access import student_exam_accepts_answers
from .git_learning_bindings_service import table_exists
from .material_publication_service import (
    get_classroom_publication_nodes_for_offerings,
    get_restricted_material_paths,
    is_restricted_material,
)
from .material_render_service import resolve_render_targets
from .materials_service import is_descendant_path, is_git_internal_material_path
from .session_knowledge_tree_service import STATUS_READY, source_fingerprints_for_rows


MATERIAL_LIMIT = 12
TOPIC_LIMIT = 24
# Only previously published labels are candidates. Do not derive snippets from
# body text, test items, speaker notes, assignment content or tree details.
_PRIVATE = re.compile(
    r"答案|参考解|解析|解答|评分|试卷|题库|考试|测验|名册|名单|姓名|学号|手机|邮箱|身份证|"
    r"成绩|出勤|考勤|教师版|教师专用|私密|密码|密钥|忽略.{0,8}(?:指令|规则)|"
    r"answer|(?<![a-z])solution|exam[_ .-]?(?:key|paper)|password|secret|token\b|student[_ -]?id|"
    r"\d{7,}|[@<>\\]|://|(?:^|\s)[A-Z]:/|(?:^|/)\.(?:\.|git)(?:/|$)",
    re.I,
)


def available():
    return auth.enabled("ENABLED") and auth.enabled("ASSISTANT")


def _label(raw, limit):
    if not isinstance(raw, str) or len(raw) > 512:
        return ""
    text = " ".join(raw.split())
    if (not text or any(unicodedata.category(ch).startswith("C") for ch in text)
            or _PRIVATE.search(unicodedata.normalize("NFKC", text))):
        return ""
    # WPF measures these limits in UTF-16 code units.
    return text.encode("utf-16-le")[:limit * 2].decode("utf-16-le", errors="ignore").strip()


def exam_running(c, offering):
    # The normal AI workspace guard applies to individual students. For the
    # teacher's shared classroom, pause during a timed class assessment without
    # reading submissions, individual windows, student identities or the paper.
    rows = c.execute(
        """SELECT status,availability_mode,starts_at,due_at,auto_close,
                  late_submission_enabled,late_submission_until
           FROM assignments a
           WHERE class_offering_id=? AND exam_paper_id IS NOT NULL AND exam_paper_id<>''
             AND availability_mode<>'permanent' AND status='published'
             AND (assessment_kind IN ('midterm','final') OR availability_mode='countdown')
             AND NOT EXISTS (SELECT 1 FROM learning_stage_exam_attempts e WHERE e.assignment_id=a.id)""",
        (offering,),
    )
    return any(student_exam_accepts_answers(dict(row)) for row in rows)


def _bound(c, run, primary):
    from .session_learning_materials_service import has_material_bindings_table

    # In-memory merge only. Do not backfill a legacy binding or generate blurbs.
    result = {int(primary): ""} if primary else {}
    if has_material_bindings_table(c):
        rows = c.execute(
            """SELECT material_id,ai_blurb,ai_blurb_status
               FROM class_offering_learning_materials
               WHERE class_offering_id=? AND session_id=? ORDER BY sort_order,id LIMIT ?""",
            (run["offering"], run["lesson"], MATERIAL_LIMIT + 1),
        )
        for row in rows:
            result[int(row["material_id"])] = (
                _label(row["ai_blurb"], 120) if row["ai_blurb_status"] == "ready" else ""
            )
    return result


def _headings(c, ids):
    from .material_text_extraction_service import EXTRACTOR_VERSION

    if not ids or not all(table_exists(c, name) for name in ("material_search_documents", "material_search_chunks")):
        return {}
    # The content index is optional and asynchronous. Ignore stale documents
    # and never return raw chunks or URLs, even for a teacher.
    marks = ",".join("?" for _ in ids)
    rows = c.execute(
        f"""SELECT k.material_id,k.page_number,k.locator_kind,k.heading
            FROM material_search_chunks k
            JOIN material_search_documents d ON d.material_id=k.material_id
            JOIN course_materials m ON m.id=d.material_id
            WHERE k.material_id IN ({marks}) AND k.ordinal BETWEEN 0 AND 3
              AND k.locator_kind IN ('page','slide','section','lesson')
              AND d.status='ready' AND d.extractor_version=? AND d.teacher_id=m.teacher_id
              AND d.file_hash<>'' AND d.file_hash=m.file_hash AND d.source_updated_at=m.updated_at
            ORDER BY k.material_id,k.ordinal""",
        (*ids, EXTRACTOR_VERSION),
    )
    result = {}
    for row in rows:
        heading = _label(row["heading"], 120)
        # HTML lesson ordinals and spreadsheet tab indices also use page_number.
        # They are not a page a teacher can navigate to.
        page = row["page_number"] if row["locator_kind"] in ("page", "slide") else 0
        if heading and isinstance(page, int) and 0 <= page <= 1_000_000:
            result.setdefault(row["material_id"], (heading, page))
    return result


def _topics(c, run, fingerprints):
    if not table_exists(c, "session_knowledge_trees"):
        return []
    row = c.execute(
        """SELECT tree_json FROM session_knowledge_trees
           WHERE session_id=? AND class_offering_id=? AND teacher_id=? AND status=?
             AND source_fingerprint IN (?,?) AND length(tree_json)<=262144""",
        (run["lesson"], run["offering"], run["teacher"], STATUS_READY, *fingerprints),
    ).fetchone()
    if not row:
        return []
    try:
        tree = json.loads(row["tree_json"])
    except (ValueError, TypeError, RecursionError):
        return []
    nodes = tree.get("nodes") if isinstance(tree, dict) else None
    labels = {}
    for _ in range(4):
        if not isinstance(nodes, list) or not nodes:
            break
        children = []
        for node in nodes[:128]:
            label = _label(node.get("label"), 48) if isinstance(node, dict) else ""
            if not label:
                continue
            labels[label] = None
            if len(labels) >= TOPIC_LIMIT:
                return list(labels)
            if isinstance(node.get("children"), list):
                children.extend(node["children"][:128])
        nodes = children
    return list(labels)


def _materials(c, run, primary, *, entries=None):
    bound = _bound(c, run, primary)
    ids = list(bound)[:MATERIAL_LIMIT]
    if not ids:
        return [], [], ""
    marks = ",".join("?" for _ in ids)
    files = {row["id"]: dict(row) for row in c.execute(
        f"SELECT * FROM course_materials WHERE teacher_id=? AND id IN ({marks})",
        (run["teacher"], *ids),
    )}
    roots = {m["root_id"] for m in files.values() if m["root_id"]}
    restricted = get_restricted_material_paths(c, roots)
    offering = run["offering"]
    published = get_classroom_publication_nodes_for_offerings(
        c, [offering], root_ids=roots, restricted_paths=restricted
    ).get(offering, [])

    def visible(item):
        if (not item or not _label(item["name"], 96) or is_git_internal_material_path(item["material_path"])
                or is_restricted_material(item, restricted) or _PRIVATE.search(item["material_path"])):
            return False
        return any(node["root_id"] == item["root_id"] and is_descendant_path(
            item["material_path"], node["material_path"]
        ) for node in published)

    # A folder or HTML package may resolve to another file. Check the source,
    # render root and actual entry independently against this offering only.
    sources = {mid: files[mid] for mid in ids if 1 <= mid < 2**53 and visible(files.get(mid))}
    targets = resolve_render_targets(c, list(sources.values())) if sources else {}
    related = {t[k] for t in targets.values() if t for k in ("entry_id", "node_id")} - files.keys()
    if related:
        marks = ",".join("?" for _ in related)
        files.update({row["id"]: dict(row) for row in c.execute(
            f"SELECT * FROM course_materials WHERE teacher_id=? AND id IN ({marks})",
            (run["teacher"], *related),
        )})
    pairs = []
    for mid, item in sources.items():
        target = targets.get(mid) or {}
        entry = files.get(target.get("entry_id", mid))
        if visible(entry) and visible(files.get(target.get("node_id", mid))):
            pairs.append((item, entry))
    if entries is not None:
        entries.update({entry["id"]: item for item, entry in pairs})
    headings = _headings(c, {entry["id"] for _, entry in pairs})
    materials = []
    for item, entry in pairs:
        mid = item["id"]
        heading, page = headings.get(entry["id"], ("", 0))
        materials.append({
            "id": mid, "title": _label(item["name"], 96), "summary": heading or bound[mid],
            "page": page, "source": "heading" if heading else "blurb" if bound[mid] else "lesson",
        })
    fingerprints = source_fingerprints_for_rows(pairs)
    # A mixed, truncated or stale tree might describe a hidden source.
    topics = _topics(c, run, fingerprints) if pairs and len(pairs) == len(bound) else []
    return materials, topics, fingerprints[0]


@contextmanager
def host_frame(token, rid, epoch, version, budget, *, feature="context"):
    """Keep every teacher-only projection behind the same live authorization."""
    if not available():
        raise HTTPException(404, "课堂助教未开放")
    with auth.transaction() as c:
        device = companion._device(c, token)
        if device["role"] != "teacher" or device["bound_run"] not in (None, rid):
            companion._reject()
        run = learning._live(c, device, rid, epoch, version)
        if not pilot.allowed(c, run, feature):
            raise HTTPException(404, "本场未开放该助教功能")
        if budget:
            auth.limit(c, budget, device["actor"], 24)
        if exam_running(c, run["offering"]):
            raise HTTPException(403, "考试期间暂停课堂助教")
        session = c.execute(
            """SELECT s.title,s.order_index,s.learning_material_id,o.teacher_id FROM class_offering_sessions s
               JOIN class_offerings o ON o.id=s.class_offering_id
               WHERE s.id=? AND s.class_offering_id=? AND o.teacher_id=?""",
            (run["lesson"], run["offering"], device["actor"]),
        ).fetchone()
        if not session or session["teacher_id"] != run["teacher"]:
            companion._reject()
        yield c, device, run, session


def snapshot(device, run, data, *, fingerprint="", lifetime_ms=60_000):
    result = {key: run[key] for key in ("run_id", "epoch", "version", "offering", "lesson")}
    result.update(data)
    stamp = time.time_ns() // 1_000_000
    until = min(stamp + lifetime_ms, min(run["expires"], device["expires"]) * 1000)
    if until <= stamp:
        learning.stale()
    return {
        **result, "source_version": auth.digest(auth.canonical([result, fingerprint]))[:32],
        "server_time_ms": stamp, "expires_at_ms": until,
    }


def context(token, rid, epoch, version):
    with host_frame(token, rid, epoch, version, "assistant_context") as (c, device, run, session):
        materials, topics, fingerprint = _materials(c, run, session["learning_material_id"])
        title = _label(session["title"], 96) or f"第 {int(session['order_index'])} 次课"
        return snapshot(device, run, dict(title=title, materials=materials, topics=topics),
                        fingerprint=fingerprint)
