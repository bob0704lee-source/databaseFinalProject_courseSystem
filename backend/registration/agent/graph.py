"""
LangGraph 選課助理。

節點
----
  confirm  有待確認的寫入動作且使用者回覆 yes/no：執行或取消（不經過 LLM）
  agent    Llama 3.2 依對話選擇工具與參數（只綁定該角色可用的工具）
  guard    驗證工具呼叫：
             - 工具不存在、缺少必要參數、或關鍵參數不是使用者說的（grounding）→ direct
             - read 工具 → 執行，結果由程式排版後直接回覆
               （search_courses 只回覆「已列出課程」，並回傳 search 動作讓網頁列出課程）
             - write 工具 → prepare() 解析目標，回問 yes/no，存入 state.pending
  direct   不帶工具重新回答（閒聊、或請使用者補充資訊）

流程
----
  START ─┬─(pending + yes/no)──▶ confirm ──▶ END
         ├─(打招呼／道謝等閒聊)──▶ direct ──▶ END
         └────────────────────▶ agent ──┬─(無工具呼叫)──▶ END
                                         └──▶ guard ──┬──▶ END
                                                      └──▶ direct ──▶ END

輸入：使用者訊息（英文自然語言）、actor（由 session 取得的登入者）
輸出：assistant 回覆文字、actions（實際寫入的動作，供前端重新整理）、是否有待確認動作
權限：工具依角色提供，且全部經由 registration.services（再次檢查 RBAC 與選課規則）
失敗處理：
  - ServiceError → 以英文訊息回覆，資料不變
  - 模型產生無效工具呼叫 → 改由 direct 節點回覆
  - Ollama 無法連線 → 由 run_agent 拋出 AgentUnavailable，API 回傳 503
"""

import json
import re
import uuid
from typing import Annotated, TypedDict

from django.conf import settings
from langchain_core.messages import (
    AIMessage, AnyMessage, HumanMessage, RemoveMessage, SystemMessage, ToolMessage,
)
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages

from .. import services
from ..models import AppUser, Role
from ..services.catalog import resolve_course
from ..services.errors import ServiceError
from .tools import course_is_grounded, is_grounded, loose_course_match, mentioned_course, tools_for

YES = re.compile(r'^\s*(y|yes|yeah|yep|yup|sure|ok|okay|confirm(ed)?|go ahead|do it|please do)\b', re.I)
NO = re.compile(r"^\s*(n|no|nope|cancel|stop|never ?mind|don'?t|do not)\b", re.I)
# 純閒聊（打招呼、道謝、詢問身分）：不綁定工具，避免 3B 模型誤呼叫工具
SMALL_TALK = re.compile(
    r"^\s*(hi|hello|hey|good (morning|afternoon|evening)|thanks?( you)?|thx|bye|goodbye|see you|"
    r"who are you|what can you do|how are you|help)\b"
    r"[\s,!.?]*(there|again|so much|a lot)?[\s,!.?]*"
    r"(who are you|what can you do|how are you)?[\s!.?]*$",
    re.I,
)

# 越權請求（RBAC）：教師要求加退選、學生要求修改成績 → 固定訊息拒絕
# 注意 \benrol+\b 只符合 enroll／enrol，不會誤判 "who is enrolled" 這類查詢
FORBIDDEN = {
    Role.TEACHER: re.compile(r"\b(enrol+|unenrol+|register|drop|withdraw)\b", re.I),
    Role.STUDENT: re.compile(
        r"\b(set|change|update|modify|edit|give|raise|assign|fix)\b.*\b(scores?|grades?|marks?)\b", re.I),
}
REFUSAL = {
    Role.TEACHER: ('Teachers cannot enroll students in or drop students from courses; '
                   'students must do that themselves. I can show your course rosters or update scores.'),
    Role.STUDENT: ('Students cannot change grades. I can show your grades, search courses, '
                   'or enroll you in / drop a course.'),
}

# 模型在沒有執行任何動作時，卻聲稱「已加選／已更新」或承諾「我會幫你退選」→ 改為安全訊息
CLAIM = re.compile(
    r"\b(i('ve| have)|has been|have been|successfully|is now|are now|was)\b[^.!?]*"
    r"\b(enrol+ed|dropped|added|removed|updated|changed|assigned|registered|graded|set|given|gave)\b"
    r"|\bi('ll| will| am going to|'m going to)\b[^.!?]*"
    r"\b(enrol+|drop|add|remove|update|change|assign|register|grade|set|give)\b"
    r"|\bno longer (enrol+ed|registered|taking)\b|\bscore updated\b|\bnow has \d",
    re.I,
)

