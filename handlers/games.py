"""Мини-игры на виртуальные «ямки» (без реальных денег) и опросы."""

from __future__ import annotations

import logging
import random
import secrets
import time
from typing import Final

from aiogram import Bot, F, Router
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

import config
from database import queries
from database.db import Database
from handlers.social import command, label, ready, target_id
from services import achievements, permissions, social
from utils import error_handler

logger = logging.getLogger(__name__)

router: Final[Router] = Router(name="games")
router.message.filter(F.chat.type.in_({"group", "supergroup"}))

GAMES_KEY = "games_enabled"
MAX_BET = 1000
POLL_COOLDOWN = 60
_duels: dict[str, tuple[int, int, int, int, float]] = {}
_polls: dict[int, float] = {}

HELP = (
    "🎮 <b>Игры</b> (ямки — виртуальные)\n"
    "<code>.ферма</code> — урожай раз в 4 часа "
    "(10% шанс супермонетки: +100 🪙)\n"
    "<code>.баланс</code>, <code>.топ</code>\n"
    "<code>.монетка 50 орёл</code> / <code>решка</code>\n"
    "<code>.кубик 50</code> — против меня\n"
    "<code>.слоты 50</code>\n"
    "<code>.дуэль 50</code> — реплаем\n"
    "<code>.мафия</code> — партия в чате (роли в личке)\n"
    "<code>.игры вкл</code> / <code>выкл</code> — админам\n\n"
    "👤 <code>.профиль</code>, <code>.ачивки</code>, <code>.настройки</code>, "
    "<code>.осебе текст</code>, <code>.реп</code> реплаем, <code>.топреп</code>\n"
    "🎭 <code>.ник Мила</code> — свой ник (или <code>.ник</code> — показать)\n"
    "❤️ <code>.отношения</code>, <code>.брак</code>, <code>.расстаться</code>, "
    "<code>.развод да</code>, <code>.браки</code>\n"
    "📊 <code>.опрос Вопрос | да | нет</code> (<code>.опрос открытый …</code> — с именами)\n"
    "💡 Команды понимают <code>.</code>, <code>/</code> и <code>!</code> — как удобнее"
)


async def enabled(message: Message, db: Database) -> bool:
    settings = await queries.get_chat_settings(db, message.chat.id)
    if settings.get(GAMES_KEY, True):
        return True
    await message.reply("Игры в этом чате выключены~")
    return False


def parse_bet(args: str) -> int:
    first = args.split()[0] if args.split() else ""
    return int(first) if first.isdecimal() and 0 < int(first) <= MAX_BET else 0


async def take_bet(message: Message, args: str, db: Database, usage: str):
    """(игрок, ставка) со списанной ставкой или None."""
    user = await ready(message, db)
    if user is None or not await enabled(message, db):
        return None
    bet = parse_bet(args)
    if not bet:
        await message.reply(f"Пример: <code>{usage}</code> (ставка 1–{MAX_BET})")
        return None
    if not await social.add_coins(db, message.chat.id, user.id, -bet):
        await message.reply("Не хватает ямок~ Загляни на <code>.ферма</code>")
        return None
    return user, bet


@router.message(command("игры"))
async def games_help(message: Message, args: str, db: Database, bot: Bot) -> None:
    word = args.strip().lower()
    if word in ("вкл", "выкл"):
        rights = await permissions.check_moderation_rights(bot, message)
        if not rights.allowed:
            return
        await queries.update_chat_setting(db, message.chat.id, GAMES_KEY, word == "вкл")
        await message.reply(f"Игры: {'✅' if word == 'вкл' else '❌'}")
        return
    if await ready(message, db) is not None:
        await message.reply(HELP)


