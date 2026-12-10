"""Магазин бустов для дуэлей, коллекционные предметы и рюкзак."""

from __future__ import annotations

from typing import Final

from aiogram import F, Router
from aiogram.types import Message

from database.db import Database
from handlers.social import command, ready
from services import items

router: Final[Router] = Router(name="shop")
router.message.filter(F.chat.type.in_({"group", "supergroup"}))


async def shop_text(db: Database) -> str:
    lines = ["🛒 <b>Магазин</b>", "", "<b>Бусты для дуэлей</b> (тратятся при срабатывании)"]
    for boost in items.BOOSTS:
        lines.append(f"{boost.emoji} <b>{boost.title}</b> — {boost.price} 🪙\n   {boost.desc}")
    lines += ["", f"<b>Коллекция Ямо</b> (цена плавает, продажа через 3 дня, не дешевле {items.MIN_PRICE} 🪙)"]
    for number, item in enumerate(items.COLLECTIBLES, 1):
        price, prev = await items.price_of(db, item)
        lines.append(f"{number}. {item.emoji} <b>{item.title}</b> — {price} 🪙 {items.trend(price, prev)}")
    lines += ["", "Купить: <code>.купить броня 2</code> или <code>.купить 5</code>",
              "Продать предмет: <code>.продать 5</code>", "Свои вещи: <code>.рюкзак</code>"]
    return "\n".join(lines)


@router.message(command("магазин", "лавка"))
async def show_shop(message: Message, db: Database) -> None:
    if await ready(message, db) is not None:
        await message.reply(await shop_text(db))


@router.message(command("купить"))
async def buy(message: Message, args: str, db: Database) -> None:
    user = await ready(message, db)
    if user is None:
        return
    words = args.split()
    qty = 1
    if len(words) > 1 and words[-1].isdecimal():
        qty = max(1, min(int(words[-1]), items.BOOST_STACK))
        words = words[:-1]
    kind, product = items.find(" ".join(words))
    chat_id = message.chat.id
    if product is None:
        await message.reply("Не знаю такого товара~ Список: <code>.магазин</code>")
    elif kind == "boost":
        refusal = await items.buy_boost(db, chat_id, user.id, product, qty)
        await message.reply(refusal or f"{product.emoji} {product.title} ×{qty} в рюкзаке (−{product.price * qty} 🪙)")
    else:
        await message.reply(await items.buy_item(db, chat_id, user.id, product))


@router.message(command("продать"))
async def sell(message: Message, args: str, db: Database) -> None:
    user = await ready(message, db)
    if user is None:
        return
    kind, product = items.find(args)
    if kind != "item":
        await message.reply("Продаются только коллекционные предметы: <code>.продать 5</code>")
        return
    await message.reply(await items.sell_item(db, message.chat.id, user.id, product))


@router.message(command("рюкзак", "инвентарь"))
async def backpack(message: Message, db: Database) -> None:
    user = await ready(message, db)
    if user is None:
        return
    chat_id = message.chat.id
    lines = ["🎒 <b>Рюкзак</b>"]
    boosts = await items.boosts_of(db, chat_id, user.id)
    if boosts:
        lines.append("Бусты: " + ", ".join(
            f"{items.BOOST_BY_CODE[c].emoji} {items.BOOST_BY_CODE[c].title} ×{n}" for c, n in boosts.items()
        ))
    else:
        lines.append("Бустов нет: <code>.магазин</code>")
    owned = await items.owned_items(db, chat_id, user.id)
    if owned:
        import time

        lines.append("\n<b>Коллекция</b>")
        for row in owned:
            item = items.ITEM_BY_CODE.get(row["item_id"])
            if item is None:
                continue
            price, prev = await items.price_of(db, item)
            wait = row["bought_at"] + items.SELL_DELAY - time.time()
            when = "можно продать" if wait <= 0 else f"продажа через {int(wait // 3600)} ч"
            lines.append(
                f"{item.emoji} {item.title} — {price} 🪙 {items.trend(price, prev)} · {when}"
            )
    await message.reply("\n".join(lines))


@router.message(command("коллекция"))
async def collection(message: Message, db: Database) -> None:
    user = await ready(message, db)
    if user is None:
        return
    count, worth = await items.collection_value(db, message.chat.id, user.id)
    await message.reply(
        f"🏺 Коллекция: {count}/{len(items.COLLECTIBLES)}, гарантированно на {worth} 🪙\n"
        "Подробности: <code>.рюкзак</code>"
    )
