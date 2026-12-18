"""API 層測試：session 登入、CSRF、HTTP 狀態碼、錯誤訊息格式、RBAC。"""

import json

from django.test import Client, override_settings

from .models import AppUser, Enrollment
from .tests import ServiceTestBase


@override_settings(TERM_OVERRIDE='115-1', MAIL_BACKEND='console', LOGIN_EMAIL_VALIDATION=False, DEBUG=True)
class ApiTestBase(ServiceTestBase):
    def setUp(self):
        self.c = Client()

    def login(self, user_id, email='me@gmail.com'):
        r = self.post('/api/auth/login', {'email': email, 'password': user_id})
        self.assertEqual(r.status_code, 200, r.content)
        return r

    def post(self, url, data=None):
        return self.c.post(url, json.dumps(data or {}), content_type='application/json')

    def put(self, url, data=None):
        return self.c.put(url, json.dumps(data or {}), content_type='application/json')


class AuthApiTests(ApiTestBase):
    def test_me_before_and_after_login_and_logout(self):
        self.assertIsNone(self.c.get('/api/auth/me').json()['user'])
        body = self.login('B002', 'bbb@gmail.com').json()
        self.assertEqual(body['user']['user_id'], 'B002')
        self.assertEqual(body['term']['academic_year'], '115-1')
        self.assertEqual(self.c.get('/api/auth/me').json()['user']['email'], 'bbb@gmail.com')
        self.post('/api/auth/logout')
        self.assertIsNone(self.c.get('/api/auth/me').json()['user'])

    def test_wrong_password(self):
        r = self.post('/api/auth/login', {'email': 'x@gmail.com', 'password': 'NOPE'})
        self.assertEqual(r.status_code, 401)
        self.assertEqual(r.json()['message'], '密碼輸入錯誤。')

    def test_requires_login(self):
        r = self.c.get('/api/courses')
        self.assertEqual((r.status_code, r.json()['code']), (401, 'NOT_AUTHENTICATED'))

    def test_demo_accounts_has_no_email_and_only_in_debug(self):
        AppUser.objects.filter(pk='B001').update(email='secret@gmail.com')
        accounts = self.c.get('/api/auth/demo-accounts').json()['accounts']
        self.assertTrue(accounts)
        self.assertTrue(all('email' not in a for a in accounts))
        with override_settings(DEBUG=False):
            self.assertEqual(self.c.get('/api/auth/demo-accounts').status_code, 404)

    def test_csrf_enforced(self):
        c = Client(enforce_csrf_checks=True)
        payload = json.dumps({'email': 'a@gmail.com', 'password': 'B001'})
        r = c.post('/api/auth/login', payload, content_type='application/json')
        self.assertEqual(r.status_code, 403)  # 沒有 CSRF token
        token = c.get('/api/auth/csrf').json()['csrfToken']
        r = c.post('/api/auth/login', payload, content_type='application/json', HTTP_X_CSRFTOKEN=token)
        self.assertEqual(r.status_code, 200)

    def test_cannot_impersonate_via_body(self):
        self.login('B002')
        r = self.post('/api/student/enrollments', {'course_id': self.db.id, 'student_id': 'B001'})
        self.assertEqual(r.status_code, 201)
        self.assertEqual(Enrollment.objects.get(pk=r.json()['enrollment_id']).student_id, 'B002')


