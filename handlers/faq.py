"""Инструкция: гайд по всем возможностям бота.

Раздел живёт в личке: вход — кнопка «📖 ИНСТРУКЦИЯ» в главном меню или
`/help`. Дальше — список разделов: нажатие редактирует сообщение, а кнопки
всех остальных разделов остаются на месте (открытый помечен галочкой).
Тексты хранятся в :mod:`yamochan.utils.faq_texts`, клавиатуры — в
:mod:`yamochan.keyboards.inline`.

Маршрутизация ``callback_data``:
    * ``faq:main`` — главный экран (туда же ведёт «🔙 Назад в меню»);
    * ``faq:section:{id}`` — конкретный раздел гайда.

Возврат в главное меню бота — кнопка ``back:main`` (её обрабатывает
:mod:`yamochan.handlers.callbacks`). Любая ошибка логируется, а
пользователь получает мягкое сообщение и бот продолжает работу.
"""

from __future__ import annotations

import logging
from typing import Final, Optional

from aiogram import F, Router
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, Message

from keyboards import inline
from utils import error_handler, faq_texts, html_utils, telegram

logger = logging.getLogger(__name__)

router: Final[Router] = Router(name="faq")


async def _render(
    callback: CallbackQuery,
    text: str,
    markup: InlineKeyboardMarkup,
) -> None:
    """Показать экран инструкции вместо текущего сообщения.

    Если сообщение отредактировать нельзя (устарело, недоступно или текст
    не изменился), бот отправляет новое сообщение или обновляет клавиатуру.
    Текст заранее чинится :func:`yamochan.utils.html_utils.safe_html_text`.

    :param callback: нажатие на инлайн-кнопку.
    :param text: текст нового экрана.
    :param markup: клавиатура нового экрана.
    """
    message: Optional[Message] = (
        callback.message if isinstance(callback.message, Message) else None
    )
    if message is None:
        if callback.from_user is not None:
            try:
                await callback.bot.send_message(
                    callback.from_user.id,
                    html_utils.safe_html_text(text),
                    reply_markup=markup,
                )
            except Exception as exc:
                error_handler.log_exception("отправке экрана инструкции", exc)
        return
    try:
        await telegram.render_screen(message, text, markup)
    except Exception as exc:
        error_handler.log_exception("обновлении экрана инструкции", exc)


@router.callback_query(F.data == f"{inline.CB_FAQ}main")
async def faq_main(callback: CallbackQuery) -> None:
    """Показать главный экран инструкции со списком разделов."""
    try:
        await _render(
            callback,
            faq_texts.build_main_text(),
            inline.faq_main_keyboard(),
        )
        await callback.answer()
    except Exception as exc:
        error_handler.log_exception("показе главного экрана инструкции", exc)
        await error_handler.notify_user_softly(callback)


@router.callback_query(F.data.startswith(f"{inline.CB_FAQ}section:"))
async def faq_section(callback: CallbackQuery) -> None:
    """Показать выбранный раздел инструкции.

    Сообщение редактируется, а клавиатура остаётся полной: все разделы
    видны, открытый помечен галочкой — можно читать подряд.

    Формат ``callback_data``: ``faq:section:{идентификатор}``.
    """
    try:
        parts = (callback.data or "").split(":", 2)
        section_id = parts[2] if len(parts) > 2 else ""
        text = faq_texts.build_section_text(section_id)
        if not text:
            logger.info("Неизвестный раздел инструкции: %r", callback.data)
            await callback.answer("Раздел не найден~ 🤔", show_alert=True)
            return
        await _render(callback, text, inline.faq_section_keyboard(section_id))
        await callback.answer()
    except Exception as exc:
        error_handler.log_exception("показе раздела инструкции", exc)
        await error_handler.notify_user_softly(callback)
