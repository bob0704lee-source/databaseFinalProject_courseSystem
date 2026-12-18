"""
新增展示用課程：每系 3 門上學期課程，時段刻意與同系現有課程衝堂，方便展示防衝堂檢核。

用法：
    python manage.py seed_demo_courses            # 新增（已存在的課號會略過，可重複執行）
    python manage.py seed_demo_courses --dry-run  # 只列出將新增的課程，不寫入
    python manage.py seed_demo_courses --remove   # 移除這批課程（僅限沒有任何選課紀錄者）

授課教師須已存在於 users（來自 backup.dump）；全部在同一個交易中完成，任何一筆失敗即全部不寫入。
"""

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from registration.models import AppUser, Course, CourseSchedule, Enrollment

OPEN_NOTE = '開放外系選修'

FL = 'Applied Foreign Languages'
AD = 'Architecture'
CS = 'Computer Science and Information Engineering'
ET = 'Electronic and Computer Engineering'
IM = 'Industrial Management'

# (課號, 課名, 類型, 學分, 層級, 系所, 教師, 人數上限, 開放外系, 時段, 教室, 大綱)
DEMO_COURSES = [
    # 應用外語系
    ('FL2105301', 'English Grammar and Composition (I)', 'Required', 2, 'Undergraduate', FL, 'T008', 40, False,
     ['M3', 'M4'], 'T4-302',
     'Builds accurate sentence structure and paragraph writing through grammar review and guided composition.'),
    ('FL2307701', 'Japanese (I)', 'Elective', 2, 'Undergraduate', FL, 'T007', 35, True,
     ['T3', 'T4'], 'T4-305',
     'Introduces hiragana, katakana, basic grammar, and everyday conversation in Japanese.'),
    ('FL4210701', 'Cross-Cultural Communication', 'Elective', 3, 'Undergraduate', FL, 'T009', 32, True,
     ['F2', 'F3', 'F4'], 'T4-401',
     'Examines cultural values, verbal and nonverbal communication, and intercultural competence in global settings.'),
    # 建築系
    ('AD1302301', 'Architectural Design (I)', 'Required', 3, 'Undergraduate', AD, 'T024', 40, False,
     ['W6', 'W7', 'W8'], 'RB-506',
     'Studio course on spatial composition, site analysis, and design development through models and drawings.'),
    ('AD2105701', 'Building Materials and Construction', 'Elective', 3, 'Undergraduate', AD, 'T022', 38, False,
     ['T2', 'T3', 'T4'], 'T4-306',
     'Covers properties of concrete, steel, timber, and masonry, and their construction methods and details.'),
    ('AD5307701', 'Urban Design and Planning Theory', 'Elective', 3, 'Graduate', AD, 'T026', 25, True,
     ['W3', 'W4'], 'RB-708',
     'Reviews urban form theories, public space design, and planning strategies for sustainable cities.'),
    # 資訊工程系
    ('CS2004301', 'Discrete Mathematics', 'Required', 3, 'Undergraduate', CS, 'T013', 50, False,
     ['W6', 'W7', 'W8'], 'TR-411',
     'Covers logic, sets, relations, combinatorics, graph theory, and proof techniques for computer science.'),
    ('CS3012701', 'Database Systems', 'Elective', 3, 'Undergraduate', CS, 'T016', 45, True,
     ['M6', 'M7', 'M8'], 'TR-412',
     'Introduces the relational model, SQL, normalization, indexing, transactions, and concurrency control.'),
    ('CS5112701', 'Natural Language Processing', 'Elective', 3, 'Graduate', CS, 'T012', 30, False,
     ['R7', 'R8', 'R9'], 'TR-509',
     'Explores language modeling, sequence labeling, transformers, and large language model applications.'),
    # 電子工程系
    ('ET2103301', 'Electronic Circuits (I)', 'Required', 3, 'Undergraduate', ET, 'T017', 45, False,
     ['M2', 'M3', 'M4'], 'IB-403',
     'Analyzes diodes, BJT and MOSFET amplifiers, biasing, and small-signal models.'),
    ('ET3302701', 'Embedded Systems', 'Elective', 3, 'Undergraduate', ET, 'T021', 40, True,
     ['F6', 'F7', 'F8'], 'IB-506',
     'Covers microcontroller architecture, peripherals, interrupts, and real-time embedded programming.'),
    ('ET5208701', 'VLSI Design Automation', 'Elective', 3, 'Graduate', ET, 'T019', 28, False,
     ['R3', 'R4'], 'IB-602',
     'Studies algorithms for logic synthesis, placement, routing, and timing analysis in chip design.'),
    # 工業管理系
    ('IM2105301', 'Operations Research (I)', 'Required', 3, 'Undergraduate', IM, 'T005', 45, False,
     ['T2', 'T3', 'T4'], 'MA-210',
     'Introduces linear programming, the simplex method, duality, and transportation and assignment models.'),
    ('IM3208701', 'Production and Inventory Management', 'Elective', 3, 'Undergraduate', IM, 'T006', 40, False,
     ['T6', 'T7', 'T8'], 'MA-305',
     'Covers demand forecasting, aggregate planning, MRP, scheduling, and inventory control models.'),
    ('IM4601701', 'Information Systems Analysis and Design', 'Elective', 3, 'Undergraduate', IM, 'T004', 42, True,
     ['W8', 'W9', 'W10'], 'MA-417',
     'Teaches requirements analysis, process and data modeling, UML, and system design methods.'),
]

