"""
學生加選 / 退選（網頁 API 與 LangGraph Agent 共用）。

enroll(actor, course_id) / drop(actor, course_id)
  輸入：actor（目前登入者，必須由 session 取得，不可由使用者輸入指定）、course_id
  輸出：ActionResult（成功時），含 enrollment_id、目前學分、寄信結果
  規則：本學期課程、外系限制、大學部（B 開頭）不可選研究所課程、不可重複、
        18 學分上限、不可衝堂、名額未滿；退選直接刪除紀錄（模擬加退選期間）
  權限：actor 必須是學生，且只能操作自己的選課
  失敗處理：拋出 ServiceError 子類別（code / 中文 message / 英文 message_en），
            資料庫交易整個回滾；寄信在交易提交後才執行，失敗只反映在 email 欄位。

併發控制（CLAUDE.md 第 5 點）：
  交易內依固定順序加列鎖：先 users(該學生) 再 courses(該課程)，都用 SELECT ... FOR UPDATE。
  - 鎖學生列：同一學生同時送出多筆加選時會排隊，學分與衝堂檢核不會被繞過。
  - 鎖課程列：多名學生同時加選同一門課時會排隊，名額計算不會超收。
  - 固定加鎖順序避免死結；UNIQUE (student_id, course_id, academic_year) 作為最後防線。
"""

from dataclasses import dataclass, field

from django.db import IntegrityError, transaction

from ..models import AppUser, Course, CourseLevel, CourseSchedule, Enrollment, EnrollmentStatus
from .errors import NotFound, RuleViolation
from .ids import parse_id
from .notifications import MailResult, send_enrollment_confirmation
from .permissions import require_student
from .term import Term, current_term

SEMESTER_CREDIT_LIMIT = 18


@dataclass
class ActionResult:
    action: str                 # 'enroll' | 'drop'
    enrollment_id: int          # 退選後該筆已刪除，此為刪除前的 id
    student_id: str
    course: Course
    academic_year: str
    total_credits: int
    credit_limit: int
    email: MailResult = field(default_factory=lambda: MailResult('skipped'))

    @property
    def message(self):
        verb = '加選' if self.action == 'enroll' else '退選'
        return f'{verb}成功：「{self.course.course_name}」。目前 {self.total_credits}/{self.credit_limit} 學分。'

    @property
    def message_en(self):
        verb = 'Enrolled in' if self.action == 'enroll' else 'Dropped'
        return (f'{verb} "{self.course.course_name}". '
                f'Current load: {self.total_credits}/{self.credit_limit} credits.')

    def to_dict(self):
        return {
            'ok': True,
            'action': self.action,
            'message': self.message,
            'message_en': self.message_en,
            'enrollment_id': self.enrollment_id,
            'course_id': self.course.id,
            'academic_year': self.academic_year,
            'total_credits': self.total_credits,
            'credit_limit': self.credit_limit,
            'email': self.email.to_dict(),
        }


# ---------------------------------------------------------------- helpers

def is_undergraduate(student: AppUser) -> bool:
    """學號 B 開頭為大學部；M（碩士）、D（博士）不受研究所課程限制。"""
    return student.user_id.upper().startswith('B')


def credit_limit_for(student: AppUser) -> int:
    """個人上限（max_credits）不得超過全校規定的 18 學分。"""
    personal = student.max_credits or SEMESTER_CREDIT_LIMIT
    return min(personal, SEMESTER_CREDIT_LIMIT)


def _active_enrollments(student_id: str, term: Term):
    return Enrollment.objects.filter(
        student_id=student_id,
        academic_year=term.academic_year,
        enrollment_status=EnrollmentStatus.ENROLLED,
    )


def _current_credits(student_id: str, term: Term) -> int:
    return sum(e.course.credits for e in _active_enrollments(student_id, term).select_related('course'))


