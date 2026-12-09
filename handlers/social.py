"""Профиль, репутация, отношения и браки.

Анонимные админы сюда не допускаются: паре, репутации и профилю нужна
постоянная личность, а раскрывать её нельзя. Сообщения от лица канала (тгк)
наоборот поддерживаются: у канала есть свой идентификатор, поэтому он
выступает персоной — с ником из ``+ник`` вместо данных владельца аккаунта.
"""

from __future__ import annotations

import secrets
import time
from typing import Final, Optional

from aiogram import Bot, F, Router
from aiogram.enums import ChatType
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

import config
from database import queries
from database.db import Database
from keyboards import inline
from services import achievements, cooldown, levels, permissions, personas, social
from services import profile as profile_service
from utils import actors, command_filter, error_handler, html_utils, telegram

router: Final[Router] = Router(name="social")
router.message.filter(F.chat.type.in_({ChatType.GROUP, ChatType.SUPERGROUP}))

PROPOSAL_TTL = 300
ABOUT_LIMIT = 200
_proposals: dict[str, tuple[int, int, int, bool, float]] = {}

ANON_TEXT = "Эта команда не для анонимов~ 🕶"
NO_TARGET = "Ответь на сообщение человека или укажи @username~"
STATUS_CLEAR_WORDS: Final[frozenset[str]] = frozenset(
    {"сброс", "удалить", "очистить", "-", "clear", "reset"}
)
STATUS_CANCEL_WORDS: Final[frozenset[str]] = frozenset(
    {"/cancel", "/отмена", "отмена", "cancel"}
)


class StatusStates(StatesGroup):
    """Ожидание нового статуса после кнопки «✏️ Изменить»."""

    waiting_text = State()


def actor_of(message: Message) -> Optional[actors.Actor]:
    """Автор сообщения: человек или персона канала (``None`` — аноним/бот).

    Раньше модуль работал только с ``message.from_user``, поэтому сообщения
    от лица канала (тгк) молча пропускались. Теперь автор приводится к
    единому виду: у персоны канала есть свой идентификатор и ник.

    :param message: входящее сообщение.
    """
    actor = actors.resolve_actor(message)
    if actor is None or actor.is_anonymous:
        return None
    return actor


def command(*names: str):
    """Новые команды работают только с префиксом, чтобы не ловить обычную речь."""
    def check(message: Message):
        parsed = command_filter.split_command(message.text, require_prefix=True)
        if parsed is None or parsed[0] not in names:
            return False
        return {"args": parsed[1], "name": parsed[0]}
    return check


async def ready(message: Message, db: Database) -> Optional[personas.Persona]:
    """Проверить автора и вернуть его персону (``None`` — команду не выполняем).

    Кулдаун считается по идентификатору персоны (у канала — по id канала),
    а профиль заводится один раз: дальше ник и статистика живут в нём.

    :param message: сообщение с командой.
    :param db: соединение с базой данных.
    """
    chat_id = message.chat.id
    raw_actor = actors.resolve_actor(message)
    if raw_actor is not None and raw_actor.is_anonymous:
        # У анонимного админа нет личности — так и говорим (один раз в окно).
        if not cooldown.acquire(chat_id, 0):
            await message.reply(ANON_TEXT)
        return None
    if raw_actor is None:
        # Бот или служебный автор: команд не выполняем и не отвечаем.
        return None
    if cooldown.acquire(chat_id, raw_actor.key):
        return None
    await queries.ensure_chat(db, chat_id, message.chat.title)
    return await personas.persona_for(db, chat_id, raw_actor)


async def target_id(message: Message, db: Database, args: str) -> Optional[int]:
    """Идентификатор цели: ``@username``/``@ник`` в тексте или реплай.

    :param message: сообщение с командой.
    :param db: соединение с базой данных.
    :param args: аргументы команды.
    """
    token = args.split()[0] if args.split() else ""
    if token.startswith("@"):
        found = await queries.get_user_by_username(db, token)
        if found is None:
            # Ник — единственный способ обратиться к персоне канала.
            found = await queries.get_user_by_nick(db, token, message.chat.id)
        return found.user_id if found else None
    reply = telegram.real_reply(message)
    if reply is None:
        return None
    reply_actor = actors.resolve_actor(reply)
    if reply_actor is None or reply_actor.is_anonymous:
        return None
    persona = await personas.persona_for(db, message.chat.id, reply_actor)
    return persona.id if persona is not None else None


