"""Питомцы: зоомагазин, прокачка, рынок и битвы."""

from __future__ import annotations

import random
import secrets
import time
from typing import Final

from aiogram import Bot, F, Router
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from database.db import Database
from handlers.games import enabled, parse_bet
from handlers.social import NO_BUTTONS, command, label, ready, target_id
from services import pets, social
from utils import error_handler, html_utils

router: Final[Router] = Router(name="pets")
router.message.filter(F.chat.type.in_({"group", "supergroup"}))

_battles: dict[str, tuple[int, int, int, int, float]] = {}

HELP = (
    "🐾 <b>Питомцы</b>\n"
    "<code>.зоомагазин</code> — кого можно взять\n"
    "<code>.питомец купить кот Барсик</code>\n"
    "<code>.питомцы</code> — твои питомцы\n"
    "<code>.питомец тренировать 12</code> — прокачка (платная, раз в 30 мин)\n"
    "<code>.питомец выбрать 12</code> — кто идёт в бой\n"
    "<code>.питомец имя 12 Новое</code>\n"
    "<code>.питомец продать 12</code> — боту (50% цены и 40% вложенного)\n"
    "<code>.питомец выставить 12 800</code> · <code>снять 12</code> · <code>взять 12</code> · <code>.рынок</code>\n"
    "<code>.битва 50</code> — реплаем на соперника, ставка по желанию (0 — просто бой)"
)


def pet_line(pet) -> str:
    species = pets.BY_CODE[pet["species"]]
    st = pets.stats_of(species, pet["level"])
    need = "макс." if pet["level"] >= pets.MAX_LEVEL else f"{pet['xp']}/{pets.xp_needed(pet['level'])}"
    tag = f" 🏷 {pet['listed_price']} 🪙" if pet["listed_price"] else ""
    return (
        f"{species.emoji} <b>#{pet['id']} {html_utils.h(pet['name'])}</b> · {species.title} · ур. {pet['level']} ({need})\n"
        f"   ❤️{st.hp} ⚔️{st.atk} 🛡{st.df} 💨{st.spd}{tag}"
    )


@router.message(command("зоомагазин"))
async def pet_shop(message: Message, db: Database) -> None:
    if await ready(message, db) is None:
        return
    lines = ["🐾 <b>Зоомагазин</b>"]
    for number, sp in enumerate(pets.SPECIES, 1):
        lines.append(f"{number}. {sp.emoji} <b>{sp.title}</b> — {sp.price} 🪙 · ❤️{sp.hp} ⚔️{sp.atk} 🛡{sp.df} 💨{sp.spd}")
    lines.append("\nКупить: <code>.питомец купить кот Барсик</code> (до 3 питомцев)")
    await message.reply("\n".join(lines))


@router.message(command("питомцы"))
async def my_pets(message: Message, db: Database) -> None:
    user = await ready(message, db)
    if user is None:
        return
    owned = await pets.mine(db, message.chat.id, user.id)
    if not owned:
        await message.reply("Питомцев пока нет. Загляни в <code>.зоомагазин</code> 🐾")
        return
    await message.reply("🐾 <b>Твои питомцы</b>\n" + "\n".join(pet_line(p) for p in owned))


@router.message(command("рынок"))
async def pet_market(message: Message, db: Database) -> None:
    if await ready(message, db) is None:
        return
    listed = await pets.market(db, message.chat.id)
    await message.reply(
        "🏷 <b>Рынок питомцев</b>\n" + ("\n".join(pet_line(p) for p in listed) or "Пока пусто~")
        + ("\n\nВзять: <code>.питомец взять №</code>" if listed else "")
    )


@router.message(command("питомец", "pet"))
async def pet_command(message: Message, args: str, db: Database) -> None:
    user = await ready(message, db)
    if user is None or not await enabled(message, db):
        return
    words = args.split()
    sub = words[0].lower() if words else ""
    chat_id = message.chat.id
    if not sub:
        await message.reply(HELP)
        return
    if sub == "купить":
        species = pets.find_species(words[1]) if len(words) > 1 else None
        if species is None:
            await message.reply("Кого? <code>.питомец купить кот Барсик</code> (список: <code>.зоомагазин</code>)")
            return
        pet_id, error = await pets.buy(db, chat_id, user.id, species, pets.clean_name(" ".join(words[2:])))
        await message.reply(error or f"{species.emoji} Теперь у тебя новый друг! Номер: <b>#{pet_id}</b>")
        return
    number = int(words[1]) if len(words) > 1 and words[1].lstrip("#").isdecimal() else 0
    if not number:
        await message.reply(HELP)
        return
    number = int(words[1].lstrip("#"))
    if sub in ("тренировать", "тренировка", "качать"):
        reply = await pets.train(db, chat_id, user.id, number)
    elif sub == "продать":
        reply = await pets.sell_to_bot(db, chat_id, user.id, number)
    elif sub == "выставить":
        price = int(words[2]) if len(words) > 2 and words[2].isdecimal() else 0
        reply = await pets.list_for_sale(db, chat_id, user.id, number, price)
    elif sub == "снять":
        reply = await pets.unlist(db, chat_id, user.id, number)
    elif sub == "взять":
        reply = await pets.buy_listed(db, chat_id, user.id, number)
    elif sub == "выбрать":
        reply = await pets.set_active(db, chat_id, user.id, number)
    elif sub in ("имя", "назвать"):
        reply = await pets.rename(db, chat_id, user.id, number, pets.clean_name(" ".join(words[2:])))
    else:
        reply = HELP
    await message.reply(reply)


