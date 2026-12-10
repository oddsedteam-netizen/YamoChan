"""Питомцы: покупка, прокачка, продажа, рынок и бои. Логика боя — чистая функция."""

from __future__ import annotations

import asyncio
import random
import re
import time
from dataclasses import dataclass
from typing import Any, Final, Optional

from database.db import Database
from services import social

MAX_PETS: Final[int] = 3
MAX_LEVEL: Final[int] = 20
TRAIN_COOLDOWN: Final[int] = 30 * 60
BATTLE_COOLDOWN: Final[int] = 10 * 60
MARKET_FEE: Final[float] = 0.05
MAX_LIST_PRICE: Final[int] = 100_000
NAME_LIMIT: Final[int] = 16

lock = asyncio.Lock()


@dataclass(frozen=True)
class Species:
    code: str
    emoji: str
    title: str
    price: int
    hp: int
    atk: int
    df: int
    spd: int


SPECIES: Final[tuple[Species, ...]] = (
    Species("chick", "🐣", "Ямоцыплёнок", 200, 30, 6, 2, 5),
    Species("cat", "🐱", "Ямокот", 500, 36, 8, 3, 8),
    Species("fox", "🦊", "Ямолис", 900, 42, 10, 4, 9),
    Species("wolf", "🐺", "Ямоволк", 1400, 50, 12, 6, 7),
    Species("dragon", "🐲", "Ямодракон", 2200, 60, 14, 8, 6),
)
BY_CODE: Final[dict[str, Species]] = {s.code: s for s in SPECIES}
ALIASES: Final[dict[str, str]] = {
    "цыплёнок": "chick", "цыпленок": "chick", "кот": "cat", "кошка": "cat",
    "лис": "fox", "лиса": "fox", "волк": "wolf", "дракон": "dragon",
}


def find_species(query: str) -> Optional[Species]:
    q = query.lower().replace("ё", "е").strip()
    if q.isdecimal() and 1 <= int(q) <= len(SPECIES):
        return SPECIES[int(q) - 1]
    for alias, code in ALIASES.items():
        if q == alias.replace("ё", "е"):
            return BY_CODE[code]
    for species in SPECIES:
        if species.title.lower().replace("ё", "е").startswith(q) and len(q) >= 3:
            return species
    return None


def clean_name(raw: str) -> str:
    """Имя без разметки, пингов и ссылок."""
    name = re.sub(r"[<>@#&\n\r]|https?://|t\.me", "", raw, flags=re.IGNORECASE)
    return " ".join(name.split())[:NAME_LIMIT]


def xp_needed(level: int) -> int:
    return 50 * level


def train_cost(level: int) -> int:
    return 30 + 15 * level


@dataclass(frozen=True)
class Stats:
    hp: int
    atk: int
    df: int
    spd: int

    @property
    def power(self) -> int:
        return self.hp + self.atk * 4 + self.df * 3 + self.spd


