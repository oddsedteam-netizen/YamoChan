"""Персоны: профиль автора (включая канал) и его видимое имя.

Модуль связывает :mod:`yamochan.utils.actors` с базой данных:

    * :func:`ensure_actor_profile` — создаёт/обновляет профиль автора.
      Для сообщения «от лица канала» профиль заводится по идентификатору
      канала: так у персоны есть статистика, ямки и репутация, а данные
      владельца аккаунта в базу не попадают;
    * :func:`ensure_actor_in_chat` — то же плюс запись участника чата
      (нужна спискам, топам и вызовам);
    * :func:`actor_display_name` — имя для текстов: ник, иначе имя/название.

Ошибки базы не пробрасываются: персона — удобство, а не повод уронить
обработчик.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Optional

from database import queries
from database.db import Database
from database.models import UserProfile
from utils import error_handler
from utils.actors import Actor

logger = logging.getLogger(__name__)


@dataclass(slots=True)
class Persona:
    """Автор действия, у которого есть постоянный профиль.

    Используется там, где нужен «игрок»: игры, репутация, браки. Для
    сообщений от лица канала ``id`` — идентификатор канала, а ``name`` —
    ник или название канала, поэтому владелец аккаунта не раскрывается.
    """

    actor: Actor
    profile: UserProfile

    @property
    def id(self) -> int:
        """Идентификатор персоны (пользователя или канала)."""
        return int(self.profile.user_id)

    @property
    def name(self) -> str:
        """Видимое имя: ник, иначе имя/название канала."""
        return self.profile.display_name

    @property
    def nickname(self) -> str:
        """Подпись «ник» (пустая строка, если ника нет)."""
        return self.profile.nick.strip()

    @property
    def username(self) -> Optional[str]:
        """``@username`` персоны; у канала и при нике его нет."""
        if self.actor.is_channel or self.profile.has_nick:
            return None
        return self.actor.username

    @property
    def first_name(self) -> str:
        """Совместимость с объектом пользователя Telegram."""
        return self.name

    @property
    def full_name(self) -> str:
        """Совместимость с объектом пользователя Telegram."""
        return self.name

    @property
    def is_channel(self) -> bool:
        """Это персона канала (сообщение от лица тгк)?"""
        return self.actor.is_channel


async def persona_for(
    db: Database,
    chat_id: Optional[int],
    actor: Optional[Actor],
) -> Optional[Persona]:
    """Собрать персону автора: профиль + запись участника чата.

    :param db: соединение с базой данных.
    :param chat_id: идентификатор чата (``None`` — личные сообщения).
    :param actor: автор сообщения.
    :returns: :class:`Persona` или ``None``, если у автора нет личности.
    """
    if actor is None or not actor.has_identity:
        return None
    if chat_id is None:
        profile = await ensure_actor_profile(db, actor)
    else:
        profile = await ensure_actor_in_chat(db, int(chat_id), actor)
    if profile is None:
        return None
    return Persona(actor=actor, profile=profile)


async def ensure_actor_profile(
    db: Database,
    actor: Optional[Actor],
) -> Optional[UserProfile]:
    """Создать или обновить профиль автора сообщения.

    :param db: соединение с базой данных.
    :param actor: автор сообщения (пользователь или канал).
    :returns: профиль или ``None``, если у автора нет личности (аноним).
    """
    if actor is None or not actor.has_identity:
        return None
    try:
        if actor.is_channel:
            # У канала нет @username: единственное видимое имя — название.
            return await queries.ensure_user(
                db, int(actor.actor_id or 0), None, actor.name
            )
        return await queries.ensure_user(
            db, int(actor.actor_id or 0), actor.username, actor.name
        )
    except Exception as exc:
        error_handler.log_exception("создании профиля автора", exc)
        return None


async def ensure_actor_in_chat(
    db: Database,
    chat_id: int,
    actor: Optional[Actor],
) -> Optional[UserProfile]:
    """Профиль автора и запись «участник чата» одним шагом.

    :param db: соединение с базой данных.
    :param chat_id: идентификатор чата.
    :param actor: автор сообщения.
    """
    profile = await ensure_actor_profile(db, actor)
    if profile is None:
        return None
    try:
        await queries.ensure_chat_user(db, int(chat_id), int(profile.user_id))
    except Exception as exc:
        error_handler.log_exception("записи участника чата", exc)
    return profile


async def actor_display_name(
    db: Database,
    actor: Optional[Actor],
    *,
    fallback: str = "Участник",
) -> str:
    """Видимое имя автора: ник из профиля, иначе имя или название канала.

    :param db: соединение с базой данных.
    :param actor: автор сообщения.
    :param fallback: имя, если ничего не нашлось.
    """
    if actor is None:
        return fallback
    if not actor.has_identity:
        return actor.name or fallback
    try:
        profile = await queries.get_user(db, int(actor.actor_id or 0))
    except Exception as exc:
        error_handler.log_exception("чтении профиля автора", exc)
        profile = None
    if profile is not None and profile.display_name:
        return profile.display_name
    return actor.name or fallback


def visible_username(profile: Optional[UserProfile], username: Optional[str]) -> Optional[str]:
    """Юзернейм для текстов бота: при заданном нике он скрывается.

    Ник — это способ остаться узнаваемым без раскрытия аккаунта, поэтому
    вместе с ником перестаёт показываться и ``@username``.

    :param profile: профиль автора (может отсутствовать).
    :param username: юзернейм из Telegram.
    """
    if profile is not None and profile.has_nick:
        return None
    return username or (profile.username if profile is not None else None)


async def member_display_name(
    db: Database,
    member: object,
    *,
    fallback: str = "Участник",
) -> str:
    """Имя участника для подстановок: ник из профиля, иначе имя из Telegram.

    :param db: соединение с базой данных.
    :param member: объект пользователя Telegram (или что-то с ``id``).
    :param fallback: имя, если ничего не нашлось.
    """
    user_id = getattr(member, "id", None)
    if user_id:
        try:
            profile = await queries.get_user(db, int(user_id))
        except Exception as exc:
            error_handler.log_exception("чтении профиля участника", exc)
            profile = None
        if profile is not None and profile.display_name:
            return profile.display_name
    first_name = str(getattr(member, "first_name", "") or "").strip()
    full_name = str(getattr(member, "full_name", "") or "").strip()
    return first_name or full_name or fallback
