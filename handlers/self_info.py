"""Команда ``.яинфо``: профиль того, кто её вызвал.

Команда доступна всем участникам группы (в отличие от админской ``.инфо``).
Если её вызвал администратор — включая владельца чата, супер-админа бота,
владельца бота и анонимного админа, — карточка не раскрывает ни имя, ни
``@username``, ни Telegram-ID. Остаются плашка «АДМИН» и статистика: так
работает то же правило антидеанона, что и в РП-командах и Call-режиме.
"""

from __future__ import annotations

import logging
from typing import Final

from aiogram import Bot, F, Router
from aiogram.enums import ChatType, ParseMode
from aiogram.filters import BaseFilter
from aiogram.types import Message

import config
from database import queries
from database.db import Database
from services import achievements, levels, permissions, social
from services import profile as profile_service
from utils import command_filter, error_handler, html_utils

logger = logging.getLogger(__name__)

router: Final[Router] = Router(name="self_info")

GROUP_CHAT_TYPES: Final[set[str]] = {ChatType.GROUP, ChatType.SUPERGROUP}


class SelfInfoCommandFilter(BaseFilter):
    """Фильтр: сообщение — команда ``.яинфо``.

    Команда распознаётся с префиксами ``.``, ``/``, ``!`` и без префикса,
    как и остальные команды бота.
    """

    async def __call__(self, message: Message) -> bool:
        """Проверить, что сообщение — команда ``.яинфо``.

        :param message: входящее сообщение.
        :returns: ``True``, если это команда своего профиля.
        """
        parsed = command_filter.split_command(message.text or message.caption)
        return parsed is not None and parsed[0] == config.COMMAND_ME_INFO


@router.message(F.chat.type.in_(GROUP_CHAT_TYPES), SelfInfoCommandFilter())
async def cmd_self_info(message: Message, db: Database, bot: Bot) -> None:
    """Показать профиль автора команды ``.яинфо``.

    :param message: сообщение с командой.
    :param db: соединение с базой данных (прокидывается middleware).
    :param bot: экземпляр бота (нужен для проверки прав администратора).
    """
    try:
        chat_id = message.chat.id
        sender = message.from_user
        anonymous = await permissions.is_anonymous_admin_sender(bot, chat_id, message)

        if anonymous or sender is None or sender.is_bot:
            if anonymous:
                await message.reply(
                    config.ME_INFO_ANON_ADMIN_TEXT,
                    parse_mode=ParseMode.HTML,
                )
            return

        await queries.ensure_chat(db, chat_id, message.chat.title)
        await queries.ensure_user(db, sender.id, sender.username, sender.first_name)
        await queries.ensure_chat_user(db, chat_id, sender.id)

        try:
            await achievements.sync(db, sender.id)
        except Exception as exc:
            error_handler.log_exception("проверке достижений в «.яинфо»", exc)

        profile = await queries.get_user(db, sender.id)
        chat_user = await queries.get_chat_user(db, chat_id, sender.id)
        stats = await queries.get_user_global_stats(db, sender.id)
        punishments = await queries.get_active_punishments(db, chat_id, sender.id)
        is_admin = await permissions.is_hidden_actor(
            bot, db, chat_id, sender.id, message
        )
        settings = await social.get_profile_settings(db, sender.id)
        unlocked = await achievements.unlocked_codes(db, sender.id)
        games = await social.get_game_stats(db, sender.id)
        favorite = str(settings.get("favorite_rp") or "").strip()

        await message.reply(
            profile_service.build_self_info_text(
                profile,
                chat_user,
                stats,
                punishments,
                sender.full_name or sender.first_name or "Участник",
                sender.username,
                is_admin=is_admin,
                level_line=levels.level_line(profile.total_messages if profile else 0),
                achievements_line=achievements.unlocked_line(unlocked),
                status_line=profile_service.build_status_line(settings) or None,
                favorite_line=(
                    f"💞 Любимая РП: <code>.{html_utils.h(favorite)}</code>"
                    if favorite else None
                ),
                games_line=profile_service.build_games_line(games) or None,
            ),
            parse_mode=ParseMode.HTML,
        )
        logger.info(
            "Команда «.%s» от %s в чате %s (скрыт автор: %s)",
            config.COMMAND_ME_INFO,
            sender.id,
            chat_id,
            "да" if is_admin else "нет",
        )
    except Exception as exc:
        error_handler.log_exception(f"команде «.{config.COMMAND_ME_INFO}»", exc)
        await error_handler.notify_user_softly(message)
