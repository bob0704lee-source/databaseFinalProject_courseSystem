"""
服務層測試。執行：python manage.py test registration

在 Django 自動建立的獨立測試資料庫（test_databaseProject）上執行，不影響正式資料。
學期固定為 115-1（TERM_OVERRIDE），使結果不受執行日期影響。
"""

import threading
from datetime import datetime
from decimal import Decimal

from django.db import close_old_connections, connection
from django.test import TestCase, TransactionTestCase, override_settings

from .models import AppUser, Course, CourseSchedule, Enrollment
from .services import (
    authenticate, drop, enroll, get_my_enrollments, get_roster,
    search_courses, set_score, set_score_for_student,
)
from .services.errors import ServiceError
from .services.term import term_from_date

DEPT = 'Computer Science and Information Engineering'
OTHER_DEPT = 'Architecture'


def make_user(user_id, role='student', dept=DEPT, email=None, max_credits=18):
    return AppUser.objects.create(
        user_id=user_id, name=f'User {user_id}', department=dept, grade=1 if role == 'student' else None,
        max_credits=max_credits if role == 'student' else None, role=role, email=email,
    )


def make_course(code, teacher, periods, credits=3, cap=40, semester='1', dept=DEPT, open_=True,
                level='Undergraduate'):
    c = Course.objects.create(
        course_code=code, course_name=f'Course {code}', course_type='Elective', credits=credits,
        instructor=teacher, enrollment_cap=cap, course_level=level,
        offering_department=dept, semester=semester, open_to_non_majors=open_,
    )
    for p in periods:
        CourseSchedule.objects.create(course=c, day_period=p, classroom='R101')
    return c


def wipe_legacy_tables():
    # 這四張表 managed=False，Django 的 flush 不會清它們，需手動清除
    with connection.cursor() as cur:
        cur.execute('TRUNCATE enrollments, course_schedules, courses, users RESTART IDENTITY CASCADE')


class TermTests(TestCase):
    def test_term_boundaries(self):
        cases = {
            '2026-09-01': '115-1', '2026-12-31': '115-1',
            '2027-01-01': '115-2', '2027-08-31': '115-2', '2027-09-01': '116-1',
        }
        for d, expected in cases.items():
            self.assertEqual(str(term_from_date(datetime.fromisoformat(d))), expected, d)


@override_settings(TERM_OVERRIDE='115-1', MAIL_BACKEND='console', LOGIN_EMAIL_VALIDATION=False)
class ServiceTestBase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.teacher = make_user('T001', role='teacher')
        cls.other_teacher = make_user('T002', role='teacher')
        cls.alice = make_user('B001', email='alice@example.com')
        cls.bob = make_user('B002')                      # 無 email
        cls.outsider = make_user('B003', dept=OTHER_DEPT)

        cls.db = make_course('CS101', cls.teacher, ['M1', 'M2', 'M3'])
        cls.ai = make_course('CS102', cls.teacher, ['M3', 'M4'])            # 與 CS101 衝堂 M3
        cls.spring = make_course('CS201', cls.teacher, ['T1'], semester='2')
        cls.closed = make_course('CS301', cls.other_teacher, ['F1'], open_=False)
        cls.tiny = make_course('CS401', cls.teacher, ['F5'], cap=1)
        cls.grad = make_course('CS501', cls.teacher, ['R1'], level='Graduate')

    def assertFails(self, code, fn, *args):
        with self.assertRaises(ServiceError) as ctx:
            fn(*args)
        self.assertEqual(ctx.exception.code, code, ctx.exception.message)
        return ctx.exception


