"""Репутация, отношения/браки, настройки профиля и игровая валюта: работа с базой."""

from __future__ import annotations

import asyncio
import time
from typing import Any, Final, Optional

import config
from database.db import Database

FARM_COOLDOWN = 4 * 3600
DAY = 24 * 3600
REP_DAILY_LIMIT = 5
MUTUAL_WINDOW = 7 * DAY
MUTUAL_BONUS = 1
DIVERSITY_BONUS = 1
DIVERSITY_AFTER = 2  # третья и следующие цели за сутки

lock = asyncio.Lock()  # составные операции «проверил → записал»

GAME_STAT_FIELDS: Final[frozenset[str]] = frozenset(
    {"duels_won", "mafia_won", "jackpots", "farm_count"}
)

PROFILE_FIELDS: Final[frozenset[str]] = frozenset(
    {"favorite_rp", "status_emoji", "status_text", "hide_coins", "hide_stats"}
)

DEFAULT_PROFILE_SETTINGS: Final[dict[str, Any]] = {
    "favorite_rp": "",
    "status_emoji": "",
    "status_text": "",
    "hide_coins": False,
    "hide_stats": False,
}

RANKS = ((100, "👑 Легенда"), (50, "💎 Уважаемый"), (20, "🌟 Свой человек"),
         (5, "🌸 Приятный"), (0, "🌱 Новичок"))


def rank(reputation: int) -> str:
    return next((title for floor, title in RANKS if reputation >= floor), "🌧 Подмоченная репутация")


def _day_key() -> str:
    """Ключ суток в UTC для дневных лимитов репутации."""
    return time.strftime("%Y-%m-%d", time.gmtime())


async def vote(
    db: Database, chat_id: int, from_id: int, to_id: int, delta: int
) -> tuple[Optional[str], int]:
    """Изменить репутацию голосом.

    :returns: ``(причина отказа или None, сколько репутации реально начислено)``.
    """
    async with lock:
        since = time.time() - DAY
        if await db.fetch_value(
            "SELECT COUNT(*) FROM rep_votes WHERE from_id = ? AND to_id = ? AND created_at > ?",
            (from_id, to_id, since), default=0,
        ):
            return "pair", 0
        if await db.fetch_value(
            "SELECT COUNT(*) FROM rep_votes WHERE from_id = ? AND created_at > ?",
            (from_id, since), default=0,
        ) >= REP_DAILY_LIMIT:
            return "daily", 0
        applied = int(delta)
        if delta > 0:
            # Ответная симпатия: если человек уже ставил тебе плюс за неделю.
            mutual = await db.fetch_value(
                "SELECT COUNT(*) FROM rep_votes "
                "WHERE from_id = ? AND to_id = ? AND delta > 0 AND created_at > ?",
                (to_id, from_id, time.time() - MUTUAL_WINDOW), default=0,
            )
            if mutual:
                applied += MUTUAL_BONUS
            # Разнообразие: плюс третьему и каждому следующему человеку за сутки.
            distinct = await db.fetch_value(
                "SELECT COUNT(DISTINCT to_id) FROM rep_votes "
                "WHERE from_id = ? AND created_at > ?",
                (from_id, since), default=0,
            )
            if int(distinct) >= DIVERSITY_AFTER:
                applied += DIVERSITY_BONUS
        await db.execute(
            "INSERT INTO rep_votes (chat_id, from_id, to_id, delta, created_at) VALUES (?, ?, ?, ?, ?)",
            (chat_id, from_id, to_id, applied, time.time()),
        )
        await db.execute("UPDATE users SET reputation = reputation + ? WHERE user_id = ?", (applied, to_id))
    return None, applied


