"""
LangGraph Agent 的工具。

設計原則
--------
1. 工具只呼叫 registration.services（與網頁 API 共用），模型無法產生或執行任何 SQL。
2. 每個工具都綁定「目前登入者 actor」（來自 session）。模型只能決定做什麼、對哪門課，
   不能決定以誰的身分執行。
3. 依角色提供不同工具集：學生拿不到教師工具，反之亦然；服務層仍會再做一次 RBAC。
4. 工具分兩類：
   - read：直接執行，結果由程式排版成文字（不讓 3B 模型改寫數字或名單）。
   - write（加選／退選／登錄成績）：prepare() 只解析目標並產生確認問題，
     使用者回覆 yes 後才由 execute() 呼叫服務層寫入（寄信也在服務層、交易提交後）。

每個工具的輸入／輸出／權限／失敗處理寫在下方 TOOL_SPECS 的 description 與各函式 docstring。
失敗一律以 ServiceError.message_en 的英文訊息回覆使用者。
"""

import re
from dataclasses import dataclass, field
from typing import Callable

from .. import services
from ..models import AppUser, Course, Role
from ..services.catalog import resolve_course
from ..services.enrollment import credit_limit_for
from ..services.errors import InvalidInput, NotFound, RuleViolation
from ..services.grading import _parse_score

DAY_NAMES = {'M': 'Mon', 'T': 'Tue', 'W': 'Wed', 'R': 'Thu', 'F': 'Fri', 'S': 'Sat', 'U': 'Sun'}
MAX_LIST = 15


# ------------------------------------------------------------------ 排版

def fmt_schedule(course) -> str:
    """[W8, W9, W10, R6] → 'Wed 8,9,10; Thu 6 (room IB-409-2)'"""
    by_day: dict[str, list[str]] = {}
    rooms = set()
    for s in course.schedules.all():
        by_day.setdefault(s.day_period[0], []).append(s.day_period[1:])
        if s.classroom:
            rooms.add(s.classroom)
    if not by_day:
        return 'time TBA'
    order = 'MTWRFSU'
    parts = [
        f'{DAY_NAMES.get(d, d)} {",".join(sorted(p, key=lambda x: int(x) if x.isdigit() else 99))}'
        for d, p in sorted(by_day.items(), key=lambda kv: order.find(kv[0]))
    ]
    room = f' (room {", ".join(sorted(rooms))})' if rooms else ''
    return '; '.join(parts) + room


def fmt_course_line(c, with_seats=True) -> str:
    seats = ''
    if with_seats and hasattr(c, 'enrolled_count'):
        seats = f', {c.enrolled_count}/{c.enrollment_cap} enrolled'
    level = 'graduate' if c.course_level == 'Graduate' else 'undergraduate'
    return (f'- {c.course_code} {c.course_name}: {c.credits} credits, {level}, '
            f'{fmt_schedule(c)}, taught by {c.instructor.name}{seats}')


def email_note(mail) -> str:
    if mail.status == 'sent':
        return f' A confirmation email was sent to {mail.recipient}.'
    if mail.status == 'logged':
        return ' (Test mode: the confirmation email was logged, not sent.)'
    if mail.status == 'skipped':
        return ' No email address is on file, so no confirmation email was sent.'
    if mail.status == 'failed':
        return f' However, the confirmation email could not be sent ({mail.error}).'
    return ''


# ------------------------------------------------------------------ 工具定義

@dataclass
class Pending:
    """等待使用者確認的寫入動作（存在 LangGraph state 中）。"""
    tool: str
    question: str
    params: dict = field(default_factory=dict)

    def to_dict(self):
        return {'tool': self.tool, 'question': self.question, 'params': self.params}


@dataclass
class ToolSpec:
    name: str
    description: str
    parameters: dict                      # JSON Schema（給模型看）
    roles: tuple[str, ...]
    kind: str                             # 'read' | 'write'
    run: Callable | None = None           # read：run(actor, **args) -> str 或 (str, 前端動作)
    prepare: Callable | None = None       # write：prepare(actor, **args) -> Pending
    execute: Callable | None = None       # write：execute(actor, params) -> (reply, action)
    grounded: tuple[str, ...] = ()        # 這些參數值必須出現在使用者訊息中（防止模型自行編造）

    @property
    def required(self):
        return self.parameters.get('required', [])

    def as_llm_tool(self):
        return {
            'type': 'function',
            'function': {'name': self.name, 'description': self.description, 'parameters': self.parameters},
        }


def _obj(props: dict, required: list[str]):
    return {'type': 'object', 'properties': props, 'required': required}


# ---------- 學生：查詢