# 學生讀取類問題的工具校正（3B 模型常把「有哪些課」與「我的課」搞混）
ASKS_CATALOG = re.compile(r"\b(what|which|any|list|show)\b.*\bcourses?\b.*\b(there|offered|available|open)\b", re.I)
ASKS_MINE = re.compile(r"\bmy\b|\bam i\b|\bi'?m (taking|enrolled)\b", re.I)

# 學生明確下指令（動詞＋課程）但模型沒有呼叫工具時，由程式補上工具呼叫（仍需使用者確認）
STUDENT_INTENTS = [
    ('drop_course', re.compile(r"\b(drop|withdraw|unenrol+|quit)\b", re.I)),
    ('enroll_course', re.compile(r"\b(enrol+|add|register|sign me up|take)\b", re.I)),
]

HISTORY_TURNS = 3  # 送給 3B 模型的對話輪數，避免上下文過長

# 對話狀態（含待確認動作）。thread_id = "<user_id>:<session_key>"，不同使用者互不相通。
CHECKPOINTER = InMemorySaver()


class AgentUnavailable(Exception):
    pass


class State(TypedDict, total=False):
    messages: Annotated[list[AnyMessage], add_messages]
    pending: dict | None
    actions: list[dict]


# ------------------------------------------------------------------ prompt

def system_prompt(actor: AppUser) -> str:
    term = services.current_term()
    if actor.role == Role.STUDENT:
        abilities = ('search courses, show the student\'s current courses and schedule, show grades, '
                     'enroll in a course, and drop a course')
    else:
        abilities = 'list the teacher\'s courses, show a course roster, and assign or update a student\'s score'
    return (
        f'You are the course registration assistant of XX University. '
        f'You are talking to {actor.name} (ID {actor.user_id}, {actor.role}, {actor.department}). '
        f'The current term is {term}. '
        f'You can {abilities}. '
        'Always reply in English, in one to three short sentences. '
        'Use a tool only when the user asks for something a tool does. '
        'For greetings, thanks or general questions, answer directly without tools. '
        'Never invent courses, credits, schedules, grades or results; they come only from tools. '
        'Students cannot change grades and teachers cannot enroll or drop courses for students.'
    )


def recent_history(messages: list[AnyMessage]) -> list[AnyMessage]:
    human_idx = [i for i, m in enumerate(messages) if isinstance(m, HumanMessage)]
    start = human_idx[-HISTORY_TURNS] if len(human_idx) >= HISTORY_TURNS else 0
    return messages[start:]


def default_llm():
    from langchain_ollama import ChatOllama

    return ChatOllama(
        model=settings.OLLAMA_MODEL,
        base_url=settings.OLLAMA_BASE_URL,
        temperature=0,
        client_kwargs={'timeout': settings.OLLAMA_TIMEOUT_SECONDS},
    )


# ------------------------------------------------------------------ graph

