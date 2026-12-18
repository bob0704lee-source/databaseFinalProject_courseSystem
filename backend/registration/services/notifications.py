"""
選課確認信。

  輸入：student_id、course、action（'enroll' / 'drop'）、academic_year
  輸出：MailResult(status, recipient, error)
        status ∈ {'sent', 'logged', 'skipped', 'failed'}
  權限：只能由 enrollment 服務在「資料庫交易成功提交之後」呼叫，不對外開放。
  失敗處理：任何例外都被攔截並轉成 status='failed'，絕不向外拋出，
            因此寄信失敗不會影響（也不會回滾）已完成的選課變更。

MAIL_BACKEND：
  console（預設）只寫 log，不實際寄出，status='logged'
  gmail          Gmail API（需先執行 python manage.py gmail_authorize）
"""

import logging
from dataclasses import dataclass

from django.conf import settings

from ..models import AppUser
from . import gmail

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class MailResult:
    status: str
    recipient: str | None = None
    error: str | None = None

    def to_dict(self):
        return {'status': self.status, 'recipient': self.recipient, 'error': self.error}


def _build_message(student: AppUser, course, action: str, academic_year: str):
    verb_zh = '加選' if action == 'enroll' else '退選'
    verb_en = 'enrolled in' if action == 'enroll' else 'dropped'
    subject = f'[選課確認] {verb_zh}成功：{course.course_code} {course.course_name}'
    body = (
        f'{student.name} 同學您好：\n\n'
        f'您已於 {academic_year} 學期{verb_zh}「{course.course_code} {course.course_name}」'
        f'（{course.credits} 學分）。\n\n'
        f'Hi {student.name}, you have successfully {verb_en} '
        f'{course.course_code} {course.course_name} for term {academic_year}.\n'
    )
    return subject, body


def send_enrollment_confirmation(student_id: str, course, action: str, academic_year: str) -> MailResult:
    recipient = None
    try:
        # 交易提交後重新讀取，確保寄到最新的 users.email（最後登入者輸入的信箱）
        student = AppUser.objects.get(pk=student_id)
        recipient = student.email
        if not recipient:
            return MailResult('skipped', None, '此帳號尚未設定電子郵件。')

        subject, body = _build_message(student, course, action, academic_year)
        backend = getattr(settings, 'MAIL_BACKEND', 'console')

        if backend == 'console':
            logger.info('[MAIL console] to=%s subject=%s\n%s', student.email, subject, body)
            return MailResult('logged', student.email)

        if backend == 'gmail':
            message_id = gmail.send_mail(student.email, subject, body)
            logger.info('[MAIL gmail] to=%s id=%s', student.email, message_id)
            return MailResult('sent', student.email)

        raise ValueError(f'未知的 MAIL_BACKEND：{backend}')
    except Exception as exc:  # noqa: BLE001 — 寄信錯誤必須隔離，不可影響選課結果
        logger.exception('寄送選課確認信失敗')
        return MailResult('failed', recipient, str(exc))