def stats_of(species: Species, level: int) -> Stats:
    up = level - 1
    return Stats(species.hp + 5 * up, species.atk + up, species.df + up // 2, species.spd)


def sell_value(species: Species, invested: int) -> int:
    """Выкуп ботом: половина цены и 40 % вложенного в тренировки."""
    return int(species.price * 0.5 + invested * 0.4)


def grant_xp(level: int, xp: int, gain: int) -> tuple[int, int, int]:
    """(новый уровень, остаток опыта, сколько уровней взято)."""
    start = level
    xp += gain
    while level < MAX_LEVEL and xp >= xp_needed(level):
        xp -= xp_needed(level)
        level += 1
    if level >= MAX_LEVEL:
        xp = 0
    return level, xp, level - start


def simulate(a: Stats, b: Stats, rng: random.Random, names: tuple[str, str]) -> tuple[int, list[str]]:
    """Бой до 20 раундов. Возвращает (0 или 1 — победитель, журнал)."""
    hp = [a.hp, b.hp]
    stats = (a, b)
    order = [0, 1] if (a.spd, rng.random()) >= (b.spd, rng.random()) else [1, 0]
    log: list[str] = []
    for rnd in range(1, 21):
        for i in order:
            j = 1 - i
            if hp[0] <= 0 or hp[1] <= 0:
                break
            if rng.random() < 0.08:
                log.append(f"{rnd}. {names[j]} увернулся от {names[i]}")
                continue
            dmg = max(1, round(stats[i].atk * rng.uniform(0.8, 1.2) - stats[j].df * 0.5))
            crit = rng.random() < 0.10
            if crit:
                dmg = round(dmg * 1.5)
            hp[j] -= dmg
            log.append(f"{rnd}. {names[i]} {'💥 критует' if crit else 'бьёт'} на {dmg}")
        if hp[0] <= 0 or hp[1] <= 0:
            break
    ratio = [max(0, hp[0]) / a.hp, max(0, hp[1]) / b.hp]
    winner = 0 if ratio[0] > ratio[1] else 1 if ratio[1] > ratio[0] else rng.randint(0, 1)
    return winner, log


# ---------- база ----------

async def mine(db: Database, chat_id: int, user_id: int) -> list[Any]:
    return await db.fetch_all(
        "SELECT * FROM pets WHERE chat_id = ? AND owner_id = ? ORDER BY id", (chat_id, user_id)
    )


async def get(db: Database, chat_id: int, pet_id: int) -> Optional[Any]:
    return await db.fetch_one("SELECT * FROM pets WHERE id = ? AND chat_id = ?", (pet_id, chat_id))


async def get_owned(db: Database, chat_id: int, user_id: int, pet_id: int) -> Optional[Any]:
    pet = await get(db, chat_id, pet_id)
    return pet if pet is not None and pet["owner_id"] == user_id else None


async def buy(db: Database, chat_id: int, user_id: int, species: Species, name: str) -> tuple[Optional[int], str]:
    async with lock:
        if len(await mine(db, chat_id, user_id)) >= MAX_PETS:
            return None, f"Больше {MAX_PETS} питомцев не прокормить~"
        if not await social.add_coins(db, chat_id, user_id, -species.price):
            return None, f"Не хватает ямок: нужно {species.price} 🪙"
        pet_id = await db.insert(
            "INSERT INTO pets (chat_id, owner_id, species, name, created_at) VALUES (?, ?, ?, ?, ?)",
            (chat_id, user_id, species.code, name or species.title, time.time()),
        )
    return int(pet_id), ""


async def train(db: Database, chat_id: int, user_id: int, pet_id: int) -> str:
    async with lock:
        pet = await get_owned(db, chat_id, user_id, pet_id)
        if pet is None:
            return "Такого питомца у тебя нет~"
        if pet["listed_price"]:
            return "Он выставлен на рынок. Сначала <code>.питомец снять</code>"
        if pet["level"] >= MAX_LEVEL:
            return "Питомец достиг максимума — дальше расти некуда~ 🌟"
        wait = pet["trained_at"] + TRAIN_COOLDOWN - time.time()
        if wait > 0:
            return f"Устал. Отдых ещё {int(wait // 60) + 1} мин"
        cost = train_cost(pet["level"])
        if not await social.add_coins(db, chat_id, user_id, -cost):
            return f"Тренировка стоит {cost} 🪙, а ямок не хватает~"
        level, xp, gained = grant_xp(pet["level"], pet["xp"], 30)
        await db.execute(
            "UPDATE pets SET level = ?, xp = ?, invested = invested + ?, trained_at = ? WHERE id = ?",
            (level, xp, cost, time.time(), pet_id),
        )
    text = f"💪 {pet['name']} потренировался: +30 опыта (−{cost} 🪙)"
    return text + (f"\n🎉 Новый уровень: <b>{level}</b>!" if gained else "")


async def sell_to_bot(db: Database, chat_id: int, user_id: int, pet_id: int) -> str:
    async with lock:
        pet = await get_owned(db, chat_id, user_id, pet_id)
        if pet is None:
            return "Такого питомца у тебя нет~"
        value = sell_value(BY_CODE[pet["species"]], pet["invested"])
        if not await db.execute_rowcount("DELETE FROM pets WHERE id = ? AND owner_id = ?", (pet_id, user_id)):
            return "Питомца уже нет~"
        await db.execute("DELETE FROM pet_active WHERE chat_id = ? AND pet_id = ?", (chat_id, pet_id))
        await social.add_coins(db, chat_id, user_id, value)
    return f"🤝 {pet['name']} уехал в добрые руки. Выручка: {value} 🪙"


async def list_for_sale(db: Database, chat_id: int, user_id: int, pet_id: int, price: int) -> str:
    if not 1 <= price <= MAX_LIST_PRICE:
        return f"Цена: от 1 до {MAX_LIST_PRICE} 🪙"
    async with lock:
        if await get_owned(db, chat_id, user_id, pet_id) is None:
            return "Такого питомца у тебя нет~"
        await db.execute("UPDATE pets SET listed_price = ? WHERE id = ?", (price, pet_id))
    return f"🏷 Питомец #{pet_id} выставлен за {price} 🪙 (комиссия {int(MARKET_FEE * 100)}% с продавца). Смотри <code>.рынок</code>"


async def unlist(db: Database, chat_id: int, user_id: int, pet_id: int) -> str:
    if not await db.execute_rowcount(
        "UPDATE pets SET listed_price = NULL WHERE id = ? AND chat_id = ? AND owner_id = ?",
        (pet_id, chat_id, user_id),
    ):
        return "Такого питомца у тебя нет~"
    return "Снят с рынка~"


async def market(db: Database, chat_id: int) -> list[Any]:
    return await db.fetch_all(
        "SELECT * FROM pets WHERE chat_id = ? AND listed_price IS NOT NULL ORDER BY listed_price LIMIT 15",
        (chat_id,),
    )


async def buy_listed(db: Database, chat_id: int, buyer_id: int, pet_id: int) -> str:
    async with lock:
        pet = await get(db, chat_id, pet_id)
        if pet is None or not pet["listed_price"]:
            return "Этого питомца нет на рынке~"
        seller, price = pet["owner_id"], int(pet["listed_price"])
        if seller == buyer_id:
            return "Это твой питомец~ Снять: <code>.питомец снять</code>"
        if len(await mine(db, chat_id, buyer_id)) >= MAX_PETS:
            return f"Больше {MAX_PETS} питомцев не прокормить~"
        if not await social.add_coins(db, chat_id, buyer_id, -price):
            return f"Не хватает ямок: нужно {price} 🪙"
        moved = await db.execute_rowcount(
            "UPDATE pets SET owner_id = ?, listed_price = NULL WHERE id = ? AND owner_id = ? AND listed_price = ?",
            (buyer_id, pet_id, seller, price),
        )
        if not moved:
            await social.add_coins(db, chat_id, buyer_id, price)
            return "Сделка сорвалась: питомца уже забрали~"
        await db.execute("DELETE FROM pet_active WHERE chat_id = ? AND pet_id = ?", (chat_id, pet_id))
        await social.add_coins(db, chat_id, seller, price - int(price * MARKET_FEE))
    return f"🐾 {pet['name']} теперь твой! (−{price} 🪙)"


async def set_active(db: Database, chat_id: int, user_id: int, pet_id: int) -> str:
    pet = await get_owned(db, chat_id, user_id, pet_id)
    if pet is None:
        return "Такого питомца у тебя нет~"
    await db.execute(
        "INSERT INTO pet_active (chat_id, user_id, pet_id) VALUES (?, ?, ?) "
        "ON CONFLICT(chat_id, user_id) DO UPDATE SET pet_id = excluded.pet_id",
        (chat_id, user_id, pet_id),
    )
    return f"⭐ В бой пойдёт {pet['name']}"


async def rename(db: Database, chat_id: int, user_id: int, pet_id: int, name: str) -> str:
    if not name:
        return "Имя пустое или состоит из запрещённых символов~"
    if not await db.execute_rowcount(
        "UPDATE pets SET name = ? WHERE id = ? AND chat_id = ? AND owner_id = ?",
        (name, pet_id, chat_id, user_id),
    ):
        return "Такого питомца у тебя нет~"
    return f"✏️ Теперь его зовут {name}"


async def fighter(db: Database, chat_id: int, user_id: int) -> Optional[Any]:
    """Питомец для боя: выбранный, иначе самый сильный не на рынке."""
    row = await db.fetch_one(
        "SELECT p.* FROM pets p JOIN pet_active a ON a.pet_id = p.id "
        "WHERE a.chat_id = ? AND a.user_id = ? AND p.owner_id = ? AND p.listed_price IS NULL",
        (chat_id, user_id, user_id),
    )
    if row is not None:
        return row
    pets = [p for p in await mine(db, chat_id, user_id) if not p["listed_price"]]
    return max(pets, key=lambda p: (p["level"], p["id"]), default=None)


def rest_left(pet: Any) -> int:
    return max(0, int(pet["battled_at"] + BATTLE_COOLDOWN - time.time()))


async def finish_battle(db: Database, pet_id: int, won: bool) -> tuple[int, int]:
    """Опыт за бой. Возвращает (получено уровней, новый уровень)."""
    async with lock:
        pet = await db.fetch_one("SELECT level, xp FROM pets WHERE id = ?", (pet_id,))
        if pet is None:
            return 0, 1
        level, xp, gained = grant_xp(pet["level"], pet["xp"], 40 if won else 15)
        await db.execute(
            "UPDATE pets SET level = ?, xp = ?, battled_at = ? WHERE id = ?",
            (level, xp, time.time(), pet_id),
        )
    return gained, level


async def best_level(db: Database, chat_id: int, user_id: int) -> tuple[int, int]:
    """(сколько питомцев, максимальный уровень)."""
    pets = await mine(db, chat_id, user_id)
    return len(pets), max((p["level"] for p in pets), default=0)
