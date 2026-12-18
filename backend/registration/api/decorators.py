"""
API 共用包裝：HTTP 方法限制、登入檢查、JSON 解析、ServiceError → JSON 錯誤回應。

錯誤回應格式（前端直接拿 message 顯示於彈窗）：
  {"ok": false, "code": "...", "message": "中文", "message_en": "English", "detail": {...}}

HTTP 狀態碼：
  400 InvalidInput / 其他 ServiceError    401 未登入 / 登入失敗
  403 PermissionDenied                    404 NotFound
  405 方法不允許                          409 RuleViolation（違反選課規則）
"""

import json
import logging
from functools import wraps

from django.http import HttpResponse, JsonResponse

from ..services.errors import InvalidInput, NotFound, PermissionDenied, RuleViolation, ServiceError

logger = logging.getLogger(__name__)


def error_response(code, message, message_en, status, detail=None):
    return JsonResponse(
        {'ok': False, 'code': code, 'message': message, 'message_en': message_en, 'detail': detail or {}},
        status=status,
    )


def _status_for(exc: ServiceError) -> int:
    if isinstance(exc, PermissionDenied):
        return 403
    if isinstance(exc, NotFound):
        return 404
    if isinstance(exc, RuleViolation):
        return 409
    if isinstance(exc, InvalidInput):
        return 400
    if exc.code == 'INVALID_CREDENTIALS':
        return 401
    return 400


def api(methods=('GET',), login_required=True):
    """
    view 簽名為 view(request, *args, body, **kwargs)，回傳 dict（200）或 (dict, status)。
    """
    methods = tuple(m.upper() for m in methods)

    def decorator(view):
        @wraps(view)
        def wrapper(request, *args, **kwargs):
            if request.method not in methods:
                return error_response('METHOD_NOT_ALLOWED', '不支援此操作。', 'Method not allowed.', 405)

            if login_required and request.app_user is None:
                return error_response('NOT_AUTHENTICATED', '請先登入。', 'Please log in first.', 401)

            # 同一瀏覽器的分頁共用 session cookie：分頁 B 登入別的帳號後，分頁 A 畫面上的身分已過時。
            # 前端以 X-App-User 帶上「此分頁顯示的登入者」，與 session 不一致時拒絕，避免以錯誤身分加退選／登分。
            expected = request.headers.get('X-App-User')
            if login_required and expected and expected != request.app_user.user_id:
                return error_response(
                    'SESSION_USER_CHANGED',
                    '此瀏覽器的登入帳號已在其他分頁變更，剛才的操作未執行。',
                    'The signed-in account was changed in another tab. Nothing was done.',
                    409,
                    {'current_user_id': request.app_user.user_id},
                )

            body = {}
            if request.method in ('POST', 'PUT', 'PATCH') and request.body:
                try:
                    body = json.loads(request.body)
                except (json.JSONDecodeError, UnicodeDecodeError):
                    return error_response('INVALID_JSON', '請求格式錯誤。', 'Malformed JSON body.', 400)
                if not isinstance(body, dict):
                    return error_response('INVALID_JSON', '請求格式錯誤。', 'JSON body must be an object.', 400)

            try:
                result = view(request, *args, body=body, **kwargs)
            except ServiceError as exc:
                return JsonResponse(exc.to_dict(), status=_status_for(exc))
            except Exception:  # noqa: BLE001
                logger.exception('API 未預期錯誤')
                return error_response('SERVER_ERROR', '系統發生錯誤，請稍後再試。',
                                      'Internal server error.', 500)

            if isinstance(result, HttpResponse):  # view 已自行產生回應（例如 error_response）
                return result
            status = 200
            if isinstance(result, tuple):
                result, status = result
            return JsonResponse(result, status=status)

        return wrapper

    return decorator
