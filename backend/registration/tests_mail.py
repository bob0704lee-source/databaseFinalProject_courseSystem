"""寄信測試：不會真的連線 Gmail（token 路徑指向不存在的檔案，或以 mock 取代 send_mail）。"""

import base64
import email
from email.header import decode_header, make_header
from pathlib import Path
from unittest import mock

from django.test import override_settings

from .models import Enrollment
from .services import drop, enroll
from .services.gmail import GmailError, build_raw_message
from .tests import ServiceTestBase

NO_TOKEN = Path('Z:/does-not-exist/gmail-token.json')


class RawMessageTests(ServiceTestBase):
    def test_utf8_subject_and_body(self):
        raw = build_raw_message('a@gmail.com', '[選課確認] 加選成功：資料庫系統', '您已加選「資料庫系統」。')
        msg = email.message_from_bytes(base64.urlsafe_b64decode(raw))
        self.assertEqual(msg['To'], 'a@gmail.com')
        self.assertEqual(str(make_header(decode_header(msg['Subject']))), '[選課確認] 加選成功：資料庫系統')
        self.assertIn('您已加選「資料庫系統」。', msg.get_payload(decode=True).decode('utf-8'))
        self.assertIsNone(msg['From'])  # 由 Gmail 以授權帳號填入


@override_settings(MAIL_BACKEND='gmail', GMAIL_TOKEN_FILE=NO_TOKEN)
class GmailBackendTests(ServiceTestBase):
    def test_not_authorized_reports_failed_but_keeps_enrollment(self):
        r = enroll(self.alice, self.db.id)
        self.assertEqual(r.email.status, 'failed')
        self.assertEqual(r.email.recipient, 'alice@example.com')
        self.assertIn('gmail_authorize', r.email.error)
        self.assertTrue(Enrollment.objects.filter(pk=r.enrollment_id).exists())

    def test_sent_on_enroll_and_drop(self):
        with mock.patch('registration.services.gmail.send_mail', return_value='msg-1') as send:
            r1 = enroll(self.alice, self.db.id)
            r2 = drop(self.alice, self.db.id)
        self.assertEqual((r1.email.status, r2.email.status), ('sent', 'sent'))
        self.assertEqual(send.call_count, 2)
        to, subject, body = send.call_args_list[0].args
        self.assertEqual(to, 'alice@example.com')
        self.assertIn('加選成功', subject)
        self.assertIn('退選成功', send.call_args_list[1].args[1])

    def test_gmail_error_does_not_roll_back(self):
        with mock.patch('registration.services.gmail.send_mail', side_effect=GmailError('網路逾時')):
            r = enroll(self.alice, self.db.id)
        self.assertEqual((r.email.status, r.email.error), ('failed', '網路逾時'))
        self.assertTrue(Enrollment.objects.filter(pk=r.enrollment_id, enrollment_status='enrolled').exists())

    def test_failed_enroll_sends_nothing(self):
        enroll(self.alice, self.db.id)
        with mock.patch('registration.services.gmail.send_mail') as send:
            with self.assertRaises(Exception):
                enroll(self.alice, self.ai.id)  # 衝堂
        send.assert_not_called()

    def test_mail_sent_after_commit(self):
        # 寄信當下，選課紀錄必須已存在於資料庫中
        seen = {}

        def fake_send(to, subject, body):
            seen['exists'] = Enrollment.objects.filter(student_id='B001', course_id=self.db.id).exists()
            return 'msg'

        with mock.patch('registration.services.gmail.send_mail', side_effect=fake_send):
            enroll(self.alice, self.db.id)
        self.assertTrue(seen['exists'])
