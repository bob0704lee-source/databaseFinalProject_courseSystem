"""
併發加選壓力測試：驗證 FOR UPDATE 列鎖在多人同時加選下仍維持名額、學分上限與防衝堂規則。

只允許在名稱以 _sim 結尾的資料庫執行（會新增並刪除選課紀錄、暫時修改課程上限）。

用法（於 backend 目錄）：
    DB_NAME=databaseProject_sim python manage.py race_test
    DB_NAME=databaseProject_sim python manage.py race_test --control
    DB_NAME=databaseProject_sim python manage.py race_test --http http://127.0.0.1:8001

測試項目（皆以多執行緒＋Barrier 同時送出，每個執行緒使用獨立的 PostgreSQL 連線）：
  1. 全體學生同時搶同一門課（上限暫設 5／6／7）→ 資料庫人數不得超過上限；有人因額滿被拒時，人數須剛好等於上限
  2. 同一學生同時送出 10 次加選 → 只成功 1 次、資料庫只有 1 筆
  3. 同一學生同時加選兩門衝堂課（各 3 次）→ 只成功 1 門
  4. 已選 15 學分的學生同時加選 3 門 3 學分課 → 只成功 1 門，總學分 ≤ 18
  --control：對照組，暫時讓 select_for_update 失效再跑第 1 項，示範沒有列鎖時會超收（不計入通過與否）
  --http URL：端對端測試。每位學生以各自的 session 登入，再同時以 HTTP 加選同一門課。
              URL 指向的 Django 伺服器必須連到同一個 _sim 資料庫，例如另開：
              DB_NAME=databaseProject_sim MAIL_BACKEND=console python manage.py runserver 127.0.0.1:8001
              （登入會依規則覆寫模擬資料庫中學生的 email）

輸出：每項 PASS／FAIL 與實際結果；任一項失敗時指令以錯誤結束。
清理：無論成功或中途失敗，都會刪除測試期間新增的選課紀錄並還原課程上限；寄信一律改用 console，不會寄出 Gmail。
"""

import logging
import threading
from collections import Counter
from contextlib import contextmanager

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import connections
from django.db.models.query import QuerySet

from registration.models import AppUser, Course, CourseLevel, Enrollment, EnrollmentStatus, Role
from registration.services import enroll
from registration.services.errors import ServiceError
from registration.services.term import current_term

DEMO_CAPS = (5, 6, 7)