def _find_time_conflicts(student_id: str, term: Term, course: Course) -> list[dict]:
    target_periods = set(
        CourseSchedule.objects.filter(course=course).values_list('day_period', flat=True)
    )
    if not target_periods:
        return []
    enrolled_course_ids = _active_enrollments(student_id, term).values_list('course_id', flat=True)
    clashes = (
        CourseSchedule.objects
        .filter(course_id__in=enrolled_course_ids, day_period__in=target_periods)
        .exclude(course=course)
        .select_related('course')
        .order_by('course_id', 'day_period')
    )
    grouped: dict[int, dict] = {}
    for s in clashes:
        g = grouped.setdefault(s.course_id, {
            'course_id': s.course_id,
            'course_code': s.course.course_code,
            'course_name': s.course.course_name,
            'periods': [],
        })
        g['periods'].append(s.day_period)
    return list(grouped.values())


def _get_course_locked(course_id) -> Course:
    try:
        return Course.objects.select_for_update().get(pk=parse_id(course_id))
    except Course.DoesNotExist:
        raise NotFound(
            'COURSE_NOT_FOUND',
            '找不到該門課程。',
            'Course not found.',
            {'course_id': course_id},
        )


def _notify(result: ActionResult) -> ActionResult:
    result.email = send_enrollment_confirmation(
        result.student_id, result.course, result.action, result.academic_year
    )
    return result


# ---------------------------------------------------------------- enroll

def enroll(actor: AppUser, course_id) -> ActionResult:
    require_student(actor)
    term = current_term()

    try:
        with transaction.atomic():
            # 固定加鎖順序：學生 → 課程
            student = AppUser.objects.select_for_update().get(pk=actor.user_id)
            course = _get_course_locked(course_id)
            result = _enroll_locked(student, course, term)
    except IntegrityError:
        # 正常情況下列鎖已排除重複；此處為 UNIQUE 約束的最後防線
        raise RuleViolation(
            'ALREADY_ENROLLED',
            '加選失敗：您已加選此課程。',
            'Enrollment failed: you are already enrolled in this course.',
            {'course_id': course_id},
        )

    # 交易已提交，才寄信；寄信失敗不回滾
    return _notify(result)


def _enroll_locked(student: AppUser, course: Course, term: Term) -> ActionResult:
    name = course.course_name

    if course.semester != term.course_semester:
        raise RuleViolation(
            'NOT_CURRENT_SEMESTER',
            f'加選失敗：「{name}」不是本學期（{term}）開設的課程。',
            f'Enrollment failed: "{name}" is not offered in the current term ({term}).',
            {'course_semester': course.semester, 'current_term': str(term)},
        )

    if not course.open_to_non_majors and course.offering_department != student.department:
        raise RuleViolation(
            'NOT_OPEN_TO_NON_MAJORS',
            f'加選失敗：「{name}」不開放外系選修（開課系所：{course.offering_department}）。',
            f'Enrollment failed: "{name}" is restricted to {course.offering_department} students.',
            {'offering_department': course.offering_department},
        )

    if is_undergraduate(student) and course.course_level == CourseLevel.GRADUATE:
        raise RuleViolation(
            'GRADUATE_COURSE_RESTRICTED',
            f'加選失敗：「{name}」為研究所課程，大學部學生不可選修。',
            f'Enrollment failed: "{name}" is a graduate course and is not open to undergraduates.',
            {'course_level': course.course_level},
        )

    existing = Enrollment.objects.filter(
        student=student, course=course, academic_year=term.academic_year
    ).first()
    if existing and existing.enrollment_status == EnrollmentStatus.ENROLLED:
        raise RuleViolation(
            'ALREADY_ENROLLED',
            f'加選失敗：您已加選「{name}」。',
            f'Enrollment failed: you are already enrolled in "{name}".',
        )
    if existing and existing.enrollment_status == EnrollmentStatus.COMPLETED:
        raise RuleViolation(
            'ALREADY_COMPLETED',
            f'加選失敗：您本學期的「{name}」已結算成績。',
            f'Enrollment failed: "{name}" is already completed for this term.',
        )

    limit = credit_limit_for(student)
    current = _current_credits(student.user_id, term)
    if current + course.credits > limit:
        raise RuleViolation(
            'CREDIT_LIMIT_EXCEEDED',
            f'加選失敗：目前已選 {current} 學分，加上「{name}」{course.credits} 學分將超過上限 {limit} 學分。',
            f'Enrollment failed: you have {current} credits; adding "{name}" '
            f'({course.credits}) would exceed the {limit}-credit limit.',
            {'current_credits': current, 'course_credits': course.credits, 'limit': limit},
        )

    conflicts = _find_time_conflicts(student.user_id, term, course)
    if conflicts:
        desc = '、'.join(f'「{c["course_name"]}」({",".join(c["periods"])})' for c in conflicts)
        desc_en = ', '.join(f'"{c["course_name"]}" ({",".join(c["periods"])})' for c in conflicts)
        raise RuleViolation(
            'TIME_CONFLICT',
            f'加選失敗：「{name}」與已選課程衝堂：{desc}。',
            f'Enrollment failed: "{name}" conflicts with {desc_en}.',
            {'conflicts': conflicts},
        )

    enrolled_count = Enrollment.objects.filter(
        course=course,
        academic_year=term.academic_year,
        enrollment_status=EnrollmentStatus.ENROLLED,
    ).count()
    if enrolled_count >= course.enrollment_cap:
        raise RuleViolation(
            'COURSE_FULL',
            f'加選失敗：「{name}」名額已滿（{enrolled_count}/{course.enrollment_cap}）。',
            f'Enrollment failed: "{name}" is full ({enrolled_count}/{course.enrollment_cap}).',
            {'enrolled': enrolled_count, 'cap': course.enrollment_cap},
        )

    if existing:
        # 退選現在會直接刪除紀錄，正常不會走到這裡；
        # 保留此分支以相容狀態為 dropped 的舊資料（例如手動匯入）
        existing.enrollment_status = EnrollmentStatus.ENROLLED
        existing.score = None
        existing.save(update_fields=['enrollment_status', 'score'])
        enrollment = existing
    else:
        enrollment = Enrollment.objects.create(
            student=student,
            course=course,
            academic_year=term.academic_year,
            enrollment_status=EnrollmentStatus.ENROLLED,
        )

    return ActionResult(
        action='enroll',
        enrollment_id=enrollment.id,
        student_id=student.user_id,
        course=course,
        academic_year=term.academic_year,
        total_credits=current + course.credits,
        credit_limit=limit,
    )


