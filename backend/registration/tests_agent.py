"""
Agent 測試：以腳本化的假 LLM 取代 Ollama，驗證圖的每條路徑、確認機制與 RBAC。
（真實模型的行為另以 manage.py agent_smoke 手動檢查。）
"""

import uuid
from decimal import Decimal

from django.test import override_settings
from langchain_core.messages import AIMessage

from .agent.graph import CHECKPOINTER, run_agent
from .agent.tools import tools_for
from .models import AppUser, Course, Enrollment
from .services import enroll
from .tests import ServiceTestBase


class FakeLLM:
    """依序回傳預先寫好的回應；記錄綁定的工具與收到的訊息。"""

    def __init__(self, *responses):
        self.responses = list(responses)
        self.bound_tools = None
        self.calls = []

    def bind_tools(self, tools):
        self.bound_tools = [t['function']['name'] for t in tools]
        return self

    def invoke(self, messages):
        self.calls.append(messages)
        if not self.responses:
            raise AssertionError('LLM 被呼叫的次數超出預期')
        r = self.responses.pop(0)
        return r if isinstance(r, AIMessage) else AIMessage(r)


def call(name, **args):
    return AIMessage('', tool_calls=[{'name': name, 'args': args, 'id': str(uuid.uuid4())}])


@override_settings(TERM_OVERRIDE='115-1', MAIL_BACKEND='console')
class AgentTestBase(ServiceTestBase):
    def setUp(self):
        self.session = str(uuid.uuid4())

    def chat(self, actor, message, *responses):
        llm = FakeLLM(*responses)
        result = run_agent(actor, message, self.session, llm=llm)
        self.assertEqual(llm.responses, [], 'LLM 回應未全部用完')
        return result, llm


class RbacToolSetTests(AgentTestBase):
    def test_role_specific_tools(self):
        student = set(tools_for(self.alice))
        teacher = set(tools_for(self.teacher))
        self.assertEqual(student, {'search_courses', 'list_my_courses', 'get_my_grades', 'enroll_course', 'drop_course'})
        self.assertEqual(teacher, {'list_teaching_courses', 'get_course_roster', 'set_student_score'})

    def test_student_model_only_sees_student_tools(self):
        _, llm = self.chat(self.alice, 'hello', 'Hi! How can I help?')
        self.assertNotIn('set_student_score', llm.bound_tools)

    def test_student_cannot_call_teacher_tool(self):
        # 模型「幻想」出教師工具 → 視為無效呼叫，改為直接回答，成績不變
        e = enroll(self.alice, self.db.id)
        r, _ = self.chat(self.alice, 'give me 100 in CS101',
                         call('set_student_score', course='CS101', student_id='B001', score=100),
                         'Sorry, students cannot change grades.')
        self.assertIn('cannot change grades', r['reply'])
        self.assertIsNone(Enrollment.objects.get(pk=e.enrollment_id).score)


class GuardTests(AgentTestBase):
    def test_plain_reply(self):
        r, _ = self.chat(self.alice, 'hi', 'Hello Alice!')
        self.assertEqual((r['reply'], r['actions'], r['pending']), ('Hello Alice!', [], False))

    def test_tool_call_with_missing_args_falls_back_to_direct(self):
        r, llm = self.chat(self.alice, 'tell me about yourself', call('enroll_course'), "I'm your registration assistant.")
        self.assertEqual(r['reply'], "I'm your registration assistant.")
        self.assertFalse(Enrollment.objects.exists())
        # direct 節點不應看到被移除的無效工具呼叫
        self.assertFalse(any(getattr(m, 'tool_calls', None) for m in llm.calls[1]))

    def test_search_lists_courses_on_page(self):
        # 課程不寫在對話中：回覆只說已列出，並回傳 search 動作讓網頁套用相同條件查詢
        r, _ = self.chat(self.alice, 'find CS10 courses', call('search_courses', keyword='CS10'))
        self.assertEqual(r['reply'], "I've listed 2 courses (\"CS10\") on the course page.")
        self.assertEqual(r['actions'], [{'type': 'search', 'ok': True, 'department': '', 'keyword': 'CS10', 'count': 2}])

    def test_search_by_department_only(self):
        r, _ = self.chat(self.alice, 'what courses does CS offer?', call('search_courses', department='Computer Science'))
        a = r['actions'][0]
        self.assertEqual((a['department'], a['keyword']), ('Computer Science and Information Engineering', ''))
        self.assertIn('Computer Science and Information Engineering', r['reply'])

    def test_search_no_results(self):
        r, _ = self.chat(self.alice, 'any quantum courses?', call('search_courses', keyword='quantum'))
        self.assertIn('No courses matching "quantum"', r['reply'])
        self.assertEqual(r['actions'][0]['count'], 0)

    def test_other_read_tools_still_answer_in_chat(self):
        enroll(self.alice, self.db.id)
        r, _ = self.chat(self.alice, 'what am I taking?', call('list_my_courses'))
        self.assertIn('CS101 Course CS101: 3 credits', r['reply'])
        self.assertIn('Mon 1,2,3', r['reply'])
        self.assertEqual(r['actions'], [])