def build_graph(actor: AppUser, llm=None, checkpointer=CHECKPOINTER):
    llm = llm or default_llm()
    tools = tools_for(actor)
    llm_with_tools = llm.bind_tools([t.as_llm_tool() for t in tools.values()])

    def last_user_text(state) -> str:
        for m in reversed(state['messages']):
            if isinstance(m, HumanMessage):
                return str(m.content)
        return ''

    # --- START 路由
    def route_start(state):
        text = last_user_text(state)
        if state.get('pending') and (YES.match(text) or NO.match(text)):
            return 'confirm'
        if FORBIDDEN[actor.role].search(text):
            return 'refuse'
        if SMALL_TALK.match(text):
            return 'direct'
        return 'agent'

    # --- refuse：越權請求以固定訊息拒絕（RBAC，不交給 LLM 措辭）
    def refuse(state):
        return {'messages': [AIMessage(REFUSAL[actor.role])], 'pending': None}

    # --- confirm：執行或取消待確認動作（不經過 LLM）
    def confirm(state):
        pending = state['pending']
        if NO.match(last_user_text(state)):
            return {'messages': [AIMessage('Okay, I cancelled that. Nothing was changed.')], 'pending': None}

        spec = tools.get(pending['tool'])
        if spec is None or spec.kind != 'write':  # 角色已不符等情況
            return {'messages': [AIMessage('That action is no longer available.')], 'pending': None}
        try:
            reply, action = spec.execute(actor, pending['params'])
            actions = [{**action, 'ok': True}]
        except ServiceError as exc:
            reply, actions = exc.message_en, [{'type': pending['tool'], 'ok': False, 'code': exc.code}]
        return {'messages': [AIMessage(reply)], 'pending': None, 'actions': actions}

    # --- agent：LLM 選擇工具
    def agent(state):
        msgs = [SystemMessage(system_prompt(actor))] + recent_history(state['messages'])
        ai = llm_with_tools.invoke(msgs)
        if not ai.tool_calls:
            ai = _recover_text_tool_call(ai)
        if not ai.tool_calls and actor.role == Role.STUDENT:
            ai = _intent_fallback(ai, last_user_text(state), actor)
        if ai.tool_calls and actor.role == Role.STUDENT:
            ai = _fix_read_tool(ai, last_user_text(state))
        if not ai.tool_calls:
            ai = AIMessage(_sanitize_claims(str(ai.content), actor), id=ai.id)
        if actor.role == Role.TEACHER:
            # 在幻覺過濾之後：程式產生的補齊問題不需再過濾
            ai = _teacher_score_fallback(ai, last_user_text(state), actor)
        if not ai.id:
            ai.id = str(uuid.uuid4())
        return {'messages': [ai], 'pending': None}

    def route_agent(state):
        last = state['messages'][-1]
        return 'guard' if getattr(last, 'tool_calls', None) else END

    # --- guard：驗證並處理工具呼叫
    def guard(state):
        ai: AIMessage = state['messages'][-1]
        calls = ai.tool_calls

        user_text = last_user_text(state)

        def valid(call):
            spec = tools.get(call['name'])
            if spec is None:
                return False
            args = call.get('args') or {}
            if not all(str(args.get(k, '')).strip() for k in spec.required):
                return False
            # 課程參數以使用者原話為準：模型若填了使用者沒說的課（例如從先前搜尋結果挑課號），
            # 改用原話中提到的課程；原話沒有提到任何課程則視為無效，請使用者說清楚
            if 'course' in spec.parameters['properties'] and not course_is_grounded(args.get('course'), user_text):
                mention = mentioned_course(user_text)
                if not mention:
                    # 原話只說了部分課名（"statistics"）→ 寬鬆比對，須唯一命中
                    mention = loose_course_match(user_text, actor, enrolled_only=(call['name'] == 'drop_course'))
                if not mention:
                    return False
                args['course'] = mention
            # 寫入動作的關鍵參數（例如分數、學號）必須出自使用者原話，不可由模型編造
            return all(is_grounded(args.get(k), user_text) for k in spec.grounded)

        if not all(valid(c) for c in calls):
            # 無效呼叫（3B 模型常見：打招呼也呼叫工具、或參數空白）→ 移除，改由 direct 回答
            return {'messages': [RemoveMessage(id=ai.id)], 'pending': None, 'actions': [{'type': 'invalid_tool_call'}]}

        out: list[AnyMessage] = []
        write_calls = [c for c in calls if tools[c['name']].kind == 'write']

        if write_calls:
            call = write_calls[0]  # 一次只處理一個寫入動作
            for c in calls:  # 每個 tool_call 都需要對應的 ToolMessage
                note = 'awaiting user confirmation' if c is call else 'skipped: one action at a time'
                out.append(ToolMessage(note, tool_call_id=c['id']))
            try:
                pending = tools[call['name']].prepare(actor, **_clean_args(call['args']))
            except ServiceError as exc:
                out.append(AIMessage(exc.message_en))
                return {'messages': out, 'pending': None}
            except TypeError:
                out.append(AIMessage('Sorry, I did not understand which item you meant. Could you rephrase?'))
                return {'messages': out, 'pending': None}
            out.append(AIMessage(pending.question))
            return {'messages': out, 'pending': pending.to_dict()}

        results, ui_actions = [], []
        for c in calls:
            try:
                result = tools[c['name']].run(actor, **_clean_args(c['args']))
            except ServiceError as exc:
                result = exc.message_en
            except TypeError:
                result = 'Sorry, I could not run that request. Could you rephrase?'
            if isinstance(result, tuple):  # (回覆文字, 前端動作)，例如 search：讓網頁列出課程
                result, ui_action = result
                ui_actions.append(ui_action)
            out.append(ToolMessage(result, tool_call_id=c['id']))
            results.append(result)
        out.append(AIMessage('\n\n'.join(results)))
        return {'messages': out, 'pending': None, 'actions': ui_actions}

    def route_guard(state):
        return 'direct' if any(a.get('type') == 'invalid_tool_call' for a in state.get('actions') or []) else END

    # --- direct：不帶工具回答
    def direct(state):
        msgs = [
            SystemMessage(system_prompt(actor) + ' Answer now without using any tool. '
                          'If the user wants an action but did not give enough details '
                          '(for example which course), ask for them.'),
        ] + recent_history(state['messages'])
        ai = llm.invoke(msgs)
        text = _sanitize_claims(str(ai.content), actor) or 'How can I help you with course registration?'
        return {'messages': [AIMessage(text)], 'actions': []}

    g = StateGraph(State)
    g.add_node('confirm', confirm)
    g.add_node('agent', agent)
    g.add_node('guard', guard)
    g.add_node('direct', direct)
    g.add_node('refuse', refuse)
    g.add_conditional_edges(START, route_start, ['confirm', 'refuse', 'agent', 'direct'])
    g.add_edge('confirm', END)
    g.add_edge('refuse', END)
    g.add_conditional_edges('agent', route_agent, ['guard', END])
    g.add_conditional_edges('guard', route_guard, ['direct', END])
    g.add_edge('direct', END)
    return g.compile(checkpointer=checkpointer)


