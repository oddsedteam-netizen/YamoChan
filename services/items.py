"""Магазин: бусты для дуэлей и коллекционные предметы с плавающей ценой."""

from __future__ import annotations

import asyncio
import random
import time
from dataclasses import dataclass
from typing import Any, Final, Optional

from database.db import Database
from services import social

MIN_PRICE: Final[int] = 300          # гарантированная цена продажи
SELL_DELAY: Final[int] = 3 * 86400   # продать можно через 3 дня после покупки
MAX_FACTOR: Final[int] = 3           # потолок цены — три базовых
BOOST_STACK: Final[int] = 9
DAILY_DOWN: Final[float] = -0.07
DAILY_UP: Final[float] = 0.085       # средний дрейф ≈ +0,75 % в сутки

market_lock = asyncio.Lock()


@dataclass(frozen=True)
class Boost:
    code: str
    emoji: str
    title: str
    price: int
    desc: str
    aliases: tuple[str, ...] = ()


@dataclass(frozen=True)
class Collectible:
    code: str
    emoji: str
    title: str
    base: int
    desc: str


BOOSTS: Final[tuple[Boost, ...]] = (
    Boost("armor", "🛡", "Броня", 120, "+30% к промаху соперника, срабатывает один раз", ("броня", "броню")),
    Boost("sight", "🎯", "Прицел", 150, "+15% к шансу попасть, на всю дуэль", ("прицел",)),
    Boost("medkit", "🩹", "Аптечка", 200, "один раз не даёт тебя убить", ("аптечка", "аптечку")),
    Boost("uno", "🔄", "UNO", 250, "меняет ход: стреляешь ты, а не соперник", ("uno", "уно")),
    Boost("second", "🍀", "Второй шанс", 180, "после промаха шанс выстрелить ещё раз", ("второй шанс", "шанс", "второй")),
)
BOOST_BY_CODE: Final[dict[str, Boost]] = {b.code: b for b in BOOSTS}

COLLECTIBLES: Final[tuple[Collectible, ...]] = (
    Collectible("yamka", "🕳", "Ямка удачи", 500, "та самая ямка, в которую все падают"),
    Collectible("scroll", "📜", "Свиток правил", 550, "прочитан до конца. Почти никем"),
    Collectible("cake", "🍰", "Тортик модератора", 600, "взятка за мягкий бан"),
    Collectible("sakura", "🌸", "Сакура из ямки", 650, "цветёт круглый год"),
    Collectible("letter", "💌", "Любовное письмо Ямо", 700, "адресат неизвестен"),
    Collectible("plush", "🧸", "Плюшевый банхаммер", 800, "бьёт мягко, но обидно"),
    Collectible("bow", "🎀", "Бантик Ямо-чан", 900, "носит только её доверие"),
    Collectible("phones", "🎧", "Наушники Ямо", 950, "в них играет тишина в чате"),
    Collectible("key", "🔑", "Ключ от чата", 1100, "открывает всё, кроме совести"),
    Collectible("dimple", "😊", "Золотая ямочка", 1200, "редкая улыбка Ямо-чан"),
    Collectible("crown", "👑", "Корона чата", 1400, "тяжела на голове и в кошельке"),
    Collectible("hammer", "🔨", "Банхаммер Ямо-чан", 1500, "тот самый. Не трогать без повода"),
)
ITEM_BY_CODE: Final[dict[str, Collectible]] = {c.code: c for c in COLLECTIBLES}


def norm(text: str) -> str:
    return " ".join(text.lower().replace("ё", "е").split())


def find(query: str) -> tuple[Optional[str], Any]:
    """Найти товар по названию, номеру предмета или началу слова."""
    q = norm(query)
    if not q:
        return None, None
    if q.isdecimal() and 1 <= int(q) <= len(COLLECTIBLES):
        return "item", COLLECTIBLES[int(q) - 1]
    for boost in BOOSTS:
        if q in boost.aliases or q == norm(boost.title):
            return "boost", boost
    for item in COLLECTIBLES:
        if q == item.code or norm(item.title).startswith(q) or (len(q) >= 4 and q in norm(item.title)):
            return "item", item
    return None, None


# ---------- бусты ----------

async def boosts_of(db: Database, chat_id: int, user_id: int) -> dict[str, int]:
    rows = await db.fetch_all(
        "SELECT boost, qty FROM user_boosts WHERE chat_id = ? AND user_id = ? AND qty > 0",
        (chat_id, user_id),
    )
    return {r["boost"]: int(r["qty"]) for r in rows if r["boost"] in BOOST_BY_CODE}


async def buy_boost(db: Database, chat_id: int, user_id: int, boost: Boost, qty: int) -> Optional[str]:
    """Купить буст. Возвращает текст отказа или None."""
    async with market_lock:
        have = (await boosts_of(db, chat_id, user_id)).get(boost.code, 0)
        if have + qty > BOOST_STACK:
            return f"Больше {BOOST_STACK} штук одного буста не унести~"
        if not await social.add_coins(db, chat_id, user_id, -boost.price * qty):
            return "Не хватает ямок~"
        await db.execute(
            "INSERT INTO user_boosts (chat_id, user_id, boost, qty) VALUES (?, ?, ?, ?) "
            "ON CONFLICT(chat_id, user_id, boost) DO UPDATE SET qty = qty + excluded.qty",
            (chat_id, user_id, boost.code, qty),
        )
    return None


