"""
REST API。所有業務規則與權限檢核都在 registration.services 內完成，
這裡只負責：取出 session 身分 → 呼叫服務 → 轉成 JSON。

身分一律使用 request.app_user（由 session 而來），不接受請求內容指定學號或教師編號。
"""

from django.conf import settings
from django.db.models import Prefetch, prefetch_related_objects
from django.middleware.csrf import get_token
from django.views.decorators.csrf import ensure_csrf_cookie

from .. import services
from ..models import AppUser, CourseSchedule, EnrollmentStatus, Role
from ..services.enrollment import credit_limit_for
from .decorators import api, error_response
from .middleware import SESSION_KEY
from .serializers import course_to_dict, enrollment_to_dict, user_to_dict


def _term_dict():
    t = services.current_term()
    return {'academic_year': t.academic_year, 'year': t.year, 'semester': t.semester}


def _prefetch_course_schedules(enrollments):
    prefetch_related_objects(
        enrollments, Prefetch('course__schedules', queryset=CourseSchedule.objects.order_by('day_period'))
    )
    return enrollments


# ----------------------------------------------------------------- auth

@ensure_csrf_cookie
@api(methods=['GET'], login_required=False)
def csrf(request, body):
    """GET /api/auth/csrf — 設定 csrftoken cookie；前端之後以 X-CSRFToken 標頭送回。"""
    return {'ok': True, 'csrfToken': get_token(request)}


@api(methods=['POST'], login_required=False)
def login(request, body):
    """
    POST /api/auth/login  {"email": "...", "password": "<user_id>"}
    成功：寫入 session，並以輸入的 email 覆寫 users.email。
    """
    user = services.authenticate(body.get('password'), body.get('email'))
    request.session.cycle_key()  # 防止 session fixation
    request.session[SESSION_KEY] = user.user_id
    return {'ok': True, 'user': user_to_dict(user), 'term': _term_dict()}


@api(methods=['POST'], login_required=False)
def logout(request, body):
    """POST /api/auth/logout"""
    request.session.flush()
    return {'ok': True}


@api(methods=['GET'], login_required=False)
def me(request, body):
    """GET /api/auth/me — 未登入回傳 user=null（不視為錯誤，供前端重新整理時判斷）。"""
    user = request.app_user
    return {'ok': True, 'user': user_to_dict(user) if user else None, 'term': _term_dict()}


@api(methods=['GET'], login_required=False)
def demo_accounts(request, body):
    """GET /api/auth/demo-accounts — 僅 DEBUG 開放；不含 email，前端只把 user_id 填入密碼欄。"""
    if not settings.DEBUG:
        return error_response('NOT_FOUND', '找不到此頁面。', 'Not found.', 404)
    users = AppUser.objects.order_by('role', 'user_id')
    return {
        'ok': True,
        'accounts': [
            {'user_id': u.user_id, 'name': u.name, 'role': u.role, 'department': u.department}
            for u in users
        ],
    }


# ----------------------------------------------------------------- 共用查詢

@api(methods=['GET'])
def term(request, body):
    """GET /api/term"""
    return {'ok': True, 'term': _term_dict()}


@api(methods=['GET'])
def courses(request, body):
    """
    GET /api/courses?department=&keyword=
    本學期課程，含上課時段、已選人數；學生登入時另附 is_enrolled。
    """
    found = services.search_courses(
        department=request.GET.get('department') or None,
        keyword=request.GET.get('keyword') or None,
    )
    enrolled_ids = set()
    if request.app_user.role == Role.STUDENT:
        enrolled_ids = {e.course_id for e in services.get_my_enrollments(request.app_user)}
    return {
        'ok': True,
        'term': _term_dict(),
        'courses': [course_to_dict(c, {'is_enrolled': c.id in enrolled_ids}) for c in found],
    }


# ----------------------------------------------------------------- 學生

