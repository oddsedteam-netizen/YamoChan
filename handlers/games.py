"""Мини-игры на виртуальные «ямки» (без реальных денег) и опросы."""

from __future__ import annotations

import asyncio
import logging
import random
import secrets
import time
from dataclasses import dataclass, field
from typing import Final, Optional

from aiogram import Bot, F, Router
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

import config
from database import queries
from database.db import Database
from handlers.social import NO_BUTTONS, command, label, ready, target_id
from services import achievements, items, permissions, social
from services import duel as duel_engine
from utils import error_handler

logger = logging.getLogger(__name__)

router: Final[Router] = Router(name="games")
router.message.filter(F.chat.type.in_({"group", "supergroup"}))

GAMES_KEY = "games_enabled"
MAX_BET = 1000
POLL_COOLDOWN = 60
_polls: dict[int, float] = {}

HELP = (
    "🎮 <b>Игры</b> (ямки — виртуальные)\n"
    "<code>.ферма</code> — урожай раз в 4 часа "
    "(10% шанс супермонетки: +100 🪙)\n"
    "<code>.баланс</code>, <code>.топ</code>\n"
    "<code>.монетка 50 орёл</code> / <code>решка</code>\n"
    "<code>.кубик 50</code> — против меня\n"
    "<code>.слоты 50</code>\n"
    "<code>.дуэль 50</code> — стрельба на двоих, реплаем\n"
    "<code>.магазин</code>, <code>.рюкзак</code> — бусты и коллекция\n"
    "<code>.зоомагазин</code>, <code>.питомцы</code>, <code>.битва</code> — питомцы\n"
    "<code>.мафия</code> — партия в чате (роли в личке)\n"
    "<code>.игры вкл</code> / <code>выкл</code> — админам\n\n"
    "👤 <code>.профиль</code>, <code>.ачивки</code>, <code>.настройки</code>, "
    "<code>.осебе текст</code>, <code>.реп</code> реплаем, <code>.топреп</code>\n"
    "🎭 <code>.ник Мила</code> — свой ник (или <code>.ник</code> — показать)\n"
    "❤️ <code>.отношения</code> → <code>.помолвка</code> → <code>.брак</code>, <code>.пара</code>, "
    "<code>.свидание</code>, <code>.подарок 100</code>, <code>.семья внести 100</code>, "
    "<code>.расстаться</code>, <code>.развод да</code>, <code>.браки</code>\n"
    "🤝 <code>.дружба</code>, <code>.друзья</code>, <code>.раздружиться</code>\n"
    "🏷 <code>.тег Котик</code> / <code>.тег чата Котик</code> — админам, вместо «Админ»\n"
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


# ---------- дуэль на выстрелах ----------

TURN_SECONDS = 45
_challenges: dict[str, tuple[int, int, int, int, float]] = {}
_matches: dict[str, "Match"] = {}
_busy: set[tuple[int, int]] = set()
_tasks: set[asyncio.Task] = set()


@dataclass
class Match:
    chat_id: int
    bet: int
    duel: duel_engine.Duel
    names: dict[int, str]
    log: list[str]
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    message: Optional[Message] = None


def duel_keyboard(key: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="🔫 Выстрелить", callback_data=f"dl:shoot:{key}"),
        InlineKeyboardButton(text="🔄 UNO", callback_data=f"dl:uno:{key}"),
    ]])


def describe(event: tuple, names: dict[int, str]) -> str:
    kind = event[0]
    if kind == "armor":
        return f"🛡 Броня {names[event[1]]} приняла удар на себя"
    if kind == "miss":
        return f"💨 {names[event[1]]} промахнулся"
    if kind == "hit":
        return f"💥 {names[event[1]]} попал — {names[event[2]]} выбыл(а)!"
    if kind == "medkit":
        return f"🩹 {names[event[2]]} ранен(а), но аптечка спасла"
    if kind == "again":
        return f"🍀 Второй шанс: {names[event[1]]} стреляет снова"
    return "🤝 Патроны кончились — ничья"


