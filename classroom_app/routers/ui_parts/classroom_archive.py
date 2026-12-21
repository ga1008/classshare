"""Private teacher view of the same sealed revisions used by the desktop."""

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import HTMLResponse

from ...core import templates
from ...dependencies import get_current_teacher
from ...schemas.classecho import Key
from ...services import classecho_evidence as evidence
from ...services import classecho_minutes as minutes
from ...services.classecho_identity import digest, enabled, require_personal_web, transaction
from .common import _build_manage_template_context

router = APIRouter()


def _clock(ms):
    return f"{ms // 3600000:02d}:{ms // 60000 % 60:02d}:{ms // 1000 % 60:02d}"


@router.get("/manage/archive/classroom-recordings", response_class=HTMLResponse)
def classroom_archive(
    request: Request,
    user: Annotated[dict, Depends(get_current_teacher)],
    rec: Key | None = None,
    rev: int = Query(0, ge=0, le=10000),
    after: int = Query(0, ge=0, le=20000),
    offering: int | None = None,
    page: int = Query(0, ge=0, le=5000),
):
    if not enabled("ENABLED") or not enabled("EVIDENCE"):
        raise HTTPException(404, "课堂实录未启用")
    if bool(rec) != bool(rev) or (after and not rev):
        raise HTTPException(422, "请重新选择实录")
    who = {
        "role": "teacher",
        "actor": int(user["id"]),
        "user": user,
        "public_device": False,
    }
    with transaction(False) as c:
        if user.get("session_id"):
            require_personal_web(c, who["actor"], digest(user["session_id"]))
        if rec:
            result = evidence.timeline(c, who, rec, after, rev, private_web=True)
            if not result["sealed"]:
                raise HTTPException(404, "仅显示已封存版本")
            info = c.execute(
                "SELECT title,offering FROM ce_instant_runs WHERE run_id=? AND owner_id=? AND deleted_at IS NULL",
                (result["run_id"], who["actor"]),
            ).fetchone()
            if offering is not None and (not info or info["offering"] != offering):
                raise HTTPException(404, "请核对所属课堂")
            if info:
                result.update(title=info["title"], minutes=minutes.read(c, rec, rev), offering=info["offering"])
            result["reads"] = c.execute(
                "SELECT COUNT(*) AS n FROM ce_evidence_audit WHERE recording_id=? AND rev=? AND action='agent_read'",
                (rec, rev),
            ).fetchone()["n"]
        else:
            if offering is not None and not c.execute(
                "SELECT 1 FROM ce_instant_runs WHERE offering=? AND owner_id=? AND deleted_at IS NULL LIMIT 1",
                (offering, who["actor"]),
            ).fetchone():
                raise HTTPException(404, "未找到该课堂")
            result = evidence.archive(c, who, page, offering=offering, private_web=True)
    context = _build_manage_template_context(
        request,
        user,
        page_title="课堂实录",
        active_page="classroom_archive",
        extra={
            "result": result,
            "rec": rec,
            "rev": rev,
            "after": after,
            "offering": offering,
            "page": page,
            "clock": _clock,
        },
    )
    return templates.TemplateResponse(
        request,
        "manage/classroom_archive.html",
        context,
        headers={
            "Cache-Control": "private, no-store",
            "Referrer-Policy": "no-referrer",
            "X-Robots-Tag": "noindex, noarchive",
            "Content-Security-Policy": "frame-ancestors 'none'",
        },
    )
