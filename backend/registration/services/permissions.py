"""
角色檢查。服務層每個需要身分的函式都在開頭呼叫這裡，
因此無論從網頁 API 或 Agent 工具進來，RBAC 都會生效。
"""

from ..models import AppUser, Role
from .errors import PermissionDenied


def require_student(actor: AppUser) -> None:
    if actor is None or actor.role != Role.STUDENT:
        raise PermissionDenied(
            'FORBIDDEN_NOT_STUDENT',
            '權限不足：只有學生可以執行加選或退選。',
            'Permission denied: only students can add or drop courses.',
        )


def require_teacher(actor: AppUser) -> None:
    if actor is None or actor.role != Role.TEACHER:
        raise PermissionDenied(
            'FORBIDDEN_NOT_TEACHER',
            '權限不足：只有教師可以查詢修課名單或登錄成績。',
            'Permission denied: only teachers can view rosters or assign grades.',
        )


def require_instructor_of(actor: AppUser, course) -> None:
    require_teacher(actor)
    if course.instructor_id != actor.user_id:
        raise PermissionDenied(
            'FORBIDDEN_NOT_INSTRUCTOR',
            f'權限不足：您不是「{course.course_name}」的授課教師。',
            f'Permission denied: you are not the instructor of "{course.course_name}".',
        )