def board(match: Match) -> str:
    duel = match.duel
    shooter = match.names[duel.turn]
    header = (
        f"⚔️ <b>{match.names[duel.a.uid]}</b> против <b>{match.names[duel.b.uid]}</b> · ставка {match.bet} 🪙\n"
        f"🎒 Бустов: {len(duel.a.boosts)} / {len(duel.b.boosts)} · выстрелов: {duel.shots}/{duel_engine.MAX_SHOTS}"
    )
    tail = "\n".join(match.log[-5:])
    if duel.finished:
        return f"{header}\n\n{tail}"
    return f"{header}\n\n{tail}\n\n🎯 Стреляет <b>{shooter}</b> ({TURN_SECONDS} с на ход)"


def short_names(a: int, b: int, label_a: str, label_b: str) -> dict[int, str]:
    """Одинаковые подписи (два «Админа») различаем номерами."""
    if label_a == label_b:
        return {a: f"{label_a} №1", b: f"{label_b} №2"}
    return {a: label_a, b: label_b}


@router.message(command("дуэль"))
async def duel(message: Message, args: str, db: Database, bot: Bot) -> None:
    user = await ready(message, db)
    if user is None or not await enabled(message, db):
        return
    bet = parse_bet(args)
    rest = " ".join(args.split()[1:])
    who = await target_id(message, db, rest)
    if user.id < 0 or (who is not None and who < 0):
        await message.reply(NO_BUTTONS)
        return
    if not bet or who is None or who == user.id:
        await message.reply("Пример: <code>.дуэль 50</code> реплаем на соперника")
        return
    chat_id = message.chat.id
    if (chat_id, user.id) in _busy or (chat_id, who) in _busy:
        await message.reply("Кто-то из вас уже в дуэли~")
        return
    if await social.balance(db, chat_id, user.id) < bet:
        await message.reply("У тебя нет столько ямок~")
        return
    now = time.time()
    for key in [k for k, v in _challenges.items() if v[4] < now]:
        del _challenges[key]
    key = secrets.token_hex(6)
    _challenges[key] = (chat_id, user.id, who, bet, now + 120)
    keyboard = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="⚔️ Принять", callback_data=f"duel:yes:{key}"),
        InlineKeyboardButton(text="🏳 Отказ", callback_data=f"duel:no:{key}"),
    ]])
    await message.reply(
        f"⚔️ {await label(bot, db, chat_id, user.id)} вызывает "
        f"<a href=\"tg://user?id={who}\">тебя</a> на дуэль за {bet} 🪙\n"
        "Стреляете по очереди, бусты из <code>.рюкзак</code> сработают сами.",
        reply_markup=keyboard,
    )


@router.callback_query(F.data.startswith("duel:"))
async def duel_answer(callback: CallbackQuery, db: Database, bot: Bot) -> None:
    try:
        _, answer, key = callback.data.split(":", 2)
        data = _challenges.get(key)
        if data is None or data[4] < time.time():
            await callback.answer("Дуэль уже неактуальна~", show_alert=True)
            return
        chat_id, author, who, bet, _expires = data
        if callback.from_user.id != who:
            await callback.answer("Вызывали не тебя~", show_alert=True)
            return
        _challenges.pop(key, None)
        if answer != "yes":
            await callback.message.edit_text("🏳 Дуэль отклонена")
            await callback.answer()
            return
        if (chat_id, author) in _busy or (chat_id, who) in _busy:
            await callback.message.edit_text("Кто-то из вас уже в другой дуэли~")
            await callback.answer()
            return
        for uid in (author, who):
            if await social.balance(db, chat_id, uid) < bet:
                await callback.message.edit_text("У кого-то из вас уже не хватает ямок~")
                await callback.answer()
                return
        fighters = []
        for uid in (author, who):
            have = await items.boosts_of(db, chat_id, uid)
            fighters.append(duel_engine.Fighter(uid, {code for code in have if code in items.BOOST_BY_CODE}))
        names = short_names(
            author, who, await label(bot, db, chat_id, author), await label(bot, db, chat_id, who)
        )
        match = Match(chat_id, bet, duel_engine.start(fighters[0], fighters[1], random.Random()), names, [])
        match.message = callback.message
        _matches[key] = match
        _busy.update({(chat_id, author), (chat_id, who)})
        await callback.message.edit_text(board(match), reply_markup=duel_keyboard(key))
        arm_timer(key, bot, db)
        await callback.answer()
    except Exception as exc:
        error_handler.log_exception("дуэли", exc)


