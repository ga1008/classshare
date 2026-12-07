"""Teacher-directed asynchronous attendance comparison operations."""
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from ..database import get_db_connection
from ..dependencies import get_current_teacher
from ..services import attendance_comparison_jobs as jobs
from ..services.trusted_network_service import require_same_origin
from .smart_classroom_write import Location

PositiveId = Annotated[int, Field(gt=0, strict=True)]


def _no_store(response: Response):
    response.headers["Cache-Control"] = "no-store"


router = APIRouter(prefix="/api/classrooms/{offering_id}/login-attendance/comparison/jobs",
                   tags=["login_attendance"], dependencies=[Depends(_no_store)])


class ComparisonRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["refresh", "pull", "push", "restore"]
    session_id: PositiveId | None = None
    student_id: PositiveId | None = None
    session_ids: list[PositiveId] | None = Field(default=None, min_length=1, max_length=200)
    student_ids: list[PositiveId] | None = Field(default=None, min_length=1, max_length=1000)
    idempotency_key: str = Field(min_length=8, max_length=100, pattern=r"^[A-Za-z0-9._:-]+$")
    location: Location | None = None


@router.post("", status_code=202)
def enqueue(offering_id: int, data: ComparisonRequest, request: Request, user: dict = Depends(get_current_teacher)):
    require_same_origin(request)
    with get_db_connection() as conn:
        return jobs.enqueue(conn, user, offering_id, data.model_dump())


@router.get("/active")
def active(offering_id: int, user: dict = Depends(get_current_teacher)):
    with get_db_connection() as conn:
        return {"job": jobs.active(conn, user, offering_id)}


@router.get("/{job_id}")
def status(offering_id: int, job_id: int, user: dict = Depends(get_current_teacher)):
    with get_db_connection() as conn:
        return jobs.status(conn, user, offering_id, job_id)