@router.message(command("ферма"))
async def farm(message: Message, db: Database) -> None:
    user = await ready(message, db)
    if user is None or not await enabled(message, db):
        return
    amount = random.randint(50, 150)
    wait = await social.farm(db, message.chat.id, user.id, amount)
    if wait:
        await message.reply(f"🌱 Ещё растёт: {wait // 3600} ч {wait % 3600 // 60} мин")
        return
    bonus = social.supercoin_bonus(random.random())
    if bonus:
        await social.add_coins(db, message.chat.id, user.id, bonus)
    count = await social.bump_game_stat(db, user.id, "farm_count")
    awarded = await achievements.check_stat(db, user.id, "farm_count", count)
    lines = [f"🌾 Собрано {amount} 🪙"]
    if bonus:
        lines.append(config.FARM_SUPERCOIN_TEXT.format(bonus=bonus))
    await message.reply(
        "\n".join(lines) + achievements.new_awarded_line(awarded)
    )
    if bonus:
        logger.info(
            "Супермонетка в чате %s у %s: +%s ямок.", message.chat.id, user.id, bonus
        )


@router.message(command("баланс"))
async def show_balance(message: Message, db: Database) -> None:
    user = await ready(message, db)
    if user is not None:
        await message.reply(f"🪙 {await social.balance(db, message.chat.id, user.id)}")


@router.message(command("топ"))
async def top(message: Message, db: Database, bot: Bot) -> None:
    if await ready(message, db) is None:
        return
    rows = await social.top_coins(db, message.chat.id)
    lines = [f"{i}. {await label(bot, db, message.chat.id, r['user_id'])} — {r['value']} 🪙"
             for i, r in enumerate(rows, 1)]
    await message.reply("🏆 <b>Топ богачей</b>\n" + ("\n".join(lines) or "Пока пусто~"))


@router.message(command("монетка"))
async def coin(message: Message, args: str, db: Database) -> None:
    parts = args.lower().split()
    side = parts[1].replace("ё", "е") if len(parts) > 1 else ""
    if side not in ("орел", "решка"):
        if await ready(message, db) is not None:
            await message.reply("Пример: <code>.монетка 50 орёл</code>")
        return
    taken = await take_bet(message, args, db, ".монетка 50 орёл")
    if taken is None:
        return
    user, bet = taken
    result = random.choice(("орел", "решка"))
    if result == side:
        await social.add_coins(db, message.chat.id, user.id, bet * 2)
    await message.reply(
        f"🪙 Выпало: {result.replace('орел', 'орёл')}. " + (f"+{bet}" if result == side else f"−{bet}")
    )


@router.message(command("кубик"))
async def dice(message: Message, args: str, db: Database) -> None:
    taken = await take_bet(message, args, db, ".кубик 50")
    if taken is None:
        return
    user, bet = taken
    mine, yours = random.randint(1, 6), random.randint(1, 6)
    payout = bet * 2 if yours > mine else bet if yours == mine else 0
    if payout:
        await social.add_coins(db, message.chat.id, user.id, payout)
    await message.reply(f"🎲 У тебя {yours}, у меня {mine}. Итог: {payout - bet:+d}")


@router.message(command("слоты", "казино"))
async def slots(message: Message, args: str, db: Database) -> None:
    taken = await take_bet(message, args, db, ".слоты 50")
    if taken is None:
        return
    user, bet = taken
    try:
        value = (await message.reply_dice(emoji="🎰")).dice.value
    except Exception as exc:
        await social.add_coins(db, message.chat.id, user.id, bet)  # вернуть ставку
        error_handler.log_exception("слотах", exc)
        return
    # 64 — три семёрки, 1/22/43 — остальные тройки.
    jackpot = value == 64
    multiplier = 30 if jackpot else 10 if value in (1, 22, 43) else 0
    if multiplier:
        await social.add_coins(db, message.chat.id, user.id, bet * multiplier)
    suffix = ""
    if jackpot:
        await social.award_rep(
            db, message.chat.id, user.id, 1, kind="jackpot", daily_cap=1
        )
        count = await social.bump_game_stat(db, user.id, "jackpots")
        awarded = await achievements.check_stat(db, user.id, "jackpots", count)
        suffix = achievements.new_awarded_line(awarded)
    await message.reply(
        f"🎰 {'+' + str(bet * (multiplier - 1)) if multiplier else '−' + str(bet)}"
        + suffix
    )


