"""Private learning documents for completed teacher tasks. Caller holds the task lock."""
import hashlib
import logging
import re
from datetime import datetime
from pathlib import Path

from fastapi import HTTPException

from .agent_actor_service import task_actor_identity
from .agent_sdk.recorder import redact
from .agent_task_service import _load_json, _load_owned_task_row, _json_dumps, resolve_task_workspace_artifact
from .file_service import lock_global_file_references
from .materials_service import make_unique_material_name
from .organization_scope_service import load_teacher_org_scope
from .session_material_generation_service import _create_file_row

_REPORT = re.compile(r"周报|月报|日报|报告|总结|结论|纪要|分析表|简报|调研|教案|讲义|导学|学习文档|复盘|report\b", re.I)


def _documents(task, detail, manual):
    body = str(detail.get("deliverable_markdown") or "").strip()
    instruction = str(task.get("private_instruction") or "")
    weekly = bool(re.search(r"周报|weekly report", instruction + body[:80], re.I))
    docs = {}
    for item in detail.get("artifacts") or []:
        path = str(item.get("path") or "") if isinstance(item, dict) else ""
        if not re.fullmatch(r"outputs/[^/\\]+\.(?:md|markdown|txt|csv|html?)", path, re.I):
            continue
        try:
            file = resolve_task_workspace_artifact(task["id"], path)["path"]
            content = file.read_text(encoding="utf-8-sig").strip()
        except (ValueError, OSError):
            # Never silently claim an unavailable output was copied.
            if not manual or not body:
                raise
            continue
        if content:
            docs.setdefault(redact(content), file.name)
    structured = len(body) >= 240 and re.search(r"(?m)^(?:#{1,4} |\|.+\|)", body)
    if body and (manual or weekly or _REPORT.search(instruction + "\n" + body[:80])
                 or task.get("task_type") == "lesson_document" or structured):
        heading = re.search(r"(?m)^#{1,3}\s+(.+)", body)
        title = heading[1] if heading else task.get("title") or "任务结论"
        docs.setdefault(redact(body), f"{title}.md")
    return docs, weekly


def archive_reports(conn, task, detail, *, manual=False):
    role, teacher = task_actor_identity(task)
    if role != "teacher" or teacher != task.get("teacher_id") or detail.get("learning_documents"):
        return
    docs, weekly = _documents(task, detail, manual)
    if not docs:
        return
    scope = load_teacher_org_scope(conn, teacher)
    now = datetime.now().isoformat()
    # Lock the entire batch in hash order before the shared writer publishes
    # and verifies the immutable bytes, including blobs that do not exist yet.
    hashes = [hashlib.sha256((text + "\n").encode()).hexdigest() for text in docs]
    lock_global_file_references(conn, hashes, require_exists=False)
    records = []
    for content, filename in docs.items():
        tag = "周报" if weekly or "周报" in filename else "报告"
        clean = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "-", filename)
        name = make_unique_material_name(conn, teacher, None,
            f"【Agent·{tag}】{Path(clean).stem[:80]} · {task['id']}{Path(clean).suffix}")
        row = _create_file_row(conn, teacher_id=teacher, parent_id=None, root_id=None,
                               name=name, material_path=name, content=content + "\n", now=now)
        conn.execute("""UPDATE course_materials SET owner_role='teacher', owner_user_pk=?, scope_level='private',
                     school_code=?, school_name=?, college=?, department=? WHERE id=? AND teacher_id=?""",
                     (teacher, scope["school_code"], scope["school_name"], scope["college"], scope["department"],
                      row["id"], teacher))
        records.append({"id": row["id"], "name": name})
    detail["learning_documents"] = records
    detail.pop("archive_failed", None)


def archive_on_completion(conn, task, detail):
    conn.execute("SAVEPOINT agent_report")
    try:
        archive_reports(conn, task, detail)
    except Exception:
        conn.execute("ROLLBACK TO SAVEPOINT agent_report")
        logging.exception("Agent report archive failed for task %s", task["id"])
        detail["archive_failed"] = True
    finally:
        conn.execute("RELEASE SAVEPOINT agent_report")


def save_completed_report(conn, task_id, teacher):
    _load_owned_task_row(conn, task_id, teacher)
    conn.execute("UPDATE agent_tasks SET status=status WHERE id=?", (task_id,))
    task = _load_owned_task_row(conn, task_id, teacher)
    if task["status"] != "completed":
        raise HTTPException(409, "只能保存已完成的任务。")
    detail = _load_json(task["result_detail_json"], {})
    if not detail.get("deliverable_markdown"):
        detail["deliverable_markdown"] = task.get("result_summary") or ""
    try:
        archive_reports(conn, task, detail, manual=True)
    except (ValueError, OSError):
        raise HTTPException(409, "无法读取任务文档，请检查原文件是否仍可下载。") from None
    if not detail.get("learning_documents"):
        raise HTTPException(409, "没有可保存的报告。")
    conn.execute("UPDATE agent_tasks SET result_detail_json=? WHERE id=?", (_json_dumps(detail), task_id))
    conn.commit()
    return {"documents": detail["learning_documents"]}
