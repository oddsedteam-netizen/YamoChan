"""Профиль, репутация, отношения и браки.

Анонимные админы и каналы сюда не допускаются: паре, репутации и профилю
нужна постоянная личность, а раскрывать её нельзя.
"""

from __future__ import annotations

import secrets
import time
from typing import Final, Optional

from aiogram import Bot, F, Router
from aiogram.enums import ChatType
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

import config
from database import queries
from database.db import Database
from services import cooldown, permissions, social
from utils import command_filter, error_handler, html_utils, telegram

router: Final[Router] = Router(name="social")
router.message.filter(F.chat.type.in_({ChatType.GROUP, ChatType.SUPERGROUP}))

PROPOSAL_TTL = 300
ABOUT_LIMIT = 200
_proposals: dict[str, tuple[int, int, int, bool, float]] = {}

ANON_TEXT = "Эта команда не для анонимов и каналов~ 🕶"
NO_TARGET = "Ответь на сообщение человека или укажи @username~"


def person(message: Message):
    """Автор как обычный пользователь или None (аноним/канал/бот)."""
    user = message.from_user
    if message.sender_chat is not None or user is None or user.is_bot:
        return None
    return user


def command(*names: str):
    """Новые команды работают только с префиксом, чтобы не ловить обычную речь."""
    def check(message: Message):
        parsed = command_filter.split_command(message.text, require_prefix=True)
        if parsed is None or parsed[0] not in names:
            return False
        return {"args": parsed[1], "name": parsed[0]}
    return check


async def ready(message: Message, db: Database):
    """Аноним, кулдаун, регистрация автора. None — команду не выполняем."""
    user = person(message)
    if user is None:
        if not cooldown.acquire(message.chat.id, message.sender_chat.id if message.sender_chat else 0):
            await message.reply(ANON_TEXT)
        return None
    if cooldown.acquire(message.chat.id, user.id):
        return None
    await queries.ensure_chat(db, message.chat.id, message.chat.title)
    await queries.ensure_user(db, user.id, user.username, user.first_name)
    await queries.ensure_chat_user(db, message.chat.id, user.id)
    return user


async def target_id(message: Message, db: Database, args: str) -> Optional[int]:
    token = args.split()[0] if args.split() else ""
    if token.startswith("@"):
        found = await queries.get_user_by_username(db, token)
        return found.user_id if found else None
    reply = telegram.real_reply(message)
    if reply is None or reply.sender_chat is not None or reply.from_user is None or reply.from_user.is_bot:
        return None
    user = reply.from_user
    await queries.ensure_user(db, user.id, user.username, user.first_name)
    await queries.ensure_chat_user(db, message.chat.id, user.id)
    return user.id


async def label(bot: Bot, db: Database, chat_id: int, user_id: int) -> str:
    """Имя без пинга. Админы — «Админ», как и в остальных публичных списках."""
    if user_id in await permissions.get_chat_admin_ids(bot, chat_id):
        return config.RP_ADMIN_LABEL
    profile = await queries.get_user(db, user_id)
    return html_utils.h(profile.display_name if profile else "Участник")