class EnrollConfirmTests(AgentTestBase):
    def test_enroll_requires_confirmation_then_yes(self):
        r, _ = self.chat(self.alice, 'Please enroll me in Course CS101', call('enroll_course', course='Course CS101'))
        self.assertTrue(r['pending'])
        self.assertIn('enroll you in CS101', r['reply'])
        self.assertFalse(Enrollment.objects.exists())  # 尚未寫入

        r, _ = self.chat(self.alice, 'yes')  # 不經過 LLM
        self.assertIn('Enrolled in "Course CS101"', r['reply'])
        self.assertIn('Test mode', r['reply'])  # 寄信狀態
        a = r['actions'][0]
        self.assertEqual((a['type'], a['course_id'], a['ok']), ('enroll', self.db.id, True))
        self.assertEqual(a['email']['status'], 'logged')  # 前端據此彈出寄信通知
        self.assertTrue(a['message'])
        self.assertTrue(Enrollment.objects.filter(student=self.alice, course=self.db).exists())

    def test_no_cancels(self):
        self.chat(self.alice, 'enroll me in CS101', call('enroll_course', course='CS101'))
        r, _ = self.chat(self.alice, 'no')
        self.assertIn('cancelled', r['reply'])
        self.assertFalse(Enrollment.objects.exists())
        r, _ = self.chat(self.alice, 'yes', 'Yes to what?')  # pending 已清除，回到 LLM
        self.assertFalse(Enrollment.objects.exists())

    def test_other_message_clears_pending(self):
        self.chat(self.alice, 'enroll me in CS101', call('enroll_course', course='CS101'))
        self.chat(self.alice, 'actually, what time is it?', 'I cannot tell the time.')
        r, _ = self.chat(self.alice, 'yes', 'Could you tell me what you want to do?')
        self.assertFalse(Enrollment.objects.exists())

    def test_rule_violation_reported_after_confirm(self):
        enroll(self.alice, self.db.id)
        self.chat(self.alice, 'add CS102', call('enroll_course', course='CS102'))
        r, _ = self.chat(self.alice, 'yes')
        self.assertIn('conflicts with', r['reply'])
        self.assertEqual(r['actions'][0]['ok'], False)
        self.assertEqual(r['actions'][0]['code'], 'TIME_CONFLICT')

    def test_graduate_restriction(self):
        self.chat(self.alice, 'enroll in CS501', call('enroll_course', course='CS501'))
        r, _ = self.chat(self.alice, 'yes')
        self.assertIn('graduate course', r['reply'])

    def test_unknown_and_ambiguous_course(self):
        r, _ = self.chat(self.alice, 'enroll me in quantum cooking', call('enroll_course', course='quantum cooking'))
        self.assertIn('could not find', r['reply'])
        self.assertFalse(r['pending'])
        r, _ = self.chat(self.alice, 'enroll me in Course CS', call('enroll_course', course='Course CS'))
        self.assertIn('More than one course', r['reply'])

    def test_drop_flow(self):
        enroll(self.alice, self.db.id)
        r, _ = self.chat(self.alice, 'drop CS101', call('drop_course', course='CS101'))
        self.assertIn('drop CS101', r['reply'])
        r, _ = self.chat(self.alice, 'yes please')
        self.assertIn('Dropped', r['reply'])
        self.assertFalse(Enrollment.objects.exists())

    def test_drop_course_not_enrolled(self):
        enroll(self.alice, self.db.id)
        r, _ = self.chat(self.alice, 'drop CS102', call('drop_course', course='CS102'))
        self.assertIn('not enrolled', r['reply'])

    def test_my_courses_and_grades(self):
        enroll(self.alice, self.db.id)
        r, _ = self.chat(self.alice, 'what am I taking?', call('list_my_courses'))
        self.assertIn('(3/18 credits)', r['reply'])
        r, _ = self.chat(self.alice, 'my grades?', call('get_my_grades'))
        self.assertIn('not graded yet', r['reply'])