class StudentApiTests(ApiTestBase):
    def test_stale_tab_identity_is_rejected(self):
        # 同一瀏覽器：分頁 A 以 B001 登入，分頁 B 改登 B002 → 分頁 A 仍以為自己是 B001
        self.login('B001')
        self.login('B002')
        r = self.c.post('/api/student/enrollments', json.dumps({'course_id': self.db.id}),
                        content_type='application/json', headers={'X-App-User': 'B001'})
        self.assertEqual(r.status_code, 409)
        self.assertEqual(r.json()['code'], 'SESSION_USER_CHANGED')
        self.assertEqual(r.json()['detail']['current_user_id'], 'B002')
        self.assertFalse(Enrollment.objects.exists())  # 沒有幫 B002 加選
        # 身分相符則正常執行
        r = self.c.post('/api/student/enrollments', json.dumps({'course_id': self.db.id}),
                        content_type='application/json', headers={'X-App-User': 'B002'})
        self.assertEqual(r.status_code, 201)

    def test_enroll_list_drop_flow(self):
        self.login('B001', 'alice@gmail.com')
        r = self.post('/api/student/enrollments', {'course_id': self.db.id})
        self.assertEqual(r.status_code, 201)
        body = r.json()
        self.assertEqual(body['total_credits'], 3)
        self.assertEqual(body['email'], {'status': 'logged', 'recipient': 'alice@gmail.com', 'error': None})

        mine = self.c.get('/api/student/enrollments').json()
        self.assertEqual(mine['total_credits'], 3)
        self.assertEqual(mine['credit_limit'], 18)
        self.assertEqual(mine['enrollments'][0]['course']['schedules'][0]['day_period'], 'M1')

        courses = {c['course_code']: c for c in self.c.get('/api/courses').json()['courses']}
        self.assertTrue(courses['CS101']['is_enrolled'])
        self.assertEqual(courses['CS101']['enrolled_count'], 1)

        r = self.c.delete(f'/api/student/enrollments/{self.db.id}')
        self.assertEqual(r.status_code, 200)
        self.assertEqual(Enrollment.objects.count(), 0)

    def test_rule_violation_returns_409_with_message(self):
        self.login('B001')
        self.post('/api/student/enrollments', {'course_id': self.db.id})
        r = self.post('/api/student/enrollments', {'course_id': self.ai.id})
        self.assertEqual(r.status_code, 409)
        body = r.json()
        self.assertEqual(body['code'], 'TIME_CONFLICT')
        self.assertIn('衝堂', body['message'])
        self.assertIn('conflicts', body['message_en'])

    def test_graduate_restriction_via_api(self):
        self.login('B001')
        r = self.post('/api/student/enrollments', {'course_id': self.grad.id})
        self.assertEqual((r.status_code, r.json()['code']), (409, 'GRADUATE_COURSE_RESTRICTED'))

    def test_course_search_filters(self):
        self.login('B001')
        r = self.c.get('/api/courses', {'keyword': 'CS10'}).json()
        self.assertEqual([c['course_code'] for c in r['courses']], ['CS101', 'CS102'])

    def test_teacher_cannot_use_student_endpoints(self):
        self.login('T001')
        r = self.post('/api/student/enrollments', {'course_id': self.db.id})
        self.assertEqual((r.status_code, r.json()['code']), (403, 'FORBIDDEN_NOT_STUDENT'))

    def test_bad_json(self):
        self.login('B001')
        r = self.c.post('/api/student/enrollments', 'not json', content_type='application/json')
        self.assertEqual(r.status_code, 400)

    def test_wrong_method(self):
        self.login('B001')
        self.assertEqual(self.c.get(f'/api/student/enrollments/{self.db.id}').status_code, 405)


class TeacherApiTests(ApiTestBase):
    def setUp(self):
        super().setUp()
        self.login('B001')
        self.eid = self.post('/api/student/enrollments', {'course_id': self.db.id}).json()['enrollment_id']
        self.post('/api/auth/logout')

    def test_courses_roster_and_score(self):
        self.login('T001')
        mine = self.c.get('/api/teacher/courses').json()['courses']
        self.assertEqual({c['course_code'] for c in mine}, {'CS101', 'CS102', 'CS201', 'CS401', 'CS501'})
        cs101 = next(c for c in mine if c['course_code'] == 'CS101')
        self.assertEqual(cs101['enrolled_count'], 1)

        roster = self.c.get(f'/api/teacher/courses/{self.db.id}/roster').json()
        self.assertEqual(roster['students'][0]['student']['user_id'], 'B001')

        r = self.put(f'/api/teacher/enrollments/{self.eid}/score', {'score': 91.5})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()['enrollment']['score'], 91.5)

        r = self.put(f'/api/teacher/enrollments/{self.eid}/score', {'score': 150})
        self.assertEqual((r.status_code, r.json()['code']), (400, 'INVALID_SCORE'))

    def test_other_teacher_forbidden(self):
        self.login('T002')
        self.assertEqual(self.c.get(f'/api/teacher/courses/{self.db.id}/roster').status_code, 403)
        r = self.put(f'/api/teacher/enrollments/{self.eid}/score', {'score': 60})
        self.assertEqual((r.status_code, r.json()['code']), (403, 'FORBIDDEN_NOT_INSTRUCTOR'))

    def test_student_cannot_grade(self):
        self.login('B001')
        r = self.put(f'/api/teacher/enrollments/{self.eid}/score', {'score': 100})
        self.assertEqual((r.status_code, r.json()['code']), (403, 'FORBIDDEN_NOT_TEACHER'))
        self.assertIsNone(Enrollment.objects.get(pk=self.eid).score)

    def test_missing_score(self):
        self.login('T001')
        self.assertEqual(self.put(f'/api/teacher/enrollments/{self.eid}/score', {}).status_code, 400)