def _sanitize_claims(text: str, actor: AppUser) -> str:
    """寫入只會發生在 confirm 節點；LLM 自由回覆若聲稱已完成動作，一律視為幻覺並替換。"""
    if not CLAIM.search(text or ''):
        return text
    hint = ('tell me exactly what you want, for example "enroll me in Calculus (I)".'
            if actor.role == Role.STUDENT else
            'tell me exactly what you want, for example "give B1130104 85 in Calculus (I)".')
    return f"I haven't made any changes. If you want me to do something, {hint}"


def _replace_call(ai: AIMessage, name: str, args: dict) -> AIMessage:
    return AIMessage('', id=ai.id, tool_calls=[
        {'name': name, 'args': args, 'id': str(uuid.uuid4()), 'type': 'tool_call'}])


def _fix_read_tool(ai: AIMessage, user_text: str) -> AIMessage:
    """
    讀取工具選錯時依使用者原話校正（只替換讀取工具，不會產生寫入）：
      「What courses are there?」卻呼叫 list_my_courses → 改為 search_courses（列出全部）
      「When is my Calculus class?」卻呼叫 search_courses → 改為 list_my_courses
    """
    if len(ai.tool_calls) != 1:
        return ai
    name = ai.tool_calls[0]['name']
    mine = ASKS_MINE.search(user_text)
    if name == 'list_my_courses' and not mine and ASKS_CATALOG.search(user_text):
        return _replace_call(ai, 'search_courses', {})
    if name == 'search_courses' and mine:
        return _replace_call(ai, 'list_my_courses', {})
    return ai


STUDENT_ID_RE = re.compile(r"(?<![A-Za-z0-9])[BMD]\d{3,9}(?![A-Za-z0-9])", re.I)
NUMBER_RE = re.compile(r"(?<![A-Za-z0-9.])-?\d+(?:\.\d+)?(?![A-Za-z0-9]|\.\d)")


