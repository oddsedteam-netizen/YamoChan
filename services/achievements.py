"""Достижения (ачивки) профиля.

Каждое достижение выдаётся один раз, хранится в таблице ``achievements`` и
даёт разовый бонус к репутации. Условия проверяются по уже существующей
статистике (сообщения, репутация, победы в играх, брак), поэтому отдельного
счётчика событий не нужно: :func:`sync` догоняет всё, что пользователь успел
заработать, даже если бот в тот момент не работал.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Final, Iterable, Mapping, Optional, Sequence

from database import queries
from database.db import Database
from services import social


@dataclass(frozen=True, slots=True)
class Achievement:
    """Одно достижение и условие его выдачи."""

    code: str
    emoji: str
    title: str
    description: str
    reward: int
    stat: str
    threshold: int = 1


ACHIEVEMENTS: Final[tuple[Achievement, ...]] = (
    Achievement("messages_100", "🐣", "Первые шаги", "100 сообщений", 1, "total_messages", 100),
    Achievement("messages_1000", "💬", "Болтун", "1 000 сообщений", 2, "total_messages", 1000),
    Achievement("messages_10000", "🗣", "Голос чата", "10 000 сообщений", 5, "total_messages", 10000),
    Achievement("rep_10", "🌸", "Приятный", "репутация 10", 1, "reputation", 10),
    Achievement("rep_50", "💎", "Уважаемый", "репутация 50", 3, "reputation", 50),
    Achievement("rep_100", "👑", "Легенда", "репутация 100", 5, "reputation", 100),
    Achievement("duel_1", "⚔️", "Первая дуэль", "победа в дуэли", 1, "duels_won", 1),
    Achievement("duel_10", "🏆", "Дуэлянт", "10 побед в дуэлях", 3, "duels_won", 10),
    Achievement("mafia_1", "🕵️", "Первая мафия", "победа в мафии", 1, "mafia_won", 1),
    Achievement("mafia_3", "🎭", "Дон", "3 победы в мафии", 3, "mafia_won", 3),
    Achievement("jackpot_1", "🎰", "Джекпот", "три семёрки в слотах", 2, "jackpots", 1),
    Achievement("farmer_10", "🌾", "Фермер", "10 собранных урожаев", 1, "farm_count", 10),
    Achievement("married", "💍", "Супруги", "заключён брак", 2, "married", 1),
)

BY_CODE: Final[dict[str, Achievement]] = {item.code: item for item in ACHIEVEMENTS}
TOTAL: Final[int] = len(ACHIEVEMENTS)


async def unlocked_codes(db: Database, user_id: int) -> set[str]:
    """Коды уже полученных достижений пользователя."""
    rows = await db.fetch_all("SELECT code FROM achievements WHERE user_id = ?", (user_id,))
    return {str(row["code"]) for row in rows}


async def award(db: Database, user_id: int, code: str) -> Optional[Achievement]:
    """Выдать достижение, если оно ещё не выдано.

    :returns: достижение, если оно только что открылось, иначе ``None``.
    """
    achievement = BY_CODE.get(code)
    if achievement is None:
        return None
    inserted = await db.execute_rowcount(
        "INSERT OR IGNORE INTO achievements (user_id, code, unlocked_at) VALUES (?, ?, ?)",
        (user_id, code, time.time()),
    )
    if inserted != 1:
        return None
    if achievement.reward:
        await social.award_rep(
            db, 0, user_id, achievement.reward, kind=f"ach:{code}"
        )
    return achievement


async def _stats(db: Database, user_id: int) -> dict[str, int]:
    """Собрать все показатели, на которые опираются условия."""
    profile = await queries.get_user(db, user_id)
    games = await social.get_game_stats(db, user_id)
    married = int(await db.fetch_value(
        "SELECT COUNT(*) FROM couples WHERE user1 = ? OR user2 = ?",
        (user_id, user_id), default=0,
    ))
    stats = {
        "total_messages": int(profile.total_messages) if profile else 0,
        "reputation": int(profile.reputation) if profile else 0,
        "married": 1 if married else 0,
    }
    stats.update(games)
    return stats


def _earned(achievement: Achievement, stats: Mapping[str, int]) -> bool:
    """Выполнено ли условие достижения при данных показателях."""
    return int(stats.get(achievement.stat, 0)) >= achievement.threshold


async def sync(db: Database, user_id: int) -> list[Achievement]:
    """Выдать все достижения, которые пользователь уже заслужил.

    Репутация за достижения может сама перешагнуть порог следующего
    достижения, поэтому проверка повторяется несколько раз.
    """
    awarded: list[Achievement] = []
    for _ in range(3):
        stats = await _stats(db, user_id)
        unlocked = await unlocked_codes(db, user_id)
        missing = [
            item for item in ACHIEVEMENTS
            if item.code not in unlocked and _earned(item, stats)
        ]
        if not missing:
            break
        for item in missing:
            got = await award(db, user_id, item.code)
            if got is not None:
                awarded.append(got)
    return awarded


async def check_stat(
    db: Database, user_id: int, stat: str, value: int
) -> list[Achievement]:
    """Выдать достижения по одному показателю (после победы, джекпота и т. п.)."""
    awarded: list[Achievement] = []
    for item in ACHIEVEMENTS:
        if item.stat == stat and int(value) >= item.threshold:
            got = await award(db, user_id, item.code)
            if got is not None:
                awarded.append(got)
    return awarded


async def check_messages(
    db: Database, user_id: int, total_messages: int
) -> list[Achievement]:
    """Выдать достижения за сообщения на порогах 100/1 000/10 000."""
    return await check_stat(db, user_id, "total_messages", total_messages)


def unlocked_line(unlocked: Iterable[str], limit: int = 6) -> str:
    """Компактная строка «🏅 Ачивки: 3/13 🐣🌸⚔️»."""
    codes = set(unlocked)
    got = [item for item in ACHIEVEMENTS if item.code in codes]
    emojis = "".join(item.emoji for item in got[:limit])
    return f"🏅 Ачивки: {len(got)}/{TOTAL}" + (f" {emojis}" if emojis else "")


def list_text(unlocked: Iterable[str]) -> str:
    """Полный список достижений: полученные и закрытые."""
    codes = set(unlocked)
    lines = ["🏅 <b>Достижения</b>", ""]
    for item in ACHIEVEMENTS:
        mark = "✅" if item.code in codes else "🔒"
        lines.append(
            f"{mark} {item.emoji} <b>{item.title}</b> — {item.description} "
            f"(+{item.reward} реп.)"
        )
    lines.append("")
    lines.append(f"Открыто: {len(codes & set(BY_CODE))}/{TOTAL}")
    return "\n".join(lines)


def new_awarded_line(awarded: Sequence[Achievement]) -> str:
    """Строка-уведомление о новых достижениях (или пустая строка)."""
    if not awarded:
        return ""
    parts = ", ".join(f"{item.emoji} {item.title}" for item in awarded)
    return f"\n🏅 Новое достижение: {parts}"