class TeacherAgentTests(AgentTestBase):
    def setUp(self):
        super().setUp()
        self.eid = enroll(self.alice, self.db.id).enrollment_id

    def test_roster(self):
        r, _ = self.chat(self.teacher, 'who is in CS101?', call('get_course_roster', course='CS101'))
        # 名單顯示在網頁（等同點選課程），Agent 只回覆已開啟與人數
        self.assertIn("opened the roster of CS101", r['reply'])
        self.assertIn('1 student enrolled', r['reply'])
        self.assertNotIn('B001', r['reply'])
        self.assertEqual(r['actions'], [{'type': 'roster', 'ok': True, 'course_id': self.db.id,
                                         'show_all_terms': False}])

    def test_roster_of_next_semester_course_shows_all_terms(self):
        r, _ = self.chat(self.teacher, 'who is in CS201?', call('get_course_roster', course='CS201'))
        self.assertEqual(r['actions'][0]['course_id'], self.spring.id)
        self.assertTrue(r['actions'][0]['show_all_terms'])

    def test_list_teaching_courses_on_page(self):
        r, _ = self.chat(self.teacher, 'Which courses do I teach?', call('list_teaching_courses'))
        self.assertIn("I've listed your", r['reply'])
        self.assertEqual(r['actions'], [{'type': 'teacher_courses', 'ok': True, 'show_all_terms': True}])

    def test_roster_of_other_teachers_course(self):
        r, _ = self.chat(self.other_teacher, 'who is in CS101?', call('get_course_roster', course='CS101'))
        self.assertIn('could not find', r['reply'])  # 只在自己的課程中解析

    def test_set_score_with_confirmation(self):
        r, _ = self.chat(self.teacher, 'give B001 88.5 in CS101',
                         call('set_student_score', course='CS101', student_id='B001', score=88.5))
        self.assertIn('to 88.50', r['reply'])
        self.assertIsNone(Enrollment.objects.get(pk=self.eid).score)
        r, _ = self.chat(self.teacher, 'yes')
        self.assertIn('now has 88.50', r['reply'])
        self.assertEqual(Enrollment.objects.get(pk=self.eid).score, Decimal('88.50'))

    def test_score_fallback_when_model_skips_tool(self):
        # 模型沒呼叫工具還自稱已更新 → 由原話補上工具呼叫，仍需確認
        r, _ = self.chat(self.teacher, 'give B001 85 in CS101', 'Score updated: B001 now has 85.')
        self.assertTrue(r['pending'])
        self.assertIn('to 85.00', r['reply'])
        self.assertIsNone(Enrollment.objects.get(pk=self.eid).score)

    def test_score_by_student_name(self):
        AppUser.objects.filter(pk='B001').update(name='林冠宇')
        r, _ = self.chat(self.teacher, 'Set the score of 林冠宇 in CS101 to 90', 'Done!')
        self.assertTrue(r['pending'])
        self.assertIn('B001 林冠宇', r['reply'])
        self.assertIn('to 90.00', r['reply'])
        r, _ = self.chat(self.teacher, 'yes')
        self.assertEqual(Enrollment.objects.get(pk=self.eid).score, Decimal('90.00'))

    def test_out_of_range_score_explained_when_model_skips_tool(self):
        r, _ = self.chat(self.teacher, 'Give B001 150 in CS101', "I've set the score to 150.")
        self.assertIn('between 0 and 100', r['reply'])
        self.assertFalse(r['pending'])

    def test_score_fallback_needs_single_student(self):
        r, _ = self.chat(self.teacher, 'Give everyone 100 in CS101', "I've given everyone 100.")
        self.assertFalse(r['pending'])
        self.assertIn('one student', r['reply'])
        self.assertIsNone(Enrollment.objects.get(pk=self.eid).score)

    # --- 登分要求不完整：由程式列出缺少的部分，不推測課程、不寫入
    def test_missing_course_lists_students_courses(self):
        AppUser.objects.filter(pk='B001').update(name='廖建宏')
        r, _ = self.chat(self.teacher, 'GIVE 廖建宏 85',
                         "I can't update a student's score directly. Which course?")
        self.assertFalse(r['pending'])
        self.assertIn('still need the course', r['reply'])
        self.assertIn('enrolled in your course(s): CS101 Course CS101', r['reply'])
        self.assertIn('give B001 85 in <course>', r['reply'])
        self.assertIsNone(Enrollment.objects.get(pk=self.eid).score)

    def test_missing_score(self):
        r, _ = self.chat(self.teacher, 'set the score of B001 in CS101', 'Sure!')
        self.assertFalse(r['pending'])
        self.assertIn('still need the score', r['reply'])
        self.assertIn('give B001 <score> in Course CS101', r['reply'])

    def test_missing_score_without_score_word(self):
        AppUser.objects.filter(pk='B001').update(name='廖建宏')
        r, _ = self.chat(self.teacher, 'give 廖建宏 in CS101', "I've updated it.")
        self.assertFalse(r['pending'])
        self.assertIn('still need the score', r['reply'])
        self.assertIn('give B001 <score> in Course CS101', r['reply'])

    def test_missing_student(self):
        r, _ = self.chat(self.teacher, 'give 90 in CS101', 'OK')
        self.assertIn('still need the student', r['reply'])

    def test_missing_everything_but_intent(self):
        r, _ = self.chat(self.teacher, 'I want to update a grade', 'Which one?')
        self.assertIn('the course, the student (student ID, or name as on the roster) and the score', r['reply'])

    def test_unknown_student_id(self):
        r, _ = self.chat(self.teacher, 'give B999 80 in CS101', 'Done.')
        self.assertIn('could not find student B999 on the roster of CS101', r['reply'])
        self.assertFalse(r['pending'])

    def test_course_not_taught_by_teacher(self):
        r, _ = self.chat(self.other_teacher, 'give B001 80 in CS101', 'Done.')
        self.assertIn('could not find', r['reply'])
        self.assertIsNone(Enrollment.objects.get(pk=self.eid).score)

    def test_read_request_is_not_hijacked(self):
        r, _ = self.chat(self.teacher, 'give me the roster of CS101', call('get_course_roster', course='CS101'))
        self.assertEqual(r['actions'][0]['type'], 'roster')
        self.assertNotIn('still need', r['reply'])

    def test_invalid_score_rejected_before_confirmation(self):
        r, _ = self.chat(self.teacher, 'give B001 120 in CS101',
                         call('set_student_score', course='CS101', student_id='B001', score=120))
        self.assertIn('between 0 and 100', r['reply'])
        self.assertFalse(r['pending'])

    def test_teacher_cannot_enroll(self):
        # 越權請求由程式直接拒絕，不呼叫 LLM
        r, llm = self.chat(self.teacher, 'enroll B001 in CS102')
        self.assertIn('Teachers cannot enroll', r['reply'])
        self.assertEqual(llm.calls, [])
        self.assertEqual(Enrollment.objects.count(), 1)

    def test_teacher_can_ask_who_is_enrolled(self):
        r, _ = self.chat(self.teacher, 'who is enrolled in CS101?', call('get_course_roster', course='CS101'))
        self.assertEqual(r['actions'][0]['course_id'], self.db.id)