def _teacher_score_fallback(ai: AIMessage, user_text: str, actor: AppUser) -> AIMessage:
    """
    教師的登分要求由程式判讀，不依賴模型：
      完整（自己的課程＋一位學生＋一個分數）→ 產生 set_student_score 呼叫，仍需教師回覆 yes 才寫入。
      不完整 → 回覆固定格式的問題，列出缺少的部分（課程／學生／分數）；若已知學生，
               一併列出他修了該教師的哪些課，方便補齊。課程一律由教師指定，不自動推測。
      全班給分、多個學號、學號不在名單、姓名對到多位 → 明確說明原因。
      非登分要求（例如 "who is in CS101?"、"give me the roster"）→ 原樣交回。
    輸入：模型回覆、使用者原話、教師　　權限：僅教師（只查自己授課課程的名單）
    分數超出範圍交給 prepare 階段回報 INVALID_SCORE（0–100）。
    """
    # 先只看寫入動詞（"give me the roster" 這類讀取請求除外）；是否真的是登分要求，等解析出課程／學生後再判斷
    if not WRITE_SCORE_VERB.search(user_text) or READ_REQUEST.search(user_text):
        return ai

    def reply(text):
        return AIMessage(text, id=ai.id)

    if EVERYONE.search(user_text):
        return reply("I can record one student's score at a time. Please name the student, "
                     'for example "give B1130104 85 in Calculus (I)".')

    # 課程：原話中的課號／課名（或部分課名）；模型給的課程參數若出自原話也採用
    my_courses = services.list_my_courses(actor)
    llm_args = next((c.get('args') or {} for c in ai.tool_calls if c['name'] == 'set_student_score'), {})
    course_text = mentioned_course(user_text) or loose_course_match(user_text, actor, enrolled_only=False)
    if not course_text and llm_args.get('course') and course_is_grounded(llm_args['course'], user_text):
        course_text = str(llm_args['course'])
    course = None
    if course_text:
        try:
            course = resolve_course(course_text, my_courses)
        except ServiceError as exc:
            return reply(exc.message_en)

    # 學生：學號，或名單中的姓名（有課程時只看該課名單；沒有課程時看本學期所有授課名單，僅用於提示）
    semester = services.current_term().course_semester
    scope = [course] if course else [c for c in my_courses if c.semester == semester]
    ids = {m.upper() for m in STUDENT_ID_RE.findall(user_text)}
    if len(ids) > 1:
        return reply("I can record one student's score at a time. Please mention only one student ID.")
    lowered = user_text.lower()
    matches = []  # (course, enrollment)
    for c in scope:
        for e in services.get_roster(actor, c.id)[1]:
            hit = (e.student.user_id.upper() in ids) if ids else \
                  bool(e.student.name) and e.student.name.lower() in lowered
            if hit:
                matches.append((c, e))
    students = {e.student.user_id: e.student for _, e in matches}
    where = f'the roster of {course.course_code} {course.course_name}' if course else 'any of your course rosters this term'
    if ids and not students:
        return reply(f'I could not find student {next(iter(ids))} on {where}.')
    if len(students) > 1:
        names = ', '.join(f'{s.user_id} {s.name}' for s in students.values())
        return reply(f'More than one student matches: {names}. Please use the student ID.')
    student = next(iter(students.values()), None)
    student_ref = (next(iter(ids)) if ids else student.name) if student else None

    # 登分要求：寫入動詞＋（數字、score/grade 字樣、課程或學生任一）；否則不是在登分，交回模型
    if not (NUMBER_RE.search(user_text) or SCORE_WORD.search(user_text) or course or student):
        return ai

    # 分數：去掉學生與課程文字後，剩下唯一的一個數字
    rest = user_text
    for s in filter(None, (student_ref, course and course.course_code, course and course.course_name, course_text)):
        rest = re.sub(re.escape(s), ' ', rest, flags=re.I)
    numbers = NUMBER_RE.findall(rest)
    score = numbers[0] if len(numbers) == 1 else None

    if course and student and score:
        return _replace_call(ai, 'set_student_score',
                             {'course': course_text, 'student_id': student_ref, 'score': score})

    # 要求不完整 → 由程式明確列出缺少的部分（不推測、不寫入）
    missing = []
    if not course:
        missing.append('the course')
    if not student:
        missing.append('the student (student ID, or name as on the roster)')
    if not score:
        missing.append('the score (0-100)' + (' — I found more than one number' if len(numbers) > 1 else ''))
    lines = ['To record a score I still need ' + _join(missing) + '.']
    student_courses = sorted({c.course_code: c for c, _ in matches}.values(), key=lambda c: c.course_code)
    if student and not course:
        listed = ', '.join(f'{c.course_code} {c.course_name}' for c in student_courses)
        lines.append(f'{student.user_id} {student.name} is enrolled in your course(s): {listed}.')
    example_course = course.course_name if course else '<course>'
    lines.append(f'Please send the complete request, for example: '
                 f'"give {student.user_id if student else "<student ID>"} {score or "<score>"} in {example_course}".')
    return reply('\n'.join(lines))


