"""Мини-игра «Мафия» в группе.

Партия проходит целиком в чате, а роли и ночные действия — в личке с ботом:
поэтому войти в лобби можно только после ``/start`` в личке (бот проверяет
это отправкой сообщения и честно отказывает, если написать некуда).

Флоу: лобби → роли в личку → ночь (мафия убивает, доктор лечит, шериф
проверяет) → утро → голосование в чате → следующая ночь. Побеждает мафия,
когда её становится не меньше, чем мирных, или город, когда мафия выбита.
Победители получают ямки, репутацию и зачёт в статистику игр.
"""

from __future__ import annotations

import asyncio
import random
import secrets
import time
from collections import Counter
from dataclasses import dataclass, field
from typing import Final, Optional

from aiogram import Bot, F, Router
from aiogram.enums import ChatType, ParseMode
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)

from database import queries
from database.db import Database
from handlers.social import command, label, ready
from services import achievements, social
from utils import actors, error_handler, html_utils

router: Final[Router] = Router(name="mafia")
router.message.filter(F.chat.type.in_({ChatType.GROUP, ChatType.SUPERGROUP}))

MIN_PLAYERS: Final[int] = 4
MAX_PLAYERS: Final[int] = 10
LOBBY_TTL: Final[int] = 10 * 60
NIGHT_SECONDS: Final[int] = 75
VOTE_SECONDS: Final[int] = 90
WIN_REP: Final[int] = 2
WIN_REP_CAP: Final[int] = 4
CITY_REWARD: Final[int] = 100
MAFIA_REWARD: Final[int] = 150

ROLE_MAFIA: Final[str] = "mafia"
ROLE_DOCTOR: Final[str] = "doctor"
ROLE_SHERIFF: Final[str] = "sheriff"
ROLE_CITIZEN: Final[str] = "citizen"

ROLE_TITLES: Final[dict[str, str]] = {
    ROLE_MAFIA: "🕵️ Мафия",
    ROLE_DOCTOR: "💊 Доктор",
    ROLE_SHERIFF: "🔍 Шериф",
    ROLE_CITIZEN: "👤 Мирный житель",
}

ROLE_HINTS: Final[dict[str, str]] = {
    ROLE_MAFIA: "Ночью выбери жертву кнопкой ниже. Тебя не должны вычислить.",
    ROLE_DOCTOR: "Ночью выбери, кого лечить (можно себя).",
    ROLE_SHERIFF: "Ночью проверь одного игрока — узнаешь, мафия ли он.",
    ROLE_CITIZEN: "Днём слушай, спорь и голосуй против мафии.",
}

HELP: Final[str] = (
    "🕵️ <b>Мафия</b>\n"
    "<code>.мафия</code> — открыть лобби\n"
    "<code>.мафия старт</code> — начать (хост)\n"
    "<code>.мафия стоп</code> — отменить (хост)\n\n"
    "4–10 игроков. Роли приходят в личку, поэтому сначала нажми /start у меня "
    "в личке — иначе роль не доставить.\n"
    "Мафия, доктор (с 5 игроков), шериф (с 6) и мирные. Победители получают "
    "ямки, репутацию и зачёт в профиль."
)


@dataclass(slots=True)
class Player:
    """Игрок партии."""

    user_id: int
    name: str
    role: str = ROLE_CITIZEN
    alive: bool = True


@dataclass(slots=True)
class Game:
    """Состояние одной партии в чате."""

    token: str
    chat_id: int
    host_id: int
    created_at: float = field(default_factory=time.time)
    players: dict[int, Player] = field(default_factory=dict)
    phase: str = "lobby"  # lobby | night | vote | over
    day: int = 0
    actions: dict[int, int] = field(default_factory=dict)
    votes: dict[int, int] = field(default_factory=dict)
    lobby_message_id: Optional[int] = None
    task: Optional[asyncio.Task] = None


_games: dict[int, Game] = {}
_tokens: dict[str, Game] = {}


