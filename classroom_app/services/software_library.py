"""Teacher-owned catalog entries. Every read, including HEAD, uses the same visibility predicate."""

import hashlib
import json
import sqlite3
import time
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

from fastapi import HTTPException

from ..database import get_db_connection
from ..schemas.software_tools import SCOPES, Description, Edit, Publish
from .download_policy import apply_download_policy, format_download_size
from .file_service import bind_global_file_references, resolve_global_file_path
from .organization_scope_service import load_teacher_org_memberships
from .resource_access_service import TeacherLibraryAccess, _load_student_context

PAGE = 12
COLUMNS = ("name", "version", "platform", "introduction", "instructions")
ORG = ("school_code", "school_name", "college", "department")
LOCAL = timezone(timedelta(hours=8))
TEACHES = """SELECT class_id FROM class_offerings WHERE teacher_id=?
    UNION SELECT l.class_id FROM class_offering_class_links l
        JOIN class_offerings o ON o.id=l.offering_id WHERE o.teacher_id=?"""


@contextmanager
def transaction():
    with get_db_connection() as conn:
        if isinstance(conn, sqlite3.Connection) and not conn.in_transaction:
            conn.execute("BEGIN IMMEDIATE")
        yield conn


def lock(conn):
    return "" if isinstance(conn, sqlite3.Connection) else " FOR UPDATE"


def _active_class(conn):
    if isinstance(conn, sqlite3.Connection):
        return "c.deleted_at IS NULL AND c.archived_at IS NULL"
    # Pre-resource-scope PostgreSQL imports have only the core class columns.
    return "(to_jsonb(c)->>'deleted_at') IS NULL AND (to_jsonb(c)->>'archived_at') IS NULL"


def _visibility(conn, user):
    uid = int(user["id"])
    terms = ["s.scope_level='public'"]
    params = []
    if user["role"] == "teacher":
        access = TeacherLibraryAccess(conn, uid)
        if access.is_super_admin:
            return "1=1", []
        scopes = access.memberships
        terms.append("s.teacher_id=?")
        params.append(uid)
        target = "x.class_id IN (" + TEACHES + ")"
        params.extend([uid] * 2)
    elif user["role"] == "student":
        student = _load_student_context(conn, uid)
        scopes = [student["scope"]] if student else []
        target = "x.class_id=?"
        params.append(student["class_id"] if student else None)
    else:
        raise HTTPException(403, "请使用教师或学生账号")
    terms.append("(s.scope_level='class' AND EXISTS (SELECT 1 FROM software_tool_classes x "
                 "JOIN classes c ON c.id=x.class_id WHERE x.tool_id=s.id AND " + _active_class(conn) + " AND " + target + "))")
    for org in scopes:
        # Same normalized school + department/college keys as resource_access_service.
        levels = ["s.scope_level='school'"]
        params.append(org["school_code"])
        for level in ("college", "department"):
            if org[level]:
                levels.append(f"(s.scope_level='{level}' AND s.{level}=?)")
                params.append(org[level])
        terms.append("(s.school_code=? AND (" + " OR ".join(levels) + "))")
    return "(" + " OR ".join(terms) + ")", params


def _org_key(org, level):
    return hashlib.sha256(json.dumps([org["school_code"], level, org.get(level, "")]).encode()).hexdigest()


def organizations(conn, teacher):
    result = {}
    for org in load_teacher_org_memberships(conn, teacher):
        for level in ("school", "college", "department"):
            if level != "school" and not org[level]:
                continue
            fields = {"school_code": org["school_code"], "school_name": org["school_name"],
                      "college": org["college"] if level == "college" else "",
                      "department": org["department"] if level == "department" else ""}
            result[_org_key(org, level)] = (level, fields)
    return result


def _available_classes(conn, teacher, ids=()):
    access = TeacherLibraryAccess(conn, teacher)
    restriction = " AND c.id IN (" + ",".join("?" for _ in ids) + ")" if ids else ""
    rows = conn.execute("SELECT c.*,m.class_id AS assigned FROM classes c LEFT JOIN (" + TEACHES +
                        ") m ON m.class_id=c.id WHERE " + _active_class(conn) + restriction +
                        " ORDER BY c.name,c.id", (teacher, teacher, *ids)).fetchall()
    # Class and course resources share creator, explicit scope and legacy school fallback.
    return [r for r in rows if r["assigned"] or access.can_use_course(r)]