WRITE_SCORE_VERB = re.compile(r"\b(give|set|assign|update|change|record|enter|put|mark)\b", re.I)
SCORE_WORD = re.compile(r"\b(score|scores|grade|grades|points?|marks?)\b", re.I)
READ_REQUEST = re.compile(r"\b(give|show|tell|send) (me|us)\b", re.I)
EVERYONE = re.compile(r"\b(everyone|everybody|all (the )?students|whole class)\b", re.I)


def _join(items):
    return items[0] if len(items) == 1 else ', '.join(items[:-1]) + ' and ' + items[-1]


def _intent_fallback(ai: AIMessage, user_text: str, actor: AppUser) -> AIMessage:
    """
    模型沒有呼叫工具，但使用者明確說了「drop / enroll + 某門課」→ 補上對應的寫入工具呼叫。
    只是產生「待確認」問題，實際寫入仍需使用者回覆 yes。
    課名先找完整比對；找不到時用寬鬆比對（"statistics" → "Statistics (I)"，須唯一）。
    """
    exact = mentioned_course(user_text)
    for tool_name, pattern in STUDENT_INTENTS:
        if pattern.search(user_text):
            course = exact or loose_course_match(user_text, actor, enrolled_only=(tool_name == 'drop_course'))
            if not course:
                return ai
            return _replace_call(ai, tool_name, {'course': course})
    return ai


def _recover_text_tool_call(ai: AIMessage) -> AIMessage:
    """
    小模型有時把工具呼叫寫成文字，例如 {"name": "search_courses", "parameters": {...}}。
    解析成正式的 tool_call 交給 guard 驗證；工具不存在則會被判為無效、改由 direct 回答。
    """
    text = str(ai.content or '').strip()
    if not (text.startswith('{') and text.endswith('}')):
        return ai
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        return ai
    if not isinstance(data, dict) or 'name' not in data:
        return ai
    args = data.get('parameters', data.get('arguments', {}))
    return AIMessage(
        '',
        id=ai.id,
        tool_calls=[{'name': str(data['name']), 'args': args if isinstance(args, dict) else {},
                     'id': str(uuid.uuid4()), 'type': 'tool_call'}],
    )


def _clean_args(args: dict) -> dict:
    """模型有時把參數包成字串或多給欄位；只保留非空值。"""
    if isinstance(args, str):
        try:
            args = json.loads(args)
        except json.JSONDecodeError:
            return {}
    return {k: v for k, v in (args or {}).items() if v not in (None, '')}


# ------------------------------------------------------------------ 對外入口

def thread_id_for(actor: AppUser, session_key: str) -> str:
    return f'{actor.user_id}:{session_key}'


def run_agent(actor: AppUser, message: str, session_key: str, llm=None) -> dict:
    graph = build_graph(actor, llm=llm)
    config = {'configurable': {'thread_id': thread_id_for(actor, session_key)}}
    try:
        state = graph.invoke({'messages': [HumanMessage(message)], 'actions': []}, config)
    except ServiceError:
        raise
    except Exception as exc:  # 多半是 Ollama 未啟動或逾時
        if _is_connection_error(exc):
            raise AgentUnavailable(str(exc)) from exc
        raise
    reply = next((str(m.content) for m in reversed(state['messages']) if isinstance(m, AIMessage)), '')
    reply = reply.strip() or 'Sorry, I did not catch that. Could you rephrase?'
    actions = [a for a in state.get('actions') or [] if a.get('type') != 'invalid_tool_call']
    return {'reply': reply, 'actions': actions, 'pending': bool(state.get('pending'))}


def reset_conversation(actor: AppUser, session_key: str) -> None:
    CHECKPOINTER.delete_thread(thread_id_for(actor, session_key))


def _is_connection_error(exc: Exception) -> bool:
    import httpx

    seen = exc
    while seen is not None:
        if isinstance(seen, (httpx.ConnectError, httpx.TimeoutException, ConnectionError)):
            return True
        seen = seen.__cause__ or seen.__context__
    return False