# ---------------------------------------------------------------- drop

def drop(actor: AppUser, course_id) -> ActionResult:
    require_student(actor)
    term = current_term()

    with transaction.atomic():
        student = AppUser.objects.select_for_update().get(pk=actor.user_id)
        course = _get_course_locked(course_id)

        enrollment = (
            Enrollment.objects.select_for_update()
            .filter(
                student=student,
                course=course,
                academic_year=term.academic_year,
                enrollment_status=EnrollmentStatus.ENROLLED,
            )
            .first()
        )
        if enrollment is None:
            raise RuleViolation(
                'NOT_ENROLLED',
                f'退選失敗：您本學期尚未選修「{course.course_name}」。',
                f'Drop failed: you are not enrolled in "{course.course_name}" this term.',
            )

        # 目前模擬加退選期間：退選直接刪除該筆紀錄
        enrollment_id = enrollment.id
        enrollment.delete()

        result = ActionResult(
            action='drop',
            enrollment_id=enrollment_id,
            student_id=student.user_id,
            course=course,
            academic_year=term.academic_year,
            total_credits=_current_credits(student.user_id, term),
            credit_limit=credit_limit_for(student),
        )

    return _notify(result)


# ---------------------------------------------------------------- queries

def get_my_enrollments(actor: AppUser, academic_year: str | None = None, include_history: bool = False):
    """
    學生查詢自己的選課。
      預設：本學期、狀態為 enrolled。
      include_history=True：所有學期、所有狀態（成績查詢用）。
    權限：學生本人。
    """
    require_student(actor)
    qs = Enrollment.objects.filter(student_id=actor.user_id).select_related('course', 'course__instructor')
    if not include_history:
        qs = qs.filter(
            academic_year=academic_year or current_term().academic_year,
            enrollment_status=EnrollmentStatus.ENROLLED,
        )
    return list(qs.order_by('-academic_year', 'course__course_code'))
