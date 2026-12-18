"""
學期推算。

輸入：可選的 datetime（未給則用台北現在時間）。
輸出：Term(year, semester)，例如 Term(115, 1)；str(term) == '115-1'。
權限：無（純計算，網頁與 Agent 共用）。
失敗處理：TERM_OVERRIDE 格式錯誤時拋出 ImproperlyConfigured，避免寫入錯誤學期。

規則（民國年 = 西元年 - 1911）：
  9–12 月 → (當年民國年, 1)      例：2026/12 → 115-1
  1–8  月 → (當年民國年 - 1, 2)  例：2027/03 → 115-2
"""

import re
from dataclasses import dataclass
from datetime import datetime
from zoneinfo import ZoneInfo

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured

TAIPEI = ZoneInfo('Asia/Taipei')
_TERM_RE = re.compile(r'^(\d{3})-([12])$')


@dataclass(frozen=True)
class Term:
    year: int
    semester: int

    def __str__(self):
        return f'{self.year}-{self.semester}'

    @property
    def academic_year(self) -> str:
        """寫入 enrollments.academic_year 的值，例如 '115-1'。"""
        return str(self)

    @property
    def course_semester(self) -> str:
        """對應 courses.semester 的值（'1' 或 '2'）。"""
        return str(self.semester)


def term_from_date(now: datetime) -> Term:
    now = now.astimezone(TAIPEI) if now.tzinfo else now.replace(tzinfo=TAIPEI)
    roc_year = now.year - 1911
    if now.month >= 9:
        return Term(roc_year, 1)
    return Term(roc_year - 1, 2)


def current_term(now: datetime | None = None) -> Term:
    override = getattr(settings, 'TERM_OVERRIDE', '')
    if override:
        m = _TERM_RE.match(override)
        if not m:
            raise ImproperlyConfigured(
                f"TERM_OVERRIDE 格式錯誤：{override!r}，應為 '115-2' 這種格式"
            )
        return Term(int(m.group(1)), int(m.group(2)))
    return term_from_date(now or datetime.now(TAIPEI))