class EnrollTests(ServiceTestBase):
    def test_enroll_success_writes_term_and_mails_after_commit(self):
        r = enroll(self.alice, self.db.id)
        e = Enrollment.objects.get(pk=r.enrollment_id)
        self.assertEqual((e.academic_year, e.enrollment_status), ('115-1', 'enrolled'))
        self.assertEqual(r.total_credits, 3)
        self.assertEqual(r.email.status, 'logged')
        self.assertEqual(r.email.recipient, 'alice@example.com')

    def test_teacher_cannot_enroll(self):
        self.assertFails('FORBIDDEN_NOT_STUDENT', enroll, self.teacher, self.db.id)

    def test_course_not_found(self):
        self.assertFails('COURSE_NOT_FOUND', enroll, self.alice, 99999)

    def test_not_current_semester(self):
        self.assertFails('NOT_CURRENT_SEMESTER', enroll, self.alice, self.spring.id)

    def test_not_open_to_non_majors(self):
        self.assertFails('NOT_OPEN_TO_NON_MAJORS', enroll, self.outsider, self.closed.id)

    def test_undergraduate_cannot_take_graduate_course(self):
        self.assertFails('GRADUATE_COURSE_RESTRICTED', enroll, self.alice, self.grad.id)

    def test_master_and_doctoral_can_take_graduate_course(self):
        for sid in ('M001', 'D001'):
            self.assertEqual(enroll(make_user(sid), self.grad.id).course.id, self.grad.id)

    def test_duplicate(self):
        enroll(self.alice, self.db.id)
        self.assertFails('ALREADY_ENROLLED', enroll, self.alice, self.db.id)

    def test_time_conflict(self):
        enroll(self.alice, self.db.id)
        err = self.assertFails('TIME_CONFLICT', enroll, self.alice, self.ai.id)
        self.assertEqual(err.detail['conflicts'][0]['periods'], ['M3'])

    def test_course_full(self):
        enroll(self.alice, self.tiny.id)
        self.assertFails('COURSE_FULL', enroll, self.bob, self.tiny.id)

    def test_credit_limit_18(self):
        for i in range(6):  # 6 門 × 3 學分 = 18
            enroll(self.bob, make_course(f'X{i}', self.teacher, [f'W{i + 1}']).id)
        extra = make_course('X9', self.teacher, ['R9'])
        err = self.assertFails('CREDIT_LIMIT_EXCEEDED', enroll, self.bob, extra.id)
        self.assertEqual(err.detail['current_credits'], 18)

    def test_personal_limit_cannot_exceed_18(self):
        rich = make_user('B009', max_credits=30)
        for i in range(6):
            enroll(rich, make_course(f'Y{i}', self.teacher, [f'W{i + 1}']).id)
        self.assertFails('CREDIT_LIMIT_EXCEEDED', enroll, rich, make_course('Y9', self.teacher, ['R9']).id)

    def test_dropped_courses_do_not_count(self):
        enroll(self.alice, self.db.id)
        drop(self.alice, self.db.id)
        r = enroll(self.alice, self.ai.id)  # CS101 已退選，不再衝堂
        self.assertEqual(r.total_credits, 3)

    def test_no_email_is_skipped(self):
        r = enroll(self.bob, self.db.id)
        self.assertEqual(r.email.status, 'skipped')

    @override_settings(MAIL_BACKEND='bogus-backend')
    def test_mail_failure_keeps_enrollment(self):
        r = enroll(self.alice, self.db.id)
        self.assertEqual(r.email.status, 'failed')
        self.assertTrue(Enrollment.objects.filter(pk=r.enrollment_id, enrollment_status='enrolled').exists())


class DropTests(ServiceTestBase):
    def test_drop_deletes_record_and_reenroll_creates_new(self):
        first = enroll(self.alice, self.db.id).enrollment_id
        r = drop(self.alice, self.db.id)
        self.assertEqual(r.enrollment_id, first)
        self.assertFalse(Enrollment.objects.filter(pk=first).exists())
        self.assertEqual(r.total_credits, 0)
        self.assertEqual(r.email.status, 'logged')
        again = enroll(self.alice, self.db.id).enrollment_id
        self.assertNotEqual(first, again)
        self.assertEqual(Enrollment.objects.count(), 1)

    def test_drop_not_enrolled(self):
        self.assertFails('NOT_ENROLLED', drop, self.alice, self.db.id)

    def test_teacher_cannot_drop(self):
        enroll(self.alice, self.db.id)
        self.assertFails('FORBIDDEN_NOT_STUDENT', drop, self.teacher, self.db.id)

    def test_my_enrollments(self):
        enroll(self.alice, self.db.id)
        enroll(self.alice, self.tiny.id)
        drop(self.alice, self.tiny.id)
        self.assertEqual([e.course_id for e in get_my_enrollments(self.alice)], [self.db.id])
        self.assertEqual(len(get_my_enrollments(self.alice, include_history=True)), 1)


