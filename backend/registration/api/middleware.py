"""
從 session 取出目前登入者，掛在 request.app_user。

身分只來自 session（登入時由伺服器寫入），API 一律不接受請求內容指定 user_id，
確保使用者無法冒用他人身分。每次請求都重新讀取資料庫，角色變更立即生效。
"""

from ..models import AppUser

SESSION_KEY = 'app_user_id'


class AppUserMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        request.app_user = None
        user_id = request.session.get(SESSION_KEY)
        if user_id:
            request.app_user = AppUser.objects.filter(pk=user_id).first()
            if request.app_user is None:  # 帳號已不存在
                request.session.flush()
        return self.get_response(request)