def arm_timer(key: str, bot: Bot, db: Database) -> None:
    """Если игрок молчит, за него стреляет бот — ставки не зависают."""
    match = _matches.get(key)
    if match is None:
        return
    version = match.duel.version

    async def tick() -> None:
        await asyncio.sleep(TURN_SECONDS)
        current = _matches.get(key)
        if current is None or current.duel.version != version:
            return
        try:
            await take_turn(key, current.duel.turn, bot, db, auto=True)
        except Exception as exc:
            error_handler.log_exception("автоходе дуэли", exc)

    task = asyncio.create_task(tick())
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)


async def take_turn(key: str, uid: int, bot: Bot, db: Database, *, auto: bool = False) -> Optional[str]:
    """Выстрел игрока. Возвращает текст отказа или None."""
    match = _matches.get(key)
    if match is None:
        return "Дуэль уже закончилась~"
    async with match.lock:
        duel = match.duel
        if duel.finished:
            return "Дуэль уже закончилась~"
        if duel.turn != uid:
            return "Сейчас не твой ход~"
        events = duel_engine.shoot(duel, random.Random())
        if auto:
            match.log.append("⏰ Время вышло — выстрел за игрока")
        match.log.extend(describe(e, match.names) for e in events)
        if duel.finished:
            await settle(key, match, db)
        await edit_board(match, key, duel.finished)
    if not duel.finished:
        arm_timer(key, bot, db)
    return None


async def edit_board(match: Match, key: str, finished: bool) -> None:
    if match.message is None:
        return
    try:
        await match.message.edit_text(board(match), reply_markup=None if finished else duel_keyboard(key))
    except Exception as exc:
        error_handler.log_exception("обновлении дуэли", exc)


async def settle(key: str, match: Match, db: Database) -> None:
    """Расчёт: ставка переходит от проигравшего, бусты списываются."""
    duel = match.duel
    chat_id = match.chat_id
    _matches.pop(key, None)
    for fighter in (duel.a, duel.b):
        _busy.discard((chat_id, fighter.uid))
        for code in duel_engine.used_boosts(duel, fighter.uid):
            await items.consume_boost(db, chat_id, fighter.uid, code)
    if duel.winner is None:
        return
    winner = duel.winner
    loser = duel.opponent(winner).uid
    # Ставка не замораживалась, поэтому забираем сколько есть.
    pay = min(match.bet, await social.balance(db, chat_id, loser))
    if pay and await social.add_coins(db, chat_id, loser, -pay):
        await social.add_coins(db, chat_id, winner, pay)
    await social.award_rep(db, chat_id, winner, 1, kind="duel", daily_cap=3)
    wins = await social.bump_game_stat(db, winner, "duels_won")
    awarded = await achievements.check_stat(db, winner, "duels_won", wins)
    match.log.append(f"🏆 {match.names[winner]} забирает {pay} 🪙" + achievements.new_awarded_line(awarded))


@router.callback_query(F.data.startswith("dl:"))
async def duel_buttons(callback: CallbackQuery, db: Database, bot: Bot) -> None:
    try:
        _, action, key = callback.data.split(":", 2)
        match = _matches.get(key)
        uid = callback.from_user.id
        if match is None:
            await callback.answer("Дуэль уже закончилась~", show_alert=True)
            return
        if uid not in (match.duel.a.uid, match.duel.b.uid):
            await callback.answer("Ты не участвуешь~", show_alert=True)
            return
        if action == "shoot":
            refusal = await take_turn(key, uid, bot, db)
        else:
            async with match.lock:
                ok = duel_engine.play_uno(match.duel, uid)
                if ok:
                    match.log.append(f"🔄 {match.names[uid]} играет UNO и забирает ход!")
                    await edit_board(match, key, False)
            refusal = None if ok else "UNO сейчас не сыграть: нет карты или ход уже твой~"
            if ok:
                arm_timer(key, bot, db)
        await callback.answer(refusal or "", show_alert=bool(refusal))
    except Exception as exc:
        error_handler.log_exception("кнопках дуэли", exc)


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
