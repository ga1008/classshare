import asyncio
import base64
import configparser
import hashlib
import os
import re
import shlex
import subprocess
import tempfile
from datetime import datetime
from pathlib import Path, PurePosixPath
from urllib.parse import urlsplit, urlunsplit

from cryptography.fernet import Fernet, InvalidToken
from fastapi import HTTPException

from ..config import SECRET_KEY
from ..db.connection import execute_insert_returning_id
from .file_service import delete_global_file, global_file_write_path, resolve_global_file_path
from .file_service import count_global_file_references as _count_global_file_references
from .material_attributes_service import subtree_pattern
from .materials_service import infer_material_profile, is_git_internal_material_path, serialize_material_row
from .git_learning_bindings_service import sync_repository_learning_bindings


REPO_STATUS_UNSCANNED = "unscanned"
REPO_STATUS_PLAIN = "plain"
REPO_STATUS_REPOSITORY = "repository"
REPO_STATUS_INVALID = "invalid"

DEFAULT_REMOTE_NAME = "origin"
DEFAULT_COMMIT_MESSAGE = "update by LS"
GIT_COMMAND_TIMEOUT_SECONDS = 180
LEARNING_README_NAME = "readme.md"
# 可自动绑定课次的 HTML 入口文件名（与 README.md 兼容）。
LEARNING_HTML_INDEX_NAMES = {"index.html", "index.htm", "main.html", "main.htm"}

_repo_locks: dict[int, asyncio.Lock] = {}
_repo_locks_guard = asyncio.Lock()
_fernet_instance: Fernet | None = None


def _now_iso() -> str:
    return datetime.now().isoformat()