@router.message(command("битва"))
async def battle(message: Message, args: str, db: Database, bot: Bot) -> None:
    user = await ready(message, db)
    if user is None or not await enabled(message, db):
        return
    words = args.split()
    bet = parse_bet(args) if words and words[0].isdecimal() else 0
    who = await target_id(message, db, " ".join(words[1:] if bet else words))
    if user.id < 0 or (who is not None and who < 0):
        await message.reply(NO_BUTTONS)
        return
    if who is None or who == user.id:
        await message.reply("Пример: <code>.битва 50</code> реплаем на соперника")
        return
    chat_id = message.chat.id
    mine = await pets.fighter(db, chat_id, user.id)
    if mine is None:
        await message.reply("Сначала заведи питомца: <code>.зоомагазин</code>")
        return
    if pets.rest_left(mine):
        await message.reply(f"{html_utils.h(mine['name'])} отдыхает ещё {pets.rest_left(mine) // 60 + 1} мин")
        return
    if bet and await social.balance(db, chat_id, user.id) < bet:
        await message.reply("У тебя нет столько ямок~")
        return
    now = time.time()
    for key in [k for k, v in _battles.items() if v[4] < now]:
        del _battles[key]
    key = secrets.token_hex(6)
    _battles[key] = (chat_id, user.id, who, bet, now + 120)
    keyboard = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="🐾 Принять бой", callback_data=f"pb:yes:{key}"),
        InlineKeyboardButton(text="🏳 Отказ", callback_data=f"pb:no:{key}"),
    ]])
    stake = f" за {bet} 🪙" if bet else ""
    await message.reply(
        f"🐾 {await label(bot, db, chat_id, user.id)} вызывает "
        f"<a href=\"tg://user?id={who}\">тебя</a> на битву питомцев{stake}",
        reply_markup=keyboard,
    )


@router.callback_query(F.data.startswith("pb:"))
async def battle_answer(callback: CallbackQuery, db: Database, bot: Bot) -> None:
    try:
        _, answer, key = callback.data.split(":", 2)
        data = _battles.get(key)
        if data is None or data[4] < time.time():
            await callback.answer("Вызов уже неактуален~", show_alert=True)
            return
        chat_id, author, who, bet, _expires = data
        if callback.from_user.id != who:
            await callback.answer("Вызывали не тебя~", show_alert=True)
            return
        _battles.pop(key, None)
        if answer != "yes":
            await callback.message.edit_text("🏳 Битва отклонена")
            await callback.answer()
            return
        a = await pets.fighter(db, chat_id, author)
        b = await pets.fighter(db, chat_id, who)
        problem = None
        if a is None or b is None:
            problem = "У кого-то нет питомца~"
        elif pets.rest_left(a) or pets.rest_left(b):
            problem = "Кто-то из бойцов ещё отдыхает~"
        elif bet and (await social.balance(db, chat_id, author) < bet or await social.balance(db, chat_id, who) < bet):
            problem = "У кого-то не хватает ямок~"
        if problem:
            await callback.message.edit_text(problem)
            await callback.answer()
            return
        sa, sb = pets.BY_CODE[a["species"]], pets.BY_CODE[b["species"]]
        names = (html_utils.h(a["name"]), html_utils.h(b["name"]))
        if names[0] == names[1]:
            names = (names[0] + " №1", names[1] + " №2")
        winner, log = pets.simulate(
            pets.stats_of(sa, a["level"]), pets.stats_of(sb, b["level"]), random.Random(), names
        )
        won, lost = (a, b) if winner == 0 else (b, a)
        owners = (author, who) if winner == 0 else (who, author)
        up_w = await pets.finish_battle(db, won["id"], True)
        up_l = await pets.finish_battle(db, lost["id"], False)
        pay = 0
        if bet:
            pay = min(bet, await social.balance(db, chat_id, owners[1]))
            if pay and await social.add_coins(db, chat_id, owners[1], -pay):
                await social.add_coins(db, chat_id, owners[0], pay)
        lines = [
            f"🐾 <b>{sa.emoji} {names[0]}</b> ({await label(bot, db, chat_id, author)}) vs "
            f"<b>{sb.emoji} {names[1]}</b> ({await label(bot, db, chat_id, who)})",
            *log[-6:],
            f"\n🏆 Победил(а) <b>{html_utils.h(won['name'])}</b>"
            + (f": +{pay} 🪙" if pay else "") + " · +40 опыта, проигравшему +15",
        ]
        if up_w[0]:
            lines.append(f"🎉 {html_utils.h(won['name'])} получил уровень {up_w[1]}!")
        if up_l[0]:
            lines.append(f"🎉 {html_utils.h(lost['name'])} получил уровень {up_l[1]}!")
        await callback.message.edit_text("\n".join(lines))
        await callback.answer()
    except Exception as exc:
        error_handler.log_exception("битве питомцев", exc)
