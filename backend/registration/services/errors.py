"""
服務層統一的失敗型別。

每個失敗都有：
  code       機器可讀代碼（前端 / Agent 可依此分支）
  message    中文訊息（網頁彈窗顯示）
  message_en 英文訊息（英文聊天機器人回覆）
  detail     額外資料（例如衝堂的課程與節次）
"""


class ServiceError(Exception):
    def __init__(self, code: str, message: str, message_en: str, detail: dict | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.message_en = message_en
        self.detail = detail or {}

    def to_dict(self):
        return {
            'ok': False,
            'code': self.code,
            'message': self.message,
            'message_en': self.message_en,
            'detail': self.detail,
        }


class PermissionDenied(ServiceError):
    """角色或身分不符（RBAC）。"""


class NotFound(ServiceError):
    """查無資料。"""


class RuleViolation(ServiceError):
    """違反選課規則（學分、衝堂、名額、學期等）。"""


class InvalidInput(ServiceError):
    """輸入格式錯誤。"""
