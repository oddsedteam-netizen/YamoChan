"""Репутация, отношения/браки и игровая валюта: только работа с базой."""

from __future__ import annotations

import asyncio
import time
from typing import Any, Optional

from database.db import Database

FARM_COOLDOWN = 4 * 3600
DAY = 24 * 3600
REP_DAILY_LIMIT = 5

lock = asyncio.Lock()  # составные операции «проверил → записал»

RANKS = ((100, "👑 Легенда"), (50, "💎 Уважаемый"), (20, "🌟 Свой человек"),
         (5, "🌸 Приятный"), (0, "🌱 Новичок"))


def rank(reputation: int) -> str:
    return next((title for floor, title in RANKS if reputation >= floor), "🌧 Подмоченная репутация")


async def vote(db: Database, chat_id: int, from_id: int, to_id: int, delta: int) -> Optional[str]:
    """Изменить репутацию. Возвращает причину отказа или None."""
    async with lock:
        since = time.time() - DAY
        if await db.fetch_value(
            "SELECT COUNT(*) FROM rep_votes WHERE from_id = ? AND to_id = ? AND created_at > ?",
            (from_id, to_id, since), default=0,
        ):
            return "pair"
        if await db.fetch_value(
            "SELECT COUNT(*) FROM rep_votes WHERE from_id = ? AND created_at > ?",
            (from_id, since), default=0,
        ) >= REP_DAILY_LIMIT:
            return "daily"
        await db.execute(
            "INSERT INTO rep_votes (chat_id, from_id, to_id, delta, created_at) VALUES (?, ?, ?, ?, ?)",
            (chat_id, from_id, to_id, delta, time.time()),
        )
        await db.execute("UPDATE users SET reputation = reputation + ? WHERE user_id = ?", (delta, to_id))
    return None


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