def editor_choices(conn, teacher):
    options = [{"value": key, "level": level, "label": " · ".join(filter(None, (org["school_name"], org.get(level))))}
               for key, (level, org) in organizations(conn, teacher).items()]
    classes = [{"value": str(r["id"]), "label": r["name"]} for r in _available_classes(conn, teacher)]
    return {"organizations": options, "classes": classes}


def _fields(conn, teacher, data: Description):
    org = dict.fromkeys(ORG, "")
    if data.class_ids:
        if len(_available_classes(conn, teacher, data.class_ids)) != len(data.class_ids):
            raise HTTPException(403, "班级不存在或不可用，请刷新后重选")
    elif data.organization:
        level, org = organizations(conn, teacher).get(data.organization, (None, None))
        if level != data.scope_level:
            raise HTTPException(403, "组织身份已变化，请刷新后重选")
    return (*(getattr(data, k) for k in COLUMNS), data.scope_level, *(org[k] for k in ORG))


def _classes(conn, identity, ids):
    conn.execute("DELETE FROM software_tool_classes WHERE tool_id=?", (identity,))
    for class_id in sorted(ids):
        conn.execute("INSERT INTO software_tool_classes(tool_id,class_id) VALUES (?,?)", (identity, class_id))


def _present(conn, row, user, detail=False):
    data = dict(row)
    teacher = data.pop("teacher_id")
    owner = user["role"] == "teacher" and teacher == int(user["id"])
    data.update(owned=owner, size_label=format_download_size(data["file_size"]),
                date=datetime.fromtimestamp(data["updated_at"], LOCAL).strftime("%Y-%m-%d"),
                scope_label=SCOPES[data["scope_level"]])
    if detail:
        data["download_url"] = f"/api/software-tools/{data['id']}/download"
        if owner:
            data["organization"] = _org_key(data, data["scope_level"]) if data["school_code"] else ""
            data["class_ids"] = []
            if data["scope_level"] == "class":
                classes = conn.execute("SELECT c.id,c.name FROM software_tool_classes x JOIN classes c ON c.id=x.class_id "
                                       "WHERE x.tool_id=? AND " + _active_class(conn) + " ORDER BY c.name,c.id",
                                       (data["id"],)).fetchall()
                data["class_ids"] = [int(r["id"]) for r in classes]
                data["audience"] = "、".join(r["name"] for r in classes) or "无有效班级"
            elif data["school_code"]:
                data["audience"] = " · ".join(filter(None, (data["school_name"], data["college"], data["department"])))
        for key in ORG:
            data.pop(key)
    return apply_download_policy(data, resource_label="安装包")


def catalog(conn, user, *, q="", platform="", mine=False, page=1):
    where, args = _visibility(conn, user)
    if mine:
        if user["role"] != "teacher":
            raise HTTPException(403, "仅教师可管理")
        where += " AND s.teacher_id=?"
        args.append(int(user["id"]))
    if platform:
        where += " AND s.platform=?"
        args.append(platform)
    if q:
        text = "%" + q.lower().replace("!", "!!").replace("%", "!%").replace("_", "!_") + "%"
        fields = ("s.name", "s.version", "s.filename", "s.introduction", "t.name")
        where += " AND (" + " OR ".join(f"LOWER({f}) LIKE ? ESCAPE '!'" for f in fields) + ")"
        args.extend([text] * len(fields))
    rows = conn.execute("""SELECT s.id,s.teacher_id,s.name,s.platform,s.version,s.file_size,s.scope_level,
            s.updated_at,substr(s.introduction,1,160) AS introduction,t.name AS publisher
            FROM software_tools s JOIN teachers t ON t.id=s.teacher_id WHERE """ + where +
            " ORDER BY s.updated_at DESC,s.id DESC LIMIT ? OFFSET ?", (*args, PAGE + 1, (page - 1) * PAGE)).fetchall()
    return {"items": [_present(conn, r, user) for r in rows[:PAGE]], "more": len(rows) > PAGE, "page": page}


