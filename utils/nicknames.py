"""Команда «+ник»: разбор и проверка ника.

Ник — это имя, под которым человек (или персона канала) виден во всех
текстах бота: в профиле, РП-командах, наказаниях, вызовах и списках. Ник
один на всё: и для чатов, и для личных сообщений.

Правила разбора повторяют ``-чат``/``+чат``: знак ``+`` ставит ник,
``-`` сбрасывает. Без знака команда не срабатывает — иначе обычное слово
«ник» в разговоре стирало бы имя.
"""

from __future__ import annotations

import re
from typing import Final, Optional

import config
from utils import command_filter

NICK_COMMANDS: Final[frozenset[str]] = frozenset(config.NICK_ALIASES)

SIGNS: Final[tuple[str, str]] = (config.NICK_SIGN_SET, config.NICK_SIGN_CLEAR)

# Символы, которые ломают разметку или похожи на упоминание/команду.
FORBIDDEN_CHARS: Final[re.Pattern[str]] = re.compile(r"[<>@/\\`\"'|]")

# Слова, которые нельзя занять ником: с ними путаются команды и цели.
RESERVED_EXTRA: Final[frozenset[str]] = frozenset(
    {
        "профиль", "кто", "осебе", "топреп", "отношения", "брак", "расстаться",
        "развод", "браки", "игры", "ферма", "баланс", "топ", "монетка", "кубик",
        "слоты", "казино", "дуэль", "опрос", "мафия", "mafia", "чат", "chat",
        "реп", "rep", "ник", "nick", "никнейм",
    }
)


def normalize(raw: Optional[str]) -> str:
    """Схлопнуть пробелы и обрезать края ника.

    :param raw: то, что написал пользователь.
    """
    return " ".join(str(raw or "").split())


def parse_nick_command(text: Optional[str]) -> Optional[tuple[bool, str]]:
    """Разобрать ``+ник Мила`` / ``-ник``.

    Ник пишется после знака и имени команды: ``+ник Мила Ким`` — валидный
    ник из двух слов, ``-ник`` — сброс.

    :param text: текст сообщения.
    :returns: пара ``(ставить_ли_ник, значение)`` или ``None``, если это
        не команда ника.
    """
    raw = (text or "").strip()
    if len(raw) < 2:
        return None
    sign = raw[0]
    if sign not in SIGNS:
        return None
    body = raw[1:].lstrip()
    if not body:
        return None
    head, tail = command_filter.split_head(body)
    name = head.split("@", 1)[0].strip().lower()
    if name not in NICK_COMMANDS:
        return None
    return sign == config.NICK_SIGN_SET, normalize(tail)


def reserved_words() -> frozenset[str]:
    """Слова, которые нельзя занять ником (команды бота)."""
    return frozenset(command_filter.KNOWN_COMMANDS) | RESERVED_EXTRA


def nick_problem(raw: Optional[str]) -> Optional[str]:
    """Почему ник не годится (``None`` — ник подходит).

    Возможные причины: ``empty``, ``short``, ``long``, ``chars``,
    ``reserved``.

    :param raw: предложенный ник.
    """
    value = normalize(raw)
    if not value:
        return "empty"
    if len(value) < config.NICK_MIN_LENGTH:
        return "short"
    if len(value) > config.NICK_MAX_LENGTH:
        return "long"
    if FORBIDDEN_CHARS.search(value):
        return "chars"
    if value[0] in ".+-!":
        # Иначе ник выглядел бы как команда или упоминание.
        return "chars"
    if not any(char.isalnum() for char in value):
        return "chars"
    if value.lower() in reserved_words():
        return "reserved"
    return None


def invalid_nick_text(problem: Optional[str]) -> str:
    """Текст ответа на неподходящий ник.

    :param problem: результат :func:`nick_problem`.
    """
    if problem == "reserved":
        return config.NICK_RESERVED_TEXT
    if problem == "empty":
        return config.NICK_EMPTY_TEXT
    return config.NICK_INVALID_TEXT.format(
        min=config.NICK_MIN_LENGTH, max=config.NICK_MAX_LENGTH
    )


def is_nick_command(text: Optional[str]) -> bool:
    """Это команда ника (нужно счётчикам активности).

    :param text: текст сообщения.
    """
    return parse_nick_command(text) is not None
