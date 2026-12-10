"""Свой тег админа вместо «Админ» в РП и публичных списках."""

from __future__ import annotations

import re
from typing import Final, Optional

import config
from database.db import Database

TAG_LIMIT: Final[int] = 20
CHAT_DEFAULT: Final[int] = 0  # запись «для всех админов чата и анонимов»


def clean(raw: str) -> str:
    """Тег без ссылок, пингов и разметки."""
    text = re.sub(r"[<>@#&\n\r]|https?://|t\.me|tg://", "", raw, flags=re.IGNORECASE)
    return " ".join(text.split())[:TAG_LIMIT]


async def set_tag(db: Database, chat_id: int, user_id: int, tag: str) -> None:
    if not tag:
        await db.execute("DELETE FROM admin_tags WHERE chat_id = ? AND user_id = ?", (chat_id, user_id))
        return
    await db.execute(
        "INSERT INTO admin_tags (chat_id, user_id, tag) VALUES (?, ?, ?) "
        "ON CONFLICT(chat_id, user_id) DO UPDATE SET tag = excluded.tag",
        (chat_id, user_id, tag),
    )


async def tag_for(db: Database, chat_id: int, user_id: Optional[int] = None) -> str:
    """Личный тег → тег чата → «Админ». Анонимы (``user_id=None``) получают тег чата."""
    for uid in ((user_id,) if user_id else ()) + (CHAT_DEFAULT,):
        found = await db.fetch_value(
            "SELECT tag FROM admin_tags WHERE chat_id = ? AND user_id = ?", (chat_id, uid), default=""
        )
        if found:
            return str(found)
    return config.RP_ADMIN_LABEL