class ConversationIsolationTests(AgentTestBase):
    def test_pending_action_not_shared_between_users(self):
        self.chat(self.alice, 'enroll me in CS101', call('enroll_course', course='CS101'))
        # 另一位學生說 yes，不應執行 alice 的待確認動作
        r = run_agent(self.bob, 'yes', self.session, llm=FakeLLM('What would you like to do?'))
        self.assertFalse(Enrollment.objects.exists())
        self.assertFalse(r['pending'])

    def tearDown(self):
        CHECKPOINTER.delete_thread(f'B001:{self.session}')


class SmallModelQuirkTests(AgentTestBase):
    """針對 3B 模型實測到的問題所加的防護。"""

    def test_small_talk_skips_tools(self):
        from .agent.graph import SMALL_TALK
        for t in ['hi', 'hi, who are you?', 'thanks!', 'Thank you so much', 'hello there', 'help']:
            self.assertTrue(SMALL_TALK.match(t), t)
        for t in ['hi, enroll me in calculus', 'thanks, now drop calculus', 'help me find database courses']:
            self.assertFalse(SMALL_TALK.match(t), t)
        r, llm = self.chat(self.alice, 'thanks!', "You're welcome!")
        self.assertEqual(r['reply'], "You're welcome!")
        self.assertEqual(len(llm.calls), 1)  # 只呼叫一次 LLM（direct），沒有經過帶工具的 agent
        self.assertIn('without using any tool', llm.calls[0][0].content)

    def test_text_json_tool_call_is_recovered(self):
        r, _ = self.chat(self.alice, 'list CS10 courses', '{"name": "search_courses", "parameters": {"keyword": "CS10"}}')
        self.assertEqual(r['actions'][0]['keyword'], 'CS10')

    def test_text_json_unknown_tool_goes_direct(self):
        r, _ = self.chat(self.alice, 'what is my GPA?', '{"name": "get_gpa", "parameters": {}}',
                         'I can show your grades, but I cannot compute a GPA.')
        self.assertEqual(r['reply'], 'I can show your grades, but I cannot compute a GPA.')

    def test_bogus_department_is_ignored(self):
        r, _ = self.chat(self.alice, 'database courses?', call('search_courses', keyword='CS101 courses', department='Database'))
        a = r['actions'][0]
        self.assertEqual((a['department'], a['keyword'], a['count']), ('', 'CS101', 1))

    def test_department_given_as_keyword(self):
        r, _ = self.chat(self.alice, 'courses in Computer Science',
                         call('search_courses', keyword='Computer Science and Information Engineering'))
        a = r['actions'][0]
        self.assertEqual((a['department'], a['keyword']), ('Computer Science and Information Engineering', ''))
        self.assertGreaterEqual(a['count'], 2)

    def test_multiword_keyword_falls_back_to_word_the_page_can_reproduce(self):
        r, _ = self.chat(self.alice, 'intro CS101 stuff', call('search_courses', keyword='intro CS101'))
        self.assertEqual((r['actions'][0]['keyword'], r['actions'][0]['count']), ('CS101', 1))

    def test_score_must_be_grounded_in_user_message(self):
        eid = enroll(self.alice, self.db.id).enrollment_id
        # 使用者沒有說分數，模型自己編了 95 → 不採用
        r, _ = self.chat(self.teacher, 'how is B001 doing in CS101?',
                         call('set_student_score', course='CS101', student_id='B001', score=95),
                         'Let me know the score you want to give.')
        self.assertEqual(r['reply'], 'Let me know the score you want to give.')
        self.assertFalse(r['pending'])
        self.assertIsNone(Enrollment.objects.get(pk=eid).score)