# 泛指用語：模型常把整句（例如 "available this term"）當成關鍵字，這些字不作為搜尋條件
GENERIC_WORDS = {
    'course', 'courses', 'class', 'classes', 'subject', 'subjects', 'program', 'programs',
    'any', 'some', 'the', 'a', 'an', 'all', 'every', 'about', 'on', 'in', 'for', 'of', 'to', 'me', 'i', 'can',
    'available', 'offered', 'offer', 'open', 'opened', 'this', 'current', 'currently', 'now', 'term',
    'semester', 'there', 'are', 'is', 'what', 'which', 'list', 'show', 'take', 'other', 'more',
}


def _known_department(text):
    """模型常把主題誤填為系所；只接受實際存在的系所（可部分符合），否則忽略。"""
    if not text:
        return None
    t = text.strip().lower()
    depts = Course.objects.values_list('offering_department', flat=True).distinct()
    matches = [d for d in depts if t == d.lower() or (len(t) >= 4 and t in d.lower())]
    return matches[0] if len(matches) == 1 else None


def resolve_search_filters(keyword='', department=''):
    """
    把模型給的參數整理成網頁「選課」頁可直接套用的查詢條件（系所下拉選單＋課程名稱欄）。
    容錯：系所不存在則忽略；去除 courses/classes 等通用字；關鍵字若是系所名稱則改用系所篩選；
          多字關鍵字查不到時，改用第一個查得到的單字（確保網頁用同一條件能查出同樣結果）。
    輸出：(department 或 '', keyword 或 '', 課程清單)
    """
    dept = _known_department(department)
    words = [w for w in re.split(r'\s+', str(keyword or '').strip()) if w and w.lower() not in GENERIC_WORDS]
    kw = ' '.join(words)
    if kw and not dept and _known_department(kw):
        dept, kw = _known_department(kw), ''

    found = services.search_courses(department=dept, keyword=kw or None)
    if not found and len(words) > 1:
        for w in words:
            found = services.search_courses(department=dept, keyword=w)
            if found:
                kw = w
                break
    return dept or '', kw, found


def _search_courses(actor, keyword='', department=''):
    """
    輸入：關鍵字／系所（皆可省略）。
    輸出：(簡短回覆, search 動作)。課程清單不寫在對話中，而是由前端依 search 動作
          在「選課」頁套用相同的系所／關鍵字並查詢，列在網頁上。
    權限：已登入者（工具僅提供給學生）。
    """
    dept, kw, found = resolve_search_filters(keyword, department)
    term = services.current_term()
    scope = ', '.join(x for x in (dept, f'"{kw}"' if kw else '') if x) or 'all departments'
    action = {'type': 'search', 'ok': True, 'department': dept, 'keyword': kw, 'count': len(found)}
    if not found:
        return f'No courses matching {scope} are offered in {term}.', action
    noun = 'course' if len(found) == 1 else 'courses'
    return f"I've listed {len(found)} {noun} ({scope}) on the course page.", action


def _my_courses(actor):
    """輸出：學生本學期已選課程、時段與總學分。權限：學生本人。"""
    rows = services.get_my_enrollments(actor)
    limit = credit_limit_for(actor)
    term = services.current_term()
    if not rows:
        return f'You are not enrolled in any course for {term} yet (0/{limit} credits).'
    total = sum(e.course.credits for e in rows)
    lines = [fmt_course_line(e.course, with_seats=False) for e in rows]
    return f'Your courses for {term} ({total}/{limit} credits):\n' + '\n'.join(lines)


def _my_grades(actor):
    """輸出：學生所有學期的成績紀錄。權限：學生本人。"""
    rows = services.get_my_enrollments(actor, include_history=True)
    if not rows:
        return 'You have no enrollment records yet.'
    lines = [
        f'- {e.academic_year} {e.course.course_code} {e.course.course_name}: '
        f'{"not graded yet" if e.score is None else e.score} ({e.enrollment_status})'
        for e in rows
    ]
    return 'Your grades:\n' + '\n'.join(lines)


# ---------- 學生：加選／退選（需確認）

def _write_action(kind, r):
    """回傳給前端的動作：附上中文結果訊息與寄信狀態，讓網頁彈出與按鈕加退選相同的通知。"""
    return {'type': kind, 'course_id': r.course.id, 'message': r.message, 'email': r.email.to_dict()}


def _prepare_enroll(actor, course):
    """解析課程（限本學期開課），產生確認問題。失敗：COURSE_NOT_FOUND / COURSE_AMBIGUOUS。"""
    c = resolve_course(course, services.search_courses())
    q = (f'Do you want me to enroll you in {c.course_code} {c.course_name} '
         f'({c.credits} credits, {fmt_schedule(c)})? Please reply "yes" or "no".')
    return Pending('enroll_course', q, {'course_id': c.id})


