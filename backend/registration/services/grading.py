"""
教師功能：修課名單與成績（網頁 API 與 LangGraph Agent 共用）。

get_roster(actor, course_id, academic_year=None)
  輸入：actor（教師）、course_id、可選 academic_year（預設本學期）
  輸出：(course, [Enrollment])，不含已退選者
  權限：actor 必須是該課程的授課教師
  失敗：COURSE_NOT_FOUND、FORBIDDEN_NOT_TEACHER、FORBIDDEN_NOT_INSTRUCTOR

set_score(actor, enrollment_id, score) / set_score_for_student(actor, course_id, student_id, score)
  輸入：分數 0–100（最多兩位小數），None 表示清除成績
  輸出：更新後的 Enrollment
  權限：actor 必須是該課程的授課教師（學生一律拒絕）
  失敗：ENROLLMENT_NOT_FOUND、CANNOT_GRADE_DROPPED、INVALID_SCORE、權限錯誤
"""

from decimal import Decimal, InvalidOperation

from django.db import transaction

from ..models import AppUser, Course, Enrollment, EnrollmentStatus
from .errors import InvalidInput, NotFound, RuleViolation
from .ids import parse_id
from .permissions import require_instructor_of, require_teacher
from .term import current_term


def _get_course(course_id) -> Course:
    try:
        return Course.objects.get(pk=parse_id(course_id))
    except Course.DoesNotExist:
        raise NotFound('COURSE_NOT_FOUND', '找不到該門課程。', 'Course not found.', {'course_id': course_id})


def list_my_courses(actor: AppUser):
    """教師查詢自己授課的課程。"""
    require_teacher(actor)
    return list(Course.objects.filter(instructor_id=actor.user_id).order_by('semester', 'course_code'))


def get_roster(actor: AppUser, course_id, academic_year: str | None = None):
    require_teacher(actor)
    course = _get_course(course_id)
    require_instructor_of(actor, course)
    year = academic_year or current_term().academic_year
    enrollments = list(
        Enrollment.objects
        .filter(course=course, academic_year=year)
        .exclude(enrollment_status=EnrollmentStatus.DROPPED)
        .select_related('student')
        .order_by('student_id')
    )
    return course, enrollments


def _parse_score(score) -> Decimal | None:
    if score is None or score == '':
        return None
    invalid = InvalidInput(
        'INVALID_SCORE',
        '成績必須是 0 到 100 之間的數字（最多兩位小數）。',
        'Score must be a number between 0 and 100 (up to 2 decimal places).',
        {'score': str(score)},
    )
    if isinstance(score, bool):
        raise invalid
    try:
        value = Decimal(str(score).strip())
    except InvalidOperation:
        raise invalid
    if not value.is_finite() or value < 0 or value > 100 or value != value.quantize(Decimal('0.01')):
        raise invalid
    return value.quantize(Decimal('0.01'))


def set_score(actor: AppUser, enrollment_id, score) -> Enrollment:
    require_teacher(actor)
    value = _parse_score(score)

    with transaction.atomic():
        try:
            enrollment = (
                Enrollment.objects.select_for_update()
                .select_related('course', 'student')
                .get(pk=parse_id(enrollment_id))
            )
        except Enrollment.DoesNotExist:
            raise NotFound(
                'ENROLLMENT_NOT_FOUND', '找不到該筆選課紀錄。', 'Enrollment record not found.',
                {'enrollment_id': enrollment_id},
            )
        require_instructor_of(actor, enrollment.course)

        if enrollment.enrollment_status == EnrollmentStatus.DROPPED:
            raise RuleViolation(
                'CANNOT_GRADE_DROPPED',
                f'無法登錄成績：{enrollment.student.name} 已退選此課程。',
                f'Cannot grade: {enrollment.student.name} has dropped this course.',
            )

        enrollment.score = value
        enrollment.save(update_fields=['score'])
    return enrollment


def set_score_for_student(actor: AppUser, course_id, student_id: str, score, academic_year: str | None = None) -> Enrollment:
    """以「課程＋學號」指定成績（Agent 較常用這種說法）。"""
    require_teacher(actor)
    course = _get_course(course_id)
    require_instructor_of(actor, course)
    year = academic_year or current_term().academic_year
    enrollment = Enrollment.objects.filter(
        course=course, student_id=(student_id or '').strip(), academic_year=year
    ).first()
    if enrollment is None:
        raise NotFound(
            'ENROLLMENT_NOT_FOUND',
            f'找不到學號 {student_id} 在 {year} 學期修習「{course.course_name}」的紀錄。',
            f'No enrollment found for student {student_id} in "{course.course_name}" ({year}).',
        )
    return set_score(actor, enrollment.id, score)