class GradingTests(ServiceTestBase):
    def setUp(self):
        self.e_alice = enroll(self.alice, self.db.id).enrollment_id
        self.e_bob = enroll(self.bob, self.db.id).enrollment_id

    def test_roster_only_for_instructor(self):
        drop(self.bob, self.db.id)
        course, rows = get_roster(self.teacher, self.db.id)
        self.assertEqual([e.student_id for e in rows], ['B001'])
        self.assertFails('FORBIDDEN_NOT_INSTRUCTOR', get_roster, self.other_teacher, self.db.id)
        self.assertFails('FORBIDDEN_NOT_TEACHER', get_roster, self.alice, self.db.id)

    def test_set_score(self):
        set_score(self.teacher, self.e_alice, '88.5')
        self.assertEqual(Enrollment.objects.get(pk=self.e_alice).score, Decimal('88.50'))
        set_score_for_student(self.teacher, self.db.id, 'B002', 70)
        self.assertEqual(Enrollment.objects.get(pk=self.e_bob).score, Decimal('70.00'))
        set_score(self.teacher, self.e_alice, None)
        self.assertIsNone(Enrollment.objects.get(pk=self.e_alice).score)

    def test_student_cannot_set_score(self):
        self.assertFails('FORBIDDEN_NOT_TEACHER', set_score, self.alice, self.e_alice, 100)

    def test_other_teacher_cannot_set_score(self):
        self.assertFails('FORBIDDEN_NOT_INSTRUCTOR', set_score, self.other_teacher, self.e_alice, 100)

    def test_invalid_scores(self):
        for bad in [-1, 100.01, 'abc', 'NaN', 'Infinity', 88.555, True]:
            self.assertFails('INVALID_SCORE', set_score, self.teacher, self.e_alice, bad)

    def test_cannot_grade_after_drop(self):
        drop(self.bob, self.db.id)
        self.assertFails('ENROLLMENT_NOT_FOUND', set_score, self.teacher, self.e_bob, 60)


class CatalogTests(ServiceTestBase):
    def test_search_current_term_only_with_counts(self):
        enroll(self.alice, self.db.id)
        codes = {c.course_code: c for c in search_courses()}
        self.assertNotIn('CS201', codes)       # 下學期課程不顯示
        self.assertEqual(codes['CS101'].enrolled_count, 1)
        self.assertEqual([c.course_code for c in search_courses(keyword='cs10')], ['CS101', 'CS102'])

    def test_keyword_matches_code_prefix_and_word_start_only(self):
        Course.objects.filter(pk=self.db.id).update(course_code='FL101', course_name='English Phonetics')
        Course.objects.filter(pk=self.ai.id).update(course_code='ET102', course_name='Digital Systems (II)')
        codes = lambda kw: [c.course_code for c in search_courses(keyword=kw)]
        self.assertEqual(codes('ET'), ['ET102'])          # 不會比到 Phon"et"ics
        self.assertEqual(codes('pho'), ['FL101'])         # 課名字首
        self.assertEqual(codes('english phon'), ['FL101'])
        self.assertEqual(codes('(II)'), ['ET102'])        # 特殊字元照字面比對
        self.assertEqual(codes('101'), [])                # 課號只比開頭


class AuthTests(ServiceTestBase):
    def test_login_by_id_overwrites_email(self):
        authenticate('B002', 'aaa@gmail.com')
        authenticate('B002', 'bbb@gmail.com')
        self.assertEqual(AppUser.objects.get(pk='B002').email, 'bbb@gmail.com')

    def test_teacher_login_also_overwrites(self):
        authenticate('T001', 't@gmail.com')
        self.assertEqual(AppUser.objects.get(pk='T001').email, 't@gmail.com')

    def test_blank_email_keeps_old_when_validation_off(self):
        authenticate('B001', '')
        self.assertEqual(AppUser.objects.get(pk='B001').email, 'alice@example.com')

    def test_wrong_id(self):
        self.assertFails('INVALID_CREDENTIALS', authenticate, 'NOPE', 'x@gmail.com')

    @override_settings(LOGIN_EMAIL_VALIDATION=True)
    def test_email_validation_when_enabled(self):
        self.assertFails('INVALID_EMAIL', authenticate, 'B001', '')
        self.assertFails('INVALID_EMAIL', authenticate, 'B001', 'not-an-email')
        self.assertFails('INVALID_EMAIL', authenticate, 'B001', 'x@example.com')
        self.assertFails('INVALID_EMAIL', authenticate, 'B001', 'x@yahoo.com')
        self.assertFails('INVALID_EMAIL', authenticate, 'B001', 'x@ntust.edu.tw')
        self.assertFails('INVALID_EMAIL', authenticate, 'B001', 'x@evil-gmail.com')
        for ok in ('ok@gmail.com', 'ok@yahoo.com.tw', 'ok@mail.ntust.edu.tw', 'OK@Gmail.COM'):
            authenticate('B001', ok)
            self.assertEqual(AppUser.objects.get(pk='B001').email, ok)


