"""
共用服務層：網頁 API 與 LangGraph Agent 工具都只能透過這裡讀寫選課資料，
以確保 18 學分上限、衝堂、名額、學期與 RBAC 檢核在兩條路徑一致。
"""

from .auth import authenticate
from .catalog import search_courses
from .enrollment import drop, enroll, get_my_enrollments
from .errors import InvalidInput, NotFound, PermissionDenied, RuleViolation, ServiceError
from .grading import get_roster, list_my_courses, set_score, set_score_for_student
from .term import Term, current_term

__all__ = [
    'authenticate', 'search_courses', 'enroll', 'drop', 'get_my_enrollments',
    'get_roster', 'list_my_courses', 'set_score', 'set_score_for_student',
    'current_term', 'Term',
    'ServiceError', 'PermissionDenied', 'NotFound', 'RuleViolation', 'InvalidInput',
]