@router.message(command("дуэль"))
async def duel(message: Message, args: str, db: Database, bot: Bot) -> None:
    user = await ready(message, db)
    if user is None or not await enabled(message, db):
        return
    bet = parse_bet(args)
    rest = " ".join(args.split()[1:])
    who = await target_id(message, db, rest)
    if who is not None and who < 0:
        await message.reply("Это персона канала — дуэль с каналом не получится~ 💕")
        return
    if not bet or who is None or who == user.id:
        await message.reply("Пример: <code>.дуэль 50</code> реплаем на соперника")
        return
    now = time.time()
    for key in [k for k, v in _duels.items() if v[4] < now]:
        del _duels[key]
    key = secrets.token_hex(6)
    _duels[key] = (message.chat.id, user.id, who, bet, now + 120)
    keyboard = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="⚔️ Принять", callback_data=f"duel:yes:{key}"),
        InlineKeyboardButton(text="🏳 Отказ", callback_data=f"duel:no:{key}"),
    ]])
    await message.reply(
        f"⚔️ {await label(bot, db, message.chat.id, user.id)} вызывает "
        f"<a href=\"tg://user?id={who}\">тебя</a> на дуэль за {bet} 🪙",
        reply_markup=keyboard,
    )


@router.callback_query(F.data.startswith("duel:"))
async def duel_answer(callback: CallbackQuery, db: Database, bot: Bot) -> None:
    try:
        _, answer, key = callback.data.split(":", 2)
        data = _duels.get(key)
        if data is None or data[4] < time.time():
            await callback.answer("Дуэль уже неактуальна~", show_alert=True)
            return
        chat_id, author, who, bet, _expires = data
        if callback.from_user.id != who:
            await callback.answer("Вызывали не тебя~", show_alert=True)
            return
        _duels.pop(key, None)
        if answer != "yes":
            await callback.message.edit_text("🏳 Дуэль отклонена")
        elif not await social.add_coins(db, chat_id, who, -bet):
            await callback.message.edit_text("У принявшего не хватает ямок~")
        elif not await social.add_coins(db, chat_id, author, -bet):
            await social.add_coins(db, chat_id, who, bet)
            await callback.message.edit_text("У вызвавшего уже не хватает ямок~")
        else:
            winner = random.choice((author, who))
            await social.add_coins(db, chat_id, winner, bet * 2)
            await social.award_rep(db, chat_id, winner, 1, kind="duel", daily_cap=3)
            wins = await social.bump_game_stat(db, winner, "duels_won")
            awarded = await achievements.check_stat(db, winner, "duels_won", wins)
            await callback.message.edit_text(
                f"⚔️ Победил(а) {await label(bot, db, chat_id, winner)}: +{bet} 🪙"
                + achievements.new_awarded_line(awarded)
            )
        await callback.answer()
    except Exception as exc:
        error_handler.log_exception("дуэли", exc)


def parse_poll(args: str):
    """(анонимный, вопрос, варианты) или None."""
    anonymous = True
    words = args.split(maxsplit=1)
    if words and words[0].lower() == "открытый":
        anonymous, args = False, words[1] if len(words) > 1 else ""
    separator = "|" if "|" in args else "\n"
    parts = [p.strip() for p in args.split(separator) if p.strip()]
    if len(parts) < 3 or len(parts) > 11 or len(parts[0]) > 300 or any(len(p) > 100 for p in parts[1:]):
        return None
    return anonymous, parts[0], parts[1:]


@router.message(command("опрос"))
async def poll(message: Message, args: str, db: Database, bot: Bot) -> None:
    # Анонимному админу и каналу опрос тоже доступен: личность тут не нужна.
    if message.sender_chat is None and await ready(message, db) is None:
        return
    parsed = parse_poll(args)
    if parsed is None:
        await message.reply("Пример: <code>.опрос Пицца? | да | нет</code> (2–10 вариантов)")
        return
    now = time.monotonic()
    if now - _polls.get(message.chat.id, -POLL_COOLDOWN) < POLL_COOLDOWN:
        await message.reply("Опросы — не чаще раза в минуту~")
        return
    anonymous, question, options = parsed
    try:
        await bot.send_poll(
            message.chat.id, question, options, is_anonymous=anonymous,
            message_thread_id=message.message_thread_id if message.is_topic_message else None,
        )
        _polls[message.chat.id] = now
    except Exception as exc:
        error_handler.log_exception("опросе", exc)
        await message.reply("Не получилось создать опрос~ Проверь мои права.")