def _execute_enroll(actor, params):
    r = services.enroll(actor, params['course_id'])
    return r.message_en + email_note(r.email), _write_action('enroll', r)


def _prepare_drop(actor, course):
    """解析課程（限本人本學期已選課程），產生確認問題。"""
    mine = [e.course for e in services.get_my_enrollments(actor)]
    if not mine:
        raise NotFound('NOT_ENROLLED', '您本學期尚未選課。', 'You are not enrolled in any course this term.')
    try:
        c = resolve_course(course, mine)
    except NotFound:
        raise NotFound(
            'NOT_ENROLLED',
            f'您本學期沒有選修符合「{course}」的課程。',
            f'You are not enrolled in a course matching "{course}" this term.',
        )
    q = f'Do you want me to drop {c.course_code} {c.course_name}? Please reply "yes" or "no".'
    return Pending('drop_course', q, {'course_id': c.id})


def _execute_drop(actor, params):
    r = services.drop(actor, params['course_id'])
    return r.message_en + email_note(r.email), _write_action('drop', r)


# ---------- 教師

def _teaching_courses(actor):
    """
    輸出：(回覆, 前端動作)。網頁在教師頁列出所有授課課程（含非本學期），Agent 只回覆「已列出」。
    權限：教師本人。
    """
    courses = services.list_my_courses(actor)
    if not courses:
        return 'You are not assigned to any course.'
    term = services.current_term()
    current = sum(1 for c in courses if c.semester == term.course_semester)
    noun = 'course' if len(courses) == 1 else 'courses'
    reply = f"I've listed your {len(courses)} {noun} on the page ({current} offered in {term})."
    return reply, {'type': 'teacher_courses', 'ok': True, 'show_all_terms': True}


def _roster(actor, course):
    """
    輸入：課程。輸出：(回覆, 前端動作)。網頁直接開啟該課程的修課名單（等同點選課程卡片），
    Agent 只回覆「已開啟」與人數。權限：該課程授課教師。
    """
    c = resolve_course(course, services.list_my_courses(actor))
    _, rows = services.get_roster(actor, c.id)
    term = services.current_term()
    action = {'type': 'roster', 'ok': True, 'course_id': c.id,
              'show_all_terms': c.semester != term.course_semester}
    noun = 'student' if len(rows) == 1 else 'students'
    return (f"I've opened the roster of {c.course_code} {c.course_name} on the page "
            f'({len(rows)} {noun} enrolled in {term}).'), action


def _prepare_score(actor, course, student_id, score):
    """解析課程、學生（學號或姓名）與分數，產生確認問題。權限：該課程授課教師。"""
    c = resolve_course(course, services.list_my_courses(actor))
    value = _parse_score(score)
    if value is None:
        raise InvalidInput('INVALID_SCORE', '請提供成績。', 'Please tell me the score (0-100).')
    _, rows = services.get_roster(actor, c.id)
    key = str(student_id).strip().lower()
    matches = [e for e in rows if e.student.user_id.lower() == key] or \
              [e for e in rows if key and key in e.student.name.lower()]
    if not matches:
        raise NotFound(
            'ENROLLMENT_NOT_FOUND',
            f'「{c.course_name}」名單中找不到 {student_id}。',
            f'I could not find student "{student_id}" in the roster of {c.course_code} {c.course_name}.',
        )
    if len(matches) > 1:
        names = ', '.join(f'{e.student.user_id} {e.student.name}' for e in matches)
        raise RuleViolation(
            'STUDENT_AMBIGUOUS', f'符合的學生不只一位：{names}',
            f'More than one student matches "{student_id}": {names}. Please use the student ID.',
        )
    e = matches[0]
    q = (f'Do you want me to set the score of {e.student.user_id} {e.student.name} in '
         f'{c.course_code} {c.course_name} to {value}? Please reply "yes" or "no".')
    return Pending('set_student_score', q, {'enrollment_id': e.id, 'score': str(value)})


def _execute_score(actor, params):
    e = services.set_score(actor, params['enrollment_id'], params['score'])
    return (f'Score updated: {e.student.user_id} {e.student.name} now has {e.score} '
            f'in {e.course.course_code} {e.course.course_name}.'), {'type': 'score', 'enrollment_id': e.id}