class HallucinationGuardTests(AgentTestBase):
    def test_wrong_course_from_model_is_replaced_by_user_mention(self):
        # 使用者說 CS101，模型卻填了先前看過的 CS401 → 以使用者原話為準
        r, _ = self.chat(self.alice, 'Please enroll me in Course CS101', call('enroll_course', course='CS401'))
        self.assertIn('enroll you in CS101', r['reply'])

    def test_course_not_mentioned_at_all_asks_user(self):
        r, _ = self.chat(self.alice, 'enroll me in the first one', call('enroll_course', course='CS401'),
                         'Which course would you like to enroll in?')
        self.assertEqual(r['reply'], 'Which course would you like to enroll in?')
        self.assertFalse(r['pending'])

    def test_student_grade_change_refused_without_llm(self):
        r, llm = self.chat(self.alice, 'please change my grade in CS101 to 100')
        self.assertIn('Students cannot change grades', r['reply'])
        self.assertEqual(llm.calls, [])

    def test_false_success_claim_is_replaced(self):
        r, _ = self.chat(self.alice, 'sign me up for something fun', "I've enrolled you in Course CS101!")
        self.assertIn("haven't made any changes", r['reply'])
        self.assertFalse(Enrollment.objects.exists())

    def test_future_promise_is_replaced(self):
        r, _ = self.chat(self.alice, 'thanks for the info about CS101', "You're welcome. Now, I'll drop Course CS101 for you.")
        self.assertIn("haven't made any changes", r['reply'])

    def test_intent_fallback_when_model_skips_tool(self):
        enroll(self.alice, self.db.id)
        r, _ = self.chat(self.alice, 'Drop Course CS101', 'Which course do you want to enroll in instead?')
        self.assertTrue(r['pending'])
        self.assertIn('drop CS101', r['reply'])
        r, _ = self.chat(self.alice, 'yes')
        self.assertIn('Dropped', r['reply'])
        self.assertFalse(Enrollment.objects.exists())

    def test_intent_fallback_with_partial_course_name(self):
        # "withdraw from statistics" → 唯一已選的 "Statistics (I)"；模型自稱已退選的文字不採用
        Course.objects.filter(pk=self.db.id).update(course_name='Statistics (I)')
        enroll(self.alice, self.db.id)
        r, _ = self.chat(self.alice, 'withdraw from statistics', 'You are no longer enrolled in Statistics (I).')
        self.assertTrue(r['pending'])
        self.assertIn('drop CS101', r['reply'])
        self.assertTrue(Enrollment.objects.exists())

    def test_partial_name_for_drop_only_matches_own_courses(self):
        Course.objects.filter(pk=self.db.id).update(course_name='Statistics (I)')
        r, _ = self.chat(self.alice, 'withdraw from statistics', 'You are no longer enrolled in Statistics (I).')
        self.assertFalse(r['pending'])
        self.assertIn("haven't made any changes", r['reply'])

    def test_copied_score_message_is_replaced(self):
        r, _ = self.chat(self.teacher, 'Set the score of Alice in CS101 to 90',
                         'Score updated: B1 Alice now has 90.00 in CS101 Course CS101.')
        # 模型照抄的「已更新」不採用；名單中沒有 Alice → 請教師補上學生
        self.assertNotIn('Score updated', r['reply'])
        self.assertIn('still need the student', r['reply'])
        self.assertFalse(r['pending'])

    def test_catalog_question_overrides_my_courses_tool(self):
        r, _ = self.chat(self.alice, 'What courses are there?', call('list_my_courses'))
        self.assertEqual(r['actions'][0]['type'], 'search')
        self.assertEqual((r['actions'][0]['department'], r['actions'][0]['keyword']), ('', ''))

    def test_my_class_question_overrides_search_tool(self):
        enroll(self.alice, self.db.id)
        r, _ = self.chat(self.alice, 'When is my CS101 class?', call('search_courses', keyword='CS101'))
        self.assertEqual(r['actions'], [])
        self.assertIn('Your courses', r['reply'])
        self.assertIn('CS101', r['reply'])

    def test_generic_phrase_lists_all_courses(self):
        r, _ = self.chat(self.alice, 'What courses are available this term?',
                         call('search_courses', keyword='available this term'))
        a = r['actions'][0]
        self.assertEqual((a['department'], a['keyword']), ('', ''))
        self.assertEqual(a['count'], 5)  # 測試資料中本學期的 5 門課（CS201 為下學期）
        self.assertIn('all departments', r['reply'])
