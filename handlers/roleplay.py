"""Ролевые команды: обычные и 18+ (NSFW), доступные всем участникам чата.

Модуль не знает про модерацию: у RP-команд свои имена, поэтому фильтр команд
модерации их не перехватывает. Логика такая:

    * :data:`NORMAL_RP_COMMANDS` и :data:`NSFW_RP_COMMANDS` — словари
      ``"команда": ("эмодзи", "действие")``;
    * :class:`RoleplayFilter` — разбирает текст и пускает дальше только
      известные RP-команды: с префиксом ``.``/``/``/``!`` — всегда, без
      префикса — только если команда стоит первым словом и у действия есть
      цель (реплай, ``@юзернейм`` или ID). Так «я обнял её» командой не
      становится, а «погладить @user» работает;
    * один хендлер отвечает за все команды и работает по реплаю,
      ``@юзернейму`` или ID цели; текст после цели уходит комментарием;
    * ``.рп`` (``/рп``, ``!рп`` и просто «рп») присылает список всех команд
      свёрнутой цитатой — за него отвечает :func:`handle_rp_list`;
    * NSFW-команды включаются настройкой чата ``nsfw_commands``.

Настройка 18+ команд (кнопка в меню настроек чата) живёт здесь же:
префикс ``callback_data`` — ``nsfw:``.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any, Final, Optional

from aiogram import Bot, F, Router
from aiogram.enums import ChatType, ParseMode
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import BaseFilter
from aiogram.types import CallbackQuery, Message

import config
from database import queries
from database.db import Database
from database.models import ChatInfo, UserProfile
from keyboards import inline
from services import (
    admin_tags,
    cooldown,
    permissions,
    personas,
    profile as profile_service,
    rp_commands,
    social,
)
from utils import actors, command_filter, error_handler, html_utils, telegram
from utils.dedup import EventDedup

logger = logging.getLogger(__name__)

router: Final[Router] = Router(name="roleplay")

GROUP_CHAT_TYPES: Final[set[str]] = {ChatType.GROUP, ChatType.SUPERGROUP}

NORMAL_RP_COMMANDS: dict[str, tuple[str, str]] = {
    "обнять": ("🤗", "обнял(а)"),
    "погладить": ("🥰", "погладил(а)"),
    "поцеловать": ("😘", "поцеловал(а)"),
    "пнуть": ("🦵", "пнул(а)"),
    "ударить": ("👊", "ударил(а)"),
    "укусить": ("😈", "укусил(а)"),
    "лизнуть": ("👅", "лизнул(а)"),
    "потыкать": ("👉", "потыкал(а)"),
    "шлёпнуть": ("🫲", "шлёпнул(а)"),
    "обидеть": ("😢", "обидел(а)"),
    "утешить": ("🫂", "утешил(а)"),
    "подмигнуть": ("😉", "подмигнул(а)"),
    "приласкать": ("💕", "приласкал(а)"),
    "толкнуть": ("😤", "толкнул(а)"),
    "щекотать": ("🤣", "пощекотал(а)"),
    "напугать": ("👻", "напугал(а)"),
    "накормить": ("🍰", "накормил(а)"),
    "напоить": ("🍵", "напоил(а)"),
    "спасти": ("🦸", "спас(ла)"),
    "защитить": ("🛡", "защитил(а)"),
    "похвалить": ("⭐", "похвалил(а)"),
    "поблагодарить": ("🙏", "поблагодарил(а)"),
    "извиниться": ("🥺", "извинился(ась) перед"),
    "подарить": ("🎁", "подарил(а) подарок"),
    "танцевать": ("💃", "танцует с"),
    "спеть": ("🎤", "спел(а) песню для"),
    "нарисовать": ("🎨", "нарисовал(а) портрет"),
    "сфоткать": ("📸", "сфоткал(а)"),
    "выпить": ("🍻", "выпил(а) с"),
    "покурить": ("🚬", "покурил(а) с"),
    "поспать": ("😴", "уснул(а) рядом с"),
    "разбудить": ("⏰", "разбудил(а)"),
    "связать": ("🪢", "связал(а)"),
    "развязать": ("✂️", "развязал(а)"),
    "арестовать": ("🚔", "арестовал(а)"),
    "освободить": ("🔓", "освободил(а)"),
    "кинуть": ("🤾", "кинул(а)"),
    "поймать": ("🫴", "поймал(а)"),
    "прижать": ("😏", "прижал(а) к стенке"),
    "оттолкнуть": ("🙅", "оттолкнул(а)"),
    "понюхать": ("👃", "понюхал(а)"),
    "плюнуть": ("💦", "плюнул(а) в"),
    "дать5": ("🖐", "дал(а) пять"),
    "бросить": ("🗑", "бросил(а)"),
    "усыновить": ("👶", "усыновил(а)"),
    "наказать": ("⚡", "наказал(а)"),
    "простить": ("💝", "простил(а)"),
    "ущипнуть": ("🤏", "ущипнул(а)"),
    # Нежность и забота
    "приобнять": ("🤍", "приобнял(а)"),
    "чмокнуть": ("😚", "чмокнул(а)"),
    "зацеловать": ("😘", "зацеловал(а)"),
    "приголубить": ("🫶", "приголубил(а)"),
    "пожалеть": ("🥺", "пожалел(а)"),
    "успокоить": ("🫂", "успокоил(а)"),
    "подбодрить": ("💪", "подбодрил(а)"),
    "убаюкать": ("🌙", "убаюкал(а)"),
    "согреть": ("🔥", "согрел(а)"),
    "укрыть": ("🧣", "укрыл(а) пледом"),
    # Романтика
    "любоваться": ("😍", "любуется"),
    "обожать": ("💖", "обожает"),
    "скучать": ("💭", "скучает по"),
    "флиртовать": ("😉", "флиртует с"),
    "признаться": ("💌", "признался(ась) в любви"),
    "пригласить": ("🌹", "пригласил(а) на свидание"),
    "поздравить": ("🎉", "поздравил(а)"),
    "проводить": ("🚶", "проводил(а) до дома"),
    # Забота и угощения
    "полечить": ("💊", "полечил(а)"),
    "перевязать": ("🩹", "перевязал(а)"),
    "угостить": ("🧁", "угостил(а)"),
    "кофе": ("☕", "сварил(а) кофе для"),
    "чай": ("🍵", "налил(а) чай для"),
    "торт": ("🎂", "испек(ла) торт для"),
    "ужин": ("🍝", "приготовил(а) ужин для"),
    # Игривые и дружеские
    "подколоть": ("😜", "подколол(а)"),
    "дразнить": ("😝", "дразнит"),
    "разыграть": ("🎩", "разыграл(а)"),
    "щелкнуть": ("👆", "щелкнул(а) по лбу"),
    "догнать": ("🏃", "догнал(а)"),
    "обогнать": ("⚡", "обогнал(а)"),
    "побороть": ("🤼", "поборол(а)"),
    "обыграть": ("🎮", "обыграл(а)"),
    "поиграть": ("🎲", "поиграл(а) с"),
    "спрятаться": ("🙈", "спрятался(ась) за"),
    "помахать": ("👋", "помахал(а)"),
    "пожать": ("🤝", "пожал(а) руку"),
    "поздороваться": ("🙋", "поздоровался(ась) с"),
    "попрощаться": ("👋", "попрощался(ась) с"),
    "шепнуть": ("🤫", "шепнул(а) на ушко"),
    "рассмешить": ("😂", "рассмешил(а)"),
    "сплясать": ("🕺", "сплясал(а) для"),
    "рассказать": ("📖", "рассказал(а) историю"),
    # Дружба и семейное
    "подружиться": ("🤝", "подружился(ась) с"),
    "помириться": ("🕊", "помирился(ась) с"),
    "удочерить": ("👧", "удочерил(а)"),
    "прочитать": ("📚", "прочитал(а) стих для"),
    "потанцевать": ("💃", "потанцевал(а) с"),
    "женить": ("💒", "женился/вышла замуж за"),
    "развестись": ("💔", "развёлся/развелась с"),
    "пощёчина": ("🖐", "дал(а) пощёчину"),
    "поняшиться": ("🥰", "поняшился(ась) с"),
}

NSFW_RP_COMMANDS: dict[str, tuple[str, str]] = {
    "трахнуть": ("🔞", "трахнул(а)"),
    "отсосать": ("🔞", "отсосал(а) у"),
    "вылизать": ("🔞", "вылизал(а)"),
    "кончить": ("🔞", "кончил(а) на"),
    "раздеть": ("🔞", "раздел(а)"),
    "связатьбдсм": ("🔞", "связал(а) в БДСМ"),
    "отшлёпать": ("🔞", "отшлёпал(а) по попке"),
    "засунуть": ("🔞", "засунул(а) пальцы в"),
    "оседлать": ("🔞", "оседлал(а)"),
    "придушить": ("🔞", "придушил(а) во время секса"),
    "отыметь": ("🔞", "отымел(а)"),
    "сосать": ("🔞", "сосёт у"),
    "дрочить": ("🔞", "дрочит на"),
    "фистинг": ("🔞", "сделал(а) фистинг"),
    "анал": ("🔞", "сделал(а) анал с"),
    "69": ("🔞", "сделал(а) 69 с"),
    "минет": ("🔞", "сделал(а) минет"),
    "куни": ("🔞", "сделал(а) куни"),
    "сквирт": ("🔞", "довёл(а) до сквирта"),
    "отпиздить": ("🤬", "отпиздил(а)"),
}

RP_COMMANDS: Final[dict[str, tuple[str, str]]] = {
    **NORMAL_RP_COMMANDS,
    **NSFW_RP_COMMANDS,
}

RP_ALIASES: Final[dict[str, str]] = {
    "пощечина": "пощёчина",
    "шлепнуть": "шлёпнуть",
    "отшлепать": "отшлёпать",
}

# Нежные РП между партнёрами понемногу растят «любовь» пары.
LOVE_ACTIONS: Final[frozenset[str]] = frozenset({
    "обнять", "поцеловать", "погладить", "приласкать", "чмокнуть", "зацеловать", "приголубить",
    "согреть", "укрыть", "любоваться", "обожать", "скучать", "флиртовать", "признаться",
    "приобнять", "прижать", "угостить", "поняшиться", "пригласить", "подарить",
})

NO_TARGET_TEXT: Final[str] = "А кого?~ 🤔"
UNKNOWN_TARGET_TEXT: Final[str] = "Не могу найти этого пользователя~ 🤔"
NSFW_DISABLED_TEXT: Final[str] = (
    "🔞 18+ команды отключены в этом чате~ Попроси владельца включить в настройках!"
)


@dataclass(slots=True)
class ParsedRoleplay:
    """Разобранная RP-команда."""

    name: str
    args: list[str]
    tail: str = ""
    prefixed: bool = False


def split_target_token(tail: str) -> tuple[str, str]:
    """Отделить первый токен (возможную цель) от остального текста.

    :param tail: текст после имени команды.
    :returns: пара ``(первый_токен, остаток)``; остаток — это комментарий.
    """
    text = (tail or "").strip()
    if not text:
        return "", ""
    head, rest = command_filter.split_head(text)
    return head, rest.strip()


def is_target_token(token: str) -> bool:
    """Похож ли токен на цель: ``@юзернейм`` или числовой ID."""
    candidate = (token or "").strip().lstrip("(").rstrip("),.!~")
    if not candidate:
        return False
    return candidate.startswith("@") or candidate.lstrip("-").isdigit()


def has_target(message: Message, tail: str) -> bool:
    """Есть ли у команды цель: реплай, ``@юзернейм`` или ID.

    Без префикса РП-команда срабатывает только когда цель видно сразу —
    иначе обычное слово вроде «кофе» превращалось бы в действие бота.
    """
    if telegram.real_reply(message) is not None:
        # «чай будешь?» реплаем — разговор. Комментарий пишут со второй строки.
        first_line = (getattr(message, "text", None) or "").strip().splitlines()[:1]
        if not first_line or len(first_line[0].split()) == 1:
            return True
    token, _ = split_target_token(tail)
    return is_target_token(token)


def parse_roleplay(
    text: Optional[str],
    *,
    allow_plain: bool = False,
) -> Optional[ParsedRoleplay]:
    """Разобрать текст сообщения в RP-команду.

    С префиксом (``.обнять``, ``/обнять``, ``!обнять``) команда работает
    всегда. Без префикса — только если это **первое слово** сообщения и
    ``allow_plain=True``; цель (реплай/``@``/ID) дополнительно проверяет
    фильтр. Так «я обнял её» командой не становится.

    :param text: текст сообщения (или подпись).
    :param allow_plain: разрешить распознавание без префикса.
    """
    raw = (text or "").strip()
    if not raw:
        return None
    prefixed = raw[0] in command_filter.COMMAND_PREFIXES
    if not prefixed and not allow_plain:
        return None
    command = command_filter.split_command(raw)
    if command is None:
        return None
    name, tail = command
    name = RP_ALIASES.get(name, name)
    if name not in RP_COMMANDS:
        return None
    return ParsedRoleplay(
        name=name,
        args=[part for part in tail.split() if part],
        tail=tail,
        prefixed=prefixed,
    )


class RoleplayFilter(BaseFilter):
    """Фильтр: сообщение является РП-командой (встроенной или своей).

    С префиксом (``.обнять``, ``/обнять``, ``!обнять``) команда ловится
    всегда. Без префикса — только если команда стоит **первым словом** и у
    действия есть цель: реплай, ``@юзернейм`` или ID (``погладить @user``).
    Одиночное слово в обычной речи («кофе», «наказать») командой не считается.
    Кроме встроенных команд распознаются свои команды владельца из реестра
    :data:`yamochan.services.rp_commands.rp_command_store`.
    """

    def __init__(self) -> None:
        """Создать фильтр (состав команд берётся на момент сообщения)."""

    async def __call__(self, message: Message) -> Any:
        """Разобрать текст и передать команду в хендлер."""
        parsed = parse_roleplay(message.text, allow_plain=True)
        if parsed is None:
            parsed = self._custom_command(message)
        if parsed is None:
            return False
        if not parsed.prefixed and not has_target(message, parsed.tail):
            return False
        return {"command": parsed}

    @staticmethod
    def _custom_command(message: Message) -> Optional[ParsedRoleplay]:
        """Разобрать свою (пользовательскую) РП-команду чата."""
        raw = (message.text or "").strip()
        if not raw:
            return None
        prefixed = raw[0] in command_filter.COMMAND_PREFIXES
        command = command_filter.split_command(raw)
        if command is None:
            return None
        name, tail = command
        chat_id = int(getattr(getattr(message, "chat", None), "id", 0) or 0)
        if not rp_commands.rp_command_store.has(chat_id, name):
            return None
        return ParsedRoleplay(
            name=name,
            args=[part for part in tail.split() if part],
            tail=tail,
            prefixed=prefixed,
        )


RP_LIST_DEDUP: Final[EventDedup] = EventDedup(config.RP_LIST_COOLDOWN_SECONDS)


def parse_rp_list_command(text: Optional[str]) -> bool:
    """Это просьба показать список РП-команд?

    Команда ловится с префиксом (``.рп``, ``/рп``, ``!рп``, ``.ролевые``) и
    без него, но без префикса — только если сообщение состоит ровно из
    команды. Иначе обычная фраза вроде «рп зачем это» вызывала бы список.

    :param text: текст или подпись сообщения.
    """
    raw = (text or "").strip()
    if not raw:
        return False
    prefixed = raw[0] in command_filter.COMMAND_PREFIXES
    parsed = command_filter.split_command(raw)
    if parsed is None:
        return False
    name, args = parsed
    if name not in config.RP_LIST_ALIASES:
        return False
    return prefixed or not args


class RpListFilter(BaseFilter):
    """Фильтр: сообщение просит список РП-команд (``.рп`` / «рп»)."""

    async def __call__(self, message: Message) -> bool:
        """Проверить текст или подпись сообщения."""
        return parse_rp_list_command(message.text or message.caption)


def rp_list_sections(
    chat_id: int,
    nsfw_enabled: bool,
) -> tuple[list[tuple[str, list[tuple[str, str, str]]]], str]:
    """Собрать секции списка РП-команд и примечание под цитатой.

    :param chat_id: идентификатор чата (для своих команд).
    :param nsfw_enabled: включены ли 18+ команды в чате.
    :returns: пара ``(секции, примечание)``; секция — ``(заголовок, команды)``,
        команда — тройка ``(эмодзи, имя, действие)``.
    """
    normal = [
        (emoji, name, action)
        for name, (emoji, action) in NORMAL_RP_COMMANDS.items()
    ]
    sections: list[tuple[str, list[tuple[str, str, str]]]] = [
        ("Обычные команды", normal)
    ]

    custom = rp_commands.rp_command_store.all_for(chat_id)
    own = [
        (str(item.get("emoji") or "🎭"), name, str(item.get("action") or ""))
        for name, item in sorted(custom.items())
        if not bool(item.get("nsfw"))
    ]
    if own:
        sections.append(("Свои команды чата", own))

    note = ""
    if nsfw_enabled:
        spicy = [
            (emoji, name, action)
            for name, (emoji, action) in NSFW_RP_COMMANDS.items()
        ]
        own_nsfw = [
            (str(item.get("emoji") or "🔞"), name, str(item.get("action") or ""))
            for name, item in sorted(custom.items())
            if bool(item.get("nsfw"))
        ]
        sections.append((f"🔞 18+ команды ({len(spicy) + len(own_nsfw)})", spicy + own_nsfw))
    else:
        note = profile_service.RP_LIST_NSFW_DISABLED_NOTE
    return sections, note


@router.message(RpListFilter())
async def handle_rp_list(message: Message, db: Database) -> None:
    """Показать все РП-команды свёрнутой цитатой.

    Команда доступна всем участникам: ``.рп``, ``/рп``, ``!рп`` и просто
    ``рп`` (одним словом). Список уходит в ``<blockquote expandable>`` —
    Telegram прячет его под «развернуть», чтобы чат не занимало простынёй.
    Повтор чаще раза в :data:`config.RP_LIST_COOLDOWN_SECONDS` секунд
    игнорируется: иначе один человек может залить чат списком.

    :param message: сообщение с командой.
    :param db: соединение с базой данных.
    """
    try:
        chat_id = message.chat.id
        author = message.from_user
        author_id = int(author.id) if author is not None else 0
        if not RP_LIST_DEDUP.mark("rp_list", chat_id, 0):
            logger.info("Список РП-команд в чате %s запрошен слишком часто.", chat_id)
            return
        settings = await queries.get_chat_settings(db, chat_id)
        sections, note = rp_list_sections(chat_id, bool(settings.get("nsfw_commands")))
        text = profile_service.build_rp_list_text(sections, note=note)
        try:
            await message.reply(text)
        except TelegramBadRequest as exc:
            if not html_utils.is_parse_error(exc):
                raise
            # Старый клиент/API мог не понять «expandable» — шлём тот же
            # список без цитаты, чтобы команда не падала с ошибкой.
            logger.warning("Telegram отклонил свёрнутую цитату РП-списка: %s", exc)
            fallback = text.replace("<blockquote expandable>\n", "").replace(
                "\n</blockquote>", ""
            )
            await message.reply(fallback)
        logger.info(
            "Список РП-команд показан в чате %s по запросу %s.", chat_id, author_id or "?"
        )
    except Exception as exc:
        error_handler.log_exception("РП-списке", exc)
        await error_handler.notify_user_softly(message)




def _user_name(user: Any) -> str:
    """Имя пользователя из Telegram (для отправителя)."""
    return getattr(user, "full_name", None) or getattr(user, "username", None) or str(user.id)


def _profile_name(profile: Optional[UserProfile], fallback: str) -> str:
    """Имя из сохранённого профиля или запасное."""
    if profile is not None and profile.display_name:
        return profile.display_name
    return fallback


def resolve_roleplay(
    chat_id: int,
    name: str,
    settings: dict[str, Any],
) -> Optional[tuple[str, str, bool]]:
    """Найти эмодзи и действие РП-команды (встроенной или своей).

    :param chat_id: идентификатор чата.
    :param name: имя команды без префикса.
    :param settings: настройки чата (для своих команд берётся реестр).
    :returns: ``(эмодзи, действие, nsfw)`` или ``None``, если команды нет.
    """
    if name in RP_COMMANDS:
        emoji, action = RP_COMMANDS[name]
        return (emoji, action, name in NSFW_RP_COMMANDS)
    custom = rp_commands.rp_command_store.get(chat_id, name)
    if custom is None:
        return None
    return (
        str(custom.get("emoji") or "🎭"),
        str(custom.get("action") or ""),
        bool(custom.get("nsfw")),
    )


def neutral_action(action: str) -> str:
    """Убрать родовые окончания из действия — для подписи «Админ …».

    Например ``"пнул(а)"`` → ``"пнул"``, ``"танцует с"`` → ``"танцует с"``.

    :param action: строка действия из таблицы РП-команд.
    """
    text = str(action or "")
    for suffix in ("(ась)", "(лась)", "(ла)", "(а)"):
        text = text.replace(suffix, "")
    return " ".join(text.split())


async def resolve_target(
    message: Message,
    command: ParsedRoleplay,
    db: Database,
) -> tuple[Optional[tuple[int, str]], str, Optional[str]]:
    """Определить цель команды и комментарий: реплай → ``@юзернейм`` → ID.

    Текст после цели — комментарий, он попадает в ответ бота::

        погладить @user мяу
        погладить @user
        мяу

    Если команда отправлена реплаем, комментарием считается весь текст после
    самой команды (``.погладить мяу`` реплаем → «мяу»).

    :param message: сообщение с командой.
    :param command: разобранная команда (важно: ``tail`` сохраняет переводы строк).
    :param db: соединение с базой данных.
    :returns: ``((user_id, имя), комментарий, None)`` или
        ``(None, "", текст_ошибки)``.
    """
    token, rest = split_target_token(command.tail)
    reply = telegram.real_reply(message)
    if reply is not None and not token.startswith("@"):
        # Автор сообщения, на которое ответили. У персоны канала есть ник из
        # «+ник» — показываем именно его, а не название канала.
        reply_actor = actors.resolve_actor(reply)
        if reply_actor is None:
            return None, "", UNKNOWN_TARGET_TEXT
        if reply_actor.is_anonymous:
            # У анонимного админа личности нет — только видимая подпись.
            return (0, reply_actor.name), command.tail, None
        if reply_actor.is_channel:
            name = await personas.actor_display_name(
                db, reply_actor, fallback=reply_actor.name
            )
            # ID 0: канал нельзя отметить ссылкой tg://user, имя будет жирным.
            return (0, name), command.tail, None
        reply_user = reply.from_user
        if reply_user is None or reply_user.is_bot:
            return None, "", UNKNOWN_TARGET_TEXT
        profile = await queries.get_user(db, reply_user.id)
        name = _profile_name(profile, _user_name(reply_user))
        comment = rest if is_target_token(token) else command.tail
        return (reply_user.id, name), comment, None

    if not token:
        return None, "", NO_TARGET_TEXT

    candidate = token.strip()
    if candidate.startswith("@"):
        profile = await queries.get_user_by_username(db, candidate)
        if profile is None:
            # Ник из «+ник» — единственная цель у персоны канала.
            profile = await queries.get_user_by_nick(db, candidate, message.chat.id)
        if profile is None:
            return None, "", UNKNOWN_TARGET_TEXT
        return (profile.user_id, profile.display_name), rest, None

    if candidate.lstrip("-").isdigit():
        profile = await queries.get_user(db, int(candidate))
        if profile is None:
            return None, "", UNKNOWN_TARGET_TEXT
        return (profile.user_id, profile.display_name), rest, None

    return None, "", NO_TARGET_TEXT


def normalize_comment(text: Optional[str]) -> str:
    """Собрать комментарий в одну строку и обрезать до разумной длины.

    :param text: текст после цели команды.
    """
    raw = " ".join((text or "").split())
    if len(raw) > config.RP_COMMENT_MAX_LENGTH:
        raw = raw[: config.RP_COMMENT_MAX_LENGTH].rstrip() + "…"
    return raw


def build_action_text(
    emoji: str,
    action: str,
    sender_id: int,
    sender_name: str,
    target_id: int,
    target_name: str,
    *,
    actor_label: Optional[str] = None,
    comment: Optional[str] = None,
) -> str:
    """Собрать HTML-строку действия со ссылками на обоих участников.

    :param actor_label: если задан, вместо ссылки на отправителя подставляется
        нейтральная подпись (например ``"Админ"``) — так админ не деанонимится.
    :param comment: комментарий автора (текст после цели) — экранируется.
    """
    sender_link = actor_label or profile_service.user_mention(sender_name, sender_id)
    target_link = (
        profile_service.user_mention(target_name, target_id)
        if target_id > 0
        else f"<b>{html_utils.h(target_name)}</b>"
    )
    base = f"{emoji} {sender_link} {action} {target_link}~"
    text = normalize_comment(comment)
    if not text:
        return base
    return f"{base}\n💬 {html_utils.h(text)}"


@router.message(F.chat.type.in_(GROUP_CHAT_TYPES), RoleplayFilter())
async def handle_roleplay(
    message: Message,
    command: ParsedRoleplay,
    db: Database,
    bot: Bot,
) -> None:
    """Выполнить РП-команду (встроенную или свою) — доступна всем участникам.

    Если автором команды является администратор чата, а настройка
    ``rp_hide_admins`` включена, бот пишет «Админ …» вместо имени автора —
    чтобы не деанонимизировать модерацию.

    :param message: сообщение с командой.
    :param command: разобранная команда (прокидывается фильтром).
    :param db: соединение с базой данных.
    :param bot: экземпляр бота (нужен, чтобы распознать админа).
    """
    try:
        chat_id = message.chat.id
        sender = message.from_user
        if getattr(message, "is_automatic_forward", None) is True:
            return  # пост привязанного канала — не команда
        actor = actors.resolve_actor(message)
        # Анонимен только пост от имени самого чата: у персоны канала (тгк)
        # есть видимая подпись, поэтому её действия подписываются ником.
        anonymous = actor is not None and actor.is_anonymous
        channel = None
        sender_chat = getattr(message, "sender_chat", None)
        if not anonymous and sender_chat is not None and sender_chat.id != chat_id:
            channel = sender_chat
        if sender is None or sender.is_bot:
            if not anonymous and channel is None:
                return

        settings = await queries.get_chat_settings(db, chat_id)
        if actor is not None and actor.has_identity:
            # Персона канала тоже должна попасть в базу: у неё есть ник и
            # статистика, а данных владельца аккаунта мы не сохраняем.
            await personas.ensure_actor_in_chat(db, chat_id, actor)
        resolved = resolve_roleplay(chat_id, command.name, settings)
        if resolved is None:
            return
        emoji, action, nsfw = resolved

        if nsfw and not settings.get("nsfw_commands"):
            await message.reply(NSFW_DISABLED_TEXT)
            return

        target, comment, error = await resolve_target(message, command, db)
        if target is None:
            await message.reply(error or UNKNOWN_TARGET_TEXT)
            return

        author = sender_chat or sender
        if cooldown.acquire(chat_id, author.id if author else 0):
            return

        sender_id = 0
        sender_name = ""
        actor_label: Optional[str] = None
        if anonymous:
            # Анонимный админ поста: имени нет по определению — только тег чата.
            actor_label = html_utils.h(await admin_tags.tag_for(db, chat_id))
        elif channel is not None:
            channel_name = await personas.actor_display_name(
                db, actor, fallback=channel.title or "канал"
            )
            actor_label = f"<b>{html_utils.h(channel_name)}</b>"
        elif sender is not None:
            sender_id = int(sender.id)
            await queries.ensure_user(db, sender.id, sender.username, sender.first_name)
            sender_profile = await queries.get_user(db, sender.id)
            sender_name = _profile_name(sender_profile, _user_name(sender))
            if bool(settings.get(config.RP_HIDE_ADMINS_KEY, True)):
                try:
                    if await permissions.is_hidden_actor(
                        bot, db, chat_id, sender.id, message
                    ):
                        actor_label = html_utils.h(
                            await admin_tags.tag_for(db, chat_id, sender.id)
                        )
                except Exception as exc:
                    logger.info("Не удалось проверить админа для РП-команды: %s", exc)
        if actor_label is not None:
            action = neutral_action(action)

        await message.answer(
            build_action_text(
                emoji,
                action,
                sender_id,
                sender_name,
                target[0],
                target[1],
                actor_label=actor_label,
                comment=comment,
            ),
            parse_mode=ParseMode.HTML,
        )
        if sender_id and target[0] and command.name in LOVE_ACTIONS and actor_label is None:
            try:
                couple = await social.couple_of(db, chat_id, sender_id)
                if couple is not None and social.partner_of(couple, sender_id) == target[0]:
                    await social.add_love(db, couple["id"], 1)
            except Exception as exc:
                logger.info("Не удалось начислить любовь за РП: %s", exc)
        logger.info(
            "РП-команда «.%s»: %s → %s в чате %s (скрыт автор: %s, комментарий: %s)",
            command.name,
            sender_id or "аноним",
            target[0],
            chat_id,
            "да" if actor_label else "нет",
            "да" if normalize_comment(comment) else "нет",
        )
    except Exception as exc:
        error_handler.log_exception(f"РП-команде «.{command.name}»", exc)
        await error_handler.notify_user_softly(message)


def _chat_id_from(raw: Optional[str]) -> int:
    """Разобрать идентификатор чата из ``callback_data``."""
    cleaned = (raw or "").strip()
    return int(cleaned) if cleaned.lstrip("-").isdigit() else 0


def nsfw_entries() -> list[tuple[str, str, str]]:
    """Список ``(команда, эмодзи, действие)`` для экрана «Список 18+ команд»."""
    return [
        (name, emoji, action)
        for name, (emoji, action) in sorted(NSFW_RP_COMMANDS.items())
    ]


async def _render(callback: CallbackQuery, text: str, markup=None) -> None:
    """Показать новый экран вместо текущего сообщения.

    Текст чинится :func:`yamochan.utils.html_utils.safe_html_text`, а показ
    экрана делает :func:`yamochan.utils.telegram.render_screen`.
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
                error_handler.log_exception("отправке экрана 18+ команд", exc)
        return
    try:
        await telegram.render_screen(message, text, markup)
    except Exception as exc:
        error_handler.log_exception("обновлении экрана 18+ команд", exc)