TOOL_SPECS = [
    # --- student ---
    ToolSpec(
        'search_courses',
        'Search the courses offered this term by keyword (course name or code) and/or department.',
        _obj({'keyword': {'type': 'string', 'description': 'Part of the course name or code, e.g. "database"'},
              'department': {'type': 'string', 'description': 'Offering department, optional'}}, []),
        (Role.STUDENT,), 'read', run=_search_courses,
    ),
    ToolSpec(
        'list_my_courses',
        "List the courses the student is enrolled in this term, with schedule and total credits.",
        _obj({}, []), (Role.STUDENT,), 'read', run=_my_courses,
    ),
    ToolSpec(
        'get_my_grades',
        "Show the student's grades for all terms.",
        _obj({}, []), (Role.STUDENT,), 'read', run=_my_grades,
    ),
    ToolSpec(
        'enroll_course',
        'Enroll the student in a course. Only use when the user explicitly asks to enroll/add/take a course.',
        _obj({'course': {'type': 'string', 'description': 'Course code or course name'}}, ['course']),
        (Role.STUDENT,), 'write', prepare=_prepare_enroll, execute=_execute_enroll,
    ),
    ToolSpec(
        'drop_course',
        'Drop a course the student is enrolled in. Only use when the user explicitly asks to drop/withdraw.',
        _obj({'course': {'type': 'string', 'description': 'Course code or course name'}}, ['course']),
        (Role.STUDENT,), 'write', prepare=_prepare_drop, execute=_execute_drop,
    ),
    # --- teacher ---
    ToolSpec(
        'list_teaching_courses',
        'List the courses the teacher teaches, with the number of enrolled students.',
        _obj({}, []), (Role.TEACHER,), 'read', run=_teaching_courses,
    ),
    ToolSpec(
        'get_course_roster',
        'Show the list of students enrolled in one of the teacher\'s courses, with their scores.',
        _obj({'course': {'type': 'string', 'description': 'Course code or course name'}}, ['course']),
        (Role.TEACHER,), 'read', run=_roster,
    ),
    ToolSpec(
        'set_student_score',
        "Assign or update a student's score (0-100) in one of the teacher's courses.",
        _obj({'course': {'type': 'string', 'description': 'Course code or course name'},
              'student_id': {'type': 'string', 'description': 'Student ID (or name)'},
              'score': {'type': 'number', 'description': 'Score between 0 and 100'}},
             ['course', 'student_id', 'score']),
        (Role.TEACHER,), 'write', prepare=_prepare_score, execute=_execute_score,
        grounded=('student_id', 'score'),
    ),
]


def tools_for(actor: AppUser) -> dict[str, ToolSpec]:
    """依角色回傳可用工具（RBAC 第一層；服務層為第二層）。"""
    return {t.name: t for t in TOOL_SPECS if actor.role in t.roles}


def is_grounded(value, user_text: str) -> bool:
    """參數值是否真的出現在使用者訊息中（數字以數值比較，文字不分大小寫）。"""
    text = user_text.lower()
    try:
        num = float(value)
        return any(abs(float(n) - num) < 1e-9 for n in re.findall(r'\d+(?:\.\d+)?', text))
    except (TypeError, ValueError):
        v = str(value).strip().lower()
        return bool(v) and v in text


def _norm(s: str) -> str:
    return re.sub(r'[^a-z0-9]+', ' ', str(s).lower()).strip()


def course_is_grounded(value, user_text: str) -> bool:
    """模型給的課程參數是否出自使用者原話（忽略大小寫與標點）。"""
    v = _norm(value)
    return bool(v) and v in _norm(user_text)


def mentioned_course(user_text: str) -> str | None:
    """
    從使用者原話中找出提到的課程（課號優先，其次為最長的完整課名）。
    用於模型填錯課程參數時（例如從先前的搜尋結果挑了別的課號）以使用者原話為準。
    """
    text = _norm(user_text)
    if not text:
        return None
    padded = f' {text} '
    rows = list(Course.objects.values_list('course_code', 'course_name'))
    codes = [code for code, _ in rows if f' {code.lower()} ' in padded]
    if len(set(codes)) == 1:
        return codes[0]
    names = sorted({name for _, name in rows if f' {_norm(name)} ' in padded}, key=len, reverse=True)
    return names[0] if names else None


def loose_course_match(user_text: str, actor: AppUser, enrolled_only: bool) -> str | None:
    """
    寬鬆比對：去掉課名括號後綴（例如 "statistics" → "Statistics (I)"），只在唯一命中時採用。
    教師：在自己授課的課程中找。
    學生：enrolled_only=True 只在本學期已選課程中找（退選用）；否則在本學期開課中找（加選用）。
    """
    padded = f' {_norm(user_text)} '
    if actor.role == Role.TEACHER:
        names = [c.course_name for c in services.list_my_courses(actor)]
    elif enrolled_only:
        names = [e.course.course_name for e in services.get_my_enrollments(actor)]
    else:
        names = list(Course.objects.filter(semester=services.current_term().course_semester)
                     .values_list('course_name', flat=True))
    hits = set()
    for name in names:
        core = _norm(re.sub(r'\([^)]*\)', ' ', name))
        if core and f' {core} ' in padded:
            hits.add(name)
    return hits.pop() if len(hits) == 1 else None
