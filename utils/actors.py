"""Определение автора сообщения: пользователь, канал (тгк) или аноним.

Зачем модуль: Telegram присылает сообщение «от лица канала» без обычного
профиля — ``from_user`` пустой, а автор лежит в ``sender_chat``. Раньше такие
сообщения молча пропускались (или получали отказ), из-за чего команды от лица
канала «не работали». Здесь автор приводится к одному виду :class:`Actor`:

    * ``user`` — обычный человек (``message.from_user``);
    * ``channel`` — персона канала (``sender_chat.type == "channel"``):
      у неё есть идентификатор канала и название, но нет данных владельца;
    * ``anonymous`` — анонимный админ группы (пост от имени самого чата или
      служебного бота): личности нет по определению, остаётся только «Админ».

Модуль ничего не знает про базу данных и Telegram API — только разбор объекта
сообщения, поэтому его можно безопасно использовать где угодно.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Final, Optional

KIND_USER: Final[str] = "user"
KIND_CHANNEL: Final[str] = "channel"
KIND_ANONYMOUS: Final[str] = "anonymous"

ANONYMOUS_BOT_ID: Final[int] = 1087968824

ANON_ADMIN_NAME: Final[str] = "Анонимный админ"
CHANNEL_FALLBACK_NAME: Final[str] = "Канал"


@dataclass(slots=True)
class Actor:
    """Автор сообщения в едином виде.

    :param kind: ``user``, ``channel`` или ``anonymous``.
    :param actor_id: идентификатор пользователя или канала (у анонима —
        ``None``: личности нет).
    :param name: видимое имя (ник подставит вышестоящий слой).
    :param username: ``@username`` (только у обычного пользователя).
    """

    kind: str
    actor_id: Optional[int] = None
    name: str = ""
    username: Optional[str] = None

    @property
    def is_user(self) -> bool:
        """Автор — обычный пользователь."""
        return self.kind == KIND_USER

    @property
    def is_channel(self) -> bool:
        """Автор — персона канала (сообщение от лица тгк)."""
        return self.kind == KIND_CHANNEL

    @property
    def is_anonymous(self) -> bool:
        """Автор — анонимный администратор (идентичности нет)."""
        return self.kind == KIND_ANONYMOUS

    @property
    def has_identity(self) -> bool:
        """Есть ли у автора постоянный идентификатор для базы."""
        return self.kind in (KIND_USER, KIND_CHANNEL) and self.actor_id is not None

    @property
    def key(self) -> int:
        """Идентификатор для кулдаунов и логов (``0`` — у анонима)."""
        return int(self.actor_id) if self.actor_id is not None else 0


def _sender_chat(message: Any) -> Any:
    """Безопасно достать ``sender_chat`` сообщения."""
    return getattr(message, "sender_chat", None)


def _chat_id(message: Any) -> int:
    """Идентификатор чата, где отправлено сообщение."""
    chat = getattr(message, "chat", None)
    try:
        return int(getattr(chat, "id", 0) or 0)
    except (TypeError, ValueError):
        return 0


def resolve_actor(message: Any) -> Optional[Actor]:
    """Определить автора сообщения.

    :param message: сообщение Telegram (или объект с теми же полями).
    :returns: :class:`Actor` или ``None``, если автор — бот либо определить
        его невозможно.
    """
    if message is None:
        return None
    sender_chat = _sender_chat(message)
    from_user = getattr(message, "from_user", None)

    if sender_chat is not None:
        try:
            sender_id = int(getattr(sender_chat, "id", 0) or 0)
        except (TypeError, ValueError):
            sender_id = 0
        if sender_id and sender_id == _chat_id(message):
            signature = (getattr(message, "author_signature", None) or "").strip()
            return Actor(
                kind=KIND_ANONYMOUS,
                actor_id=None,
                name=signature or ANON_ADMIN_NAME,
            )
        if getattr(sender_chat, "type", None) == "channel" and sender_id:
            title = (getattr(sender_chat, "title", None) or "").strip()
            username = (getattr(sender_chat, "username", None) or "").strip() or None
            return Actor(
                kind=KIND_CHANNEL,
                actor_id=sender_id,
                name=title or CHANNEL_FALLBACK_NAME,
                username=username,
            )

    if from_user is None:
        return None
    try:
        user_id = int(getattr(from_user, "id", 0) or 0)
    except (TypeError, ValueError):
        return None
    if not user_id:
        return None
    if user_id == ANONYMOUS_BOT_ID:
        signature = (getattr(message, "author_signature", None) or "").strip()
        return Actor(
            kind=KIND_ANONYMOUS,
            actor_id=None,
            name=signature or ANON_ADMIN_NAME,
        )
    if bool(getattr(from_user, "is_bot", False)):
        return None

    first_name = (getattr(from_user, "first_name", None) or "").strip()
    full_name = (getattr(from_user, "full_name", None) or "").strip()
    username = (getattr(from_user, "username", None) or "").strip() or None
    return Actor(
        kind=KIND_USER,
        actor_id=user_id,
        name=full_name or first_name or username or "Участник",
        username=username,
    )
