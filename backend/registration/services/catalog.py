"""
課程查詢（任何已登入者皆可使用，唯讀）。

search_courses(department=None, keyword=None, current_term_only=True)
  輸入：開課系所、課名或課號關鍵字
  輸出：[Course]（已預先載入 schedules 與 instructor），每筆附帶 enrolled_count
  權限：無特別限制（唯讀）
  失敗處理：無；查無資料回傳空串列
"""

import difflib
import re

from django.db.models import Count, Prefetch, Q

from ..models import Course, CourseSchedule, EnrollmentStatus
from .errors import NotFound, RuleViolation
from .term import current_term


def search_courses(department: str | None = None, keyword: str | None = None, current_term_only: bool = True):
    term = current_term()
    qs = Course.objects.select_related('instructor').prefetch_related(
        Prefetch('schedules', queryset=CourseSchedule.objects.order_by('day_period'))
    ).annotate(
        enrolled_count=Count(
            'enrollments',
            filter=Q(
                enrollments__academic_year=term.academic_year,
                enrollments__enrollment_status=EnrollmentStatus.ENROLLED,
            ),
        )
    )
    if current_term_only:
        qs = qs.filter(semester=term.course_semester)
    if department:
        qs = qs.filter(offering_department=department)
    if keyword:
        # 課號：開頭符合（ET → ET3804301）；課名：以字首符合（stat → Statistics，但 et 不會比到 Phonetics）
        kw = keyword.strip()
        word_start = r'(^|[^a-z0-9])' + re.escape(kw)
        qs = qs.filter(Q(course_code__istartswith=kw) | Q(course_name__iregex=word_start))
    return list(qs.order_by('offering_department', 'course_code'))


# ------------------------------------------------------------------ 名稱解析（Agent 用）

def resolve_course(query, candidates):
    """
    依使用者描述（課程 id、課號或課名，可部分符合）在 candidates 中找出課程。

    輸入：query（字串或數字）、candidates（Course 的 iterable，呼叫端依權限先篩選）
    輸出：唯一符合的 Course
    失敗處理：
      COURSE_NOT_FOUND   沒有符合者（detail.suggestions 為相近課名）
      COURSE_AMBIGUOUS   多筆符合（detail.matches 為候選清單，讓使用者指定）
    """
    courses = list(candidates)
    text = str(query or '').strip()
    if not text:
        raise NotFound('COURSE_NOT_FOUND', '請指定課程。', 'Please tell me which course.')

    def norm(s):
        return re.sub(r'[^a-z0-9]+', ' ', s.lower()).strip()

    q = norm(text)
    tiers = [
        [c for c in courses if text.isdigit() and c.id == int(text)],
        [c for c in courses if c.course_code.lower() == text.lower()],
        [c for c in courses if norm(c.course_name) == q],
        [c for c in courses if q and (q in norm(c.course_name) or q in c.course_code.lower())],
        [c for c in courses if q and all(w in norm(c.course_name).split() for w in q.split())],
    ]
    for matches in tiers:
        unique = list({c.id: c for c in matches}.values())
        if len(unique) == 1:
            return unique[0]
        if len(unique) > 1:
            listing = [{'id': c.id, 'course_code': c.course_code, 'course_name': c.course_name} for c in unique[:8]]
            names = '; '.join(f'{c["course_code"]} {c["course_name"]}' for c in listing)
            raise RuleViolation(
                'COURSE_AMBIGUOUS',
                f'符合「{text}」的課程不只一門：{names}',
                f'More than one course matches "{text}": {names}. Which one do you mean?',
                {'matches': listing},
            )

    names = {norm(c.course_name): c for c in courses}
    close = difflib.get_close_matches(q, list(names), n=3, cutoff=0.6)
    suggestions = [f'{names[n].course_code} {names[n].course_name}' for n in close]
    hint_en = f' Did you mean: {"; ".join(suggestions)}?' if suggestions else ''
    raise NotFound(
        'COURSE_NOT_FOUND',
        f'找不到符合「{text}」的課程。',
        f'I could not find a course matching "{text}".{hint_en}',
        {'suggestions': suggestions},
    )
