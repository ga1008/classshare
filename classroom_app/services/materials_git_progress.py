"""In-process progress board for Git teaching-repository operations.

``execute_material_repository_action`` is one blocking request that can take
up to several minutes (export → pull → compare → publish → lesson projection).
The library UI polls ``GET /api/materials/{id}/repository/progress`` while the
request is in flight and renders the current phase. The board is per-process
(like the per-repository asyncio lock that already serialises the operation);
a poll that lands on a process without a record simply reports ``idle``.

Called by: ``materials_git_service.execute_material_repository_action`` (writes)
and ``routers/materials_parts/library.py`` (reads).
"""
from __future__ import annotations

import threading
import time
from typing import Any

PHASES: list[tuple[str, str, int]] = [
    ("queued", "等待仓库空闲", 4),
    ("export", "导出服务器工作区", 12),
    ("identity", "准备 Git 身份", 18),
    ("pull", "拉取远程更新", 40),
    ("prepare", "比对本地与远程差异", 60),
    ("publish", "写回材料库", 78),
    ("bindings", "对应课堂课次", 92),
    ("done", "完成", 100),
]
COMMIT_PUSH_PHASES: list[tuple[str, str, int]] = [
    ("queued", "等待仓库空闲", 4),
    ("export", "导出服务器工作区", 14),
    ("identity", "准备 Git 身份", 24),
    ("commit", "暂存并自动提交变更", 48),
    ("push", "推送到远程仓库", 72),
    ("prepare", "校验工作区变更", 82),
    ("publish", "写回材料库", 92),
    ("done", "完成", 100),
]


def _phases_for_action(action: str) -> list[tuple[str, str, int]]:
    if str(action or "").strip().lower() in {"commit_push", "commit", "push"}:
        return COMMIT_PUSH_PHASES
    return PHASES


_RETENTION_SECONDS = 120.0

_board: dict[int, dict[str, Any]] = {}
_guard = threading.Lock()


def _now() -> float:
    return time.time()


def _prune_locked() -> None:
    stale = [key for key, value in _board.items() if value.get("finished_at") and _now() - value["finished_at"] > _RETENTION_SECONDS]
    for key in stale:
        _board.pop(key, None)


def start(material_id: int, action: str) -> None:
    with _guard:
        _prune_locked()
        phases = _phases_for_action(action)
        first_key, first_label, first_pct = phases[0]
        _board[int(material_id)] = {
            "material_id": int(material_id),
            "action": str(action or ""),
            "phase": first_key,
            "label": first_label,
            "percent": first_pct,
            "status": "running",
            "message": "",
            "started_at": _now(),
            "updated_at": _now(),
            "finished_at": None,
            "steps": [{"phase": first_key, "label": first_label, "at": _now()}],
        }


def advance(material_id: int, phase: str, message: str = "") -> None:
    with _guard:
        record = _board.get(int(material_id))
        if not record or record.get("status") != "running":
            return
        phases = _phases_for_action(record.get("action", ""))
        phase_index = {key: idx for idx, (key, _, _) in enumerate(phases)}
        phase_meta = {key: (label, percent) for key, label, percent in phases}
        if phase not in phase_meta:
            return
        if phase_index[phase] < phase_index.get(record["phase"], 0):
            return
        label, percent = phase_meta[phase]
        record.update(phase=phase, label=label, percent=percent, message=str(message or ""), updated_at=_now())
        record["steps"].append({"phase": phase, "label": label, "at": _now()})


def finish(material_id: int, status: str, message: str = "") -> None:
    with _guard:
        record = _board.get(int(material_id))
        if not record:
            return
        ok = str(status or "") == "success"
        record.update(
            phase="done" if ok else record.get("phase", "queued"),
            label="完成" if ok else ("需要登录" if status == "auth_required" else "失败"),
            percent=100 if ok else record.get("percent", 0),
            status=str(status or "failed"),
            message=str(message or ""),
            updated_at=_now(),
            finished_at=_now(),
        )
        record["steps"].append({"phase": "done" if ok else "failed", "label": record["label"], "at": _now()})


def snapshot(material_id: int) -> dict[str, Any]:
    with _guard:
        _prune_locked()
        record = _board.get(int(material_id))
        if not record:
            return {"material_id": int(material_id), "status": "idle", "phase": "", "label": "", "percent": 0, "message": "", "elapsed_seconds": 0, "steps": []}
        elapsed = (record["finished_at"] or _now()) - record["started_at"]
        phases = _phases_for_action(record.get("action", ""))
        return {
            "material_id": record["material_id"],
            "action": record["action"],
            "status": record["status"],
            "phase": record["phase"],
            "label": record["label"],
            "percent": int(record["percent"]),
            "message": record["message"],
            "elapsed_seconds": round(elapsed, 1),
            "steps": [dict(step) for step in record["steps"]],
            "phases": [{"phase": key, "label": label, "percent": percent} for key, label, percent in phases],
        }


def is_running(material_id: int) -> bool:
    with _guard:
        record = _board.get(int(material_id))
        return bool(record and record.get("status") == "running")