SEMESTER = '1'


class Command(BaseCommand):
    help = '新增展示用課程（每系 3 門，上學期，時段與同系課程衝堂）'

    def add_arguments(self, parser):
        parser.add_argument('--dry-run', action='store_true', help='只列出，不寫入')
        parser.add_argument('--remove', action='store_true', help='移除這批課程（須無選課紀錄）')

    def handle(self, *args, dry_run=False, remove=False, **opts):
        codes = [row[0] for row in DEMO_COURSES]
        if remove:
            return self._remove(codes, dry_run)

        teachers = {row[6] for row in DEMO_COURSES}
        found = set(AppUser.objects.filter(user_id__in=teachers, role='teacher').values_list('user_id', flat=True))
        if teachers - found:
            raise CommandError(f'找不到授課教師：{sorted(teachers - found)}（請先還原 backup.dump）')

        existing = set(Course.objects.filter(course_code__in=codes, semester=SEMESTER)
                       .values_list('course_code', flat=True))
        added = 0
        with transaction.atomic():
            for (code, name, ctype, credits, level, dept, teacher, cap, open_, periods, room, outline) in DEMO_COURSES:
                if code in existing:
                    self.stdout.write(f'略過（已存在）{code} {name}')
                    continue
                self.stdout.write(f'新增 {code} {name}  {" ".join(periods)}  {room}  {teacher}')
                if dry_run:
                    continue
                course = Course.objects.create(
                    course_code=code, course_name=name, course_type=ctype, credits=credits,
                    instructor_id=teacher, enrollment_cap=cap, course_level=level,
                    offering_department=dept, semester=SEMESTER,
                    notes=OPEN_NOTE if open_ else None, outline=outline, open_to_non_majors=open_,
                )
                CourseSchedule.objects.bulk_create(
                    [CourseSchedule(course=course, day_period=p, classroom=room) for p in periods]
                )
                added += 1
        verb = '將新增' if dry_run else '已新增'
        self.stdout.write(self.style.SUCCESS(f'{verb} {added if not dry_run else len(codes) - len(existing)} 門課程'))

    def _remove(self, codes, dry_run):
        qs = Course.objects.filter(course_code__in=codes, semester=SEMESTER)
        used = set(Enrollment.objects.filter(course__in=qs).values_list('course__course_code', flat=True))
        if used:
            raise CommandError(f'以下課程已有選課紀錄，請先退選再移除：{sorted(used)}')
        n = qs.count()
        if not dry_run:
            with transaction.atomic():
                CourseSchedule.objects.filter(course__in=qs).delete()
                qs.delete()
        self.stdout.write(self.style.SUCCESS(f'{"將移除" if dry_run else "已移除"} {n} 門課程'))