async def label(bot: Bot, db: Database, chat_id: int, user_id: int) -> str:
    """Имя без пинга. Админы — «Админ», как и в остальных публичных списках."""
    if user_id in await permissions.get_chat_admin_ids(bot, chat_id):
        return config.RP_ADMIN_LABEL
    profile = await queries.get_user(db, user_id)
    return html_utils.h(profile.display_name if profile else "Участник")


def days(since: float) -> int:
    return int((time.time() - since) // social.DAY)


# ---------- репутация ----------

REP_WORDS: Final[dict[str, int]] = {
    "+": 1,
    "+реп": 1,
    "+rep": 1,
    "-реп": -1,
    "-rep": -1,
}
REP_COMMAND_NAMES: Final[tuple[str, ...]] = ("реп", "rep")
REP_MINUS_WORDS: Final[frozenset[str]] = frozenset(
    {"-", "минус", "минусреп", "minus", "down"}
)


def parse_rep_vote(text: Optional[str]) -> Optional[int]:
    """Разобрать голос за репутацию.

    Понимает и знаки, и обычные команды с любым префиксом (``.``, ``/``,
    ``!``), поэтому ``+реп``, ``.реп`` и ``/реп`` — одно и то же:

        + / +реп / +rep / .реп / /реп       → +1
        -реп / -rep                         → −1
        .реп минус / .реп -                 → −1

    :param text: текст сообщения.
    :returns: ``1``, ``-1`` или ``None``, если это не голос за репутацию.
    """
    raw = (text or "").strip()
    if not raw:
        return None
    lowered = raw.lower()
    if lowered in REP_WORDS:
        return REP_WORDS[lowered]
    parsed = command_filter.split_command(raw, require_prefix=True)
    if parsed is None or parsed[0] not in REP_COMMAND_NAMES:
        return None
    args = parsed[1].split()
    if args and args[0].lower() in REP_MINUS_WORDS:
        return -1
    return 1


@router.message(
    lambda m: parse_rep_vote(m.text) is not None and telegram.real_reply(m) is not None
)
async def reputation_vote(message: Message, db: Database, bot: Bot) -> None:
    """Поставить плюс или минус репутации реплаем (``+``, ``+реп``, ``.реп``)."""
    actor = actor_of(message)
    if actor is None:
        return
    persona = await personas.persona_for(db, message.chat.id, actor)
    if persona is None:
        return
    target = await target_id(message, db, "")
    if target is None or target == persona.id or cooldown.acquire(message.chat.id, persona.id):
        return
    text = message.text.strip().lower()
    delta = parse_rep_vote(message.text) or 0
    if not delta:
        return
    refusal, applied = await social.vote(db, message.chat.id, persona.id, target, delta)
    if refusal:
        # Голый «+» часто значит «согласен» — на него не ругаемся.
        if text != "+":
            await message.reply(
                "Этому человеку ты уже ставил(а) оценку за сутки~" if refusal == "pair"
                else f"Лимит: {social.REP_DAILY_LIMIT} оценок в сутки~"
            )
        return
    profile = await queries.get_user(db, target)
    bonus = applied - delta
    suffix = f" (бонус +{bonus})" if bonus > 0 else ""
    await message.reply(
        f"{'📈' if applied > 0 else '📉'} Репутация {await label(bot, db, message.chat.id, target)}: "
        f"<b>{profile.reputation if profile is not None else applied}</b>{suffix}"
    )


@router.message(
    lambda m: (
        parse_rep_vote(m.text) is not None
        and telegram.real_reply(m) is None
        and (m.text or "").strip()[:1] in command_filter.COMMAND_PREFIXES
    )
)
async def reputation_vote_hint(message: Message, db: Database) -> None:
    """Подсказать, что для оценки репутации нужен реплай.

    Реагируем только на команду с префиксом (``.реп``, ``/реп``): одиночный
    «+» в обычной речи подсказку не вызывает.
    """
    if await ready(message, db) is None:
        return
    await message.reply(NO_TARGET)


# ---------- профиль ----------

def settings_text(settings: dict) -> str:
    """Текст меню настроек профиля."""
    return (
        "⚙️ <b>Настройки профиля</b>\n"
        f"🪙 Ямки в профиле: {'видны' if not settings.get('hide_coins') else 'скрыты'}\n"
        f"📊 Статистика: {'видна' if not settings.get('hide_stats') else 'скрыта'}\n\n"
        "💭 <code>.статус</code> — статус с кнопками «Изменить»/«Удалить»\n"
        "💞 <code>.любимаярп обнять</code> — любимая РП\n"
        "📝 <code>.осебе текст</code> — о себе"
    )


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
    try:
        await achievements.sync(db, who)
    except Exception as exc:
        error_handler.log_exception("проверке достижений", exc)
    profile = await queries.get_user(db, who)
    chat_user = await queries.get_chat_user(db, chat_id, who)
    couple = await social.couple_of(db, chat_id, who)
    about = await social.get_about(db, who)
    settings = await social.get_profile_settings(db, who)
    unlocked = await achievements.unlocked_codes(db, who)
    games = await social.get_game_stats(db, who)
    own = who == user.id

    reputation = profile.reputation if profile is not None else 0
    total_messages = profile.total_messages if profile is not None else 0
    lines = [f"👤 <b>{await label(bot, db, chat_id, who)}</b>"]
    for extra in (profile_service.build_status_line(settings),):
        if extra:
            lines.append(extra)
    lines.append(f"⭐ Репутация: {reputation} — {social.rank(reputation)}")
    lines.append(levels.level_line(total_messages))
    lines.append(achievements.unlocked_line(unlocked))

    hidden_stats = not own and bool(settings.get("hide_stats"))
    hidden_coins = not own and bool(settings.get("hide_coins"))
    game_text = profile_service.build_games_line(games)
    if game_text and not hidden_stats:
        lines.append(game_text)
    if not hidden_coins:
        lines.append(f"🪙 Ямки: {await social.balance(db, chat_id, who)}")
    if not hidden_stats:
        lines.append(f"💬 Сообщений в чате: {chat_user.messages_count if chat_user else 0}")
        lines.append(f"⚠️ Варны: {chat_user.warns_count if chat_user else 0}/{config.MAX_WARNS}")

    status = "свободен(на)"
    if couple is not None:
        partner = await label(bot, db, chat_id, social.partner_of(couple, who))
        kind = "💍 в браке с" if couple["married"] else "💞 в отношениях с"
        status = f"{kind} {partner}, {days(couple['since'])} дн."
    lines.append(f"❤️ {status}")

    favorite = str(settings.get("favorite_rp") or "").strip()
    if favorite:
        lines.append(f"💞 Любимая РП: <code>.{html_utils.h(favorite)}</code>")
    if about:
        lines.append(f"📝 {html_utils.h(about)}")
    if own:
        lines.append("⚙️ Настройки: <code>.настройки</code>")
    await message.reply("\n".join(lines))


@router.message(command("ачивки", "достижения"))
async def show_achievements(message: Message, db: Database) -> None:
    user = await ready(message, db)
    if user is None:
        return
    try:
        awarded = await achievements.sync(db, user.id)
        unlocked = await achievements.unlocked_codes(db, user.id)
    except Exception as exc:
        error_handler.log_exception("списке достижений", exc)
        await message.reply("Не получилось загрузить достижения~")
        return
    await message.reply(
        achievements.list_text(unlocked) + achievements.new_awarded_line(awarded)
    )


@router.message(command("настройки", "профильнастройки"))
async def profile_settings(message: Message, db: Database) -> None:
    user = await ready(message, db)
    if user is None:
        return
    settings = await social.get_profile_settings(db, user.id)
    await message.reply(
        settings_text(settings),
        reply_markup=inline.profile_settings_keyboard(settings),
    )


def parse_status(args: str) -> tuple[str, str]:
    """Разобрать ``😸 мур`` на эмодзи и текст статуса."""
    raw = " ".join(args.split())
    if not raw:
        return "", ""
    first, _, rest = raw.partition(" ")
    if len(first) <= 8 and not any(ch.isalpha() for ch in first):
        return first, rest
    return "", raw


async def _save_status(db: Database, user_id: int, raw: str) -> str:
    """Сохранить статус из текста и вернуть подтверждение.

    :param db: соединение с базой данных.
    :param user_id: чей статус меняем.
    :param raw: текст от пользователя (``😸 мур``).
    """
    emoji, text = parse_status(raw)
    await social.set_profile_setting(db, user_id, "status_emoji", emoji[:8])
    await social.set_profile_setting(db, user_id, "status_text", text[:40])
    settings = await social.get_profile_settings(db, user_id)
    return profile_service.build_status_saved_text(settings)


async def _clear_status(db: Database, user_id: int) -> None:
    """Убрать статус пользователя.

    :param db: соединение с базой данных.
    :param user_id: чей статус стираем.
    """
    await social.set_profile_setting(db, user_id, "status_emoji", "")
    await social.set_profile_setting(db, user_id, "status_text", "")


async def _edit_screen(
    callback: CallbackQuery,
    text: str,
    markup: Optional[InlineKeyboardMarkup] = None,
) -> None:
    """Обновить сообщение карточки, не падая на устаревшем сообщении.

    :param callback: нажатие на инлайн-кнопку.
    :param text: новый текст экрана.
    :param markup: новая клавиатура (``None`` — убрать кнопки).
    """
    message = callback.message if isinstance(callback.message, Message) else None
    if message is None:
        if callback.from_user is not None:
            try:
                await callback.bot.send_message(
                    callback.from_user.id,
                    html_utils.safe_html_text(text),
                    reply_markup=markup,
                )
            except Exception as exc:
                error_handler.log_exception("отправке карточки статуса", exc)
        return
    await telegram.render_screen(message, text, markup)


def _status_user_id(callback: CallbackQuery) -> int:
    """Идентификатор автора карточки из ``callback_data`` (``0`` — битая)."""
    parts = (callback.data or "").split(":")
    raw = parts[-1] if parts else ""
    return int(raw) if raw.lstrip("-").isdigit() else 0


def _is_status_owner(callback: CallbackQuery, user_id: int) -> bool:
    """Нажал ли кнопку именно тот, кто вызвал ``.статус``."""
    user = callback.from_user
    return user is not None and int(user.id) == int(user_id)


async def _show_status_card(callback: CallbackQuery, db: Database, user_id: int) -> None:
    """Показать карточку статуса с кнопками.

    :param callback: нажатие на кнопку.
    :param db: соединение с базой данных.
    :param user_id: чей статус показываем.
    """
    settings = await social.get_profile_settings(db, user_id)
    has_status = bool(profile_service.build_status_line(settings))
    await _edit_screen(
        callback,
        profile_service.build_status_card_text(settings),
        inline.status_keyboard(user_id, has_status),
    )


@router.message(command("статус"))
async def status_command(
    message: Message,
    args: str,
    db: Database,
    state: FSMContext,
) -> None:
    """Показать статус с кнопками или задать новый.

    Без аргументов команда больше не стирает статус: она показывает карточку,
    где «Удалить» и «Изменить» нажимает только автор (проверка по id в
    ``callback_data``). С аргументами — ставит статус, ``сброс``/``удалить``
    стирают его командой.

    :param message: сообщение с командой.
    :param args: аргументы после команды.
    :param db: соединение с базой данных.
    :param state: состояние ожидания ввода (новая команда его сбрасывает).
    """
    persona = await ready(message, db)
    if persona is None:
        return
    # Новая команда отменяет незавершённый ввод статуса с кнопки.
    await state.clear()
    raw = " ".join(args.split())
    if raw.lower() in STATUS_CLEAR_WORDS:
        await _clear_status(db, persona.id)
        await message.reply(profile_service.build_status_cleared_text())
        return
    if not raw:
        settings = await social.get_profile_settings(db, persona.id)
        has_status = bool(profile_service.build_status_line(settings))
        await message.reply(
            profile_service.build_status_card_text(
                settings, with_buttons=not persona.is_channel
            ),
            reply_markup=(
                None
                if persona.is_channel
                else inline.status_keyboard(persona.id, has_status)
            ),
        )
        return
    await message.reply(await _save_status(db, persona.id, raw))


@router.callback_query(F.data.startswith(inline.CB_STATUS))
async def status_callback(
    callback: CallbackQuery,
    db: Database,
    state: FSMContext,
) -> None:
    """Кнопки карточки статуса — только для того, кто её вызвал.

    Формат ``callback_data``: ``stat:{edit|del|close|cancel}:{user_id}``.
    Чужое нажатие не меняет ничего и показывает предупреждение.
    """
    try:
        parts = (callback.data or "").split(":")
        action = parts[1] if len(parts) > 1 else ""
        user_id = _status_user_id(callback)
        if not user_id or not _is_status_owner(callback, user_id):
            await callback.answer("Это меню не твоё~ 🌸", show_alert=True)
            return

        if action == "close":
            await _edit_screen(callback, "✖️ Окно закрыто~")
            await callback.answer()
            return
        if action == "cancel":
            await state.clear()
            await _show_status_card(callback, db, user_id)
            await callback.answer("Хорошо, отменила~ 🌸")
            return
        if action == "del":
            await state.clear()
            await _clear_status(db, user_id)
            await _edit_screen(callback, profile_service.build_status_cleared_text())
            await callback.answer("Статус удалён 🗑")
            return
        if action == "edit":
            await state.clear()
            await state.set_state(StatusStates.waiting_text)
            await state.update_data(status_user_id=int(user_id))
            await _edit_screen(
                callback,
                profile_service.build_status_prompt_text(),
                inline.status_prompt_keyboard(user_id),
            )
            await callback.answer()
            return

        await _show_status_card(callback, db, user_id)
        await callback.answer()
    except Exception as exc:
        error_handler.log_exception("кнопке статуса", exc)
        await error_handler.notify_user_softly(callback)


@router.message(
    StatusStates.waiting_text,
    lambda m: (m.text or "").strip().lower() in STATUS_CANCEL_WORDS
    or (m.text or "").strip()[:1] not in command_filter.COMMAND_PREFIXES,
)
async def status_input(
    message: Message,
    state: FSMContext,
    db: Database,
) -> None:
    """Принять новый статус, отправленный после кнопки «Изменить».

    Статус может поменять только автор карточки: состояние FSM привязано к
    паре «чат + пользователь», но id дополнительно сверяется с сохранённым.
    Команды с префиксом сюда не попадают — их обрабатывают свои хендлеры.

    :param message: сообщение с новым статусом.
    :param state: состояние ожидания ввода.
    :param db: соединение с базой данных.
    """
    try:
        data = await state.get_data()
        user_id = int(data.get("status_user_id") or 0)
        actor = actor_of(message)
        if actor is None or int(actor.key) != user_id:
            await state.clear()
            return
        raw = (message.text or "").strip()
        if not raw:
            await message.reply("Пришли статус одним сообщением~ 💭")
            return
        if raw.lower() in STATUS_CANCEL_WORDS:
            await state.clear()
            await message.reply("Хорошо, отменила~ 🌸")
            return
        await state.clear()
        await message.reply(await _save_status(db, user_id, raw))
    except Exception as exc:
        error_handler.log_exception("вводе статуса", exc)
        await error_handler.notify_user_softly(message)


@router.message(command("любимаярп", "любимая"))
async def set_favorite_rp(message: Message, args: str, db: Database) -> None:
    user = await ready(message, db)
    if user is None:
        return
    name = args.strip().lstrip("./!").split()[0].lower()[:32] if args.strip() else ""
    await social.set_profile_setting(db, user.id, "favorite_rp", name)
    if name:
        await message.reply(f"💞 Любимая РП: <code>.{html_utils.h(name)}</code>")
    else:
        await message.reply("Любимая РП очищена~ 💞")


@router.callback_query(F.data.startswith(inline.CB_PSET))
async def profile_settings_callback(callback: CallbackQuery, db: Database) -> None:
    """Переключатели «Ямки» и «Статистика» в настройках профиля."""
    try:
        parts = (callback.data or "").split(":")
        action = parts[1] if len(parts) > 1 else ""
        if action == "close":
            if callback.message is not None:
                await callback.message.edit_text("⚙️ Настройки закрыты~")
            await callback.answer()
            return
        target = parts[-1]
        field = {"coins": "hide_coins", "stats": "hide_stats"}.get(target)
        user = callback.from_user
        if action != "toggle" or field is None or user is None:
            await callback.answer("Кнопка устарела~")
            return
        await queries.ensure_user(db, user.id, user.username, user.first_name)
        settings = await social.get_profile_settings(db, user.id)
        await social.set_profile_setting(db, user.id, field, not bool(settings[field]))
        settings = await social.get_profile_settings(db, user.id)
        if callback.message is not None:
            await callback.message.edit_text(
                settings_text(settings),
                reply_markup=inline.profile_settings_keyboard(settings),
            )
        await callback.answer("Готово~")
    except Exception as exc:
        error_handler.log_exception("настройках профиля", exc)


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
    if who < 0:
        await message.reply("С персоной канала отношения не завести~ 🕶")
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
            error = await social.pair(db, chat_id, author, who, marry)
            if error:
                text = error
            else:
                if marry:
                    for partner in (author, who):
                        await achievements.award(db, partner, "married")
                text = (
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
