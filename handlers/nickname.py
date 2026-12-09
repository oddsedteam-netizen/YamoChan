"""Команда ника: ``+ник`` / ``-ник`` и обычные ``.ник`` / ``/ник`` / ``!ник``.

Ник один на всё: он сохраняется в профиле и подставляется в профиль, РП-команды,
наказания, вызовы, топы и приветствие. Пока ник задан, бот не показывает
настоящее имя, ``@username`` и Telegram-ID — человек (или персона канала)
остаётся узнаваемым только по нику.

Формы команды:

    +ник Мила / .ник Мила / /ник Мила / !ник Мила   — поставить ник
    -ник / .ник сброс / .ник удалить                — сбросить ник
    .ник / /ник / !ник (без аргументов)             — показать текущий ник

Работает и в группе, и в личных сообщениях бота: ник общий для всего.
"""

from __future__ import annotations

import logging
from typing import Any, Final, Optional

from aiogram import F, Router
from aiogram.enums import ChatType
from aiogram.filters import BaseFilter
from aiogram.types import Message

import config
from database import queries
from database.db import Database
from database.models import UserProfile
from services import personas
from utils import actors, error_handler, html_utils, nicknames

logger = logging.getLogger(__name__)

router: Final[Router] = Router(name="nickname")

ALLOWED_CHAT_TYPES: Final[set[str]] = {
    ChatType.PRIVATE,
    ChatType.GROUP,
    ChatType.SUPERGROUP,
}


class NickCommandFilter(BaseFilter):
    """Фильтр: сообщение — команда ``+ник`` или ``-ник``."""

    async def __call__(self, message: Message) -> Any:
        """Разобрать команду и передать её значения в обработчик.

        :param message: входящее сообщение.
        :returns: словарь с действием или ``False``, если это не команда.
        """
        parsed = nicknames.parse_nick_command(message.text)
        if parsed is None:
            return False
        action, value = parsed
        return {"nick_action": action, "nick_value": value}


def _actor_label(actor: Optional[actors.Actor]) -> str:
    """Подпись автора для логов (без раскрытия аккаунта в чате)."""
    if actor is None:
        return "неизвестный"
    if actor.is_channel:
        return "канал"
    if actor.is_anonymous:
        return "аноним"
    return "пользователь"


def _nick_card_text(profile: UserProfile) -> str:
    """Текст карточки ника: что стоит сейчас и как это поменять.

    :param profile: профиль автора команды.
    """
    if profile.has_nick:
        return config.NICK_SHOW_TEXT.format(nick=html_utils.h(profile.nick.strip()))
    return config.NICK_ABSENT_TEXT


@router.message(F.chat.type.in_(ALLOWED_CHAT_TYPES), NickCommandFilter())
async def handle_nick_command(
    message: Message,
    nick_action: str,
    nick_value: str,
    db: Database,
) -> None:
    """Поставить, сбросить или показать ник автора команды.

    :param message: сообщение с командой.
    :param nick_action: ``set`` — поставить, ``clear`` — сбросить,
        ``show`` — показать текущий ник.
    :param nick_value: значение ника (для сброса и показа — пустая строка).
    :param db: соединение с базой данных (прокидывается middleware).
    """
    try:
        actor = actors.resolve_actor(message)
        if actor is None:
            return
        if actor.is_anonymous:
            await message.reply(config.NICK_ANON_TEXT)
            return

        chat_id = message.chat.id
        if message.chat.type == ChatType.PRIVATE:
            profile = await personas.ensure_actor_profile(db, actor)
        else:
            profile = await personas.ensure_actor_in_chat(db, chat_id, actor)
        if profile is None:
            await message.reply(config.NICK_EMPTY_TEXT)
            return

        if nick_action == nicknames.ACTION_SHOW:
            await message.reply(_nick_card_text(profile))
            return

        if nick_action == nicknames.ACTION_CLEAR:
            if not profile.nick.strip():
                await message.reply(config.NICK_ABSENT_TEXT)
                return
            await queries.set_user_nick(db, profile.user_id, "")
            logger.info(
                "Ник сброшен (%s) в чате %s.", _actor_label(actor), chat_id
            )
            await message.reply(config.NICK_CLEARED_TEXT)
            return

        problem = nicknames.nick_problem(nick_value)
        if problem is not None:
            await message.reply(nicknames.invalid_nick_text(problem))
            return

        value = nicknames.normalize(nick_value)
        owner = await queries.find_nick_owner(db, value)
        if owner is not None and int(owner) != int(profile.user_id):
            await message.reply(config.NICK_TAKEN_TEXT)
            return
        # Ник не должен совпадать с чужим @username: иначе цель «@ник»
        # превращалась бы в угадайку.
        username_owner = await queries.get_user_by_username(db, value)
        if username_owner is not None and int(username_owner.user_id) != int(profile.user_id):
            await message.reply(config.NICK_TAKEN_TEXT)
            return

        saved = await queries.set_user_nick(db, profile.user_id, value)
        logger.info(
            "Ник задан (%s) в чате %s: длина %s.",
            _actor_label(actor),
            chat_id,
            len(saved),
        )
        await message.reply(config.NICK_SAVED_TEXT.format(nick=html_utils.h(saved)))
    except Exception as exc:
        error_handler.log_exception("команде ника", exc)
        await error_handler.notify_user_softly(message)
