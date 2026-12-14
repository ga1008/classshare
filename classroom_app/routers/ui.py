from fastapi import APIRouter

from .ui_parts import auth as _auth
from .ui_parts import dashboard as _dashboard
from .ui_parts import classroom as _classroom
from .ui_parts import assignment_pages as _assignment_pages
from .ui_parts import manage_pages as _manage_pages
from .ui_parts import exam_pages as _exam_pages
from .ui_parts import poll_pages as _poll_pages
from .ui_parts import life_tip_pages as _life_tip_pages
from .ui_parts import lesson_plan_pages as _lesson_plan_pages
from .ui_parts import classroom_archive as _classroom_archive
from .ui_parts import assessment_plan_pages as _assessment_plan_pages
from .ui_parts import teacher_evaluation_pages as _teacher_evaluation_pages
from .ui_parts import design_system as _design_system

from .ui_parts.common import *
from .ui_parts.auth import *
from .ui_parts.dashboard import *
from .ui_parts.classroom import *
from .ui_parts.assignment_pages import *
from .ui_parts.manage_pages import *
from .ui_parts.exam_pages import *
from .ui_parts.poll_pages import *
from .ui_parts.life_tip_pages import *
from .ui_parts.lesson_plan_pages import *
from .ui_parts.assessment_plan_pages import *
from .ui_parts.teacher_evaluation_pages import *


router = APIRouter()
router.include_router(_auth.router)
router.include_router(_dashboard.router)
router.include_router(_classroom.router)
router.include_router(_assignment_pages.router)
router.include_router(_manage_pages.router)
router.include_router(_exam_pages.router)
router.include_router(_poll_pages.router)
router.include_router(_life_tip_pages.router)
router.include_router(_lesson_plan_pages.router)
router.include_router(_classroom_archive.router)
router.include_router(_assessment_plan_pages.router)
router.include_router(_teacher_evaluation_pages.router)
router.include_router(_design_system.router)


__all__ = [name for name in globals() if not name.startswith("__")]