# ---------- тексты и клавиатуры ----------

def _button_name(name: str) -> str:
    """Подпись кнопки без HTML и в пределах лимита Telegram."""
    return (name or "Игрок").strip()[:40]


def _lobby_text(game: Game) -> str:
    names = ", ".join(html_utils.h(p.name) for p in game.players.values()) or "пока никого"
    return (
        "🕵️ <b>Мафия</b>\n"
        f"Собралось {len(game.players)}/{MAX_PLAYERS}: {names}\n\n"
        f"Нужно от {MIN_PLAYERS} игроков. Жми «Войти», хост — «Старт».\n"
        "Роли придут в личку: сначала нажми /start у меня в личке."
    )


def _lobby_keyboard(token: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🙋 Войти", callback_data=f"maf:join:{token}")],
        [
            InlineKeyboardButton(text="▶️ Старт", callback_data=f"maf:start:{token}"),
            InlineKeyboardButton(text="✖️ Отмена", callback_data=f"maf:cancel:{token}"),
        ],
    ])


async def _say(
    bot: Bot,
    chat_id: int,
    text: str,
    markup: Optional[InlineKeyboardMarkup] = None,
) -> Optional[Message]:
    """Отправить сообщение в чат, не роняя игру при ошибке прав."""
    try:
        return await bot.send_message(
            chat_id, text, parse_mode=ParseMode.HTML, reply_markup=markup
        )
    except Exception as exc:
        error_handler.log_exception("сообщении мафии", exc)
        return None


async def _refresh_lobby(bot: Bot, game: Game) -> None:
    """Перерисовать сообщение лобби (или прислать новое)."""
    text, markup = _lobby_text(game), _lobby_keyboard(game.token)
    if game.lobby_message_id is not None:
        try:
            await bot.edit_message_text(
                chat_id=game.chat_id,
                message_id=game.lobby_message_id,
                text=text,
                reply_markup=markup,
                parse_mode=ParseMode.HTML,
            )
            return
        except Exception:
            pass
    sent = await _say(bot, game.chat_id, text, markup)
    if sent is not None:
        game.lobby_message_id = sent.message_id


async def enabled(message: Message, db: Database) -> bool:
    """Проверить, что игры в чате включены."""
    settings = await queries.get_chat_settings(db, message.chat.id)
    if settings.get("games_enabled", True):
        return True
    await message.reply("Игры в этом чате выключены~")
    return False


def _expired(game: Game) -> bool:
    return time.time() - game.created_at > LOBBY_TTL


def _alive(game: Game) -> list[Player]:
    return [p for p in game.players.values() if p.alive]


def _winner(game: Game) -> Optional[str]:
    """Победитель партии или ``None``, если игра продолжается."""
    alive = _alive(game)
    mafia = sum(1 for p in alive if p.role == ROLE_MAFIA)
    if mafia == 0:
        return "city"
    if mafia >= len(alive) - mafia:
        return ROLE_MAFIA
    return None


