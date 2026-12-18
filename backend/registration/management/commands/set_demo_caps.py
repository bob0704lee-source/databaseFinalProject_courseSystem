"""
展示用：把所有課程的修課人數上限改為 5–7 人，方便展示「額滿」。

用法：
    python manage.py set_demo_caps            # 改為 5–7 人（依課程 id 固定：5 + id % 3），原上限先備份
    python manage.py set_demo_caps --dry-run  # 只列出，不寫入
    python manage.py set_demo_caps --restore  # 依備份檔還原原本的上限

備份檔：backend/demo_caps_backup.json（{course_id: 原上限}）。已有備份時不會覆蓋，避免把 5–7 當成原值。
已選人數超過新上限的課程，上限改為已選人數（不讓資料出現超收）。
"""

import json
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.db.models import Count, Q

from registration.models import Course, EnrollmentStatus
from registration.services.term import current_term

BACKUP = Path(settings.BASE_DIR) / 'demo_caps_backup.json'


def demo_cap(course_id: int) -> int:
    return 5 + course_id % 3


class Command(BaseCommand):
    help = '把所有課程的修課人數上限改為 5–7 人（可還原）'

    def add_arguments(self, parser):
        parser.add_argument('--dry-run', action='store_true')
        parser.add_argument('--restore', action='store_true')

    def handle(self, *args, dry_run=False, restore=False, **opts):
        if restore:
            return self._restore(dry_run)

        year = current_term().academic_year
        courses = Course.objects.annotate(
            enrolled=Count('enrollments', filter=Q(enrollments__academic_year=year,
                                                   enrollments__enrollment_status=EnrollmentStatus.ENROLLED))
        ).order_by('offering_department', 'course_code')

        with transaction.atomic():
            if not BACKUP.exists() and not dry_run:
                BACKUP.write_text(json.dumps({str(c.id): c.enrollment_cap for c in courses}, indent=2),
                                  encoding='utf-8')
                self.stdout.write(f'原上限已備份至 {BACKUP}')
            changed = 0
            for c in courses:
                new = max(demo_cap(c.id), c.enrolled)
                if new != c.enrollment_cap:
                    changed += 1
                    if not dry_run:
                        Course.objects.filter(pk=c.id).update(enrollment_cap=new)
                self.stdout.write(f'{c.course_code} {c.course_name[:40]:40} {c.enrollment_cap:>3} → {new}'
                                  f'（已選 {c.enrolled}）')
        self.stdout.write(self.style.SUCCESS(f'{"將修改" if dry_run else "已修改"} {changed} 門課程'))

    def _restore(self, dry_run):
        if not BACKUP.exists():
            raise CommandError(f'找不到備份檔 {BACKUP}')
        original = {int(k): v for k, v in json.loads(BACKUP.read_text(encoding='utf-8')).items()}
        with transaction.atomic():
            for cid, cap in original.items():
                if not dry_run:
                    Course.objects.filter(pk=cid).update(enrollment_cap=cap)
        if not dry_run:
            BACKUP.unlink()
        self.stdout.write(self.style.SUCCESS(f'{"將還原" if dry_run else "已還原"} {len(original)} 門課程的上限'))