class Command(BaseCommand):
    help = '併發加選壓力測試（僅限 _sim 資料庫）'

    def add_arguments(self, parser):
        parser.add_argument('--control', action='store_true', help='加跑對照組：拿掉列鎖示範超收')
        parser.add_argument('--http', metavar='URL', help='加跑端對端 HTTP 測試（伺服器需連到同一個 _sim 資料庫）')

    # ------------------------------------------------------------------ 主流程
    def handle(self, *args, control=False, http=None, **opts):
        db_name = settings.DATABASES['default']['NAME']
        if not str(db_name).endswith('_sim'):
            raise CommandError(f'只允許在 _sim 資料庫執行（目前為 {db_name}）。請設定 DB_NAME=databaseProject_sim。')

        settings.MAIL_BACKEND = 'console'
        logging.disable(logging.CRITICAL)  # console 寄信內容不輸出

        self.term = current_term()
        self.sem = self.term.course_semester
        self.students = list(AppUser.objects.filter(role=Role.STUDENT).order_by('user_id'))
        self.results = []
        pre_ids = set(Enrollment.objects.values_list('id', flat=True))
        caps = dict(Course.objects.values_list('id', 'enrollment_cap'))
        self.stdout.write(f'資料庫：{db_name}　學期：{self.term}　學生 {len(self.students)} 人　'
                          f'既有選課 {len(pre_ids)} 筆\n')

        try:
            self.test_same_course()
            self.test_double_click()
            self.test_time_conflict()
            self.test_credit_limit()
            if control:
                self.test_control()
            if http:
                self.test_http(http.rstrip('/'))
        finally:
            Enrollment.objects.exclude(pk__in=pre_ids).delete()
            for cid, cap in caps.items():
                Course.objects.filter(pk=cid).exclude(enrollment_cap=cap).update(enrollment_cap=cap)
            logging.disable(logging.NOTSET)

        left = Enrollment.objects.count()
        self.report('清理', left == len(pre_ids), f'測試後選課筆數 {left}（測試前 {len(pre_ids)}），課程上限已還原')
        passed = sum(self.results)
        self.stdout.write(f'\n總結：{passed}/{len(self.results)} 通過')
        if passed != len(self.results):
            raise CommandError('有測試未通過')

    # ------------------------------------------------------------------ 工具
    def report(self, name, ok, detail):
        self.results.append(bool(ok))
        style = self.style.SUCCESS if ok else self.style.ERROR
        self.stdout.write(style(f'[{"PASS" if ok else "FAIL"}] {name}') + f' — {detail}')

    @staticmethod
    def race(jobs):
        """jobs: [(student, course_id)]，全部等齊後同時呼叫 enroll；回傳 [(結果代碼, enrollment_id)]。"""
        barrier = threading.Barrier(len(jobs))
        out = [None] * len(jobs)

        def run(i, student, course_id):
            try:
                barrier.wait()
                out[i] = ('OK', enroll(student, course_id).enrollment_id)
            except ServiceError as exc:
                out[i] = (exc.code, None)
            except Exception as exc:  # noqa: BLE001
                out[i] = (f'EXC:{type(exc).__name__}', None)
            finally:
                connections.close_all()

        threads = [threading.Thread(target=run, args=(i, s, c)) for i, (s, c) in enumerate(jobs)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        return out

    @staticmethod
    def drop_ids(out):
        Enrollment.objects.filter(pk__in=[i for _, i in out if i]).delete()

    def enrolled_count(self, course):
        return Enrollment.objects.filter(course=course, academic_year=self.term.academic_year,
                                         enrollment_status=EnrollmentStatus.ENROLLED).count()

    def eligible(self, student, course):
        """系所／層級資格（不含衝堂、學分、名額）。"""
        if course.offering_department != student.department and not course.open_to_non_majors:
            return False
        return not (student.user_id.startswith('B') and course.course_level == CourseLevel.GRADUATE)

    def free_students(self):
        busy = set(Enrollment.objects.values_list('student_id', flat=True))
        return [s for s in self.students if s.user_id not in busy]

    def open_course(self):
        """全體學生都可能選的課：本學期、學士班、開放外系，取已選人數最少者。"""
        candidates = Course.objects.filter(semester=self.sem, course_level=CourseLevel.UNDERGRADUATE,
                                           open_to_non_majors=True).order_by('id')
        if not candidates:
            raise CommandError('找不到本學期開放外系的學士班課程')
        return min(candidates, key=self.enrolled_count)

    @staticmethod
    def periods(course):
        return {s.day_period for s in course.schedules.all()}

    @contextmanager
    def cap(self, course, value):
        original = Course.objects.get(pk=course.pk).enrollment_cap
        Course.objects.filter(pk=course.pk).update(enrollment_cap=value)
        try:
            yield
        finally:
            Course.objects.filter(pk=course.pk).update(enrollment_cap=original)

    # ------------------------------------------------------------------ 1. 多人搶同一門課
    def run_same_course(self, course, cap):
        with self.cap(course, cap):
            before = self.enrolled_count(course)
            out = self.race([(s, course.id) for s in self.students])
            after = self.enrolled_count(course)
        self.drop_ids(out)
        return Counter(c for c, _ in out), before, after

    def test_same_course(self):
        course = self.open_course()
        for cap in DEMO_CAPS:
            codes, before, after = self.run_same_course(course, cap)
            unexpected = {k: v for k, v in codes.items() if k.startswith('EXC')}
            # 不得超收；若有人因額滿被拒，人數必須剛好等於上限（名額沒有被浪費）
            ok = after <= cap and (codes['COURSE_FULL'] == 0 or after == cap) \
                and codes['OK'] == after - before and not unexpected
            self.report(f'1 {len(self.students)} 人同時搶 {course.course_code}（上限 {cap}）', ok,
                       f'結果 {dict(codes)}，資料庫實際人數 {after}')

    # ------------------------------------------------------------------ 2. 同一學生連點
    def test_double_click(self):
        course = self.open_course()
        student = next(s for s in self.free_students() if self.eligible(s, course))
        out = self.race([(student, course.id)] * 10)
        codes = Counter(c for c, _ in out)
        rows = Enrollment.objects.filter(student=student, course=course).count()
        self.report('2 同一學生同時送出 10 次加選', codes['OK'] == 1 and rows == 1,
                   f'結果 {dict(codes)}，資料庫筆數 {rows}')
        self.drop_ids(out)

    # ------------------------------------------------------------------ 3. 同時加選兩門衝堂課
    def test_time_conflict(self):
        courses = list(Course.objects.filter(semester=self.sem).prefetch_related('schedules').order_by('id'))
        pair = None
        for s in self.free_students():
            mine = [c for c in courses if self.eligible(s, c)]
            pair = next(((s, a, b) for i, a in enumerate(mine) for b in mine[i + 1:]
                         if self.periods(a) & self.periods(b)), None)
            if pair:
                break
        if not pair:
            self.report('3 同時加選兩門衝堂課', False, '找不到可測試的衝堂課程組合')
            return
        student, a, b = pair
        out = self.race([(student, a.id), (student, b.id)] * 3)
        codes = Counter(c for c, _ in out)
        rows = Enrollment.objects.filter(student=student, course__in=[a, b]).count()
        self.report(f'3 {student.user_id} 同時加選衝堂的 {a.course_code} 與 {b.course_code}（各 3 次）',
                   codes['OK'] == 1 and rows == 1, f'結果 {dict(codes)}，資料庫筆數 {rows}')
        self.drop_ids(out)

    # ------------------------------------------------------------------ 4. 學分上限
    def test_credit_limit(self):
        courses = list(Course.objects.filter(semester=self.sem, credits=3)
                       .prefetch_related('schedules').order_by('id'))
        plan, student = None, None
        for s in self.free_students():
            used, chosen = set(), []
            for c in courses:
                if self.eligible(s, c) and not (self.periods(c) & used):
                    chosen.append(c)
                    used |= self.periods(c)
                if len(chosen) == 8:
                    break
            if len(chosen) == 8:
                plan, student = chosen, s
                break
        if not plan:
            self.report('4 學分上限併發', False, '找不到可湊滿 8 門不衝堂課程的學生')
            return
        base = [enroll(student, c.id).enrollment_id for c in plan[:5]]
        before = sum(c.credits for c in plan[:5])
        out = self.race([(student, c.id) for c in plan[5:]])
        codes = Counter(c for c, _ in out)
        after = sum(e.course.credits for e in Enrollment.objects.filter(student=student).select_related('course'))
        self.report(f'4 {student.user_id} 已選 {before} 學分，同時加選 3 門 3 學分課',
                   after <= 18 and codes['OK'] == (18 - before) // 3,
                   f'結果 {dict(codes)}，最終 {after} 學分')
        self.drop_ids(out)
        Enrollment.objects.filter(pk__in=base).delete()

    # ------------------------------------------------------------------ 對照組
    def test_control(self):
        course = self.open_course()
        original = QuerySet.select_for_update
        QuerySet.select_for_update = lambda self, *a, **k: self  # 模擬沒有加鎖的寫法
        try:
            counts = [self.run_same_course(course, cap)[2] for cap in DEMO_CAPS]
        finally:
            QuerySet.select_for_update = original
        over = any(n > cap for n, cap in zip(counts, DEMO_CAPS))
        self.stdout.write(self.style.WARNING('[INFO] 對照組（拿掉 FOR UPDATE）') +
                          f' — 上限 {list(DEMO_CAPS)}，實際人數 {counts}'
                          f'{"：發生超收，證明測試能偵測到鎖失效" if over else "：本次未觀察到超收，可再執行一次"}')

    # ------------------------------------------------------------------ 端對端 HTTP
    def test_http(self, base_url):
        try:
            import requests
        except ImportError:
            self.report('HTTP 端對端', False, '需要 requests 套件')
            return
        try:
            requests.get(f'{base_url}/api/auth/csrf', timeout=5).raise_for_status()
        except requests.RequestException as exc:
            self.report('HTTP 端對端', False, f'無法連線到 {base_url}：{exc}')
            return

        def login(user_id):
            s = requests.Session()
            s.get(f'{base_url}/api/auth/csrf', timeout=10)
            r = s.post(f'{base_url}/api/auth/login',
                       json={'email': f'{user_id.lower()}@example.com', 'password': user_id},
                       headers={'X-CSRFToken': s.cookies.get('csrftoken')}, timeout=10)
            r.raise_for_status()
            return s

        sessions = [(u.user_id, login(u.user_id)) for u in self.students]
        course = self.open_course()
        pre_course_ids = set(Enrollment.objects.filter(course=course).values_list('id', flat=True))
        for cap in DEMO_CAPS:
            with self.cap(course, cap):
                before = self.enrolled_count(course)
                barrier = threading.Barrier(len(sessions))
                out = [None] * len(sessions)

                def run(i, uid, s):
                    barrier.wait()
                    r = s.post(f'{base_url}/api/student/enrollments', json={'course_id': course.id},
                               headers={'X-CSRFToken': s.cookies.get('csrftoken'), 'X-App-User': uid},
                               timeout=60)
                    is_json = r.headers.get('content-type', '').startswith('application/json')
                    out[i] = (r.status_code, (r.json().get('code') if is_json else None) or
                              ('OK' if r.status_code == 201 else '?'))

                threads = [threading.Thread(target=run, args=(i, uid, s)) for i, (uid, s) in enumerate(sessions)]
                for t in threads:
                    t.start()
                for t in threads:
                    t.join()
                after = self.enrolled_count(course)
            codes = Counter(c for _, c in out)
            statuses = Counter(st for st, _ in out)
            ok = after <= cap and (codes['COURSE_FULL'] == 0 or after == cap) and statuses[201] == after - before
            self.report(f'HTTP {len(sessions)} 人各自登入後同時加選 {course.course_code}（上限 {cap}）', ok,
                       f'HTTP {dict(statuses)}，結果 {dict(codes)}，資料庫實際人數 {after}')
            # 刪除本輪新增的紀錄，讓下一輪從相同狀態開始
            Enrollment.objects.filter(course=course).exclude(pk__in=pre_course_ids).delete()