@override_settings(TERM_OVERRIDE='115-1', MAIL_BACKEND='console')
class ConcurrencyTests(TransactionTestCase):
    """真正的多執行緒、多連線併發：驗證列鎖使規則在同時請求下仍成立。"""

    def setUp(self):
        wipe_legacy_tables()
        self.teacher = make_user('T001', role='teacher')

    def tearDown(self):
        wipe_legacy_tables()

    def run_concurrently(self, calls):
        barrier = threading.Barrier(len(calls))
        results = [None] * len(calls)

        def worker(i, fn, args):
            try:
                barrier.wait()
                results[i] = ('ok', fn(*args))
            except ServiceError as e:
                results[i] = ('fail', e.code)
            except Exception as e:  # noqa: BLE001
                results[i] = ('error', repr(e))
            finally:
                close_old_connections()
                connection.close()

        threads = [threading.Thread(target=worker, args=(i, fn, args)) for i, (fn, args) in enumerate(calls)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertFalse([r for r in results if r[0] == 'error'], results)
        return results

    def test_last_seat_many_students(self):
        course = make_course('C1', self.teacher, ['M1'], cap=1)
        students = [make_user(f'S{i:02d}') for i in range(8)]
        results = self.run_concurrently([(enroll, (s, course.id)) for s in students])
        self.assertEqual(sum(r[0] == 'ok' for r in results), 1)
        self.assertEqual({r[1] for r in results if r[0] == 'fail'}, {'COURSE_FULL'})
        self.assertEqual(Enrollment.objects.filter(course=course, enrollment_status='enrolled').count(), 1)

    def test_same_student_credit_limit(self):
        s = make_user('S01')
        for i in range(5):  # 先選 15 學分
            enroll(s, make_course(f'B{i}', self.teacher, [f'W{i + 1}']).id)
        extra = [make_course(f'E{i}', self.teacher, [f'F{i + 1}']) for i in range(4)]
        results = self.run_concurrently([(enroll, (s, c.id)) for c in extra])
        self.assertEqual(sum(r[0] == 'ok' for r in results), 1)
        self.assertEqual({r[1] for r in results if r[0] == 'fail'}, {'CREDIT_LIMIT_EXCEEDED'})

    def test_same_student_time_conflict(self):
        s = make_user('S01')
        clashing = [make_course(f'K{i}', self.teacher, ['T5']) for i in range(4)]
        results = self.run_concurrently([(enroll, (s, c.id)) for c in clashing])
        self.assertEqual(sum(r[0] == 'ok' for r in results), 1)
        self.assertEqual({r[1] for r in results if r[0] == 'fail'}, {'TIME_CONFLICT'})

    def test_same_student_same_course_double_submit(self):
        s = make_user('S01')
        course = make_course('D1', self.teacher, ['M1'])
        results = self.run_concurrently([(enroll, (s, course.id))] * 5)
        self.assertEqual(sum(r[0] == 'ok' for r in results), 1)
        self.assertEqual(Enrollment.objects.filter(student=s, course=course).count(), 1)


class StrictIdTests(ServiceTestBase):
    """模擬發現：course_id=1.5 曾被 int() 截斷成 1 而加選到錯誤課程。"""

    def test_non_integer_ids_rejected(self):
        for bad in [float(self.db.id) + 0.5, float(self.db.id), True, [self.db.id], f'{self.db.id}.0', '-1', 0, None]:
            self.assertFails('COURSE_NOT_FOUND', enroll, self.alice, bad)
        self.assertFalse(Enrollment.objects.exists())

    def test_digit_string_and_int_accepted(self):
        enroll(self.alice, str(self.db.id))
        enroll(self.alice, self.tiny.id)
        self.assertEqual(Enrollment.objects.count(), 2)

    def test_score_enrollment_id_strict(self):
        eid = enroll(self.alice, self.db.id).enrollment_id
        self.assertFails('ENROLLMENT_NOT_FOUND', set_score, self.teacher, float(eid) + 0.5, 90)