async def _owner_chat(
    callback: CallbackQuery,
    db: Database,
    bot: Bot,
    chat_id: int,
) -> Optional[ChatInfo]:
    """Проверить, что кнопку нажал владелец чата, и вернуть чат."""
    user = callback.from_user
    if user is None:
        return None
    chat = await queries.get_chat(db, chat_id)
    if chat is None:
        await callback.answer("Этот чат мне ещё не знаком~ 🌸", show_alert=True)
        return None
    if not await permissions.is_chat_owner_of(bot, db, chat, user.id):
        await callback.answer("Настройки видит только владелец чата~ 🌸", show_alert=True)
        return None
    return chat


async def _show_nsfw_menu(
    callback: CallbackQuery,
    db: Database,
    enabled: bool,
    note: Optional[str] = None,
) -> None:
    """Показать экран настройки 18+ команд."""
    await _render(
        callback,
        profile_service.build_nsfw_menu_text(enabled),
        inline.nsfw_keyboard(_chat_id_from((callback.data or "").split(":")[-1]), enabled),
    )
    await callback.answer(note or "")


@router.callback_query(F.data.startswith(inline.CB_NSFW))
async def on_nsfw_callbacks(callback: CallbackQuery, db: Database, bot: Bot) -> None:
    """Включить/выключить 18+ команды и показать их список.

    Поддерживаемые форматы ``callback_data``:

        * ``nsfw:menu:{chat_id}`` — открыть экран настройки;
        * ``nsfw:enable:{chat_id}`` / ``nsfw:disable:{chat_id}`` — переключить;
        * ``nsfw:list:{chat_id}`` — список всех 18+ команд.
    """
    try:
        parts = (callback.data or "").split(":")
        action = parts[1] if len(parts) > 1 else ""
        chat_id = _chat_id_from(parts[-1])
        chat = await _owner_chat(callback, db, bot, chat_id)
        if chat is None:
            return

        settings = await queries.get_chat_settings(db, chat_id)
        enabled = bool(settings.get("nsfw_commands"))

        if action == "list":
            await _render(
                callback,
                profile_service.build_nsfw_list_text(nsfw_entries()),
                inline.nsfw_list_keyboard(chat_id),
            )
            await callback.answer()
            return

        if action in {"enable", "disable"}:
            enabled = action == "enable"
            await queries.update_chat_setting(db, chat_id, "nsfw_commands", enabled)
            logger.info("18+ команды в чате %s: %s", chat_id, enabled)
            await _show_nsfw_menu(
                callback,
                db,
                enabled,
                "18+ команды включены ✅" if enabled else "18+ команды выключены ❌",
            )
            return

        await _show_nsfw_menu(callback, db, enabled)
    except Exception as exc:
        error_handler.log_exception("настройке 18+ команд", exc)
        await error_handler.notify_user_softly(callback)
