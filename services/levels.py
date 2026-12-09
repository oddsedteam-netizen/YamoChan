"""Уровни профиля по количеству сообщений.

Уровень считается от глобального счётчика ``users.total_messages``:
порог ``L``-го уровня — ``50 * (L - 1) ** 2`` сообщений. Так первые уровни
достигаются быстро (новичок видит прогресс), а дальше рост замедляется и
не обесценивает активность ветеранов.
"""

from __future__ import annotations

import math
from typing import Final

LEVEL_STEP: Final[int] = 50
BAR_CELLS: Final[int] = 8
BAR_FULL: Final[str] = "▰"
BAR_EMPTY: Final[str] = "▱"


def level_of(total_messages: int) -> int:
    """Вернуть номер уровня для общего числа сообщений (минимум 1)."""
    return math.isqrt(max(0, int(total_messages)) // LEVEL_STEP) + 1


def bounds(level: int) -> tuple[int, int]:
    """Пороги текущего и следующего уровня: ``(начало, конец)``."""
    safe = max(1, int(level))
    return LEVEL_STEP * (safe - 1) ** 2, LEVEL_STEP * safe ** 2


def progress_bar(total_messages: int, cells: int = BAR_CELLS) -> str:
    """Полоска прогресса до следующего уровня."""
    level = level_of(total_messages)
    start, end = bounds(level)
    span = max(1, end - start)
    ratio = min(1.0, max(0.0, (int(total_messages) - start) / span))
    filled = int(round(ratio * cells))
    return BAR_FULL * filled + BAR_EMPTY * (cells - filled)


def level_line(total_messages: int) -> str:
    """Строка профиля: уровень, полоска и счётчик до следующего уровня."""
    total = max(0, int(total_messages))
    level = level_of(total)
    start, end = bounds(level)
    return (
        f"🎖 Уровень {level} · {progress_bar(total)} "
        f"{total - start}/{end - start}"
    )
