"""
選課系統資料模型。

這四張表在 PostgreSQL 中已存在（由 backup.dump 還原），因此設為 managed = False：
Django 不會自動建立或刪除它們。對這些表的結構調整一律寫在 migrations 內的 RunSQL，
確保變更有紀錄且可回復。

資料庫層的約束（CHECK / UNIQUE / FK）是最後一道防線；
學分上限、衝堂、名額、學期與角色權限等業務規則由 registration.services 負責，
網頁 API 與 LangGraph Agent 工具都必須呼叫同一套服務函式。
"""

from django.db import models


class Role(models.TextChoices):
    STUDENT = 'student', 'Student'
    TEACHER = 'teacher', 'Teacher'


class AppUser(models.Model):
    """學生與教師（資料表 users）。命名為 AppUser 以避免與 Django 內建 auth User 混淆。"""

    user_id = models.CharField(primary_key=True, max_length=20)
    name = models.CharField(max_length=100)
    department = models.CharField(max_length=100)
    grade = models.IntegerField(null=True, blank=True)
    max_credits = models.IntegerField(null=True, blank=True, default=18)
    role = models.CharField(max_length=20, choices=Role.choices)
    email = models.EmailField(max_length=255, null=True, blank=True)

    class Meta:
        managed = False
        db_table = 'users'

    def __str__(self):
        return f'{self.user_id} {self.name}'

    @property
    def is_student(self):
        return self.role == Role.STUDENT

    @property
    def is_teacher(self):
        return self.role == Role.TEACHER


class CourseType(models.TextChoices):
    REQUIRED = 'Required', 'Required'
    ELECTIVE = 'Elective', 'Elective'


class CourseLevel(models.TextChoices):
    UNDERGRADUATE = 'Undergraduate', 'Undergraduate'
    GRADUATE = 'Graduate', 'Graduate'


class Course(models.Model):
    """課程（資料表 courses）。semester 為 '1'（上學期）或 '2'（下學期），不含學年度。"""

    id = models.AutoField(primary_key=True)
    course_code = models.CharField(max_length=20)
    course_name = models.CharField(max_length=200)
    course_type = models.CharField(max_length=20, choices=CourseType.choices)
    credits = models.IntegerField()
    instructor = models.ForeignKey(
        AppUser,
        on_delete=models.PROTECT,
        db_column='instructor_id',
        related_name='taught_courses',
    )
    enrollment_cap = models.IntegerField()
    course_level = models.CharField(max_length=20, choices=CourseLevel.choices)
    offering_department = models.CharField(max_length=100)
    semester = models.CharField(max_length=20)
    notes = models.TextField(null=True, blank=True)
    outline = models.TextField(null=True, blank=True)
    open_to_non_majors = models.BooleanField(default=True)

    class Meta:
        managed = False
        db_table = 'courses'

    def __str__(self):
        return f'{self.course_code} {self.course_name}'


class CourseSchedule(models.Model):
    """上課時段（資料表 course_schedules）。day_period 例：'W8' = 週三第 8 節（M/T/W/R/F）。"""

    pk = models.CompositePrimaryKey('course_id', 'day_period')
    course = models.ForeignKey(
        Course,
        on_delete=models.CASCADE,
        db_column='course_id',
        related_name='schedules',
    )
    day_period = models.CharField(max_length=10)
    classroom = models.CharField(max_length=50, null=True, blank=True)

    class Meta:
        managed = False
        db_table = 'course_schedules'

    def __str__(self):
        return f'{self.course_id}:{self.day_period}'


class EnrollmentStatus(models.TextChoices):
    ENROLLED = 'enrolled', 'Enrolled'
    DROPPED = 'dropped', 'Dropped'
    COMPLETED = 'completed', 'Completed'


class Enrollment(models.Model):
    """
    選課紀錄（資料表 enrollments）。

    academic_year 格式為 '115-2'（學年度-學期），由服務層依 current_term() 產生，
    不接受前端或 Agent 傳入。結構調整見 migrations/0002_enrollments_schema.py：
      - 新增代理主鍵 id
      - UNIQUE (student_id, course_id, academic_year)：同學期不可重複，跨學年可重修
      - CHECK：enrollment_status、score 範圍、academic_year 格式
    """

    id = models.BigAutoField(primary_key=True)
    student = models.ForeignKey(
        AppUser,
        on_delete=models.PROTECT,
        db_column='student_id',
        related_name='enrollments',
    )
    course = models.ForeignKey(
        Course,
        on_delete=models.PROTECT,
        db_column='course_id',
        related_name='enrollments',
    )
    academic_year = models.CharField(max_length=20)
    enrollment_status = models.CharField(
        max_length=30,
        choices=EnrollmentStatus.choices,
        default=EnrollmentStatus.ENROLLED,
    )
    score = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True)

    class Meta:
        managed = False
        db_table = 'enrollments'

    def __str__(self):
        return f'{self.student_id} / {self.course_id} / {self.academic_year}'