async def award_rep(
    db: Database,
    chat_id: int,
    user_id: int,
    delta: int,
    *,
    kind: str,
    daily_cap: Optional[int] = None,
) -> int:
    """Начислить репутацию за событие (активность, игра, достижение).

    :param kind: вид начисления — по нему ведётся дневной лимит.
    :param daily_cap: максимум репутации этого вида в сутки на чат
        (``None`` — без лимита).
    :returns: сколько репутации реально начислено.
    """
    amount = int(delta)
    if amount <= 0:
        return 0
    async with lock:
        day = _day_key()
        used = int(await db.fetch_value(
            "SELECT amount FROM rep_awards WHERE chat_id = ? AND user_id = ? AND day = ? AND kind = ?",
            (chat_id, user_id, day, kind), default=0,
        ))
        if daily_cap is not None:
            amount = max(0, min(amount, int(daily_cap) - used))
        if amount <= 0:
            return 0
        await db.execute(
            "INSERT INTO rep_awards (chat_id, user_id, day, kind, amount) VALUES (?, ?, ?, ?, ?) "
            "ON CONFLICT(chat_id, user_id, day, kind) DO UPDATE SET amount = amount + excluded.amount",
            (chat_id, user_id, day, kind, amount),
        )
        await db.execute(
            "UPDATE users SET reputation = reputation + ? WHERE user_id = ?",
            (amount, user_id),
        )
    return amount


async def balance(db: Database, chat_id: int, user_id: int) -> int:
    return int(await db.fetch_value(
        "SELECT coins FROM wallets WHERE chat_id = ? AND user_id = ?", (chat_id, user_id), default=0
    ))


async def add_coins(db: Database, chat_id: int, user_id: int, delta: int) -> bool:
    """Начислить или списать. False, если на списание не хватает."""
    await db.execute("INSERT OR IGNORE INTO wallets (chat_id, user_id) VALUES (?, ?)", (chat_id, user_id))
    return await db.execute_rowcount(
        "UPDATE wallets SET coins = coins + ? WHERE chat_id = ? AND user_id = ? AND coins + ? >= 0",
        (delta, chat_id, user_id, delta),
    ) == 1


async def farm(db: Database, chat_id: int, user_id: int, amount: int) -> int:
    """Забрать урожай. Возвращает 0 при успехе или сколько секунд ждать."""
    now = time.time()
    await db.execute("INSERT OR IGNORE INTO wallets (chat_id, user_id) VALUES (?, ?)", (chat_id, user_id))
    if await db.execute_rowcount(
        "UPDATE wallets SET coins = coins + ?, farm_at = ? WHERE chat_id = ? AND user_id = ? AND farm_at <= ?",
        (amount, now, chat_id, user_id, now - FARM_COOLDOWN),
    ):
        return 0
    last = await db.fetch_value(
        "SELECT farm_at FROM wallets WHERE chat_id = ? AND user_id = ?", (chat_id, user_id), default=now
    )
    return max(1, int(float(last) + FARM_COOLDOWN - now))


def supercoin_bonus(roll: float) -> int:
    """Сколько ямок даёт супермонетка при таком «броске кубика».

    Отдельная чистая функция, чтобы шанс можно было проверить тестом:
    ``random.random()`` отдаёт число из ``[0, 1)``.

    :param roll: случайное число из ``[0, 1)``.
    :returns: бонус в ямках (``0`` — супермонетка не выпала).
    """
    try:
        value = float(roll)
    except (TypeError, ValueError):
        return 0
    if 0.0 <= value < config.FARM_SUPERCOIN_CHANCE:
        return int(config.FARM_SUPERCOIN_BONUS)
    return 0


async def top_coins(db: Database, chat_id: int) -> list[Any]:
    return await db.fetch_all(
        "SELECT user_id, coins AS value FROM wallets WHERE chat_id = ? AND coins > 0 "
        "ORDER BY coins DESC LIMIT 10", (chat_id,),
    )


async def top_reputation(db: Database, chat_id: int) -> list[Any]:
    return await db.fetch_all(
        "SELECT u.user_id, u.reputation AS value FROM users u JOIN chat_users c ON c.user_id = u.user_id "
        "WHERE c.chat_id = ? AND u.reputation != 0 ORDER BY u.reputation DESC LIMIT 10", (chat_id,),
    )


async def couple_of(db: Database, chat_id: int, user_id: int) -> Optional[Any]:
    return await db.fetch_one(
        "SELECT * FROM couples WHERE chat_id = ? AND (user1 = ? OR user2 = ?)", (chat_id, user_id, user_id)
    )


def partner_of(couple: Any, user_id: int) -> int:
    return couple["user2"] if couple["user1"] == user_id else couple["user1"]


