"""
模型 → JSON。欄位名稱沿用前端 mockData 的命名，方便前端切換到真實 API。
"""

from ..models import AppUser, Course, Enrollment


def user_to_dict(u: AppUser) -> dict:
    return {
        'user_id': u.user_id,
        'name': u.name,
        'department': u.department,
        'grade': u.grade,
        'max_credits': u.max_credits,
        'role': u.role,
        'email': u.email,
    }


_DAY_ORDER = {d: i for i, d in enumerate('MTWRFSU')}


def _period_sort_key(day_period: str):
    """'W10' → (2, 10)：依星期（M T W R F）再依節次數字排序，避免字串排序把 W10 排在 W8 前。"""
    day, num = day_period[:1].upper(), day_period[1:]
    return (_DAY_ORDER.get(day, 99), int(num) if num.isdigit() else 99, day_period)


def schedules_of(course: Course) -> list[dict]:
    rows = sorted(course.schedules.all(), key=lambda s: _period_sort_key(s.day_period))
    return [{'day_period': s.day_period, 'classroom': s.classroom} for s in rows]


def course_to_dict(c: Course, extra: dict | None = None) -> dict:
    data = {
        'id': c.id,
        'course_code': c.course_code,
        'course_name': c.course_name,
        'course_type': c.course_type,
        'credits': c.credits,
        'instructor_id': c.instructor_id,
        'instructor_name': c.instructor.name if c.instructor_id else None,
        'enrollment_cap': c.enrollment_cap,
        'course_level': c.course_level,
        'offering_department': c.offering_department,
        'semester': c.semester,
        'notes': c.notes,
        'outline': c.outline,
        'open_to_non_majors': c.open_to_non_majors,
        'schedules': schedules_of(c),
    }
    if hasattr(c, 'enrolled_count'):
        data['enrolled_count'] = c.enrolled_count
    if extra:
        data.update(extra)
    return data


def enrollment_to_dict(e: Enrollment, with_course=True, with_student=False) -> dict:
    data = {
        'id': e.id,
        'student_id': e.student_id,
        'course_id': e.course_id,
        'academic_year': e.academic_year,
        'enrollment_status': e.enrollment_status,
        'score': float(e.score) if e.score is not None else None,
    }
    if with_course:
        data['course'] = course_to_dict(e.course)
    if with_student:
        data['student'] = {
            'user_id': e.student.user_id,
            'name': e.student.name,
            'department': e.student.department,
            'grade': e.student.grade,
        }
    return data
