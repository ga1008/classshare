"""Short-lived protected teaching content, separate from the permanent interaction receipt."""

import base64
import hmac
import json

from cryptography.fernet import Fernet, InvalidToken
from fastapi import HTTPException

from .. import config
from . import classecho_identity as auth
from .account_control_service import table_exists


def ready():
    key = config.SECRET_KEY.encode()
    return len(key) >= 16 and key != b"DEFAULT_WEAK_SECRET_KEY_REPLACE_ME"


def _cipher(key, teacher, purpose):
    if not ready():
        raise HTTPException(503, "保存服务未就绪，请使用本机预览")
    context = f"ce-private-quiz-v1/{purpose}/{teacher}/{key}".encode()
    return Fernet(base64.urlsafe_b64encode(hmac.digest(config.SECRET_KEY.encode(), context, "sha256")))


def seal(key, teacher, data, purpose="draft"):
    if not data:
        return ""
    return _cipher(key, teacher, purpose).encrypt(auth.canonical(data).encode()).decode("ascii")


def read(row, token=None):
    value = row["content"] if token is None else token
    if not value:
        return {}
    try:
        cipher = _cipher(row["draft_id"], row["teacher"], "draft" if token is None else "result")
        return json.loads(cipher.decrypt(value.encode()))
    except (InvalidToken, ValueError, AttributeError) as error:
        raise HTTPException(409, "无法读取受保护内容，请核对服务配置") from error


def invalidate(c, *, rid=None, device=None):
    """Called inside the owning transition. Keep the dedupe tombstones, links and confirmed review notes."""
    if not table_exists(c, "ce_assistant_drafts"):
        return
    if rid is None and device is None:
        raise ValueError("A run or device is required")
    where, value = ("run_id=?", rid) if rid else ("host=?", device)
    where += " AND kind='quiz' AND content<>''"
    rows = c.execute(
        "SELECT job_id FROM ce_assistant_drafts WHERE " + where + " AND job_id IS NOT NULL" + auth.lock(c),
        (value,),
    ).fetchall()
    if rows:
        from .classecho_quiz_jobs import cancel

        for row in rows:
            cancel(c, row["job_id"])
    c.execute(
        """UPDATE ce_assistant_drafts SET content='',job_id=NULL,
        state=CASE WHEN state='published' THEN state ELSE 'discarded' END,
        preview=CASE WHEN state='published' THEN preview ELSE NULL END,
        expires=CASE WHEN state='published' THEN expires ELSE ? END WHERE """
        + where,
        (auth.now() + 86400, value),
    )
