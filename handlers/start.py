"""Обработчики личных сообщений бота: ``/start``, профиль и «Возможности».

В личке YamoChan здоровается, создаёт профиль пользователя, принудительно
связывает его с чатами (как владельца или как участника) и показывает главное
меню. Никаких команд модерации здесь нет — они доступны только в группах.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Final

from aiogram import Bot, F, Router
from aiogram.enums import ChatType
from aiogram.filters import Command, CommandStart
from aiogram.types import Message

from database import queries
from database.db import Database
from database.models import ChatInfo
from keyboards import inline
from services import antiraid as antiraid_service
from services import permissions, profile as profile_service
from utils import error_handler, faq_texts

logger = logging.getLogger(__name__)

router: Final[Router] = Router(name="start")

PRIVATE_HINT: Final[str] = (
    "Тут я показываю меню и настройки~ 🌸\n"
    "Команды работают в чате, а ник можно задать и здесь: +ник Мила\n"
    "Открой меню командой /start или добавь меня в свой чат!"
)


async def _show_main_menu(message: Message, db: Database) -> None:
    """Показать главное меню и заодно освежить профиль пользователя.

    Если в чатах владельца активна защита антирейда, в меню появляются
    кнопки её снятия.

    :param message: сообщение пользователя в личке.
    :param db: соединение с базой данных.
    """
    guarded: list[ChatInfo] = []
    if message.from_user is not None:
        try:
            await queries.ensure_user(
                db,
                message.from_user.id,
                message.from_user.username,
                message.from_user.first_name,
            )
        except Exception as exc:
            error_handler.log_exception("создании профиля из /start", exc)
        try:
            guarded = await antiraid_service.active_protection_chats(db, message.from_user.id)
        except Exception as exc:
            error_handler.log_exception("поиске чатов под защитой", exc)

    await message.answer(
        profile_service.build_main_menu_text(len(guarded)),
        reply_markup=inline.main_menu_keyboard(guarded),
    )


@router.message(CommandStart(), F.chat.type == ChatType.PRIVATE)
async def cmd_start(message: Message, db: Database, bot: Bot) -> None:
    """Обработать ``/start`` в личных сообщениях.

    Перед показом меню пользователь принудительно связывается со всеми
    известными чатами: владелец, который добавил бота и молчит в группе,
    всё равно увидит свой чат в «Моих чатах».

    :param message: сообщение с командой.
    :param db: соединение с базой данных (прокидывается middleware).
    :param bot: экземпляр бота.
    """
    user = message.from_user
    logger.info("Пользователь %s запустил бота в личке.", user.id if user else "?")
    if user is not None:
        # Связывание с чатами — до 50 запросов к Telegram. Даём ему 2.5 с,
        # чтобы меню не ждало: остальное доделается в фоне.
        sync_task = error_handler.spawn(
            permissions.sync_user_chats(
                bot, db, user.id, user.username, user.first_name
            ),
            name="sync_user_chats",
        )
        try:
            linked = await asyncio.wait_for(asyncio.shield(sync_task), timeout=2.5)
            if linked:
                logger.info(
                    "Пользователь %s связан с %s чатами: %s",
                    user.id,
                    len(linked),
                    linked,
                )
        except asyncio.TimeoutError:
            logger.info(
                "Синхронизация чатов пользователя %s продолжается в фоне.", user.id
            )
        except Exception as exc:
            error_handler.log_exception("синхронизации чатов пользователя", exc)
    try:
        await _show_main_menu(message, db)
    except Exception as exc:
        error_handler.log_exception("отправке главного меню", exc)
        await error_handler.notify_user_softly(message)


@router.message(Command("help"), F.chat.type == ChatType.PRIVATE)
async def cmd_help(message: Message) -> None:
    """Показать инструкцию по всем возможностям (``/help`` в личке)."""
    try:
        await message.answer(
            faq_texts.build_main_text(),
            reply_markup=inline.faq_main_keyboard(),
        )
    except Exception as exc:
        error_handler.log_exception("отправке инструкции", exc)
        await error_handler.notify_user_softly(message)


@router.message(F.chat.type == ChatType.PRIVATE)
async def private_fallback(message: Message) -> None:
    """Мягко подсказать, что делать, если текст в личке непонятен."""
    try:
        await message.answer(
            PRIVATE_HINT,
            reply_markup=inline.back_to_menu_keyboard(),
        )
    except Exception as exc:
        error_handler.log_exception("ответе в личке", exc)
