"""
python manage.py gmail_authorize

以瀏覽器登入「寄件用」Gmail 帳號並同意 gmail.send 權限，產生 GMAIL_TOKEN_FILE。
只需執行一次；之後 token 會自動更新。若更換寄件帳號或授權失效，重新執行即可。

輸入：GMAIL_CLIENT_SECRET_FILE（Google Cloud OAuth 桌面應用程式憑證）
輸出：GMAIL_TOKEN_FILE（含 refresh token，屬敏感資料，已列入 .gitignore）
"""

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from registration.services.gmail import SCOPES


class Command(BaseCommand):
    help = '授權 Gmail API（gmail.send），產生寄信用 token'

    def add_arguments(self, parser):
        parser.add_argument('--port', type=int, default=0, help='本機回呼埠號（預設自動選擇）')
        parser.add_argument('--test-to', help='授權完成後寄一封測試信到此信箱')

    def handle(self, *args, **opts):
        from google_auth_oauthlib.flow import InstalledAppFlow

        secret = settings.GMAIL_CLIENT_SECRET_FILE
        if not secret.exists():
            raise CommandError(f'找不到 OAuth 用戶端憑證：{secret}')

        flow = InstalledAppFlow.from_client_secrets_file(str(secret), SCOPES)
        self.stdout.write('即將開啟瀏覽器，請登入「寄件用」的 Gmail 帳號並同意授權…')
        creds = flow.run_local_server(port=opts['port'], open_browser=True, prompt='consent')

        token_file = settings.GMAIL_TOKEN_FILE
        token_file.parent.mkdir(parents=True, exist_ok=True)
        token_file.write_text(creds.to_json(), encoding='utf-8')
        self.stdout.write(self.style.SUCCESS(f'授權完成，token 已儲存：{token_file}'))

        if opts['test_to']:
            from registration.services.gmail import send_mail

            msg_id = send_mail(
                opts['test_to'],
                '[選課系統] Gmail 寄信測試',
                '這是一封測試信，代表選課系統已可透過 Gmail API 寄送確認信。\n\nThis is a test email.',
            )
            self.stdout.write(self.style.SUCCESS(f'測試信已寄出（message id: {msg_id}）'))