def get_tool(conn, user, identity):
    where, args = _visibility(conn, user)
    row = conn.execute("""SELECT s.*,t.name AS publisher FROM software_tools s JOIN teachers t ON t.id=s.teacher_id
                          WHERE s.id=? AND """ + where, (identity, *args)).fetchone()
    if not row:
        raise HTTPException(404, "工具不存在或已停止共享")
    return _present(conn, row, user, True)


def template_for(conn, teacher, digest):
    where, args = _visibility(conn, {"role": "teacher", "id": teacher})
    row = conn.execute("SELECT " + ",".join("s." + k for k in COLUMNS) +
                       " FROM software_tools s WHERE s.file_hash=? AND s.scope_level<>'private' AND " + where +
                       " ORDER BY s.updated_at DESC,s.id LIMIT 1", (digest, *args)).fetchone()
    return dict(row) if row else None


def publish(teacher, data: Publish):
    stamp = int(time.time())
    with transaction() as conn:
        ticket = conn.execute("SELECT * FROM software_uploads WHERE id=? AND teacher_id=?" + lock(conn),
                              (data.upload_id, teacher)).fetchone()
        if not ticket:
            existing = conn.execute("SELECT * FROM software_tools WHERE id=? AND teacher_id=?",
                                    (data.upload_id, teacher)).fetchone()
            if existing:
                # Retry of a lost success response is safe. A different form in
                # another tab must not be told that its sharing settings were saved.
                actual = _present(conn, existing, {"role": "teacher", "id": teacher}, True)
                if (all(actual[k] == getattr(data, k) for k in (*COLUMNS, "scope_level", "organization"))
                        and set(actual["class_ids"]) == set(data.class_ids)):
                    return {"id": existing["id"]}
                raise HTTPException(409, "该文件已在其他窗口保存，请在我的上传中核对资料和范围")
        if not ticket or ticket["expires"] <= stamp or not ticket["file_hash"]:
            raise HTTPException(409, "请重新选择文件并完成校验")
        fields = _fields(conn, teacher, data)
        bind_global_file_references(conn, [ticket["file_hash"]])
        if resolve_global_file_path(ticket["file_hash"]).stat().st_size != ticket["file_size"]:
            raise HTTPException(409, "文件大小异常，请联系管理员")
        conn.execute("""INSERT INTO software_tools(id,teacher_id,file_hash,file_size,filename,
            name,version,platform,introduction,instructions,scope_level,school_code,school_name,
            college,department,created_at,updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (data.upload_id, teacher, ticket["file_hash"], ticket["file_size"], ticket["filename"], *fields, stamp, stamp))
        _classes(conn, data.upload_id, data.class_ids)
        conn.execute("DELETE FROM software_uploads WHERE id=?", (data.upload_id,))
        return {"id": data.upload_id}


def change(teacher, identity, revision, data: Edit | None):
    with transaction() as conn:
        row = conn.execute("SELECT revision FROM software_tools WHERE teacher_id=? AND id=?" + lock(conn),
                           (teacher, identity)).fetchone()
        if not row:
            raise HTTPException(404, "工具不存在或无管理权限")
        if row["revision"] != revision:
            raise HTTPException(409, "资料已在其他窗口修改，请刷新后再操作")
        if data is None:
            # Never unlink shared content. Global collection accounts for all consumers.
            _classes(conn, identity, [])
            conn.execute("DELETE FROM software_tools WHERE id=?", (identity,))
        else:
            fields = _fields(conn, teacher, data)
            conn.execute("""UPDATE software_tools SET name=?,version=?,platform=?,introduction=?,instructions=?,
                scope_level=?,school_code=?,school_name=?,college=?,department=?,updated_at=?,revision=revision+1
                WHERE id=?""", (*fields, int(time.time()), identity))
            _classes(conn, identity, data.class_ids)
        return {"id": identity}