def days(since: float) -> int:
    return int((time.time() - since) // social.DAY)


# ---------- репутация ----------

REP_WORDS = {"+": 1, "+реп": 1, "+rep": 1, "-реп": -1, "-rep": -1}


@router.message(lambda m: (m.text or "").strip().lower() in REP_WORDS and telegram.real_reply(m) is not None)
async def reputation_vote(message: Message, db: Database, bot: Bot) -> None:
    user = person(message)
    if user is None:
        return
    await queries.ensure_user(db, user.id, user.username, user.first_name)
    target = await target_id(message, db, "")
    if target is None or target == user.id or cooldown.acquire(message.chat.id, user.id):
        return
    text = message.text.strip().lower()
    delta = REP_WORDS[text]
    refusal = await social.vote(db, message.chat.id, user.id, target, delta)
    if refusal:
        # Голый «+» часто значит «согласен» — на него не ругаемся.
        if text != "+":
            await message.reply(
                "Этому человеку ты уже ставил(а) оценку за сутки~" if refusal == "pair"
                else f"Лимит: {social.REP_DAILY_LIMIT} оценок в сутки~"
            )
        return
    profile = await queries.get_user(db, target)
    await message.reply(
        f"{'📈' if delta > 0 else '📉'} Репутация {await label(bot, db, message.chat.id, target)}: "
        f"<b>{profile.reputation}</b>"
    )


# ---------- профиль ----------

@router.message(command("профиль", "кто"))
async def show_profile(message: Message, args: str, db: Database, bot: Bot) -> None:
    user = await ready(message, db)
    if user is None:
        return
    chat_id = message.chat.id
    who = await target_id(message, db, args)
    if who is None:
        if args:
            await message.reply("Не знаю такого пользователя~")
            return
        who = user.id
    profile = await queries.get_user(db, who)
    chat_user = await queries.get_chat_user(db, chat_id, who)
    couple = await social.couple_of(db, chat_id, who)
    about = await social.get_about(db, who)
    status = "свободен(на)"
    if couple is not None:
        partner = await label(bot, db, chat_id, social.partner_of(couple, who))
        kind = "💍 в браке с" if couple["married"] else "💞 в отношениях с"
        status = f"{kind} {partner}, {days(couple['since'])} дн."
    lines = [
        f"👤 <b>{await label(bot, db, chat_id, who)}</b>",
        f"⭐ Репутация: {profile.reputation} — {social.rank(profile.reputation)}",
        f"🪙 Ямки: {await social.balance(db, chat_id, who)}",
        f"💬 Сообщений в чате: {chat_user.messages_count if chat_user else 0}",
        f"⚠️ Варны: {chat_user.warns_count if chat_user else 0}/{config.MAX_WARNS}",
        f"❤️ {status}",
    ]
    if about:
        lines.append(f"📝 {html_utils.h(about)}")
    await message.reply("\n".join(lines))


@router.message(command("осебе"))
async def set_about(message: Message, args: str, db: Database) -> None:
    user = await ready(message, db)
    if user is None:
        return
    about = " ".join(args.split())[:ABOUT_LIMIT]
    await social.set_about(db, user.id, about)
    await message.reply("Сохранила~ 📝" if about else "Описание очищено~")


@router.message(command("топреп"))
async def top_rep(message: Message, db: Database, bot: Bot) -> None:
    if await ready(message, db) is None:
        return
    rows = await social.top_reputation(db, message.chat.id)
    lines = [f"{i}. {await label(bot, db, message.chat.id, r['user_id'])} — {r['value']}"
             for i, r in enumerate(rows, 1)]
    await message.reply("⭐ <b>Топ репутации</b>\n" + ("\n".join(lines) or "Пока пусто~"))


# ---------- отношения и браки ----------

@router.message(command("отношения", "брак"))
async def propose(message: Message, args: str, name: str, db: Database, bot: Bot) -> None:
    user = await ready(message, db)
    if user is None:
        return
    who = await target_id(message, db, args)
    if who is None:
        await message.reply(NO_TARGET)
        return
    marry = name == "брак"
    chat_id = message.chat.id
    error = await social.can_pair(db, chat_id, user.id, who, marry)
    if error:
        await message.reply(error)
        return
    now = time.time()
    for key in [k for k, v in _proposals.items() if v[4] < now]:
        del _proposals[key]
    key = secrets.token_hex(6)
    _proposals[key] = (chat_id, user.id, who, marry, now + PROPOSAL_TTL)
    keyboard = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="💖 Да", callback_data=f"pair:yes:{key}"),
        InlineKeyboardButton(text="💔 Нет", callback_data=f"pair:no:{key}"),
    ]])
    what = "брак 💍" if marry else "отношения 💞"
    await message.reply(
        f"{await label(bot, db, chat_id, user.id)} предлагает "
        f"<a href=\"tg://user?id={who}\">тебе</a> {what}\nНа ответ 5 минут.",
        reply_markup=keyboard,
    )


@router.callback_query(F.data.startswith("pair:"))
async def answer_proposal(callback: CallbackQuery, db: Database, bot: Bot) -> None:
    try:
        _, answer, key = callback.data.split(":", 2)
        proposal = _proposals.get(key)
        if proposal is None or proposal[4] < time.time():
            await callback.answer("Предложение устарело~", show_alert=True)
            return
        chat_id, author, who, marry, _expires = proposal
        if callback.from_user.id != who:
            await callback.answer("Это не тебе~ 🌸", show_alert=True)
            return
        _proposals.pop(key, None)
        if answer != "yes":
            text = "💔 Отказ~"
        else:
            text = await social.pair(db, chat_id, author, who, marry) or (
                f"{'💍 Объявляю вас супругами' if marry else '💞 Теперь вы вместе'}: "
                f"{await label(bot, db, chat_id, author)} и {await label(bot, db, chat_id, who)}!"
            )
        await callback.message.edit_text(text)
        await callback.answer()
    except Exception as exc:
        error_handler.log_exception("предложении отношений", exc)


@router.message(command("расстаться", "развод"))
async def break_up(message: Message, args: str, name: str, db: Database) -> None:
    user = await ready(message, db)
    if user is None:
        return
    couple = await social.couple_of(db, message.chat.id, user.id)
    if couple is None:
        await message.reply("Ты и так свободен(на)~")
    elif couple["married"] and name != "развод":
        await message.reply("Вы в браке: нужен <code>.развод да</code>")
    elif couple["married"] and args.strip().lower() != "да":
        await message.reply("Точно? Напиши <code>.развод да</code>")
    else:
        await social.unpair(db, couple["id"])
        await message.reply("💔 Всё кончено~")


@router.message(command("браки"))
async def list_marriages(message: Message, db: Database, bot: Bot) -> None:
    if await ready(message, db) is None:
        return
    chat_id = message.chat.id
    lines = [
        f"{await label(bot, db, chat_id, r['user1'])} 💍 {await label(bot, db, chat_id, r['user2'])} "
        f"— {days(r['since'])} дн."
        for r in await social.marriages(db, chat_id)
    ]
    await message.reply("💒 <b>Браки чата</b>\n" + ("\n".join(lines) or "Пока никого~"))