def _safe_int(value, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _get_repo_root_relative_path(root_path: str, material_path: str) -> str:
    root_parts = [part for part in PurePosixPath(str(root_path or "")).parts if part not in ("", ".")]
    material_parts = [part for part in PurePosixPath(str(material_path or "")).parts if part not in ("", ".")]
    if material_parts[: len(root_parts)] != root_parts:
        return str(material_path or "")
    remainder = material_parts[len(root_parts) :]
    return "/".join(remainder)


def _normalize_branch_name(raw_value: str | None) -> str:
    normalized = str(raw_value or "").strip()
    if normalized.startswith("refs/heads/"):
        return normalized.split("refs/heads/", 1)[1]
    if normalized.startswith("refs/remotes/"):
        parts = normalized.split("/")
        if len(parts) >= 4:
            return "/".join(parts[3:])
    return normalized


def _detect_git_provider(host: str | None) -> str:
    lowered = str(host or "").strip().lower()
    if not lowered:
        return ""
    if "github" in lowered:
        return "github"
    if "gitee" in lowered:
        return "gitee"
    if "gitlab" in lowered:
        return "gitlab"
    if lowered in {"localhost", "127.0.0.1"}:
        return "local"
    return "self-hosted"


def parse_git_remote_url(remote_url: str | None) -> dict:
    raw_url = str(remote_url or "").strip()
    result = {
        "raw_url": raw_url,
        "display_url": raw_url,
        "protocol": "",
        "host": "",
        "path": "",
        "remote_key": "",
        "provider": "",
        "username_hint": "",
    }
    if not raw_url:
        return result

    scp_like = re.match(r"^(?P<user>[^@\s/:]+)@(?P<host>[^:\s]+):(?P<path>.+)$", raw_url)
    if scp_like:
        host = scp_like.group("host").lower()
        repo_path = scp_like.group("path").strip().lstrip("/")
        remote_key = f"ssh://{host}/{repo_path.removesuffix('.git')}".rstrip("/")
        result.update(
            {
                "protocol": "ssh",
                "host": host,
                "path": repo_path,
                "remote_key": remote_key,
                "provider": _detect_git_provider(host),
                "username_hint": scp_like.group("user"),
            }
        )
        return result

    parsed = urlsplit(raw_url)
    protocol = (parsed.scheme or "").lower()
    host = (parsed.hostname or "").lower()
    path = parsed.path.lstrip("/")
    if parsed.port:
        host = f"{host}:{parsed.port}"

    sanitized_netloc = host
    display_url = raw_url
    if protocol:
        display_url = urlunsplit((protocol, sanitized_netloc, parsed.path or "", "", ""))

    remote_key = ""
    if protocol and host:
        remote_key = f"{protocol}://{host}/{path.removesuffix('.git')}".rstrip("/")

    result.update(
        {
            "display_url": display_url,
            "protocol": protocol,
            "host": host,
            "path": path,
            "remote_key": remote_key,
            "provider": _detect_git_provider(host),
            "username_hint": parsed.username or "",
        }
    )
    return result


def _get_fernet() -> Fernet:
    global _fernet_instance
    if _fernet_instance is None:
        digest = hashlib.sha256(str(SECRET_KEY or "").encode("utf-8")).digest()
        _fernet_instance = Fernet(base64.urlsafe_b64encode(digest))
    return _fernet_instance


def _encrypt_secret(secret: str) -> str:
    return _get_fernet().encrypt(str(secret or "").encode("utf-8")).decode("utf-8")


def _decrypt_secret(secret_encrypted: str | None) -> str:
    if not secret_encrypted:
        return ""
    try:
        return _get_fernet().decrypt(str(secret_encrypted).encode("utf-8")).decode("utf-8")
    except (InvalidToken, ValueError):
        return ""


def _load_file_bytes(file_hash: str) -> bytes:
    file_path = resolve_global_file_path(str(file_hash or ""))
    if not file_path:
        raise FileNotFoundError(f"材料文件不存在: {file_hash}")
    return file_path.read_bytes()


def _load_text_from_row(row: dict | None) -> str:
    if not row or row.get("node_type") != "file" or not row.get("file_hash"):
        return ""
    try:
        return _load_file_bytes(str(row["file_hash"])).decode("utf-8", errors="ignore")
    except FileNotFoundError:
        return ""


def _store_bytes_globally(payload_bytes: bytes) -> tuple[str, int]:
    file_hash = hashlib.sha256(payload_bytes).hexdigest()
    target_path = global_file_write_path(file_hash)
    target_path.parent.mkdir(parents=True, exist_ok=True)
    if not target_path.exists():
        target_path.write_bytes(payload_bytes)
    return file_hash, len(payload_bytes)


def _build_git_entry_map(conn, root_row) -> dict[str, dict]:
    root_dict = dict(root_row)
    root_path = str(root_dict["material_path"])
    tree_root_id = _safe_int(root_dict.get("root_id") or root_dict["id"])
    git_root_path = f"{root_path}/.git"
    rows = conn.execute(
        """
        SELECT *
        FROM course_materials
        WHERE root_id = ?
          AND (material_path = ? OR material_path LIKE ? ESCAPE '!')
        ORDER BY LENGTH(material_path), material_path
        """,
        (tree_root_id, git_root_path, subtree_pattern(git_root_path)),
    ).fetchall()

    result: dict[str, dict] = {}
    for row in rows:
        row_dict = dict(row)
        result[_get_repo_root_relative_path(root_path, row_dict["material_path"])] = row_dict
    return result


def _load_packed_refs(entry_map: dict[str, dict]) -> dict[str, str]:
    packed_refs_row = entry_map.get(".git/packed-refs")
    packed_refs_text = _load_text_from_row(packed_refs_row)
    refs: dict[str, str] = {}
    for line in packed_refs_text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or stripped.startswith("^"):
            continue
        parts = stripped.split(" ", 1)
        if len(parts) != 2:
            continue
        refs[parts[1].strip()] = parts[0].strip()
    return refs


def _collect_branch_candidates(entry_map: dict[str, dict], packed_refs: dict[str, str]) -> list[str]:
    branches: list[str] = []
    for relative_path in entry_map:
        if relative_path.startswith(".git/refs/heads/"):
            branch_name = relative_path.split(".git/refs/heads/", 1)[1].strip("/")
            if branch_name:
                branches.append(branch_name)
    for ref_name in packed_refs:
        if ref_name.startswith("refs/heads/"):
            branches.append(ref_name.split("refs/heads/", 1)[1].strip("/"))

    seen: set[str] = set()
    deduped: list[str] = []
    for branch in branches:
        if branch and branch not in seen:
            deduped.append(branch)
            seen.add(branch)
    return deduped


def _parse_git_config(entry_map: dict[str, dict]) -> configparser.RawConfigParser | None:
    config_text = _load_text_from_row(entry_map.get(".git/config"))
    if not config_text.strip():
        return None

    parser = configparser.RawConfigParser(strict=False)
    try:
        parser.read_string(config_text)
    except configparser.Error:
        return None
    return parser


def refresh_root_git_metadata(conn, root_material_id: int, root_row=None, *, persist: bool = True) -> dict:
    root_material_id = int(root_material_id)
    current_row = root_row or conn.execute(
        "SELECT * FROM course_materials WHERE id = ?",
        (root_material_id,),
    ).fetchone()
    if not current_row:
        raise HTTPException(404, "仓库材料不存在")

    row_dict = dict(current_row)
    detected_at = _now_iso()
    payload = {
        "git_repo_status": REPO_STATUS_PLAIN,
        "git_provider": "",
        "git_remote_name": "",
        "git_remote_url": "",
        "git_remote_host": "",
        "git_remote_protocol": "",
        "git_default_branch": "",
        "git_head_branch": "",
        "git_detect_error": "",
        "git_detected_at": detected_at,
    }

    if row_dict.get("node_type") == "folder" and not is_git_internal_material_path(row_dict.get("material_path")):
        _detect_root_repository(conn, row_dict, payload)

    if not persist:
        row_dict.update(payload)
        return row_dict

    conn.execute(
        """
        UPDATE course_materials
        SET git_repo_status = ?, git_provider = ?, git_remote_name = ?, git_remote_url = ?,
            git_remote_host = ?, git_remote_protocol = ?, git_default_branch = ?, git_head_branch = ?,
            git_detect_error = ?, git_detected_at = ?
        WHERE id = ?
        """,
        (
            payload["git_repo_status"],
            payload["git_provider"],
            payload["git_remote_name"],
            payload["git_remote_url"],
            payload["git_remote_host"],
            payload["git_remote_protocol"],
            payload["git_default_branch"],
            payload["git_head_branch"],
            payload["git_detect_error"],
            payload["git_detected_at"],
            root_material_id,
        ),
    )
    row_dict.update(payload)
    return row_dict


def refresh_subtree_git_metadata(conn, tree_root_id: int) -> None:
    """Refresh Git metadata on the tree root AND every folder under it that directly owns a .git directory."""
    tree_root_id = int(tree_root_id)
    candidate_ids: set[int] = set()
    root_exists = conn.execute(
        "SELECT id, node_type FROM course_materials WHERE id = ?",
        (tree_root_id,),
    ).fetchone()
    if root_exists and dict(root_exists).get("node_type") == "folder":
        candidate_ids.add(tree_root_id)

    try:
        rows = conn.execute(
            """
            SELECT DISTINCT parent_id AS folder_id
            FROM course_materials
            WHERE root_id = ? AND name = '.git' AND parent_id IS NOT NULL
            """,
            (tree_root_id,),
        ).fetchall()
        for row in rows:
            fid = _safe_int(dict(row).get("folder_id"))
            if fid > 0:
                candidate_ids.add(fid)
    except Exception:
        pass

    try:
        flagged = conn.execute(
            """
            SELECT id
            FROM course_materials
            WHERE root_id = ?
              AND node_type = 'folder'
              AND COALESCE(git_repo_status, 'plain') NOT IN ('plain', 'unscanned')
            """,
            (tree_root_id,),
        ).fetchall()
        for row in flagged:
            fid = _safe_int(dict(row).get("id"))
            if fid > 0:
                candidate_ids.add(fid)
    except Exception:
        pass

    for folder_id in sorted(candidate_ids):
        try:
            refresh_root_git_metadata(conn, folder_id)
        except HTTPException:
            continue


def _detect_root_repository(conn, row_dict, payload):
    entry_map = _build_git_entry_map(conn, row_dict)
    git_dir_exists = ".git" in entry_map or any(path.startswith(".git/") for path in entry_map)
    head_row = entry_map.get(".git/HEAD")

    if not git_dir_exists:
        pass
    elif not head_row or head_row.get("node_type") != "file":
        payload["git_repo_status"] = REPO_STATUS_INVALID
        payload["git_detect_error"] = "检测到 .git 目录，但缺少 HEAD 文件。"
    else:
        head_text = _load_text_from_row(head_row).strip()
        if not head_text:
            payload["git_repo_status"] = REPO_STATUS_INVALID
            payload["git_detect_error"] = "无法读取 .git/HEAD 内容。"
        else:
            parser = _parse_git_config(entry_map)
            packed_refs = _load_packed_refs(entry_map)
            branch_candidates = _collect_branch_candidates(entry_map, packed_refs)

            head_branch = ""
            if head_text.startswith("ref:"):
                head_branch = _normalize_branch_name(head_text.split("ref:", 1)[1].strip())

            branch_remote = ""
            branch_merge = ""
            remote_name = ""
            remote_url = ""
            if parser is not None:
                if head_branch:
                    branch_section = f'branch "{head_branch}"'
                    if parser.has_section(branch_section):
                        branch_remote = str(parser.get(branch_section, "remote", fallback="")).strip()
                        branch_merge = _normalize_branch_name(parser.get(branch_section, "merge", fallback=""))

                remote_sections = [
                    section for section in parser.sections() if section.startswith('remote "') and section.endswith('"')
                ]
                remote_names = [section[8:-1] for section in remote_sections]
                remote_name = branch_remote or (DEFAULT_REMOTE_NAME if DEFAULT_REMOTE_NAME in remote_names else "")
                if not remote_name and remote_names:
                    remote_name = remote_names[0]
                if remote_name:
                    remote_section = f'remote "{remote_name}"'
                    remote_url = str(parser.get(remote_section, "url", fallback="")).strip()

            remote_head_branch = ""
            if remote_name:
                remote_head_row = entry_map.get(f".git/refs/remotes/{remote_name}/HEAD")
                remote_head_text = _load_text_from_row(remote_head_row).strip()
                if remote_head_text.startswith("ref:"):
                    remote_head_branch = _normalize_branch_name(remote_head_text.split("ref:", 1)[1].strip())

            if not remote_head_branch:
                for branch_name in branch_candidates:
                    if branch_name in {"main", "master", "dev"}:
                        remote_head_branch = branch_name
                        break

            default_branch = remote_head_branch or branch_merge or head_branch
            if not default_branch and branch_candidates:
                default_branch = branch_candidates[0]

            parsed_remote = parse_git_remote_url(remote_url)
            payload.update(
                {
                    "git_repo_status": REPO_STATUS_REPOSITORY,
                    "git_provider": parsed_remote["provider"],
                    "git_remote_name": remote_name,
                    "git_remote_url": parsed_remote["display_url"],
                    "git_remote_host": parsed_remote["host"],
                    "git_remote_protocol": parsed_remote["protocol"],
                    "git_default_branch": default_branch,
                    "git_head_branch": head_branch,
                    "git_detect_error": "",
                }
            )


def _apply_repository_metadata(item: dict, metadata: dict | None) -> dict:
    repo_meta = metadata or {}
    item["git_repo_status"] = str(repo_meta.get("git_repo_status") or item.get("git_repo_status") or REPO_STATUS_PLAIN)
    item["git_provider"] = str(repo_meta.get("git_provider") or item.get("git_provider") or "")
    item["git_remote_name"] = str(repo_meta.get("git_remote_name") or item.get("git_remote_name") or "")
    item["git_remote_url"] = str(repo_meta.get("git_remote_url") or item.get("git_remote_url") or "")
    item["git_remote_host"] = str(repo_meta.get("git_remote_host") or item.get("git_remote_host") or "")
    item["git_remote_protocol"] = str(repo_meta.get("git_remote_protocol") or item.get("git_remote_protocol") or "")
    item["git_default_branch"] = str(repo_meta.get("git_default_branch") or item.get("git_default_branch") or "")
    item["git_head_branch"] = str(repo_meta.get("git_head_branch") or item.get("git_head_branch") or "")
    item["git_detect_error"] = str(repo_meta.get("git_detect_error") or item.get("git_detect_error") or "")
    item["git_detected_at"] = str(repo_meta.get("git_detected_at") or item.get("git_detected_at") or "")
    item["is_git_repository"] = (
        item.get("node_type") == "folder"
        and item["git_repo_status"] == REPO_STATUS_REPOSITORY
    )
    preferred_branch = str(item.get("git_default_branch") or item.get("git_head_branch") or "").strip()
    can_remote_sync = bool(item["is_git_repository"] and item.get("git_remote_url") and preferred_branch)
    item["can_update"] = can_remote_sync
    item["can_commit_push"] = can_remote_sync
    # Last-sync state is read straight off the row (serialize_material_row keeps m.*).
    item.update(read_last_sync_state(item))
    if not item["is_git_repository"]:
        item["git_last_sync_summary"] = {}
    return item


def attach_git_repository_metadata(conn, items: list[dict], *, read_only: bool = False) -> list[dict]:
    folder_ids = sorted(
        {
            _safe_int(item.get("id"))
            for item in items
            if item.get("node_type") == "folder"
            and _safe_int(item.get("id")) > 0
            and not is_git_internal_material_path(item.get("material_path"))
        }
    )
    if not folder_ids:
        for item in items:
            _apply_repository_metadata(item, None)
        return items

    if read_only:
        # Material list rows already contain the persisted Git metadata. Only
        # unscanned folders (root or nested) with direct .git entries need inspection.
        unscanned = [
            item for item in items
            if item.get("node_type") == "folder"
            and _safe_int(item.get("id")) > 0
            and not is_git_internal_material_path(item.get("material_path"))
            and (not item.get("git_detected_at") or item.get("git_repo_status") == REPO_STATUS_UNSCANNED)
        ]
        candidates: set[int] = set()
        for offset in range(0, len(unscanned), 400):
            ids = [_safe_int(item["id"]) for item in unscanned[offset:offset + 400]]
            marks = ",".join("?" for _ in ids)
            candidates.update(
                int(row[0])
                for row in conn.execute(
                    f"""
                    SELECT DISTINCT m.parent_id
                    FROM course_materials m
                    WHERE m.parent_id IN ({marks}) AND m.name = '.git'
                    """,
                    ids,
                ).fetchall()
                if row[0] is not None
            )
            # Legacy compatibility: handle rows where .git directory row is missing and only .git/HEAD exists.
            missing_ids = [fid for fid in ids if fid not in candidates]
            if missing_ids:
                missing_marks = ",".join("?" for _ in missing_ids)
                candidates.update(
                    int(row[0])
                    for row in conn.execute(
                        f"""
                        SELECT DISTINCT folder.id
                        FROM course_materials folder
                        JOIN course_materials child ON child.root_id = folder.root_id
                        WHERE folder.id IN ({missing_marks})
                          AND (child.material_path = folder.material_path || '/.git'
                               OR SUBSTR(child.material_path, 1, LENGTH(folder.material_path) + 6) = folder.material_path || '/.git/')
                        """,
                        missing_ids,
                    ).fetchall()
                    if row[0] is not None
                )
        for item in unscanned:
            if _safe_int(item["id"]) in candidates:
                item.update(refresh_root_git_metadata(conn, item["id"], root_row=item, persist=False))
            else:
                item["git_repo_status"] = REPO_STATUS_PLAIN
        for item in items:
            _apply_repository_metadata(item, None)
        return items

    placeholders = ",".join("?" for _ in folder_ids)
    existing_rows = conn.execute(
        f"""
        SELECT id, git_repo_status, git_provider, git_remote_name, git_remote_url, git_remote_host,
               git_remote_protocol, git_default_branch, git_head_branch, git_detect_error, git_detected_at
        FROM course_materials
        WHERE id IN ({placeholders})
        """,
        folder_ids,
    ).fetchall()

    needs_refresh = [
        int(row["id"])
        for row in existing_rows
        if not row["git_detected_at"] or str(row["git_repo_status"] or "") == REPO_STATUS_UNSCANNED
    ]
    if needs_refresh:
        for fid in needs_refresh:
            refresh_root_git_metadata(conn, fid)
        conn.commit()
        existing_rows = conn.execute(
            f"""
            SELECT id, git_repo_status, git_provider, git_remote_name, git_remote_url, git_remote_host,
                   git_remote_protocol, git_default_branch, git_head_branch, git_detect_error, git_detected_at
            FROM course_materials
            WHERE id IN ({placeholders})
            """,
            folder_ids,
        ).fetchall()

    folder_metadata_map = {int(row["id"]): dict(row) for row in existing_rows}
    for item in items:
        metadata = folder_metadata_map.get(_safe_int(item.get("id"))) if item.get("node_type") == "folder" else None
        _apply_repository_metadata(item, metadata)
    return items


def _repository_command_strings(root_item: dict) -> dict:
    remote_name = str(root_item.get("git_remote_name") or DEFAULT_REMOTE_NAME)
    branch_name = str(root_item.get("git_default_branch") or root_item.get("git_head_branch") or "")
    update_command = f"git pull --no-rebase --no-edit --ff {remote_name} {branch_name}".strip()
    commit_command = f'git add -A && git commit -m "<自动生成提交说明>" && git push {remote_name} {branch_name}'.strip()
    return {
        "update": update_command,
        "commit_push": commit_command,
    }


def _load_saved_git_credential(conn, teacher_id: int, remote_info: dict) -> dict | None:
    remote_key = str(remote_info.get("remote_key") or "").strip()
    remote_host = str(remote_info.get("host") or "").strip().lower()
    if not remote_key and not remote_host:
        return None

    if remote_key:
        rows = conn.execute(
            """
            SELECT *
            FROM teacher_git_credentials
            WHERE teacher_id = ?
              AND (remote_key = ? OR remote_host = ?)
            ORDER BY CASE WHEN remote_key = ? THEN 0 ELSE 1 END,
                     COALESCE(last_used_at, updated_at, created_at) DESC,
                     id DESC
            """,
            (teacher_id, remote_key, remote_host, remote_key),
        ).fetchall()
    else:
        rows = conn.execute(
            """
            SELECT *
            FROM teacher_git_credentials
            WHERE teacher_id = ?
              AND remote_host = ?
            ORDER BY COALESCE(last_used_at, updated_at, created_at) DESC, id DESC
            """,
            (teacher_id, remote_host),
        ).fetchall()
    for row in rows:
        row_dict = dict(row)
        secret = _decrypt_secret(row_dict.get("secret_encrypted"))
        if not secret:
            continue
        row_dict["secret"] = secret
        return row_dict
    return None


def save_material_repository_credential(
    conn,
    material_id: int,
    teacher_id: int,
    username: str,
    secret: str,
    auth_mode: str = "password",
) -> dict:
    root_row = conn.execute(
        "SELECT * FROM course_materials WHERE id = ? AND teacher_id = ?",
        (material_id, teacher_id),
    ).fetchone()
    if not root_row:
        raise HTTPException(404, "仓库材料不存在")

    root_dict = refresh_root_git_metadata(conn, material_id, root_row)
    root_item = serialize_material_row(root_dict)
    root_item = attach_git_repository_metadata(conn, [root_item])[0]
    if not root_item.get("is_git_repository"):
        raise HTTPException(400, "当前材料不是 Git 仓库")

    remote_info = parse_git_remote_url(root_item.get("git_remote_url"))
    if remote_info["protocol"] not in {"http", "https"}:
        raise HTTPException(400, "当前远程仓库使用的不是 HTTP/HTTPS 协议，无法保存登录表单凭据")

    normalized_secret = str(secret or "").strip()
    if not normalized_secret:
        raise HTTPException(400, "请输入密码或访问令牌")

    normalized_username = str(username or remote_info.get("username_hint") or "").strip()
    now = _now_iso()
    conn.execute(
        """
        INSERT INTO teacher_git_credentials
        (teacher_id, remote_key, remote_host, remote_url, provider, auth_mode, username,
         secret_encrypted, created_at, updated_at, last_used_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL)
        ON CONFLICT(teacher_id, remote_key) DO UPDATE SET
            remote_host = excluded.remote_host,
            remote_url = excluded.remote_url,
            provider = excluded.provider,
            auth_mode = excluded.auth_mode,
            username = excluded.username,
            secret_encrypted = excluded.secret_encrypted,
            updated_at = excluded.updated_at
        """,
        (
            teacher_id,
            remote_info["remote_key"],
            remote_info["host"],
            remote_info["display_url"],
            remote_info["provider"],
            str(auth_mode or "password").strip() or "password",
            normalized_username,
            _encrypt_secret(normalized_secret),
            now,
            now,
        ),
    )
    conn.commit()
    return {
        "saved": True,
        "remote_host": remote_info["host"],
        "remote_url": remote_info["display_url"],
        "username": normalized_username,
        "provider": remote_info["provider"],
        "auth_mode": str(auth_mode or "password").strip() or "password",
    }


def get_material_repository_detail(conn, material_id: int, teacher_id: int) -> dict:
    row = conn.execute(
        "SELECT * FROM course_materials WHERE id = ? AND teacher_id = ?",
        (material_id, teacher_id),
    ).fetchone()
    if not row:
        raise HTTPException(404, "仓库材料不存在")

    row_dict = refresh_root_git_metadata(conn, material_id, row)
    conn.commit()
    root_item = serialize_material_row(row_dict)
    root_item = attach_git_repository_metadata(conn, [root_item])[0]
    if root_item.get("node_type") != "folder":
        raise HTTPException(400, "仅文件夹支持 Git 仓库功能")
    if not root_item.get("is_git_repository"):
        raise HTTPException(400, root_item.get("git_detect_error") or "当前材料不是 Git 仓库")

    remote_info = parse_git_remote_url(root_item.get("git_remote_url"))
    credential = _load_saved_git_credential(conn, teacher_id, remote_info)
    preferred_branch = str(root_item.get("git_default_branch") or root_item.get("git_head_branch") or "").strip()
    commands = _repository_command_strings(root_item)
    return {
        "material_id": root_item["id"],
        "name": root_item["name"],
        "material_path": root_item["material_path"],
        "provider": root_item.get("git_provider") or remote_info["provider"],
        "remote_name": root_item.get("git_remote_name") or DEFAULT_REMOTE_NAME,
        "remote_url": root_item.get("git_remote_url") or remote_info["display_url"],
        "remote_host": root_item.get("git_remote_host") or remote_info["host"],
        "remote_protocol": root_item.get("git_remote_protocol") or remote_info["protocol"],
        "default_branch": preferred_branch,
        "head_branch": root_item.get("git_head_branch") or "",
        "status": root_item.get("git_repo_status") or REPO_STATUS_PLAIN,
        "detect_error": root_item.get("git_detect_error") or "",
        "detected_at": root_item.get("git_detected_at") or "",
        "credential_saved": bool(credential),
        "credential_username": str((credential or {}).get("username") or remote_info.get("username_hint") or ""),
        "credential_supported": (root_item.get("git_remote_protocol") or remote_info["protocol"]) in {"http", "https"},
        "can_update": bool((root_item.get("git_remote_url") or remote_info["display_url"]) and preferred_branch),
        "can_commit_push": bool((root_item.get("git_remote_url") or remote_info["display_url"]) and preferred_branch),
        "commands": commands,
        "default_commit_message": DEFAULT_COMMIT_MESSAGE,
    }


def _fetch_subtree_rows(conn, root_row) -> list[dict]:
    root_dict = dict(root_row)
    tree_root_id = _safe_int(root_dict.get("root_id") or root_dict["id"])
    root_path = str(root_dict["material_path"])
    rows = conn.execute(
        """
        SELECT *
        FROM course_materials
        WHERE root_id = ?
          AND (material_path = ? OR material_path LIKE ? ESCAPE '!')
        ORDER BY LENGTH(material_path), material_path
        """,
        (tree_root_id, root_path, subtree_pattern(root_path)),
    ).fetchall()
    return [dict(row) for row in rows]


def _export_repository_workspace(conn, root_row, workspace_dir: Path) -> None:
    workspace_dir.mkdir(parents=True, exist_ok=True)
    for row in _fetch_subtree_rows(conn, root_row):
        if _safe_int(row.get("id")) == _safe_int(root_row["id"]):
            continue
        relative_path = _get_repo_root_relative_path(root_row["material_path"], row["material_path"])
        target_path = workspace_dir / PurePosixPath(relative_path)
        if row["node_type"] == "folder":
            target_path.mkdir(parents=True, exist_ok=True)
            continue
        target_path.parent.mkdir(parents=True, exist_ok=True)
        target_path.write_bytes(_load_file_bytes(str(row["file_hash"])))


def _scan_workspace_entries(workspace_dir: Path) -> list[dict]:
    entries: list[dict] = []
    for path in sorted(workspace_dir.rglob("*"), key=lambda item: (len(item.relative_to(workspace_dir).parts), str(item))):
        relative_path = path.relative_to(workspace_dir).as_posix()
        if path.is_symlink():
            raise HTTPException(400, "不能同步含符号链接的仓库")
        if path.is_dir():
            entries.append({"relative_path": relative_path, "node_type": "folder"})
        elif path.is_file():
            entries.append({"relative_path": relative_path, "node_type": "file"})
    return entries


def _is_changed_readme_candidate(entry: dict) -> bool:
    relative_path = str(entry.get("relative_path") or "").replace("\\", "/").strip("/")
    if not relative_path:
        return False
    if ".git" in PurePosixPath(relative_path).parts:
        return False
    if str(entry.get("node_type") or "") != "file":
        return False
    if str(entry.get("status") or "") not in {"inserted", "updated"}:
        return False
    name_lower = PurePosixPath(relative_path).name.lower()
    # 兼容 Markdown README 与 HTML 入口（index/main.html），以及 HTML 包课次入口 lesson_N.html。
    if name_lower == LEARNING_README_NAME and str(entry.get("preview_type") or "") == "markdown":
        return True
    if name_lower in LEARNING_HTML_INDEX_NAMES:
        return True
    from .html_package_service import lesson_number_from_entry_name

    return lesson_number_from_entry_name(name_lower) > 0


def _serialize_changed_entry(
    *,
    status: str,
    relative_path: str,
    material_path: str,
    row_id: int | None,
    node_type: str,
    name: str,
    preview_type: str = "",
) -> dict:
    return {
        "status": status,
        "relative_path": str(relative_path or "").replace("\\", "/").strip("/"),
        "material_path": str(material_path or "").replace("\\", "/").strip("/"),
        "material_id": int(row_id or 0),
        "id": int(row_id or 0),
        "node_type": node_type,
        "name": name,
        "preview_type": preview_type,
    }


def _collect_readme_auto_bind_candidates(changed_entries: list[dict]) -> list[dict]:
    candidates: list[dict] = []
    seen_ids: set[int] = set()
    for entry in changed_entries:
        if not _is_changed_readme_candidate(entry):
            continue
        material_id = _safe_int(entry.get("material_id") or entry.get("id"))
        if material_id <= 0 or material_id in seen_ids:
            continue
        seen_ids.add(material_id)
        candidates.append(
            {
                "id": material_id,
                "material_id": material_id,
                "name": str(entry.get("name") or LEARNING_README_NAME),
                "relative_path": str(entry.get("relative_path") or ""),
                "material_path": str(entry.get("material_path") or ""),
                "change_status": str(entry.get("status") or ""),
            }
        )
    return candidates


def _sync_workspace_to_repository(conn, root_row, workspace_dir: Path, *, protected_paths=frozenset()) -> tuple[dict, list[str], list[dict]]:
    existing_rows = _fetch_subtree_rows(conn, root_row)
    existing_map = {
        _get_repo_root_relative_path(root_row["material_path"], row["material_path"]): row
        for row in existing_rows
    }
    scanned_entries = [entry for entry in _scan_workspace_entries(workspace_dir) if entry["relative_path"] not in protected_paths]
    scanned_map = {entry["relative_path"]: entry for entry in scanned_entries}
    now = _now_iso()

    deleted_file_hashes: set[str] = set()
    summary = {
        "inserted": 0,
        "updated": 0,
        "deleted": 0,
        "unchanged": 0,
    }
    changed_entries: list[dict] = []

    deleted_paths = [
        path
        for path in existing_map
        if path and path not in scanned_map and path not in protected_paths
    ]
    for relative_path in sorted(deleted_paths, key=lambda item: item.count("/"), reverse=True):
        row = existing_map[relative_path]
        if row["node_type"] == "file" and row.get("file_hash"):
            deleted_file_hashes.add(str(row["file_hash"]))
        conn.execute("DELETE FROM course_materials WHERE id = ?", (row["id"],))
        summary["deleted"] += 1
        changed_entries.append(
            _serialize_changed_entry(
                status="deleted",
                relative_path=relative_path,
                material_path=row["material_path"],
                row_id=row["id"],
                node_type=row["node_type"],
                name=row["name"],
                preview_type=str(row.get("preview_type") or ""),
            )
        )

    path_to_id = {"": int(root_row["id"])}
    root_prefix = str(root_row["material_path"])
    tree_root_id = _safe_int(root_row.get("root_id") or root_row["id"])

    for entry in sorted(scanned_entries, key=lambda item: (item["relative_path"].count("/"), item["node_type"] != "folder", item["relative_path"])):
        relative_path = entry["relative_path"]
        parent_relative = str(PurePosixPath(relative_path).parent.as_posix())
        if parent_relative == ".":
            parent_relative = ""
        parent_id = path_to_id.get(parent_relative, int(root_row["id"]))
        material_path = f"{root_prefix}/{relative_path}" if relative_path else root_prefix
        existing_row = existing_map.get(relative_path)

        if existing_row and existing_row["node_type"] != entry["node_type"]:
            if existing_row["node_type"] == "file" and existing_row.get("file_hash"):
                deleted_file_hashes.add(str(existing_row["file_hash"]))
            conn.execute("DELETE FROM course_materials WHERE id = ?", (existing_row["id"],))
            summary["deleted"] += 1
            changed_entries.append(
                _serialize_changed_entry(
                    status="deleted",
                    relative_path=relative_path,
                    material_path=existing_row["material_path"],
                    row_id=existing_row["id"],
                    node_type=existing_row["node_type"],
                    name=existing_row["name"],
                    preview_type=str(existing_row.get("preview_type") or ""),
                )
            )
            existing_row = None

        if entry["node_type"] == "folder":
            folder_name = PurePosixPath(relative_path).name
            if existing_row:
                path_to_id[relative_path] = int(existing_row["id"])
                if (
                    _safe_int(existing_row.get("parent_id")) != parent_id
                    or str(existing_row.get("material_path") or "") != material_path
                    or str(existing_row.get("name") or "") != folder_name
                ):
                    conn.execute(
                        """
                        UPDATE course_materials
                        SET parent_id = ?, material_path = ?, name = ?, updated_at = ?
                        WHERE id = ?
                        """,
                        (parent_id, material_path, folder_name, now, existing_row["id"]),
                    )
                    summary["updated"] += 1
                    changed_entries.append(
                        _serialize_changed_entry(
                            status="updated",
                            relative_path=relative_path,
                            material_path=material_path,
                            row_id=existing_row["id"],
                            node_type="folder",
                            name=folder_name,
                            preview_type="folder",
                        )
                    )
                else:
                    summary["unchanged"] += 1
                continue

            row_id = execute_insert_returning_id(
                conn,
                """
                INSERT INTO course_materials
                (teacher_id, parent_id, root_id, material_path, name, node_type, mime_type,
                 preview_type, ai_capability, file_ext, file_hash, file_size,
                 ai_parse_status, ai_parse_result_json, ai_optimize_status, ai_optimized_markdown,
                 created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, 'folder', 'inode/directory', 'folder', 'none', '', NULL, 0,
                        'idle', NULL, 'idle', NULL, ?, ?)
                """,
                (
                    root_row["teacher_id"],
                    parent_id,
                    tree_root_id,
                    material_path,
                    folder_name,
                    now,
                    now,
                ),
            )
            path_to_id[relative_path] = int(row_id)
            summary["inserted"] += 1
            changed_entries.append(
                _serialize_changed_entry(
                    status="inserted",
                    relative_path=relative_path,
                    material_path=material_path,
                    row_id=int(row_id),
                    node_type="folder",
                    name=folder_name,
                    preview_type="folder",
                )
            )
            continue

        file_path = workspace_dir / PurePosixPath(relative_path)
        payload_bytes = file_path.read_bytes()
        file_hash, file_size = _store_bytes_globally(payload_bytes)
        profile = infer_material_profile(file_path.name)
        if existing_row:
            path_to_id[relative_path] = int(existing_row["id"])
            content_changed = str(existing_row.get("file_hash") or "") != file_hash
            file_changed = (
                _safe_int(existing_row.get("parent_id")) != parent_id
                or str(existing_row.get("material_path") or "") != material_path
                or str(existing_row.get("name") or "") != file_path.name
                or content_changed
                or _safe_int(existing_row.get("file_size")) != file_size
                or str(existing_row.get("mime_type") or "") != profile["mime_type"]
                or str(existing_row.get("preview_type") or "") != profile["preview_type"]
                or str(existing_row.get("ai_capability") or "") != profile["ai_capability"]
                or str(existing_row.get("file_ext") or "") != profile["file_ext"]
            )
            if file_changed:
                if existing_row.get("file_hash") and content_changed:
                    deleted_file_hashes.add(str(existing_row["file_hash"]))
                # Location/profile repairs do not invalidate document-derived
                # work. Only a different SHA-256 denotes new file content.
                derived_reset = """
                        ai_parse_status = 'idle', ai_parse_result_json = NULL,
                        check_questions_json = '', check_questions_status = 'idle',
                        check_questions_error = '', check_questions_generated_at = NULL,
                        ai_optimize_status = 'idle', ai_optimized_markdown = NULL,
                """ if content_changed else ""
                conn.execute(
                    f"""
                    UPDATE course_materials
                    SET parent_id = ?, material_path = ?, name = ?, mime_type = ?, preview_type = ?,
                        ai_capability = ?, file_ext = ?, file_hash = ?, file_size = ?,
                        {derived_reset}
                        updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        parent_id,
                        material_path,
                        file_path.name,
                        profile["mime_type"],
                        profile["preview_type"],
                        profile["ai_capability"],
                        profile["file_ext"],
                        file_hash,
                        file_size,
                        now,
                        existing_row["id"],
                    ),
                )
                summary["updated"] += 1
                changed_entries.append(
                    _serialize_changed_entry(
                        status="updated",
                        relative_path=relative_path,
                        material_path=material_path,
                        row_id=existing_row["id"],
                        node_type="file",
                        name=file_path.name,
                        preview_type=profile["preview_type"],
                    )
                )
            else:
                summary["unchanged"] += 1
            continue

        row_id = execute_insert_returning_id(
            conn,
            """
            INSERT INTO course_materials
            (teacher_id, parent_id, root_id, material_path, name, node_type, mime_type,
             preview_type, ai_capability, file_ext, file_hash, file_size,
             ai_parse_status, ai_parse_result_json, ai_optimize_status, ai_optimized_markdown,
             created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, 'file', ?, ?, ?, ?, ?, ?, 'idle', NULL, 'idle', NULL, ?, ?)
            """,
            (
                root_row["teacher_id"],
                parent_id,
                tree_root_id,
                material_path,
                file_path.name,
                profile["mime_type"],
                profile["preview_type"],
                profile["ai_capability"],
                profile["file_ext"],
                file_hash,
                file_size,
                now,
                now,
            ),
        )
        path_to_id[relative_path] = int(row_id)
        summary["inserted"] += 1
        changed_entries.append(
            _serialize_changed_entry(
                status="inserted",
                relative_path=relative_path,
                material_path=material_path,
                row_id=int(row_id),
                node_type="file",
                name=file_path.name,
                preview_type=profile["preview_type"],
            )
        )

    # Sharing and organization belong to the outermost material folder (tree_root_id).
    # For a nested Git repository inside a non-Git folder, newly pulled/updated
    # files must align with the outermost root folder's policy.
    outer_root_row = root_row
    if tree_root_id != int(root_row["id"]):
        fetched_outer = conn.execute(
            "SELECT * FROM course_materials WHERE id = ?",
            (tree_root_id,),
        ).fetchone()
        if fetched_outer:
            outer_root_row = dict(fetched_outer)

    scope_fields = [
        field for field in (
            "scope_level", "student_visible", "owner_role", "owner_user_pk", "school_code",
            "school_name", "college", "department", "published_at",
        ) if field in outer_root_row
    ]
    if scope_fields:
        scope_values = [outer_root_row[field] for field in scope_fields]
        differences = " OR ".join(
            f"{field} IS NOT NULL" if outer_root_row[field] is None else f"({field} IS NULL OR {field} <> ?)"
            for field in scope_fields
        )
        conn.execute(
            f"UPDATE course_materials SET {', '.join(f'{field} = ?' for field in scope_fields)}, updated_at = ? "
            f"WHERE root_id = ? AND id != ? AND (material_path = ? OR material_path LIKE ? ESCAPE '!') AND ({differences})",
            (*scope_values, now, tree_root_id, root_row["id"], root_prefix, subtree_pattern(root_prefix),
             *(value for value in scope_values if value is not None)),
        )
        changed_ids = {entry["id"] for entry in changed_entries}
        for row in existing_rows:
            if row["id"] == root_row["id"] or row["id"] in changed_ids:
                continue
            relative_path = _get_repo_root_relative_path(root_prefix, row["material_path"])
            # LessonDoc protected paths have their own publication accounting.
            if relative_path not in scanned_map:
                continue
            if not any(row.get(field) != outer_root_row[field] for field in scope_fields):
                continue
            summary["updated"] += 1
            summary["unchanged"] = max(0, summary["unchanged"] - 1)
            changed_entries.append(_serialize_changed_entry(
                status="updated",
                relative_path=relative_path,
                material_path=row["material_path"], row_id=row["id"], node_type=row["node_type"],
                name=row["name"], preview_type=str(row.get("preview_type") or ""),
            ))

    if any(summary[key] > 0 for key in ("inserted", "updated", "deleted")):
        conn.execute(
            "UPDATE course_materials SET updated_at = ? WHERE id = ?",
            (now, root_row["id"]),
        )
        if tree_root_id != int(root_row["id"]):
            conn.execute(
                "UPDATE course_materials SET updated_at = ? WHERE id = ?",
                (now, tree_root_id),
            )

    removable_hashes = [
        file_hash for file_hash in deleted_file_hashes if file_hash and _count_global_file_references(conn, file_hash) <= 0
    ]
    return summary, removable_hashes, changed_entries


def _build_combined_output(execution_log: list[dict]) -> str:
    blocks: list[str] = []
    for entry in execution_log:
        header = f"$ {entry['command']}\nexit code: {entry['returncode']}"
        stdout = str(entry.get("stdout") or "").strip()
        stderr = str(entry.get("stderr") or "").strip()
        payload = [header]
        if stdout:
            payload.append(stdout)
        if stderr:
            payload.append(stderr)
        blocks.append("\n".join(payload).strip())
    return "\n\n".join(block for block in blocks if block).strip()


def _classify_auth_failure(remote_info: dict, combined_output: str) -> dict:
    lowered = str(combined_output or "").lower()
    https_auth_patterns = (
        "authentication failed",
        "could not read username",
        "could not read password",
        "http basic: access denied",
        "terminal prompts disabled",
        "password authentication was removed",
    )
    ssh_auth_patterns = (
        "permission denied (publickey)",
        "permission denied, please try again",
        "no supported authentication methods available",
    )

    if remote_info.get("protocol") in {"http", "https"} and any(pattern in lowered for pattern in https_auth_patterns):
        return {
            "auth_required": True,
            "credential_supported": True,
            "message": "远程仓库需要认证，请填写用户名和密码或访问令牌后重试。",
        }
    if remote_info.get("protocol") == "ssh" and any(pattern in lowered for pattern in ssh_auth_patterns):
        return {
            "auth_required": False,
            "credential_supported": False,
            "message": "SSH 仓库认证失败，请在服务器上配置可用的 SSH Key，或将远程地址切换为 HTTPS。",
        }
    return {
        "auth_required": False,
        "credential_supported": remote_info.get("protocol") in {"http", "https"},
        "message": "",
    }


async def _get_repository_lock(root_id: int) -> asyncio.Lock:
    async with _repo_locks_guard:
        lock = _repo_locks.get(root_id)
        if lock is None:
            lock = asyncio.Lock()
            _repo_locks[root_id] = lock
        return lock


def _build_askpass_files(temp_dir: Path, platform_name: str | None = None) -> Path:
    platform_name = platform_name or os.name
    if platform_name == "nt":
        ps1_path = temp_dir / "askpass.ps1"
        cmd_path = temp_dir / "askpass.cmd"
        ps1_path.write_text(
            "param([string]$prompt)\n"
            "if (($prompt | Out-String) -match '(?i)username') {\n"
            "    [Console]::Out.Write($env:LS_GIT_USERNAME)\n"
            "} else {\n"
            "    [Console]::Out.Write($env:LS_GIT_PASSWORD)\n"
            "}\n",
            encoding="utf-8",
        )
        cmd_path.write_text(
            "@echo off\r\n"
            "powershell -NoProfile -ExecutionPolicy Bypass -File \"%~dp0askpass.ps1\" %*\r\n",
            encoding="utf-8",
        )
        return cmd_path

    sh_path = temp_dir / "askpass.sh"
    sh_path.write_text(
        "#!/bin/sh\n"
        "case \"$1\" in\n"
        "    *[Uu]sername*) printf '%s' \"$LS_GIT_USERNAME\" ;;\n"
        "    *) printf '%s' \"$LS_GIT_PASSWORD\" ;;\n"
        "esac\n",
        encoding="utf-8",
    )
    os.chmod(sh_path, 0o700)
    return sh_path


def _git_command_env(cwd: Path, base_env: dict | None = None) -> dict:
    """Environment that pins git to the exported workspace.

    The workspace is a temporary export of the material tree. If its ``.git``
    is incomplete (a repository uploaded without objects, a damaged HEAD), git's
    directory discovery would otherwise walk up from the temp folder and could
    operate on an unrelated checkout that happens to contain it. Pinning the
    repository and work tree, plus a discovery ceiling, turns that into a plain
    "not a git repository" failure that publishes nothing.
    """
    env = dict(base_env if base_env is not None else os.environ)
    workspace = Path(cwd)
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["GCM_INTERACTIVE"] = "never"
    env["GIT_DIR"] = str(workspace / ".git")
    env["GIT_WORK_TREE"] = str(workspace)
    env["GIT_CEILING_DIRECTORIES"] = str(workspace.parent)
    env.pop("GIT_INDEX_FILE", None)
    env.pop("GIT_OBJECT_DIRECTORY", None)
    env.pop("GIT_ALTERNATE_OBJECT_DIRECTORIES", None)
    return env


async def _run_git_command(command_tokens: list[str], cwd: Path, credential: dict | None = None) -> dict:
    temp_dir_obj = None
    env = _git_command_env(cwd)

    if credential and credential.get("secret"):
        temp_dir_obj = tempfile.TemporaryDirectory(prefix="lanshare-git-auth-")
        askpass_path = _build_askpass_files(Path(temp_dir_obj.name))
        env["GIT_ASKPASS"] = str(askpass_path)
        env["LS_GIT_USERNAME"] = str(credential.get("username") or "git")
        env["LS_GIT_PASSWORD"] = str(credential.get("secret") or "")

    process = await asyncio.create_subprocess_exec(
        *command_tokens,
        cwd=str(cwd),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        env=env,
    )

    timed_out = False
    stdout_data = b""
    stderr_data = b""
    try:
        stdout_data, stderr_data = await asyncio.wait_for(process.communicate(), timeout=GIT_COMMAND_TIMEOUT_SECONDS)
    except asyncio.TimeoutError:
        timed_out = True
        process.kill()
        stdout_data, stderr_data = await process.communicate()
    finally:
        if temp_dir_obj is not None:
            temp_dir_obj.cleanup()

    command_text = subprocess.list2cmdline(command_tokens)
    return {
        "command": command_text,
        "returncode": -1 if timed_out else int(process.returncode or 0),
        "stdout": stdout_data.decode("utf-8", errors="ignore"),
        "stderr": stderr_data.decode("utf-8", errors="ignore"),
        "timed_out": timed_out,
    }


async def _ensure_repository_identity(workspace_dir: Path, teacher_user: dict) -> list[dict]:
    execution_log: list[dict] = []
    name_result = await _run_git_command(["git", "config", "--get", "user.name"], workspace_dir)
    name_result["allow_failure"] = True
    execution_log.append(name_result)
    if name_result["returncode"] != 0 or not str(name_result.get("stdout") or "").strip():
        set_name_result = await _run_git_command(
            ["git", "config", "user.name", str(teacher_user.get("name") or f"Teacher {teacher_user['id']}")],
            workspace_dir,
        )
        execution_log.append(set_name_result)

    email_result = await _run_git_command(["git", "config", "--get", "user.email"], workspace_dir)
    email_result["allow_failure"] = True
    execution_log.append(email_result)
    if email_result["returncode"] != 0 or not str(email_result.get("stdout") or "").strip():
        email_value = str(teacher_user.get("email") or f"teacher-{teacher_user['id']}@lanshare.local")
        set_email_result = await _run_git_command(
            ["git", "config", "user.email", email_value],
            workspace_dir,
        )
        execution_log.append(set_email_result)
    return execution_log


def _parse_custom_command(command: str) -> list[str]:
    normalized = str(command or "").strip()
    if not normalized:
        raise HTTPException(400, "请输入 Git 命令")

    try:
        tokens = shlex.split(normalized, posix=False)
    except ValueError as exc:
        raise HTTPException(400, f"Git 命令格式错误: {exc}") from exc

    if not tokens:
        raise HTTPException(400, "请输入 Git 命令")
    if tokens[0].lower() != "git":
        tokens.insert(0, "git")
    return tokens


def _failed_repository_update(repo_detail: dict, remote_info: dict, execution_log: list[dict], credential: dict | None) -> dict:
    combined_output = _build_combined_output(execution_log)
    auth_state = _classify_auth_failure(remote_info, combined_output)
    lowered = combined_output.lower()
    message = "仓库更新失败，服务器材料保持不变。"
    if "conflict (" in lowered or "automatic merge failed" in lowered or "unmerged files" in lowered:
        message = "远程内容与服务器修改存在合并冲突，本次更新已取消，服务器材料保持不变；请先处理冲突后重试。"
    elif "would be overwritten by merge" in lowered or "would be overwritten by checkout" in lowered:
        message = "服务器存在会被覆盖的未提交修改，本次更新已取消，服务器材料保持不变；请先保存并处理这些修改后重试。"
    return {
        "status": "auth_required" if auth_state["auth_required"] else "failed",
        "message": auth_state["message"] or message,
        "execution_log": execution_log,
        "combined_output": combined_output,
        "repository": repo_detail,
        "sync_summary": {"inserted": 0, "updated": 0, "deleted": 0, "unchanged": 0},
        "readme_candidates": [],
        "credential_saved": bool(credential),
        "credential_supported": auth_state["credential_supported"],
    }


def _build_auto_commit_message(status_stdout: str, custom_message: str = "") -> str:
    """Build a concise, human-readable commit message from `git -c core.quotepath=false status --porcelain`."""
    manual = " ".join(str(custom_message or "").split()).strip()
    if manual:
        return manual[:200]

    buckets: dict[str, list[str]] = {"added": [], "modified": [], "deleted": [], "renamed": []}
    for raw_line in str(status_stdout or "").splitlines():
        if len(raw_line) < 4:
            continue
        code = raw_line[:2]
        path_text = raw_line[3:].strip()
        if " -> " in path_text:
            path_text = path_text.split(" -> ", 1)[1].strip()
        if len(path_text) >= 2 and path_text[0] == '"' and path_text[-1] == '"':
            path_text = path_text[1:-1]
        path_text = path_text.strip("/")
        if not path_text:
            continue
        if "A" in code or "?" in code:
            buckets["added"].append(path_text)
        elif "D" in code:
            buckets["deleted"].append(path_text)
        elif "R" in code:
            buckets["renamed"].append(path_text)
        else:
            buckets["modified"].append(path_text)

    def _describe_bucket(verb: str, paths: list[str]) -> str:
        if not paths:
            return ""
        top_labels: list[str] = []
        has_nested = False
        for item in paths:
            parts = [part for part in item.split("/") if part]
            if not parts:
                continue
            if len(parts) > 1:
                has_nested = True
            label = parts[0]
            if label not in top_labels:
                top_labels.append(label)
        if not top_labels:
            return f"{verb} {len(paths)} 个文件"
        preview = "、".join(top_labels[:2])
        if len(top_labels) > 2:
            preview += f" 等 {len(top_labels)} 项"
        if has_nested or len(paths) > len(top_labels):
            return f"{verb} {preview}（{len(paths)} 个文件）"
        return f"{verb} {preview}"

    segments = [
        _describe_bucket("新增", buckets["added"]),
        _describe_bucket("更新", buckets["modified"]),
        _describe_bucket("重命名", buckets["renamed"]),
        _describe_bucket("删除", buckets["deleted"]),
    ]
    segments = [seg for seg in segments if seg]
    if not segments:
        return DEFAULT_COMMIT_MESSAGE
    summary = "；".join(segments)
    message = f"LanShare: {summary}"
    return message[:140]


def _failed_repository_commit_push(
    repo_detail: dict,
    remote_info: dict,
    execution_log: list[dict],
    credential: dict | None,
    *,
    commit_message: str = "",
) -> dict:
    combined_output = _build_combined_output(execution_log)
    auth_state = _classify_auth_failure(remote_info, combined_output)
    lowered = combined_output.lower()
    message = "提交或推送失败，服务器材料保持不变。"
    if "non-fast-forward" in lowered or "fetch first" in lowered:
        message = "远程分支存在更新，推送被拒绝；请先点击“一键更新”拉取远程内容后再提交并推送。"
    elif "nothing to commit" in lowered:
        message = "当前工作区没有需要提交的更改。"
    return {
        "status": "auth_required" if auth_state["auth_required"] else "failed",
        "message": auth_state["message"] or message,
        "commit_message": commit_message,
        "execution_log": execution_log,
        "combined_output": combined_output,
        "repository": repo_detail,
        "sync_summary": {"inserted": 0, "updated": 0, "deleted": 0, "unchanged": 0},
        "readme_candidates": [],
        "credential_saved": bool(credential),
        "credential_supported": auth_state["credential_supported"],
    }


def _sync_outcome_summary(action: str, result: dict) -> dict:
    """Compact, JSON-safe record of one sync for ``git_last_sync_summary``."""
    summary = dict(result.get("sync_summary") or {})
    bindings = result.get("learning_bindings") or {}
    return {
        "action": str(action or ""),
        "status": str(result.get("status") or ""),
        "message": str(result.get("message") or "")[:300],
        "commit_message": str(result.get("commit_message") or "")[:200],
        "inserted": int(summary.get("inserted") or 0),
        "updated": int(summary.get("updated") or 0),
        "deleted": int(summary.get("deleted") or 0),
        "unchanged": int(summary.get("unchanged") or 0),
        "lessondoc_warning_count": len(summary.get("lessondoc_warnings") or []),
        "bound_lessons": int(bindings.get("total_assignments") or 0),
        "bound_homes": int(bindings.get("total_home_assignments") or 0),
        "removed_bindings": int(bindings.get("removed_count") or 0),
        "unresolved_count": len(bindings.get("unresolved") or []),
        "warning_count": len(bindings.get("warnings") or []),
        "classroom_count": int(bindings.get("target_classroom_count") or 0),
        "binding_message": str(bindings.get("message") or "")[:200],
    }


def _record_sync_outcome(conn_factory, material_id: int, action: str, result: dict) -> None:
    """Persist the last sync state on the repository row; never let bookkeeping break the request.

    Only a successful publication is recorded: a failed or unauthenticated pull/push
    must not touch the database at all (the progress board and the response
    carry its message), which keeps the "failed pull commits nothing" guarantee.
    """
    if str(action or "") not in {"update", "commit_push"} or str(result.get("status") or "") != "success":
        return
    try:
        import json as _json
        payload = _sync_outcome_summary(action, result)
        with conn_factory() as conn:
            conn.execute(
                "UPDATE course_materials SET git_last_sync_at = ?, git_last_sync_status = ?, git_last_sync_summary = ? WHERE id = ?",
                (_now_iso(), payload["status"], _json.dumps(payload, ensure_ascii=False), int(material_id)),
            )
            conn.commit()
    except Exception:
        # Columns may be missing on a database provisioned before this release;
        # the init path adds them on the next start.
        return


def read_last_sync_state(item: dict) -> dict:
    """Decode the persisted last-sync columns for API consumers."""
    import json as _json
    raw = item.get("git_last_sync_summary")
    summary = {}
    if raw:
        try:
            summary = _json.loads(raw) if isinstance(raw, str) else dict(raw)
        except (TypeError, ValueError):
            summary = {}
    return {
        "git_last_sync_at": str(item.get("git_last_sync_at") or ""),
        "git_last_sync_status": str(item.get("git_last_sync_status") or ""),
        "git_last_sync_summary": summary if isinstance(summary, dict) else {},
        "git_head_commit": str(item.get("git_head_commit") or ""),
    }


async def execute_material_repository_action(
    conn_factory,
    material_id: int,
    teacher_user: dict,
    action: str,
    custom_command: str = "",
) -> dict:
    """Run a repository action, publishing phase progress and recording the outcome."""
    from . import materials_git_progress as progress

    normalized_action = str(action or "").strip().lower()
    if normalized_action not in {"update", "commit_push", "commit", "push", "custom"}:
        raise HTTPException(400, "不支持的仓库操作")
    progress.start(int(material_id), normalized_action)
    try:
        result = await _execute_material_repository_action(
            conn_factory, material_id, teacher_user, normalized_action, custom_command, progress=progress,
        )
    except HTTPException as exc:
        progress.finish(int(material_id), "failed", str(exc.detail))
        _record_sync_outcome(conn_factory, material_id, normalized_action, {"status": "failed", "message": str(exc.detail)})
        raise
    except Exception as exc:
        progress.finish(int(material_id), "failed", str(exc))
        _record_sync_outcome(conn_factory, material_id, normalized_action, {"status": "failed", "message": str(exc)})
        raise
    progress.finish(int(material_id), str(result.get("status") or "failed"), str(result.get("message") or ""))
    _record_sync_outcome(conn_factory, material_id, normalized_action, result)
    result["last_sync"] = _sync_outcome_summary(normalized_action, result)
    return result


async def _execute_material_repository_action(
    conn_factory,
    material_id: int,
    teacher_user: dict,
    action: str,
    custom_command: str = "",
    *,
    progress=None,
) -> dict:
    normalized_action = str(action or "").strip().lower()
    from .lessondoc import editor_service, git_sync, pack_service
    if normalized_action not in {"update", "commit_push", "commit", "push", "custom"}:
        raise HTTPException(400, "不支持的仓库操作")

    def _phase(name: str, message: str = "") -> None:
        if progress is not None:
            progress.advance(int(material_id), name, message)

    with conn_factory() as conn:
        repo_detail = get_material_repository_detail(conn, material_id, int(teacher_user["id"]))
        remote_info = parse_git_remote_url(repo_detail["remote_url"])
        credential = _load_saved_git_credential(conn, int(teacher_user["id"]), remote_info)

    repo_lock = await _get_repository_lock(int(material_id))
    async with repo_lock:
        with tempfile.TemporaryDirectory(prefix=f"lanshare-repo-{material_id}-") as temp_dir_name:
            workspace_dir = Path(temp_dir_name) / "workspace"
            execution_log: list[dict] = []

            _phase("export")
            with conn_factory() as conn:
                root_row = conn.execute(
                    "SELECT * FROM course_materials WHERE id = ? AND teacher_id = ?",
                    (material_id, teacher_user["id"]),
                ).fetchone()
                if not root_row:
                    raise HTTPException(404, "仓库材料不存在")
                lessondoc_baseline = git_sync.capture(conn, dict(root_row), _fetch_subtree_rows(conn, root_row))
                _export_repository_workspace(conn, dict(root_row), workspace_dir)

            message = ""
            commit_message = ""
            if normalized_action == "update":
                if not repo_detail["can_update"]:
                    return {
                        "status": "failed",
                        "message": "当前仓库缺少远程地址或默认分支，无法执行自动更新。",
                        "execution_log": [],
                        "combined_output": "",
                        "repository": repo_detail,
                        "sync_summary": {"inserted": 0, "updated": 0, "deleted": 0, "unchanged": 0},
                    }
                _phase("identity")
                execution_log.extend(await _ensure_repository_identity(workspace_dir, teacher_user))
                if any(entry["returncode"] != 0 and not entry.get("allow_failure") for entry in execution_log):
                    return _failed_repository_update(repo_detail, remote_info, execution_log, credential)
                _phase("pull", f"{repo_detail['remote_name']}/{repo_detail['default_branch']}")
                execution_log.append(
                    await _run_git_command(
                        ["git", "pull", "--no-rebase", "--no-edit", "--ff", repo_detail["remote_name"], repo_detail["default_branch"]],
                        workspace_dir,
                        credential,
                    )
                )
                if execution_log[-1]["returncode"] != 0:
                    # A failed pull can leave fetched refs, merge state and conflict
                    # markers in this temporary workspace. Never publish them.
                    return _failed_repository_update(repo_detail, remote_info, execution_log, credential)
                message = "仓库更新完成"
            elif normalized_action == "push":
                if not repo_detail["can_commit_push"]:
                    raise HTTPException(400, "仓库缺少远程地址或默认分支")
                _phase("push", f"{repo_detail['remote_name']}/{repo_detail['default_branch']}")
                execution_log.append(await _run_git_command(
                    ["git", "push", repo_detail["remote_name"], repo_detail["default_branch"]], workspace_dir, credential))
                message = "推送完成" if not execution_log[-1]["returncode"] else "推送失败"
            elif normalized_action == "commit":
                subject = custom_command.strip()
                if not subject or len(subject) > 200:
                    raise HTTPException(400, "请填写 1 到 200 字的提交说明")
                _phase("identity")
                execution_log.extend(await _ensure_repository_identity(workspace_dir, teacher_user))
                _phase("commit")
                execution_log.append(await _run_git_command(["git", "add", "-A"], workspace_dir, credential))
                if not execution_log[-1]["returncode"]:
                    commit_message = subject
                    execution_log.append(await _run_git_command(["git", "commit", "-m", subject], workspace_dir, credential))
                message = "已提交到本地仓库" if not execution_log[-1]["returncode"] else "未提交，请检查改动和身份信息"
            elif normalized_action == "commit_push":
                if not repo_detail["can_commit_push"]:
                    return {
                        "status": "failed",
                        "message": "当前仓库缺少远程地址或默认分支，无法执行提交并推送。",
                        "commit_message": "",
                        "execution_log": [],
                        "combined_output": "",
                        "repository": repo_detail,
                        "sync_summary": {"inserted": 0, "updated": 0, "deleted": 0, "unchanged": 0},
                    }
                _phase("identity")
                execution_log.extend(await _ensure_repository_identity(workspace_dir, teacher_user))
                if any(entry["returncode"] != 0 and not entry.get("allow_failure") for entry in execution_log):
                    return _failed_repository_commit_push(repo_detail, remote_info, execution_log, credential)
                _phase("commit")
                add_result = await _run_git_command(["git", "add", "-A"], workspace_dir, credential)
                execution_log.append(add_result)
                if add_result["returncode"] != 0:
                    return _failed_repository_commit_push(repo_detail, remote_info, execution_log, credential)
                status_result = await _run_git_command(
                    ["git", "-c", "core.quotepath=false", "status", "--porcelain"],
                    workspace_dir,
                    credential,
                )
                execution_log.append(status_result)
                has_pending_changes = bool(str(status_result.get("stdout") or "").strip())
                if has_pending_changes:
                    commit_message = _build_auto_commit_message(str(status_result.get("stdout") or ""), custom_command)
                    commit_result = await _run_git_command(
                        ["git", "commit", "-m", commit_message],
                        workspace_dir,
                        credential,
                    )
                    execution_log.append(commit_result)
                    if commit_result["returncode"] != 0:
                        return _failed_repository_commit_push(
                            repo_detail, remote_info, execution_log, credential, commit_message=commit_message,
                        )
                _phase("push", f"{repo_detail['remote_name']}/{repo_detail['default_branch']}")
                push_result = await _run_git_command(
                    ["git", "push", repo_detail["remote_name"], repo_detail["default_branch"]],
                    workspace_dir,
                    credential,
                )
                execution_log.append(push_result)
                if push_result["returncode"] != 0:
                    return _failed_repository_commit_push(
                        repo_detail, remote_info, execution_log, credential, commit_message=commit_message,
                    )
                message = (
                    f"已完成提交并推送（{commit_message}）"
                    if commit_message
                    else "当前无未提交改动，已推送至远程仓库"
                )
            else:
                execution_log.append(await _run_git_command(_parse_custom_command(custom_command), workspace_dir, credential))
                message = "Git 命令执行完成" if execution_log[-1]["returncode"] == 0 else "Git 命令执行失败"

            _phase("prepare")
            try:
                lessondoc_prepared = git_sync.prepare(workspace_dir, lessondoc_baseline)
            except editor_service.EditorError as exc:
                raise HTTPException(exc.status, str(exc)) from exc
            removable_hashes: list[str] = []
            readme_candidates: list[dict] = []
            learning_bindings = None
            _phase("publish")
            with conn_factory() as conn:
                latest_root_row = conn.execute(
                    "SELECT * FROM course_materials WHERE id = ? AND teacher_id = ?",
                    (material_id, teacher_user["id"]),
                ).fetchone()
                if not latest_root_row:
                    raise HTTPException(404, "仓库材料不存在")
                try:
                    git_sync.lock_and_check(conn, dict(latest_root_row), _fetch_subtree_rows, lessondoc_baseline)
                except editor_service.EditorError as exc:
                    raise HTTPException(exc.status, str(exc)) from exc
                from .session_knowledge_tree_service import upgrade_repository_source_fingerprints
                latest_root_dict = dict(latest_root_row)
                upgrade_repository_source_fingerprints(
                    conn,
                    _safe_int(latest_root_dict.get("root_id") or latest_root_dict["id"]),
                    int(teacher_user["id"]),
                )
                sync_summary, removable_hashes, changed_entries = _sync_workspace_to_repository(
                    conn,
                    dict(latest_root_row),
                    workspace_dir,
                    protected_paths=lessondoc_prepared["protected"],
                )
                try:
                    document_entries, document_warnings = git_sync.apply(conn, lessondoc_prepared)
                except (editor_service.EditorError, pack_service.LessonDocWriteConflict) as exc:
                    raise HTTPException(getattr(exc, "status", 409), str(exc)) from exc
                changed_entries.extend(document_entries)
                for entry in document_entries:
                    sync_summary[entry["status"]] += 1
                sync_summary["lessondoc_warnings"] = document_warnings
                if normalized_action == "update":
                    # Publication and lesson projection are one atomic change.
                    # An unchanged pull must also repair previously missing links.
                    _phase("bindings")
                    published_rows = _fetch_subtree_rows(conn, dict(latest_root_row))
                    learning_bindings = sync_repository_learning_bindings(
                        conn, dict(latest_root_row), published_rows, int(teacher_user["id"]))
                    unresolved = {int(item["material_id"]) for item in learning_bindings["unresolved"]}
                    readme_candidates = [
                        {"id": int(row["id"]), "material_id": int(row["id"]), "name": row["name"],
                         "material_path": row["material_path"], "relative_path": _get_repo_root_relative_path(
                             latest_root_row["material_path"], row["material_path"])}
                        for row in published_rows if int(row["id"]) in unresolved
                    ]
                refreshed_row = refresh_root_git_metadata(conn, material_id, latest_root_row)

                if credential:
                    conn.execute(
                        "UPDATE teacher_git_credentials SET last_used_at = ? WHERE id = ?",
                        (_now_iso(), credential["id"]),
                    )
                conn.commit()
                updated_repository = get_material_repository_detail(conn, material_id, int(teacher_user["id"]))
                updated_repository["git_repo_status"] = refreshed_row.get("git_repo_status")

            for file_hash in removable_hashes:
                await delete_global_file(file_hash)

        combined_output = _build_combined_output(execution_log)
        auth_state = _classify_auth_failure(remote_info, combined_output)
        has_failures = any(entry["returncode"] != 0 and not entry.get("allow_failure") for entry in execution_log)

        if auth_state["auth_required"]:
            return {
                "status": "auth_required",
                "message": "远程仓库需要认证，请填写凭据后重试。",
                "execution_log": execution_log,
                "combined_output": combined_output,
                "repository": updated_repository,
                "sync_summary": sync_summary,
                "readme_candidates": readme_candidates,
                "credential_saved": bool(credential),
                "credential_supported": auth_state["credential_supported"],
            }

        if has_failures:
            return {
                "status": "failed",
                "message": auth_state["message"] or message,
                "execution_log": execution_log,
                "combined_output": combined_output,
                "repository": updated_repository,
                "sync_summary": sync_summary,
                "readme_candidates": readme_candidates,
                "credential_saved": bool(credential),
                "credential_supported": auth_state["credential_supported"],
            }

        return {
            "status": "success",
            "message": message,
            "commit_message": commit_message,
            "execution_log": execution_log,
            "combined_output": combined_output,
            "repository": updated_repository,
            "sync_summary": sync_summary,
            "changed_entries": [
                {key: entry.get(key) for key in ("status", "relative_path", "material_path", "material_id", "node_type", "name", "preview_type")}
                for entry in (changed_entries or [])
            ][:400],
            "readme_candidates": readme_candidates,
            "learning_bindings": learning_bindings,
            "credential_saved": bool(credential),
            "credential_supported": auth_state["credential_supported"],
        }
