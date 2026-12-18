"""
Gmail API 寄信。

send_mail(to, subject, body)
  輸入：收件者 email、主旨、純文字內文（皆可含中文）
  輸出：Gmail 回傳的 message id
  權限：僅供 notifications 模組在選課交易提交後呼叫
  失敗處理：拋出 GmailError（未授權、token 失效、網路逾時、API 錯誤），
            由 notifications 攔截後轉成 status='failed'，不影響選課結果。

授權：先執行 `python manage.py gmail_authorize`，以寄件帳號登入並同意 gmail.send 權限，
產生 GMAIL_TOKEN_FILE。之後 access token 過期會用 refresh token 自動更新並寫回檔案。
"""

import base64
import threading
from email.message import EmailMessage

from django.conf import settings

SCOPES = ['https://www.googleapis.com/auth/gmail.send']

_lock = threading.Lock()


class GmailError(Exception):
    pass


def _load_credentials():
    from google.auth.exceptions import RefreshError
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials

    token_file = settings.GMAIL_TOKEN_FILE
    if not token_file.exists():
        raise GmailError('Gmail 尚未授權，請先執行 python manage.py gmail_authorize')

    creds = Credentials.from_authorized_user_file(str(token_file), SCOPES)
    if creds.valid:
        return creds
    if not creds.refresh_token:
        raise GmailError('Gmail 授權已失效，請重新執行 python manage.py gmail_authorize')

    with _lock:  # 多個請求同時刷新時避免同時寫檔
        try:
            creds.refresh(Request())
        except RefreshError as exc:
            raise GmailError(f'Gmail 授權已失效，請重新執行 gmail_authorize（{exc}）') from exc
        token_file.write_text(creds.to_json(), encoding='utf-8')
    return creds


def _service():
    import httplib2
    from google_auth_httplib2 import AuthorizedHttp
    from googleapiclient.discovery import build

    http = AuthorizedHttp(_load_credentials(), http=httplib2.Http(timeout=settings.GMAIL_TIMEOUT_SECONDS))
    return build('gmail', 'v1', http=http, cache_discovery=False)


def build_raw_message(to: str, subject: str, body: str) -> str:
    """建立 UTF-8 MIME 信件並轉成 Gmail API 需要的 base64url 字串（中文主旨與內文不會亂碼）。"""
    msg = EmailMessage()
    msg['To'] = to
    # 不設定 From：Gmail 會自動使用授權的寄件帳號
    msg['Subject'] = subject
    msg.set_content(body, charset='utf-8')
    return base64.urlsafe_b64encode(msg.as_bytes()).decode('ascii')


def send_mail(to: str, subject: str, body: str) -> str:
    from googleapiclient.errors import HttpError

    raw = build_raw_message(to, subject, body)
    try:
        result = _service().users().messages().send(userId='me', body={'raw': raw}).execute()
    except GmailError:
        raise
    except HttpError as exc:
        raise GmailError(f'Gmail API 錯誤（HTTP {exc.resp.status}）') from exc
    except (TimeoutError, OSError) as exc:
        raise GmailError(f'無法連線到 Gmail：{exc}') from exc
    return result.get('id', '')
