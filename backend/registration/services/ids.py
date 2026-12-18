"""ID 解析：只接受整數或純數字字串，避免例如 1.5 被 int() 截斷成 1 而操作到錯誤的課程。"""


def parse_id(value) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value > 0 else None
    if isinstance(value, str) and value.strip().isdigit():
        n = int(value.strip())
        return n if n > 0 else None
    return None