async def can_pair(db: Database, chat_id: int, a: int, b: int, marry: bool) -> Optional[str]:
    """Причина, по которой пару создать нельзя, или None."""
    if a == b:
        return "С собой нельзя~ 🙃"
    first = await couple_of(db, chat_id, a)
    second = await couple_of(db, chat_id, b)
    if first is not None and partner_of(first, a) == b:
        if first["married"]:
            return "Вы уже в браке~ 💍"
        return None if marry else "Вы уже вместе~ 💞"
    if first is not None or second is not None:
        return "Кто-то из вас уже занят~ 💔"
    return None


async def pair(db: Database, chat_id: int, a: int, b: int, marry: bool) -> Optional[str]:
    async with lock:
        error = await can_pair(db, chat_id, a, b, marry)
        if error:
            return error
        existing = await couple_of(db, chat_id, a)
        if existing is None:
            await db.execute(
                "INSERT INTO couples (chat_id, user1, user2, married, since) VALUES (?, ?, ?, ?, ?)",
                (chat_id, a, b, int(marry), time.time()),
            )
        else:
            await db.execute(
                "UPDATE couples SET married = 1, since = ? WHERE id = ?", (time.time(), existing["id"])
            )
    return None


async def unpair(db: Database, couple_id: int) -> None:
    await db.execute("DELETE FROM couples WHERE id = ?", (couple_id,))


async def marriages(db: Database, chat_id: int) -> list[Any]:
    return await db.fetch_all(
        "SELECT * FROM couples WHERE chat_id = ? AND married = 1 ORDER BY since LIMIT 20", (chat_id,)
    )


async def get_about(db: Database, user_id: int) -> str:
    return str(await db.fetch_value("SELECT about FROM user_about WHERE user_id = ?", (user_id,), default=""))


async def set_about(db: Database, user_id: int, about: str) -> None:
    await db.execute(
        "INSERT INTO user_about (user_id, about) VALUES (?, ?) "
        "ON CONFLICT(user_id) DO UPDATE SET about = excluded.about", (user_id, about),
    )


# ---------- настройки профиля ----------

async def get_profile_settings(db: Database, user_id: int) -> dict[str, Any]:
    """Настройки оформления профиля (с значениями по умолчанию)."""
    row = await db.fetch_one("SELECT * FROM profile_settings WHERE user_id = ?", (user_id,))
    if row is None:
        return dict(DEFAULT_PROFILE_SETTINGS)
    return {
        "favorite_rp": str(row["favorite_rp"] or ""),
        "status_emoji": str(row["status_emoji"] or ""),
        "status_text": str(row["status_text"] or ""),
        "hide_coins": bool(row["hide_coins"]),
        "hide_stats": bool(row["hide_stats"]),
    }


async def set_profile_setting(
    db: Database, user_id: int, field: str, value: Any
) -> None:
    """Сохранить одно поле настроек профиля (имя поля — из белого списка)."""
    if field not in PROFILE_FIELDS:
        raise ValueError(f"Неизвестное поле настроек профиля: {field}")
    await db.execute(
        "INSERT OR IGNORE INTO profile_settings (user_id) VALUES (?)", (user_id,)
    )
    stored = int(bool(value)) if field in ("hide_coins", "hide_stats") else str(value)
    await db.execute(
        f"UPDATE profile_settings SET {field} = ? WHERE user_id = ?", (stored, user_id)
    )


# ---------- статистика игр ----------

async def get_game_stats(db: Database, user_id: int) -> dict[str, int]:
    """Победы и достижения в играх (нули, если пользователь ещё не играл)."""
    row = await db.fetch_one("SELECT * FROM game_stats WHERE user_id = ?", (user_id,))
    if row is None:
        return {"duels_won": 0, "mafia_won": 0, "jackpots": 0, "farm_count": 0}
    return {field: int(row[field] or 0) for field in GAME_STAT_FIELDS}


async def bump_game_stat(
    db: Database, user_id: int, field: str, amount: int = 1
) -> int:
    """Увеличить показатель игры и вернуть новое значение."""
    if field not in GAME_STAT_FIELDS:
        raise ValueError(f"Неизвестный показатель игры: {field}")
    await db.execute("INSERT OR IGNORE INTO game_stats (user_id) VALUES (?)", (user_id,))
    row = await db.execute_returning(
        f"UPDATE game_stats SET {field} = {field} + ? WHERE user_id = ? RETURNING {field}",
        (int(amount), user_id),
    )
    return int(row[field]) if row is not None else 0
