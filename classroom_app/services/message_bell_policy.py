"""Server-owned visibility policy for the global floating message bell."""
from __future__ import annotations

import re
from urllib.parse import unquote, urlsplit

from .notification_preferences import QUICK_FILTERS

# Matches student exam, assignment, and submission pages where the floating
# notification bell must stay hidden so students are not distracted or aided.
_STUDENT_ASSESSMENT_PATH = re.compile(
    r"^/(?:api/)?(?:mp/)?(?:assignments?|submissions?|exam(?:s)?|exam-papers)(?:/|$)",
    re.I,
)


def _normalize_path(value: object) -> str:
    return unquote(urlsplit(str(value or "")).path).rstrip("/") or "/"


def message_bell_policy(user: object, request: object = None) -> dict[str, object]:
    user_dict = user if isinstance(user, dict) else {}
    role = str(user_dict.get("role") or "").strip().lower()
    try:
        user_pk = int(user_dict.get("id") or 0)
    except (TypeError, ValueError):
        user_pk = 0

    path = _normalize_path(getattr(getattr(request, "url", None), "path", "/"))
    query_params = getattr(request, "query_params", None)
    embedded_flag = ""
    if query_params is not None and hasattr(query_params, "get"):
        embedded_flag = str(query_params.get("embedded") or "").strip().lower()
    is_embedded = embedded_flag in {"1", "true", "yes"}

    allowed = role in {"student", "teacher"} and user_pk > 0
    reason = "" if allowed else "unauthenticated"

    if allowed and is_embedded:
        allowed = False
        reason = "embedded_frame"
    elif allowed and role == "student" and _STUDENT_ASSESSMENT_PATH.match(path):
        allowed = False
        reason = "student_assessment_page"

    is_teacher = role == "teacher"
    notifications_href = (
        "/manage/me/notifications#profile-message-center"
        if is_teacher
        else "/profile?section=notifications#profile-message-center"
    )
    private_href = (
        "/manage/me/private?tab=private_message#profile-message-center"
        if is_teacher
        else "/profile?section=private&tab=private_message#profile-message-center"
    )
    return {
        "allowed": allowed,
        "filters": QUICK_FILTERS,
        "user_key": f"{role}:{user_pk}" if user_pk > 0 and role else "",
        "role": role,
        "page_path": path,
        "reason": reason,
        "notifications_href": notifications_href,
        "private_href": private_href,
    }
