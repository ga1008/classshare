"""Recipient-owned routing for message-center cards. No cross-request cache."""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime

MODES = ("auto", "silent", "normal", "strong", "email")
APPROVAL_TYPES = {
    "return": ("submission_correction", "submission_withdraw"),
    "appeal": ("login_attendance_appeal", "smart_attendance_appeal"),
}
QUICK_FILTERS = (("all", "全部"), ("return", "退回"), ("private_message", "私信"),
                 ("appeal", "申诉"), ("work", "作业"), ("grading", "批改"))


def quick_category(role: str, key: str) -> str:
    if key not in dict(QUICK_FILTERS):
        raise ValueError("无效的消息筛选")
    if key in APPROVAL_TYPES:
        return "approval_workflow"
    if key == "work":
        return "submission" if role == "teacher" else "assignment"
    if key == "grading":
        return "ai_feedback" if role == "teacher" else "grading_result"
    return key


def metadata_of(payload):
    try:
        value = json.loads(payload.get("metadata_json") or "{}")
    except (ValueError, TypeError):
        return {}
    return value if isinstance(value, dict) else {}


def event_key(payload):
    category = payload["category"]
    if category == "ai_feedback" and payload.get("ref_type") == "ai_budget_overage":
        return "ai_budget_overage"
    if category == "approval_workflow":
        kind = str(payload.get("ref_id") or "").partition(":")[0]
        for key, types in APPROVAL_TYPES.items():
            if kind in types:
                return key
    if category.startswith("blog_"):
        event = metadata_of(payload).get("event")
        if isinstance(event, str) and event.startswith("blog."):
            return event
    return category


def _read(conn, where, params):
    try:
        return conn.execute(f"SELECT * FROM user_notification_preferences WHERE {where}", params).fetchall()
    except sqlite3.OperationalError as exc:
        # Narrow standalone SQLite consumers can predate the optional preferences table.
        if "no such table: user_notification_preferences" not in str(exc):
            raise
        return []


def _mode(row):
    if not row["enabled"]:
        return "off"
    mode = dict(row).get("delivery_mode")
    return mode if mode in MODES else "auto"


def modes_for(conn, identities, key):
    """One indexed preference lookup per bounded batch, including group sends."""
    ids = list(dict.fromkeys(identities))
    result = {}
    for start in range(0, len(ids), 400):
        chunk = ids[start:start + 400]
        marks = ",".join("?" for _ in chunk)
        for row in _read(conn, f"event_key = ? AND identity IN ({marks})", (key, *chunk)):
            result[row["identity"]] = _mode(row)
    return result


def current_mode(conn, payload):
    identity = payload.get("recipient_identity")
    if not identity:
        return "auto"
    return modes_for(conn, [identity], event_key(payload)).get(identity, "auto")


def prepare_delivery(conn, payload, *, mode=None):
    """Freeze the selected attention level without changing business severity."""
    if "_delivery_mode" in payload:
        return payload
    if mode is None:
        mode = current_mode(conn, payload)
    if mode == "off":
        return None
    result = {**payload, "_delivery_mode": mode}
    if mode != "auto":
        data = metadata_of(payload)
        data["delivery_mode"] = mode
        result["metadata_json"] = json.dumps(data, ensure_ascii=False)
    return result


def _catalog(role):
    from .blog_notifications import BLOG_EVENTS
    from .message_center_service import CATEGORY_LABELS, get_visible_categories

    teacher = role == "teacher"
    labels = {**CATEGORY_LABELS, "return": "作业退回申请" if teacher else "作业退回结果",
              "appeal": "出勤申诉" if teacher else "出勤申诉结果", "approval_workflow": "其他申请审批",
              "submission": "作业提交", "ai_feedback": "AI 批改提醒", "ai_budget_overage": "AI 预算提醒"}
    core = [quick_category(role, key) for key in ("work", "grading")]
    groups = (
        ("frequent", "常用消息", ["return", "private_message", "appeal", *core]),
        ("class", "课堂与学习", ["attendance_alert", "academic_exam", "discussion_mention", "poll",
                             "collaboration", "learning_progress"]),
        ("work", "事务与协作", ["approval_workflow", "signature_workflow", "gongwen_follow",
                            "todo", "agent_task", "social", "app_feedback", "password_reset_request", "ai_budget_overage"]),
    )
    visible = set(get_visible_categories(role)) | set(APPROVAL_TYPES)
    if teacher:
        visible.add("ai_budget_overage")
    for group, label, keys in groups:
        yield group, label, [{"key": key, "label": labels[key]} for key in keys if key in visible]
    yield "blog", "博客与就业", BLOG_EVENTS


def preference_groups(conn, identity):
    saved = {row["event_key"]: dict(row) for row in _read(
        conn, "identity = ? AND event_key NOT LIKE 'seen:%' AND event_key NOT LIKE 'social-popup:%'", (identity,),
    )}
    groups = []
    for key, label, events in _catalog(identity.split(":")[0]):
        items = []
        for event in events:
            row = saved.get(event["key"], {})
            items.append({**event, "enabled": bool(row.get("enabled", True)),
                          "mode": row.get("delivery_mode", "auto")})
        groups.append({"key": key, "label": label, "events": items})
    return groups


def save_preference(conn, identity, key, enabled, mode=None):
    allowed = {e["key"] for _, _, events in _catalog(identity.split(":")[0]) for e in events}
    if key not in allowed or not isinstance(enabled, bool) or (mode is not None and mode not in MODES):
        raise ValueError("无效的通知类型或提醒方式")
    # Older switch-only clients leave the previously chosen mode untouched.
    conn.execute("""
        INSERT INTO user_notification_preferences (identity, event_key, enabled, delivery_mode, updated_at)
        VALUES (?, ?, ?, ?, ?)
        ON CONFLICT(identity, event_key) DO UPDATE SET enabled = excluded.enabled,
          delivery_mode = CASE WHEN ? = 1 THEN excluded.delivery_mode ELSE user_notification_preferences.delivery_mode END,
          updated_at = excluded.updated_at
    """, (identity, key, int(enabled), mode or "auto", datetime.now().isoformat(timespec="microseconds"),
          int(mode is not None)))
