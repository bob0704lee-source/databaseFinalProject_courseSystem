"""
登入驗證（展示用設計，由使用者決定）：

  輸入：user_id（密碼欄位，即學號或教師編號）、email（使用者自行輸入）
  輸出：登入成功的 AppUser；其 users.email 會被輸入的 email 覆寫（最後登入者為準）
  權限：無（登入前）
  失敗處理：
    INVALID_CREDENTIALS  查無此 user_id
    INVALID_EMAIL        LOGIN_EMAIL_VALIDATION 啟用時，email 空白、格式錯誤，
                         或網域不在 LOGIN_EMAIL_DOMAINS 內

LOGIN_EMAIL_VALIDATION=True（正式測試預設）：email 必填、格式正確，且網域須為
  LOGIN_EMAIL_DOMAINS 之一（gmail.com / yahoo.com.tw / mail.ntust.edu.tw，不分大小寫）。
LOGIN_EMAIL_VALIDATION=False（單元測試用）：不檢查 email；有填則照樣覆寫，空白則保留原值。
"""

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.db import transaction

from ..models import AppUser
from .errors import InvalidInput, ServiceError


def authenticate(user_id: str, email: str | None) -> AppUser:
    user_id = (user_id or '').strip()
    email = (email or '').strip()

    if getattr(settings, 'LOGIN_EMAIL_VALIDATION', False):
        if not email:
            raise InvalidInput(
                'INVALID_EMAIL',
                '請輸入電子郵件。',
                'Please enter your email address.',
            )
        try:
            validate_email(email)
        except ValidationError:
            raise InvalidInput(
                'INVALID_EMAIL',
                '請輸入有效的電子郵件地址。',
                'Please enter a valid email address.',
            )
        domains = settings.LOGIN_EMAIL_DOMAINS
        if email.rsplit('@', 1)[1].lower() not in domains:
            allowed = ' / '.join(f'@{d}' for d in domains)
            raise InvalidInput(
                'INVALID_EMAIL',
                f'電子郵件僅接受 {allowed}。',
                f'Only {allowed} email addresses are accepted.',
            )

    with transaction.atomic():
        user = AppUser.objects.select_for_update().filter(pk=user_id).first()
        if user is None:
            raise ServiceError(
                'INVALID_CREDENTIALS',
                '密碼輸入錯誤。',
                'Incorrect password.',
            )
        if email and user.email != email:
            user.email = email
            user.save(update_fields=['email'])
    return user