def _build_roles(count: int) -> list[str]:
    """Набор ролей под число игроков."""
    mafia = max(1, count // 4)
    roles = [ROLE_MAFIA] * mafia
    if count >= 5:
        roles.append(ROLE_DOCTOR)
    if count >= 6:
        roles.append(ROLE_SHERIFF)
    roles.extend([ROLE_CITIZEN] * (count - len(roles)))
    random.shuffle(roles)
    return roles


def _role_text(game: Game, player: Player) -> str:
    text = (
        f"🎭 Твоя роль: <b>{ROLE_TITLES[player.role]}</b>\n"
        f"{ROLE_HINTS[player.role]}"
    )
    if player.role == ROLE_MAFIA:
        mates = [
            p.name for p in game.players.values()
            if p.role == ROLE_MAFIA and p.user_id != player.user_id
        ]
        if mates:
            text += "\nНапарники: " + ", ".join(html_utils.h(name) for name in mates)
    return text


def _night_keyboard(game: Game, player: Player) -> Optional[InlineKeyboardMarkup]:
    """Клавиатура ночного действия для роли (или ``None`` для мирного)."""
    alive = _alive(game)
    if player.role == ROLE_MAFIA:
        targets, action = [p for p in alive if p.role != ROLE_MAFIA], "kill"
    elif player.role == ROLE_DOCTOR:
        targets, action = alive, "heal"
    elif player.role == ROLE_SHERIFF:
        targets = [p for p in alive if p.user_id != player.user_id]
        action = "check"
    else:
        return None
    if not targets:
        return None
    rows = [
        [InlineKeyboardButton(
            text=_button_name(target.name),
            callback_data=f"maf:night:{game.token}:{action}:{target.user_id}",
        )]
        for target in targets
    ]
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _vote_keyboard(game: Game) -> InlineKeyboardMarkup:
    alive = _alive(game)
    rows = []
    for index in range(0, len(alive), 2):
        rows.append([
            InlineKeyboardButton(
                text=_button_name(player.name),
                callback_data=f"maf:vote:{game.token}:{player.user_id}",
            )
            for player in alive[index:index + 2]
        ])
    return InlineKeyboardMarkup(inline_keyboard=rows)


# ---------- лобби и старт ----------

@router.message(command("мафия", "mafia"))
async def mafia_command(
    message: Message, args: str, name: str, db: Database, bot: Bot
) -> None:
    """``.мафия`` — лобби, ``.мафия старт`` / ``стоп`` / ``правила``."""
    actor = actors.resolve_actor(message)
    if actor is not None and actor.is_channel:
        # Роли раздаются в личку: у канала личных сообщений с ботом нет.
        await message.reply(
            "🎭 От имени канала в мафию не поиграть~ "
            "Роли приходят в личку, напиши команду от своего аккаунта 💕"
        )
        return
    user = await ready(message, db)
    if user is None or not await enabled(message, db):
        return
    word = args.strip().lower()
    game = _games.get(message.chat.id)

    if word in ("правила", "помощь", "help"):
        await message.reply(HELP)
        return
    if word in ("стоп", "отмена", "cancel"):
        if game is None or game.phase == "over":
            await message.reply("Игра сейчас не идёт~")
        elif user.id != game.host_id:
            await message.reply("Остановить игру может только хост~")
        else:
            await cancel_game(bot, game, "✖️ Игра отменена хостом~")
        return
    if word in ("старт", "начать", "start"):
        if game is None or game.phase != "lobby":
            await message.reply("Сначала открой лобби: <code>.мафия</code>")
        elif user.id != game.host_id:
            await message.reply("Начать игру может только хост~")
        else:
            await start_game(bot, db, game)
        return
    if game is not None and game.phase == "lobby" and _expired(game):
        await cancel_game(bot, game, "⌛ Лобби истекло~")
        game = None
    if game is not None and game.phase != "over":
        await message.reply("Игра уже идёт~ Дождись конца или <code>.мафия стоп</code>.")
        return

    await open_lobby(bot, db, message, user)


async def open_lobby(bot: Bot, db: Database, message: Message, user) -> None:
    """Открыть новое лобби в чате."""
    game = Game(
        token=secrets.token_hex(4),
        chat_id=message.chat.id,
        host_id=user.id,
    )
    game.players[user.id] = Player(
        user.id, user.full_name or user.first_name or "Игрок"
    )
    _games[game.chat_id] = game
    _tokens[game.token] = game
    await _refresh_lobby(bot, game)


@router.callback_query(F.data.startswith("maf:join:"))
async def join_lobby(callback: CallbackQuery, db: Database, bot: Bot) -> None:
    """Кнопка «Войти» в лобби."""
    try:
        token = (callback.data or "").split(":", 2)[2]
        game = _tokens.get(token)
        user = callback.from_user
        if game is None or game.phase != "lobby" or _expired(game):
            await callback.answer("Лобби закрыто~", show_alert=True)
            return
        if user is None:
            await callback.answer()
            return
        if user.id in game.players:
            await callback.answer("Ты уже в игре~")
            return
        if len(game.players) >= MAX_PLAYERS:
            await callback.answer("Мест нет~", show_alert=True)
            return
        try:
            await bot.send_message(
                user.id,
                "✅ Ты в лобби «Мафии». Роль придёт сюда, когда хост начнёт игру.",
            )
        except Exception:
            await callback.answer(
                "Сначала нажми /start у меня в личке — иначе роль не прислать~",
                show_alert=True,
            )
            return
        await queries.ensure_user(db, user.id, user.username, user.first_name)
        if game.phase != "lobby" or len(game.players) >= MAX_PLAYERS:
            await callback.answer("Лобби уже закрылось~", show_alert=True)
            return
        game.players[user.id] = Player(
            user.id, user.full_name or user.first_name or "Игрок"
        )
        await _refresh_lobby(bot, game)
        await callback.answer("Ты в игре~ 🕵️")
    except Exception as exc:
        error_handler.log_exception("входе в мафию", exc)


@router.callback_query(F.data.startswith("maf:start:"))
async def start_lobby_callback(callback: CallbackQuery, db: Database, bot: Bot) -> None:
    """Кнопка «Старт» (только хост)."""
    try:
        token = (callback.data or "").split(":", 2)[2]
        game = _tokens.get(token)
        if game is None or game.phase != "lobby":
            await callback.answer("Лобби закрыто~", show_alert=True)
            return
        if callback.from_user is None or callback.from_user.id != game.host_id:
            await callback.answer("Начать игру может только хост~", show_alert=True)
            return
        await callback.answer("Начинаем~")
        await start_game(bot, db, game)
    except Exception as exc:
        error_handler.log_exception("старте мафии", exc)


@router.callback_query(F.data.startswith("maf:cancel:"))
async def cancel_lobby_callback(callback: CallbackQuery, bot: Bot) -> None:
    """Кнопка «Отмена» (только хост)."""
    try:
        token = (callback.data or "").split(":", 2)[2]
        game = _tokens.get(token)
        if game is None:
            await callback.answer("Лобби уже закрыто~")
            return
        if callback.from_user is None or callback.from_user.id != game.host_id:
            await callback.answer("Отменить игру может только хост~", show_alert=True)
            return
        await callback.answer("Отменяем~")
        await cancel_game(bot, game, "✖️ Лобби закрыто~")
    except Exception as exc:
        error_handler.log_exception("отмене мафии", exc)


async def cancel_game(bot: Bot, game: Game, text: str) -> None:
    """Остановить партию и убрать её из реестров."""
    game.phase = "over"
    _stop_task(game)
    _games.pop(game.chat_id, None)
    _tokens.pop(game.token, None)
    await _say(bot, game.chat_id, text)


def _stop_task(game: Game) -> None:
    task = game.task
    game.task = None
    if task is not None and task is not asyncio.current_task():
        task.cancel()


async def start_game(bot: Bot, db: Database, game: Game) -> None:
    """Раздать роли и начать первую ночь."""
    if game.phase != "lobby":
        return
    game.phase = "starting"  # защита от двойного «Старт»
    players = list(game.players.values())
    if len(players) < MIN_PLAYERS:
        game.phase = "lobby"
        await _say(
            bot, game.chat_id,
            f"Для игры нужно минимум {MIN_PLAYERS} игроков, сейчас {len(players)}~",
        )
        return
    if _expired(game):
        await cancel_game(bot, game, "⌛ Лобби истекло — открой новое: <code>.мафия</code>")
        return

    # Проверяем, что каждому можно написать в личку, до раздачи ролей.
    failed: list[Player] = []
    for player in players:
        try:
            await bot.send_message(player.user_id, "🎭 Игра начинается! Роль придёт следующим сообщением.")
        except Exception:
            failed.append(player)
    for player in failed:
        game.players.pop(player.user_id, None)
    if failed:
        names = ", ".join(html_utils.h(p.name) for p in failed)
        await _say(
            bot, game.chat_id,
            f"Не смогла написать в личку: {names}. Нажмите /start у меня в личке.",
        )
    if len(game.players) < MIN_PLAYERS:
        await cancel_game(
            bot, game, f"Недостаточно игроков ({len(game.players)}). Лобби закрыто~"
        )
        return

    order = list(game.players)
    random.shuffle(order)
    for user_id, role in zip(order, _build_roles(len(order))):
        game.players[user_id].role = role

    for player in game.players.values():
        try:
            await bot.send_message(
                player.user_id,
                _role_text(game, player),
                parse_mode=ParseMode.HTML,
            )
        except Exception as exc:
            error_handler.log_exception("раздаче ролей мафии", exc)

    await _say(
        bot, game.chat_id,
        f"🎭 Игра началась! Игроков: {len(game.players)}. Роли ушли в личку.",
    )
    await begin_night(bot, db, game)


# ---------- ночь ----------

async def begin_night(bot: Bot, db: Database, game: Game) -> None:
    """Начать ночь: разослать действия и завести таймер."""
    if game.phase == "over":
        return
    game.phase = "night"
    game.day += 1
    game.actions.clear()
    await _say(
        bot, game.chat_id,
        f"🌙 <b>Ночь {game.day}</b>. Город засыпает... "
        "Мафия выбирает жертву, доктор лечит, шериф проверяет.",
    )
    for player in _alive(game):
        markup = _night_keyboard(game, player)
        if markup is None:
            continue
        try:
            await bot.send_message(
                player.user_id,
                f"🌙 Ночь {game.day}. {ROLE_HINTS[player.role]}",
                reply_markup=markup,
            )
        except Exception as exc:
            error_handler.log_exception("ночном действии мафии", exc)
    _stop_task(game)
    game.task = asyncio.create_task(_night_timeout(bot, db, game))


async def _night_timeout(bot: Bot, db: Database, game: Game) -> None:
    try:
        await asyncio.sleep(NIGHT_SECONDS)
        if _tokens.get(game.token) is game and game.phase == "night":
            await resolve_night(bot, db, game)
    except asyncio.CancelledError:
        return
    except Exception as exc:
        error_handler.log_exception("таймере ночи мафии", exc)


@router.callback_query(F.data.startswith("maf:night:"))
async def night_action(callback: CallbackQuery, db: Database, bot: Bot) -> None:
    """Ночное действие из лички: убить, лечить или проверить."""
    try:
        parts = (callback.data or "").split(":")
        if len(parts) != 5:
            await callback.answer("Кнопка устарела~")
            return
        _, _, token, action, raw_target = parts
        game = _tokens.get(token)
        user = callback.from_user
        if game is None or game.phase != "night" or user is None:
            await callback.answer("Ночь уже прошла~", show_alert=True)
            return
        player = game.players.get(user.id)
        if player is None or not player.alive:
            await callback.answer("Ты не в игре~", show_alert=True)
            return
        expected = {"kill": ROLE_MAFIA, "heal": ROLE_DOCTOR, "check": ROLE_SHERIFF}
        if expected.get(action) != player.role:
            await callback.answer("Это не твоя роль~", show_alert=True)
            return
        if not raw_target.isdecimal():
            await callback.answer("Кнопка устарела~")
            return
        target = game.players.get(int(raw_target))
        if target is None or not target.alive:
            await callback.answer("Этого игрока уже нет~", show_alert=True)
            return
        if action == "kill" and target.role == ROLE_MAFIA:
            await callback.answer("Своих не трогаем~", show_alert=True)
            return
        if user.id in game.actions:
            await callback.answer("Выбор на эту ночь уже сделан~")
            return

        game.actions[user.id] = target.user_id
        if action == "check":
            verdict = "мафия 🕵️" if target.role == ROLE_MAFIA else "не мафия 👤"
            if callback.message is not None:
                await callback.message.edit_text(
                    f"🔍 {html_utils.h(target.name)} — {verdict}",
                    parse_mode=ParseMode.HTML,
                )
        elif callback.message is not None:
            await callback.message.edit_text(
                f"✅ Выбор принят: {html_utils.h(target.name)}",
                parse_mode=ParseMode.HTML,
            )
        await callback.answer("Принято~")
        await _maybe_resolve_night(bot, db, game)
    except Exception as exc:
        error_handler.log_exception("ночном действии мафии", exc)


async def _maybe_resolve_night(bot: Bot, db: Database, game: Game) -> None:
    """Закончить ночь раньше, если все ночные роли уже выбрали."""
    if game.phase != "night":
        return
    required = {
        p.user_id for p in _alive(game)
        if p.role in (ROLE_MAFIA, ROLE_DOCTOR, ROLE_SHERIFF)
    }
    if required and required <= set(game.actions):
        await resolve_night(bot, db, game)


async def resolve_night(bot: Bot, db: Database, game: Game) -> None:
    """Свести ночные действия: убийство, лечение и утреннее объявление."""
    if game.phase != "night":
        return
    game.phase = "resolving"
    _stop_task(game)

    mafia_choices = [
        game.actions[p.user_id] for p in _alive(game)
        if p.role == ROLE_MAFIA and p.user_id in game.actions
    ]
    victim_id: Optional[int] = None
    if mafia_choices:
        counts = Counter(mafia_choices)
        best = counts.most_common(1)[0][1]
        victim_id = random.choice(
            [target for target, count in counts.items() if count == best]
        )
    doctor = next((p for p in _alive(game) if p.role == ROLE_DOCTOR), None)
    healed = game.actions.get(doctor.user_id) if doctor is not None else None

    if victim_id is None:
        morning = "☀️ Мафия промолчала — этой ночью никто не погиб."
    elif healed == victim_id:
        morning = "☀️ Доктор успел(а) на помощь — жертва выжила!"
    else:
        victim = game.players[victim_id]
        victim.alive = False
        morning = (
            "☀️ Ночью погиб(а) "
            f"{await label(bot, db, game.chat_id, victim_id)}."
        )
    await _say(bot, game.chat_id, morning)

    winner = _winner(game)
    if winner is not None:
        await finish_game(bot, db, game, winner)
    else:
        await begin_vote(bot, db, game)


# ---------- голосование ----------

async def begin_vote(bot: Bot, db: Database, game: Game) -> None:
    """Открыть дневное голосование."""
    if game.phase == "over":
        return
    game.phase = "vote"
    game.votes.clear()
    await _say(
        bot, game.chat_id,
        f"🗳 <b>День {game.day}</b>. Обсуждайте и голосуйте, кого изгнать.\n"
        f"Время: {VOTE_SECONDS} секунд.",
        _vote_keyboard(game),
    )
    _stop_task(game)
    game.task = asyncio.create_task(_vote_timeout(bot, db, game))


async def _vote_timeout(bot: Bot, db: Database, game: Game) -> None:
    try:
        await asyncio.sleep(VOTE_SECONDS)
        if _tokens.get(game.token) is game and game.phase == "vote":
            await resolve_vote(bot, db, game)
    except asyncio.CancelledError:
        return
    except Exception as exc:
        error_handler.log_exception("таймере голосования мафии", exc)


@router.callback_query(F.data.startswith("maf:vote:"))
async def cast_vote(callback: CallbackQuery, db: Database, bot: Bot) -> None:
    """Голос в чате: каждый живой игрок выбирает одного."""
    try:
        parts = (callback.data or "").split(":")
        if len(parts) != 4:
            await callback.answer("Кнопка устарела~")
            return
        _, _, token, raw_target = parts
        game = _tokens.get(token)
        user = callback.from_user
        if game is None or game.phase != "vote" or user is None:
            await callback.answer("Голосование уже закончилось~", show_alert=True)
            return
        voter = game.players.get(user.id)
        if voter is None or not voter.alive:
            await callback.answer("Погибшие не голосуют~", show_alert=True)
            return
        if not raw_target.isdecimal():
            await callback.answer("Кнопка устарела~")
            return
        target = game.players.get(int(raw_target))
        if target is None or not target.alive:
            await callback.answer("Этого игрока уже нет~", show_alert=True)
            return
        if target.user_id == voter.user_id:
            await callback.answer("За себя голосовать нельзя~", show_alert=True)
            return
        changed = voter.user_id in game.votes
        game.votes[voter.user_id] = target.user_id
        await callback.answer("Голос изменён~" if changed else "Голос учтён~")
        alive_ids = {p.user_id for p in _alive(game)}
        if alive_ids <= set(game.votes):
            await resolve_vote(bot, db, game)
    except Exception as exc:
        error_handler.log_exception("голосовании мафии", exc)


async def resolve_vote(bot: Bot, db: Database, game: Game) -> None:
    """Подвести итоги голосования и перейти к следующей ночи."""
    if game.phase != "vote":
        return
    game.phase = "resolving"
    _stop_task(game)

    alive_ids = {p.user_id for p in _alive(game)}
    counts = Counter(
        target for target in game.votes.values() if target in alive_ids
    )
    eliminated: Optional[int] = None
    if counts:
        best = counts.most_common(1)[0][1]
        leaders = [target for target, count in counts.items() if count == best]
        if len(leaders) == 1:
            eliminated = leaders[0]

    if eliminated is None:
        text = "⚖️ Голоса разделились — сегодня никто не изгнан."
    else:
        player = game.players[eliminated]
        player.alive = False
        text = (
            "⚖️ Изгнан(а) "
            f"{await label(bot, db, game.chat_id, eliminated)} — "
            f"{ROLE_TITLES[player.role]}."
        )
    await _say(bot, game.chat_id, text)

    winner = _winner(game)
    if winner is not None:
        await finish_game(bot, db, game, winner)
    else:
        await begin_night(bot, db, game)


# ---------- финал ----------

async def finish_game(bot: Bot, db: Database, game: Game, winner: str) -> None:
    """Объявить победителя и наградить его сторону."""
    if game.phase == "over":
        return
    game.phase = "over"
    _stop_task(game)
    _games.pop(game.chat_id, None)
    _tokens.pop(game.token, None)

    mafia_won = winner == ROLE_MAFIA
    reward = MAFIA_REWARD if mafia_won else CITY_REWARD
    winners = 0
    for player in game.players.values():
        wins_side = (player.role == ROLE_MAFIA) if mafia_won else (player.role != ROLE_MAFIA)
        if not wins_side:
            continue
        winners += 1
        try:
            await social.add_coins(db, game.chat_id, player.user_id, reward)
            await social.award_rep(
                db, game.chat_id, player.user_id, WIN_REP,
                kind="mafia", daily_cap=WIN_REP_CAP,
            )
            total = await social.bump_game_stat(db, player.user_id, "mafia_won")
            await achievements.check_stat(db, player.user_id, "mafia_won", total)
        except Exception as exc:
            error_handler.log_exception("награде мафии", exc)

    roles = []
    for player in game.players.values():
        roles.append(
            f"{await label(bot, db, game.chat_id, player.user_id)} — "
            f"{ROLE_TITLES[player.role]}"
        )
    head = "🕵️ <b>Победа мафии!</b>" if mafia_won else "🎉 <b>Победа города!</b>"
    await _say(
        bot, game.chat_id,
        f"{head}\n\n" + "\n".join(roles) +
        f"\n\nНаграда победителям ({winners}): +{reward} 🪙 и +{WIN_REP} ⭐",
    )