async def consume_boost(db: Database, chat_id: int, user_id: int, code: str) -> bool:
    return await db.execute_rowcount(
        "UPDATE user_boosts SET qty = qty - 1 WHERE chat_id = ? AND user_id = ? AND boost = ? AND qty > 0",
        (chat_id, user_id, code),
    ) == 1


# ---------- цены коллекционных предметов ----------

def _step(item: Collectible, day: int, price: int) -> int:
    change = random.Random(f"{item.code}:{day}").uniform(DAILY_DOWN, DAILY_UP)
    return max(MIN_PRICE, min(round(price * (1 + change)), item.base * MAX_FACTOR))


async def price_of(db: Database, item: Collectible, now: Optional[float] = None) -> tuple[int, int]:
    """(цена сейчас, цена за прошлые сутки).

    Цена — детерминированное блуждание: каждые сутки сдвиг считается от
    (предмет, день), поэтому не нужен планировщик и перезапуск ничего не ломает.
    """
    today = int((now if now is not None else time.time()) // 86400)
    async with market_lock:
        row = await db.fetch_one("SELECT day, price, prev FROM item_market WHERE item_id = ?", (item.code,))
        if row is None:
            await db.execute(
                "INSERT INTO item_market (item_id, day, price, prev) VALUES (?, ?, ?, ?)",
                (item.code, today, item.base, item.base),
            )
            return item.base, item.base
        price, prev, day = int(row["price"]), int(row["prev"]), int(row["day"])
        if day >= today:
            return price, prev
        for d in range(max(day + 1, today - 730), today + 1):
            prev, price = price, _step(item, d, price)
        await db.execute(
            "UPDATE item_market SET day = ?, price = ?, prev = ? WHERE item_id = ?",
            (today, price, prev, item.code),
        )
        return price, prev


def trend(price: int, prev: int) -> str:
    return "📈" if price > prev else "📉" if price < prev else "➖"


async def owned_items(db: Database, chat_id: int, user_id: int) -> list[Any]:
    return await db.fetch_all(
        "SELECT item_id, bought_at, bought_price FROM user_items WHERE chat_id = ? AND user_id = ? "
        "ORDER BY bought_at", (chat_id, user_id),
    )


async def buy_item(db: Database, chat_id: int, user_id: int, item: Collectible) -> str:
    price, _ = await price_of(db, item)
    async with market_lock:
        if await db.fetch_value(
            "SELECT COUNT(*) FROM user_items WHERE chat_id = ? AND user_id = ? AND item_id = ?",
            (chat_id, user_id, item.code), default=0,
        ):
            return "Такой предмет у тебя уже есть~ Коллекционный бывает один."
        if not await social.add_coins(db, chat_id, user_id, -price):
            return f"Не хватает ямок: нужно {price} 🪙"
        await db.execute(
            "INSERT INTO user_items (chat_id, user_id, item_id, bought_at, bought_price) VALUES (?, ?, ?, ?, ?)",
            (chat_id, user_id, item.code, time.time(), price),
        )
    return (
        f"{item.emoji} Куплено: <b>{item.title}</b> за {price} 🪙\n"
        f"Продать можно через 3 дня, не дешевле {MIN_PRICE} 🪙."
    )


async def sell_item(db: Database, chat_id: int, user_id: int, item: Collectible) -> str:
    price, _ = await price_of(db, item)
    async with market_lock:
        row = await db.fetch_one(
            "SELECT bought_at, bought_price FROM user_items WHERE chat_id = ? AND user_id = ? AND item_id = ?",
            (chat_id, user_id, item.code),
        )
        if row is None:
            return "У тебя нет такого предмета~"
        wait = float(row["bought_at"]) + SELL_DELAY - time.time()
        if wait > 0:
            return f"Продавать рано: ещё {int(wait // 3600)} ч {int(wait % 3600 // 60)} мин"
        payout = max(MIN_PRICE, price)
        if not await db.execute_rowcount(
            "DELETE FROM user_items WHERE chat_id = ? AND user_id = ? AND item_id = ?",
            (chat_id, user_id, item.code),
        ):
            return "Предмет уже продан~"
        await social.add_coins(db, chat_id, user_id, payout)
    diff = payout - int(row["bought_price"])
    return f"{item.emoji} Продано: <b>{item.title}</b> за {payout} 🪙 ({diff:+d})"


async def collection_value(db: Database, chat_id: int, user_id: int) -> tuple[int, int]:
    """(сколько предметов, их суммарная гарантированная стоимость)."""
    rows = await owned_items(db, chat_id, user_id)
    total = 0
    for row in rows:
        item = ITEM_BY_CODE.get(row["item_id"])
        if item is not None:
            total += max(MIN_PRICE, (await price_of(db, item))[0])
    return len(rows), total