@api(methods=['GET', 'POST'])
def student_enrollments(request, body):
    """
    GET  /api/student/enrollments            本學期已選課程（含時段，可用於課表）
    GET  /api/student/enrollments?history=1  所有選課紀錄（成績查詢）
    POST /api/student/enrollments {"course_id": 1}  加選
    """
    actor = request.app_user
    if request.method == 'POST':
        result = services.enroll(actor, body.get('course_id'))
        return result.to_dict(), 201

    history = request.GET.get('history') in ('1', 'true')
    rows = _prefetch_course_schedules(services.get_my_enrollments(actor, include_history=history))
    term_info = _term_dict()
    credits = sum(
        e.course.credits for e in rows
        if e.academic_year == term_info['academic_year'] and e.enrollment_status == EnrollmentStatus.ENROLLED
    )
    return {
        'ok': True,
        'term': term_info,
        'total_credits': credits,
        'credit_limit': credit_limit_for(actor),
        'enrollments': [enrollment_to_dict(e) for e in rows],
    }


@api(methods=['DELETE'])
def student_drop(request, course_id, body):
    """DELETE /api/student/enrollments/<course_id>  退選"""
    return services.drop(request.app_user, course_id).to_dict()


# ----------------------------------------------------------------- 教師

@api(methods=['GET'])
def teacher_courses(request, body):
    """GET /api/teacher/courses  我授課的課程（含本學期修課人數）"""
    mine = services.list_my_courses(request.app_user)
    term_info = _term_dict()
    out = []
    for c in mine:
        _, roster = services.get_roster(request.app_user, c.id)
        out.append(course_to_dict(c, {
            'is_current_term': c.semester == str(term_info['semester']),
            'enrolled_count': len(roster),
        }))
    return {'ok': True, 'term': term_info, 'courses': out}


@api(methods=['GET'])
def teacher_roster(request, course_id, body):
    """GET /api/teacher/courses/<course_id>/roster?academic_year=115-1"""
    course, rows = services.get_roster(
        request.app_user, course_id, request.GET.get('academic_year') or None
    )
    return {
        'ok': True,
        'course': course_to_dict(course),
        'academic_year': request.GET.get('academic_year') or _term_dict()['academic_year'],
        'students': [enrollment_to_dict(e, with_course=False, with_student=True) for e in rows],
    }


@api(methods=['PUT'])
def teacher_score(request, enrollment_id, body):
    """PUT /api/teacher/enrollments/<enrollment_id>/score {"score": 88.5}（null 清除成績）"""
    if 'score' not in body:
        return error_response('MISSING_SCORE', '請提供成績。', 'Missing "score".', 400)
    e = services.set_score(request.app_user, enrollment_id, body['score'])
    return {
        'ok': True,
        'message': f'已更新 {e.student.name} 的成績。',
        'message_en': f'Score updated for {e.student.name}.',
        'enrollment': enrollment_to_dict(e, with_course=False, with_student=True),
    }


# ----------------------------------------------------------------- 聊天機器人（LangGraph Agent）

AGENT_MAX_MESSAGE_LENGTH = 1000


@api(methods=['POST'])
def agent_chat(request, body):
    """
    POST /api/agent/chat {"message": "Enroll me in Calculus (I)"}
    回傳 {"reply": "...", "actions": [...], "pending": bool}
      actions：本次實際執行的寫入動作（前端據此重新整理選課資料）
      pending：是否正在等待使用者回覆 yes / no
    身分取自 session，並綁定到 Agent 工具上。
    """
    from ..agent.graph import AgentUnavailable, run_agent

    message = str(body.get('message') or '').strip()
    if not message:
        return error_response('EMPTY_MESSAGE', '請輸入訊息。', 'Please type a message.', 400)
    if len(message) > AGENT_MAX_MESSAGE_LENGTH:
        return error_response('MESSAGE_TOO_LONG', '訊息過長。', 'Message is too long.', 400)

    if not request.session.session_key:
        request.session.save()
    try:
        result = run_agent(request.app_user, message, request.session.session_key)
    except AgentUnavailable:
        return error_response(
            'AGENT_UNAVAILABLE',
            '選課助理目前無法使用（請確認 Ollama 是否已啟動）。',
            'The assistant is unavailable right now (is Ollama running?).',
            503,
        )
    return {'ok': True, **result}


@api(methods=['POST'])
def agent_reset(request, body):
    """POST /api/agent/reset — 清除目前對話與待確認動作。"""
    from ..agent.graph import reset_conversation

    if request.session.session_key:
        reset_conversation(request.app_user, request.session.session_key)
    return {'ok': True}
