"""Быстрая самопроверка проекта YamoChan (без сети и без запуска бота).

Запуск::

    python check.py

Проверяет синтаксис, импорты, константы, чистую логику и сборку экранов —
то, что чаще всего ломается при правках. Возвращает ненулевой код при любой
ошибке, чтобы использовать в CI.
"""

from __future__ import annotations

import importlib
import re
import sys
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

try:  # консоль Windows (cp1251) не умеет печатать эмодзи — чиним вывод
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
except Exception:  # noqa: BLE001
    pass

FAILURES: list[str] = []
PASSED = 0


def check(name: str, condition: bool, detail: str = "") -> None:
    """Зафиксировать результат одной проверки."""
    global PASSED
    if condition:
        PASSED += 1
        print(f"✅ {name}")
    else:
        FAILURES.append(f"{name}: {detail}")
        print(f"❌ {name} — {detail}")


def _iter_sources():
    """Все исходники проекта, кроме кеша и виртуальных окружений."""
    skip = {"__pycache__", ".venv", "venv", ".git", "node_modules"}
    for path in ROOT.rglob("*.py"):
        if skip & set(path.parts):
            continue
        yield path


def check_syntax() -> None:
    """Проверить, что все файлы компилируются."""
    ok = True
    for path in _iter_sources():
        rel = path.relative_to(ROOT)
        try:
            compile(path.read_text(encoding="utf-8"), str(path), "exec")
        except Exception as exc:  # noqa: BLE001
            ok = False
            check(f"синтаксис {rel}", False, f"{type(exc).__name__}: {exc}")
    check("синтаксис всех .py", ok)


def check_config() -> None:
    """Проверить ключевые константы конфигурации."""
    import config

    parts = str(config.BOT_VERSION).split(".")
    check(
        "версия в формате X.Y.Z",
        len(parts) == 3 and all(part.isdigit() for part in parts),
        config.BOT_VERSION,
    )
    check(
        "JOIN_DEDUP_TTL <= 10с", config.JOIN_DEDUP_TTL <= 10, str(config.JOIN_DEDUP_TTL)
    )
    check(
        "MSK_OFFSET_HOURS == 3",
        config.MSK_OFFSET_HOURS == 3,
        str(config.MSK_OFFSET_HOURS),
    )

    defaults = config.DEFAULT_CHAT_SETTINGS
    required = (
        "quiet_hours_enabled",
        "quiet_hours_start",
        "quiet_hours_end",
        "quiet_hours_days",
        "quiet_hours_message_text",
        "quiet_hours_open_message_text",
        "quiet_hours_active",
        "custom_rp_commands",
        "rp_hide_admins",
        "chat_locked",
        config.ANTISPAM_ENABLED_KEY,
    )
    missing = [key for key in required if key not in defaults]
    check("новые ключи в DEFAULT_CHAT_SETTINGS", not missing, ", ".join(missing))


def check_quiet_hours_logic() -> None:
    """Проверить парсер времени и окно «тихого времени»."""
    from services import quiet_hours as qh

    check("parse_hhmm('23:00')", qh.parse_hhmm("23:00") == (23, 0))
    check("parse_hhmm('8:5')", qh.parse_hhmm("8:5") == (8, 5))
    check("parse_hhmm('2300')", qh.parse_hhmm("2300") == (23, 0))
    check("parse_hhmm('мусор')", qh.parse_hhmm("мусор") is None)
    check("format_hhmm('8:5')", qh.format_hhmm("8:5") == "08:05")

    all_days = list(range(7))
    check(
        "окно 23:00->08:00 (внутри)",
        qh.is_within_window(
            "23:00", "08:00", all_days, moment=datetime(2024, 1, 1, 2, 0)
        )
        is True,
    )
    check(
        "окно 23:00->08:00 (вне)",
        qh.is_within_window(
            "23:00", "08:00", all_days, moment=datetime(2024, 1, 1, 12, 0)
        )
        is False,
    )
    check(
        "окно 09:00->18:00 (внутри)",
        qh.is_within_window(
            "09:00", "18:00", all_days, moment=datetime(2024, 1, 1, 12, 0)
        )
        is True,
    )
    check(
        "дни недели учитываются",
        qh.is_within_window(
            "09:00", "18:00", [0], moment=datetime(2024, 1, 2, 12, 0)
        )
        is False,
    )


def check_rp_logic() -> None:
    """Проверить антидеанон админов и нормализацию действия."""
    import config
    from handlers import roleplay as rp

    check("neutral_action('пнул(а)')", rp.neutral_action("пнул(а)") == "пнул")
    check(
        "neutral_action('извинился(ась) перед')",
        rp.neutral_action("извинился(ась) перед") == "извинился перед",
    )
    admin_line = rp.build_action_text(
        "🦵", "пнул", 1, "Вася", 2, "Петя", actor_label="Админ"
    )
    check(
        "антидеанон: имя админа не раскрывается",
        "Вася" not in admin_line and "Админ" in admin_line,
        admin_line,
    )
    normal_line = rp.build_action_text("🦵", "пнул(а)", 1, "Вася", 2, "Петя")
    check("обычная строка содержит автора", "Вася" in normal_line, normal_line)

    check("команда .погладить на месте", "погладить" in rp.NORMAL_RP_COMMANDS)
    check("roleplay: _user_name на месте", callable(getattr(rp, "_user_name", None)))
    check("roleplay: сборка списка РП на месте", callable(getattr(rp, "rp_list_sections", None)))
    names = list(rp.NORMAL_RP_COMMANDS) + list(rp.NSFW_RP_COMMANDS)
    reserved = (
        set(config.MODERATION_COMMANDS)
        | set(config.CALL_COMMANDS)
        | set(config.ADMIN_COMMANDS)
        | set(config.RP_LIST_ALIASES)
        | {
            config.COMMAND_SYNC,
            config.COMMAND_DIAGNOSTICS,
            config.COMMAND_ME_INFO,
            config.COMMAND_RULES,
            config.COMMAND_GREETING,
            "rules",
            "greeting",
        }
    )
    check(
        "РП-команды: имена уникальны",
        len(names) == len(set(names)),
        f"{len(names)} записей, {len(set(names))} уникальных",
    )
    check(
        "РП-команды не конфликтуют с остальными командами",
        not (set(names) & reserved),
        ", ".join(sorted(set(names) & reserved)),
    )
    check(
        "у всех РП-команд есть эмодзи и действие",
        all(emoji and action for emoji, action in rp.RP_COMMANDS.values()),
    )
    check(
        "обычных РП-команд больше 90",
        len(rp.NORMAL_RP_COMMANDS) >= 90,
        str(len(rp.NORMAL_RP_COMMANDS)),
    )


def check_time_words() -> None:
    """Проверить сроки, записанные словами: «час», «день», «полчаса»."""
    from services import time_parser

    cases = {
        "час": 3600,
        "часа": 3600,
        "часов": 3600,
        "день": 86400,
        "дня": 86400,
        "сутки": 86400,
        "неделя": 86400 * 7,
        "полчаса": 1800,
        "минута": 60,
        "2часа": 7200,
        "2 часа": 7200,
    }
    for token, expected in cases.items():
        check(
            f"срок словом {token!r}",
            time_parser.parse_time_token(token) == expected,
            str(time_parser.parse_time_token(token)),
        )
    check(
        "срок словом 'м' не считается (одна буква)",
        time_parser.parse_time_token("м") is None,
    )
    check(
        "extract_duration(['час', 'флуд'])",
        time_parser.extract_duration(["час", "флуд"]) == (3600, True, ["флуд"]),
        str(time_parser.extract_duration(["час", "флуд"])),
    )
    check(
        "extract_duration(['2', 'часа', 'флуд'])",
        time_parser.extract_duration(["2", "часа", "флуд"]) == (7200, True, ["флуд"]),
        str(time_parser.extract_duration(["2", "часа", "флуд"])),
    )
    check(
        "extract_duration(['3', 'дня'])",
        time_parser.extract_duration(["3", "дня"]) == (3 * 86400, True, []),
        str(time_parser.extract_duration(["3", "дня"])),
    )
    check(
        "extract_duration(['флуд']) — срока нет",
        time_parser.extract_duration(["флуд"]) == (None, False, ["флуд"]),
    )


def check_command_parsing() -> None:
    """Проверить разбор команд и команду ``.рп``."""
    import config
    from handlers import roleplay as rp
    from services import profile as profile_service, richtext
    from utils import command_filter

    # Мусор из знаков — не команда (раньше бот отвечал «Команды «...» не знаю~»).
    for garbage in ("...", "..", "!!!", "////", "---", "/////", "?"):
        check(
            f"split_command({garbage!r}) — не команда",
            command_filter.split_command(garbage) is None,
        )
    check(
        "is_command_message('...') == False",
        not command_filter.is_command_message("..."),
    )
    check(
        "split_command('.бан') без изменений",
        command_filter.split_command(".бан") == ("бан", ""),
    )
    check(
        "split_command('рп') — команда",
        command_filter.split_command("рп") == ("рп", ""),
    )
    check(
        "is_command_message('рп') == True",
        command_filter.is_command_message("рп"),
    )
    check(
        "длинное имя команды отбрасывается",
        command_filter.split_command("." + "a" * (config.MAX_COMMAND_NAME_LENGTH + 5))
        is None,
    )

    cases = {
        ".рп": True,
        "/рп": True,
        "!рп": True,
        "рп": True,
        "ролевые": True,
        ".ролевые": True,
        ".рп всё": True,
        "рп кто-то": False,
        "привет": False,
        "рп.": False,
    }
    for text, expected in cases.items():
        check(
            f"рп: {text!r}",
            rp.parse_rp_list_command(text) is expected,
        )

    # РП без префикса: только первым словом и только с целью.
    plain = rp.parse_roleplay("обнять @user", allow_plain=True)
    check(
        "РП без префикса: 'обнять @user' распознан",
        plain is not None and not plain.prefixed,
    )
    check(
        "РП без префикса: 'я обнял её' — не команда",
        rp.parse_roleplay("я обнял её", allow_plain=True) is None,
    )
    check(
        "РП: по умолчанию нужен префикс",
        rp.parse_roleplay("обнять @user") is None,
    )
    check(
        "РП с префиксом работает",
        rp.parse_roleplay(".обнять @user") is not None,
    )
    multiline = rp.parse_roleplay("погладить @user\nмяу", allow_plain=True)
    check(
        "РП: комментарий следующей строкой",
        multiline is not None and multiline.tail == "@user\nмяу",
        "" if multiline is None else repr(multiline.tail),
    )
    check("цель: '@user'", rp.is_target_token("@user"))
    check("цель: '123456'", rp.is_target_token("123456"))
    check("цель: 'мяу' — не цель", not rp.is_target_token("мяу"))
    check(
        "split_target_token('@user мяу')",
        rp.split_target_token("@user мяу") == ("@user", "мяу"),
    )
    check(
        "normalize_comment схлопывает строки",
        rp.normalize_comment("  мяу \n\n мяу2 ") == "мяу мяу2",
    )
    check(
        "normalize_comment обрезает длинное",
        len(rp.normalize_comment("я" * 500)) <= config.RP_COMMENT_MAX_LENGTH + 1,
        str(len(rp.normalize_comment("я" * 500))),
    )
    commented = rp.build_action_text(
        "🤗", "обнял(а)", 1, "Вася", 2, "Петя", comment="<b>мяу</b>"
    )
    check(
        "РП: комментарий добавлен и экранирован",
        "💬" in commented and "&lt;b&gt;мяу" in commented,
        commented,
    )

    # -чат / +чат
    from handlers import moderation as mod

    check("-чат закрывает чат", mod.parse_chat_lock("-чат") is True)
    check("+чат открывает чат", mod.parse_chat_lock("+чат") is False)
    check("-chat тоже работает", mod.parse_chat_lock("-chat") is True)
    check("слово 'чат' — не команда", mod.parse_chat_lock("чат") is None)
    check("'-чатик' — не команда", mod.parse_chat_lock("-чатик") is None)
    check("'-' без слова — не команда", mod.parse_chat_lock("-") is None)

    sections, note = rp.rp_list_sections(-100500, False)
    text = profile_service.build_rp_list_text(sections, note=note)
    check(
        "список РП: свёрнутая цитата",
        "<blockquote expandable>" in text and "</blockquote>" in text,
        text[:120],
    )
    check(
        "список РП: влезает в лимит",
        richtext.utf16_length(text) <= config.RP_LIST_TEXT_LIMIT,
        str(richtext.utf16_length(text)),
    )
    missing = [
        name for name in rp.NORMAL_RP_COMMANDS if f".{name}" not in text
    ]
    check("список РП: все обычные команды на месте", not missing, ", ".join(missing))
    check(
        "список РП: 18+ скрыты, если выключены",
        note == profile_service.RP_LIST_NSFW_DISABLED_NOTE
        and all(f".{name}" not in text for name in rp.NSFW_RP_COMMANDS),
    )

    spicy, spicy_note = rp.rp_list_sections(-100500, True)
    spicy_text = profile_service.build_rp_list_text(spicy, note=spicy_note)
    check(
        "список РП: 18+ показаны, если включены",
        all(f".{name}" in spicy_text for name in rp.NSFW_RP_COMMANDS)
        and not spicy_note,
    )
    check(
        "список РП с 18+: влезает в лимит",
        richtext.utf16_length(spicy_text) <= config.RP_LIST_TEXT_LIMIT,
        str(richtext.utf16_length(spicy_text)),
    )


def check_antispam() -> None:
    """Проверить, что антиспам выключен по умолчанию и не банит по кругу."""
    import asyncio

    import config
    from services import antiraid

    check(
        "антиспам по умолчанию выключен",
        not antiraid.antispam_enabled(dict(config.DEFAULT_CHAT_SETTINGS)),
    )
    check(
        "антиспам: мут в допустимых границах",
        antiraid.antispam_mute_seconds({"antispam_mute_seconds": 1})
        == config.ANTISPAM_MUTE_MIN_SECONDS,
    )

    enabled = {
        "antispam_enabled": True,
        "spam_msg_threshold": 3,
        "spam_msg_timeframe": 10,
    }
    manager = antiraid.AntiRaidManager()

    async def scenario() -> list[bool]:
        """Прогнать три сообщения подряд и ещё одно после срабатывания."""
        results = [await manager.register_message(-100500, 42, enabled) for _ in range(4)]
        manager2 = antiraid.AntiRaidManager()
        off = dict(config.DEFAULT_CHAT_SETTINGS)
        results.extend(
            [await manager2.register_message(-100500, 42, off) for _ in range(3)]
        )
        return results

    results = asyncio.run(scenario())
    check(
        "антиспам: срабатывает на пороге",
        results[:4] == [False, False, True, False],
        str(results[:4]),
    )
    check(
        "антиспам: с выключенной настройкой молчит",
        not any(results[4:]),
        str(results[4:]),
    )


def check_service_cleanup() -> None:
    """Убедиться, что очередь служебных сообщений не рвёт цикл."""
    path = ROOT / "services" / "service_cleanup.py"
    text = path.read_text(encoding="utf-8")
    idx = text.find("queue.extendleft(reversed(batch))")
    ok = idx != -1 and "continue" in text[idx : idx + 80]
    check("service_cleanup: continue после extendleft", ok)


def check_screens() -> None:
    """Собрать ключевые тексты и клавиатуры на фиктивных данных."""
    import config
    from database.models import ChatInfo
    from keyboards import inline
    from services import admin as admin_service
    from services import profile as profile_service

    chat = ChatInfo(chat_id=-100500, title="Тестовый чат")
    settings = dict(config.DEFAULT_CHAT_SETTINGS)
    member = type("Member", (), {"id": 42, "full_name": "Тестовый"})()

    builders = {
        "settings_keyboard": lambda: inline.settings_keyboard(
            chat.chat_id, settings
        ),
        "quiet_hours_keyboard": lambda: inline.quiet_hours_keyboard(
            chat.chat_id, settings
        ),
        "quiet_days_keyboard": lambda: inline.quiet_days_keyboard(
            chat.chat_id, settings
        ),
        "rp_custom_keyboard": lambda: inline.rp_custom_keyboard(chat.chat_id, []),
        "greeting_keyboard": lambda: inline.greeting_keyboard(
            chat.chat_id, settings
        ),
        "build_settings_text": lambda: profile_service.build_settings_text(
            chat, settings
        ),
        "build_quiet_hours_menu_text": lambda: (
            profile_service.build_quiet_hours_menu_text(chat, settings)
        ),
        "build_join_profile_summary": lambda: (
            profile_service.build_join_profile_summary(
                None, None, member, fallback_name="Тестовый"
            )
        ),
        "build_resync_chats_text": lambda: admin_service.build_resync_chats_text(3, 2, 1),
    }
    for name, factory in builders.items():
        try:
            result = factory()
            check(name, bool(result), "вернулось пусто")
        except Exception as exc:  # noqa: BLE001
            check(name, False, f"{type(exc).__name__}: {exc}")


def check_duel_engine() -> None:
    """Проверить движок дуэли: шансы, бусты и завершение боя."""
    from services import duel as engine

    check(
        "дуэль: базовый шанс попасть 40%",
        abs(engine.hit_chance(engine.Fighter(1), engine.Fighter(2)) - 0.40) < 1e-9,
    )
    check(
        "дуэль: прицел +15 %, броня −30 %",
        abs(
            engine.hit_chance(
                engine.Fighter(1, {engine.SIGHT}), engine.Fighter(2, {engine.ARMOR})
            )
            - 0.25
        )
        < 1e-9,
    )
    rigged_hit = type("RiggedHit", (), {"random": lambda self: 0.0})()
    rigged_miss = type("RiggedMiss", (), {"random": lambda self: 0.99})()
    duel = engine.Duel(engine.Fighter(1), engine.Fighter(2), 1)
    events = engine.shoot(duel, rigged_hit)
    check(
        "дуэль: попадание завершает бой",
        duel.finished and duel.winner == 1,
        str(events),
    )
    duel = engine.Duel(engine.Fighter(1), engine.Fighter(2, {engine.MEDKIT}), 1)
    events = engine.shoot(duel, rigged_hit)
    check(
        "дуэль: аптечка спасает один раз",
        not duel.finished and events[0][0] == "medkit" and duel.turn == 2,
        str(events),
    )
    duel = engine.Duel(engine.Fighter(1), engine.Fighter(2, {engine.UNO}), 1)
    check("дуэль: UNO забирает ход", engine.play_uno(duel, 2) and duel.turn == 2)
    duel = engine.Duel(engine.Fighter(1), engine.Fighter(2), 1, shots=engine.MAX_SHOTS - 1)
    events = engine.shoot(duel, rigged_miss)
    check(
        "дуэль: на лимите выстрелов — ничья",
        duel.finished and duel.winner is None and events[-1][0] == "draw",
        str(events),
    )
    duel = engine.Duel(engine.Fighter(1, {engine.SIGHT}), engine.Fighter(2), 1, finished=True)
    check("дуэль: прицел списывается после боя", "sight" in engine.used_boosts(duel, 1))


def check_shop_and_pets() -> None:
    """Проверить магазин (цены, поиск) и питомцев (опыт, выкуп, бой)."""
    import random as _random

    from services import items, pets

    for item in items.COLLECTIBLES:
        price, low, high = item.base, 10 ** 9, 0
        for day in range(1, 366):
            price = items._step(item, day, price)
            low, high = min(low, price), max(high, price)
        check(
            f"магазин: цена «{item.title}» в границах",
            low >= items.MIN_PRICE and high <= item.base * items.MAX_FACTOR,
            f"{low}..{high}",
        )
    check(
        "магазин: поиск по номеру и названию",
        items.find("5")[1] is items.COLLECTIBLES[4] and items.find("броня")[0] == "boost",
    )
    check(
        "магазин: выкуп дешевле покупки",
        pets.sell_value(pets.SPECIES[1], 0) < pets.SPECIES[1].price,
    )
    check("питомцы: опыт дорожает с уровнем", pets.xp_needed(2) > pets.xp_needed(1))
    check("питомцы: прокачка дорожает", pets.train_cost(5) > pets.train_cost(1))
    check(
        "питомцы: опыт повышает уровень",
        pets.grant_xp(1, 0, 50) == (2, 0, 1),
        str(pets.grant_xp(1, 0, 50)),
    )
    check(
        "питомцы: выше максимума не поднять",
        pets.grant_xp(pets.MAX_LEVEL, 0, 10 ** 6)[0] == pets.MAX_LEVEL,
    )
    stats = pets.stats_of(pets.SPECIES[1], 1)
    winner, log = pets.simulate(stats, stats, _random.Random(7), ("А", "Б"))
    check("питомцы: бой даёт победителя и журнал", winner in (0, 1) and bool(log))
    check("питомцы: имя чистится от разметки", "<" not in pets.clean_name("<b>Кот</b>"))


def check_relationships() -> None:
    """Проверить ступени отношений и очистку тега админа."""
    from services import admin_tags, social

    check(
        "отношения: уровни любви",
        social.love_level(0) == "🌱 Знакомство" and social.love_level(200) == "💞 Родство душ",
    )
    check(
        "отношения: стадии союза",
        social.stage({"married": 0, "engaged": 0}) == "💞 вместе"
        and social.stage({"married": 0, "engaged": 1}) == "💎 помолвлены"
        and social.stage({"married": 1, "engaged": 0}) == "💍 в браке",
    )
    tag = admin_tags.clean("@Котик https://t.me/x")
    check(
        "тег админа: ссылки и пинги вырезаются",
        tag.startswith("Котик") and "@" not in tag and "http" not in tag,
        tag,
    )
    check("тег админа: длина ограничена", len(admin_tags.clean("я" * 100)) == admin_tags.TAG_LIMIT)


def check_imports() -> None:
    """Импортировать все ключевые модули (ловит ошибки связей)."""
    modules = (
        "config",
        "database.db",
        "database.models",
        "database.queries",
        "services.time_parser",
        "services.profile",
        "services.levels",
        "services.achievements",
        "services.social",
        "services.quiet_hours",
        "services.rp_commands",
        "services.service_cleanup",
        "services.permissions",
        "services.personas",
        "services.punishment",
        "services.call",
        "services.admin",
        "services.complaints",
        "services.antiraid",
        "services.join_queue",
        "services.richtext",
        "services.duel",
        "services.items",
        "services.pets",
        "services.admin_tags",
        "keyboards.inline",
        "handlers.events",
        "handlers.social",
        "handlers.games",
        "handlers.mafia",
        "handlers.roleplay",
        "handlers.rp_custom",
        "handlers.quiet_hours",
        "handlers.callbacks",
        "handlers.rules",
        "handlers.self_info",
        "handlers.call",
        "handlers.moderation",
        "handlers.nickname",
        "handlers.shop",
        "handlers.pets",
        "handlers.admin_panel",
        "handlers.complaints",
        "handlers.antiraid",
        "handlers.diagnostics",
        "handlers.faq",
        "handlers.start",
        "utils.command_filter",
        "utils.actors",
        "utils.nicknames",
        "utils.telegram",
        "utils.lock",
        "utils.dedup",
        "utils.faq_texts",
        "bot",
    )
    for name in modules:
        try:
            importlib.import_module(name)
            check(f"импорт {name}", True)
        except Exception as exc:  # noqa: BLE001
            check(f"импорт {name}", False, f"{type(exc).__name__}: {exc}")


def check_call_logic() -> None:
    """Проверить Call-режим: распознавание команд, батчи и шапку вызова."""
    import config
    from database import queries
    from handlers import call as call_handler
    from services import call as call_service, profile as profile_service

    def parsed(text: str):
        """Разобрать текст команды вызова (или ``None``)."""
        return call_handler.parse_call(text)

    check("parse_call('.калл ...')", getattr(parsed(".калл всем"), "text", None) == "всем")
    check("parse_call('.калл')", getattr(parsed(".калл"), "text", None) == "")
    check("parse_call('!call привет')", getattr(parsed("!call привет"), "text", None) == "привет")
    check("parse_call('/калл@YamoChanBot')", parsed("/калл@YamoChanBot") is not None)
    check("parse_call('.кал') — опечатка", parsed(".кал") is not None)
    check("parse_call('.кол') — опечатка", parsed(".кол") is not None)
    check("parse_call('привет') — не команда", parsed("привет") is None)

    link = '<a href="tg://user?id=1">Участник</a>'
    batches = call_service.split_batches([link] * 120)
    check("split_batches: несколько пачек", len(batches) >= 3, str(len(batches)))
    check(
        "split_batches: каждая пачка в лимите Telegram",
        all(
            sum(sum(2 if ord(ch) > 0xFFFF else 1 for ch in item) + 1 for item in batch)
            <= config.CALL_MESSAGE_LIMIT
            for batch in batches
        ),
    )
    check("split_batches: пустой список", call_service.split_batches([]) == [])

    header = profile_service.build_call_header_text("Вася", 424242)
    check("шапка вызова содержит упоминание автора", "tg://user?id=424242" in header)
    check(
        "настройки Call: ключ call_enabled в дефолтах",
        "call_enabled" in config.DEFAULT_CHAT_SETTINGS,
    )
    check(
        "настройки Call: есть миграция старого ключа call_mode",
        "call_mode" in queries.ALIASED_SETTING_KEYS.values(),
    )


def check_privacy() -> None:
    """Проверить, что Telegram-ID не попадает в тексты бота."""
    import config
    from database.models import ChatUser, Complaint, UserProfile
    from services import complaints as complaints_service
    from services import profile as profile_service, richtext

    user_id = 424242
    member = type(
        "Member",
        (),
        {"id": user_id, "full_name": "Тестовый", "first_name": "Тестовый"},
    )()
    profile = UserProfile(user_id=user_id, first_name="Тестовый")
    chat_user = ChatUser(chat_id=-100500, user_id=user_id)
    complaint = Complaint(id=1, user_id=user_id, reason="other", description="Тест")
    texts = {
        "профиль": profile_service.build_profile_text(profile, {}, [], {}, 0),
        "инфо": profile_service.build_user_info_text(profile, chat_user, [], "Тестовый"),
        "сводка входа": profile_service.build_join_profile_summary(
            profile, chat_user, member
        ),
        "рейд": profile_service.build_raid_confirmed_text([(user_id, "Тестовый", None)]),
        "карточка жалобы": complaints_service.build_card_text(complaint),
        "уведомление о жалобе": complaints_service.build_owner_notification_text(
            complaint, 0, [], {}
        ),
    }
    for name, text in texts.items():
        # Ссылки tg://user?id=… — это упоминание, а не показ ID: их не считаем.
        visible = re.sub(r"tg://user\?id=\d+", "tg://user?id=…", text)
        check(f"Telegram-ID вырезан: {name}", str(user_id) not in visible, text)
    check("пустое имя → «Участник»", profile_service.public_name(None) == "Участник")
    check(
        "плейсхолдер {id} вырезан из приветствия",
        richtext.placeholder_values(member)[config.ID_PLACEHOLDER] == "",
    )
    neutral_header = profile_service.build_call_header_text("Вася", user_id, neutral=True)
    check(
        "антидеанон: шапка вызова не раскрывает админа",
        "Вася" not in neutral_header and "Админ" in neutral_header and str(user_id) not in neutral_header,
        neutral_header,
    )
    hidden_info = profile_service.build_user_info_text(
        profile, chat_user, [], "Тестовый", "secret_login", hide_username=True
    )
    check(
        "антидеанон: .инфо скрывает @username админа",
        "secret_login" not in hidden_info and "скрыт" in hidden_info,
        hidden_info,
    )
    admin_self = profile_service.build_self_info_text(
        profile, chat_user, {}, [], "Тестовый", "secret_login", is_admin=True
    )
    check(
        "антидеанон: .яинфо скрывает имя и @username админа",
        "Тестовый" not in admin_self
        and "secret_login" not in admin_self
        and str(user_id) not in admin_self
        and "АДМИН" in admin_self
        and "Репутация" in admin_self,
        admin_self,
    )
    self_card = profile_service.build_self_info_text(
        profile, chat_user, {}, [], "Тестовый", "login"
    )
    check(
        ".яинфо: обычный профиль содержит имя и статистику",
        "Тестовый" in self_card
        and "Репутация" in self_card
        and str(user_id) not in self_card,
        self_card,
    )

    nick_profile = UserProfile(user_id=user_id, first_name="Тестовый", nick="Мила")
    nick_card = profile_service.build_user_info_text(
        nick_profile, chat_user, [], "Тестовый", "secret_login"
    )
    check(
        "ник: .инфо показывает ник и скрывает @username",
        "Мила" in nick_card and "secret_login" not in nick_card,
        nick_card,
    )
    nick_self = profile_service.build_self_info_text(
        nick_profile, chat_user, {}, [], "Тестовый", "secret_login"
    )
    check(
        "ник: .яинфо показывает ник и скрывает @username",
        "Мила" in nick_self
        and "secret_login" not in nick_self
        and str(user_id) not in nick_self,
        nick_self,
    )
    nick_prof = profile_service.build_profile_text(nick_profile, {}, [], {}, 0)
    check(
        "ник: карточка профиля показывает ник",
        "Мила" in nick_prof and str(user_id) not in nick_prof,
        nick_prof,
    )


def check_nicknames() -> None:
    """Проверить команду ника: разбор, проверку и подстановку в профиль."""
    from database.models import UserProfile
    from services import personas
    from utils import actors as actors_module, command_filter, nicknames

    set_action = nicknames.ACTION_SET
    clear_action = nicknames.ACTION_CLEAR
    show_action = nicknames.ACTION_SHOW

    check(
        "+ник Мила распознан",
        nicknames.parse_nick_command("+ник Мила") == (set_action, "Мила"),
    )
    check(
        ".ник Мила распознан (точка)",
        nicknames.parse_nick_command(".ник Мила") == (set_action, "Мила"),
    )
    check(
        "/ник Мила распознан (слэш)",
        nicknames.parse_nick_command("/ник Мила") == (set_action, "Мила"),
    )
    check(
        "!ник Мила распознан",
        nicknames.parse_nick_command("!ник Мила") == (set_action, "Мила"),
    )
    check(
        ".ник без аргумента — показать",
        nicknames.parse_nick_command(".ник") == (show_action, ""),
    )
    check(
        "/ник без аргумента — показать",
        nicknames.parse_nick_command("/ник") == (show_action, ""),
    )
    check(
        "+ник без аргумента — показать",
        nicknames.parse_nick_command("+ник") == (show_action, ""),
    )
    check("-ник — сброс", nicknames.parse_nick_command("-ник") == (clear_action, ""))
    check(
        ".ник сброс — сброс",
        nicknames.parse_nick_command(".ник сброс") == (clear_action, ""),
    )
    check(
        "/ник удалить — сброс",
        nicknames.parse_nick_command("/ник удалить") == (clear_action, ""),
    )
    check(
        "ник из двух слов",
        nicknames.parse_nick_command("+ник  Мила  Ким ") == (set_action, "Мила Ким"),
    )
    check("+чат — не ник", nicknames.parse_nick_command("+чат") is None)
    check("+реп — не ник", nicknames.parse_nick_command("+реп") is None)
    check("одинокий «+» — не ник", nicknames.parse_nick_command("+") is None)
    check("«ник» без префикса — не команда", nicknames.parse_nick_command("ник") is None)

    check("ник: обычный подходит", nicknames.nick_problem("Мила") is None)
    check("ник: короткий", nicknames.nick_problem("Я") == "short")
    check("ник: длинный", nicknames.nick_problem("я" * 50) == "long")
    check("ник: разметка запрещена", nicknames.nick_problem("<b>Мила") == "chars")
    check("ник: команда занята", nicknames.nick_problem("бан") == "reserved")
    check("+ник — команда для счётчика", command_filter.is_command_message("+ник Мила"))
    check("-ник — тоже команда", command_filter.is_command_message("-ник"))

    check(
        "профиль: ник важнее имени",
        UserProfile(user_id=1, first_name="Вася", nick="Мила").display_name == "Мила",
    )
    check(
        "профиль: без ника — имя",
        UserProfile(user_id=1, first_name="Вася").display_name == "Вася",
    )
    check("профиль: has_nick", UserProfile(user_id=1, nick="Мила").has_nick)
    check(
        "юзернейм скрыт при нике",
        personas.visible_username(UserProfile(user_id=1, nick="Мила"), "vasya") is None,
    )
    check(
        "юзернейм виден без ника",
        personas.visible_username(UserProfile(user_id=1), "vasya") == "vasya",
    )

    chat = SimpleNamespace(id=-100500, title="Чат", type="supergroup")
    channel = SimpleNamespace(id=-100777, title="Тгк", type="channel", username=None)
    person = SimpleNamespace(id=42, first_name="Вася", username="vasya", is_bot=False)

    channel_actor = actors_module.resolve_actor(
        SimpleNamespace(chat=chat, sender_chat=channel, from_user=None)
    )
    check(
        "канал: автор — персона канала",
        channel_actor is not None
        and channel_actor.is_channel
        and channel_actor.actor_id == -100777
        and channel_actor.name == "Тгк",
        str(channel_actor),
    )
    user_actor = actors_module.resolve_actor(
        SimpleNamespace(chat=chat, sender_chat=None, from_user=person)
    )
    check(
        "пользователь: автор — человек",
        user_actor is not None and user_actor.is_user and user_actor.actor_id == 42,
        str(user_actor),
    )
    anon_actor = actors_module.resolve_actor(
        SimpleNamespace(
            chat=chat,
            sender_chat=SimpleNamespace(id=-100500, type="supergroup"),
            from_user=None,
        )
    )
    check(
        "анонимный админ — без личности",
        anon_actor is not None
        and anon_actor.is_anonymous
        and not anon_actor.has_identity,
        str(anon_actor),
    )
    bot_actor = actors_module.resolve_actor(
        SimpleNamespace(
            chat=chat,
            sender_chat=None,
            from_user=SimpleNamespace(id=7, is_bot=True),
        )
    )
    check("бот — не автор", bot_actor is None)


def check_instruction() -> None:
    """Проверить разделы инструкции и её клавиатуры."""
    from keyboards import inline
    from services import richtext
    from utils import faq_texts

    ids = faq_texts.section_ids()
    check("инструкция: разделов много", len(ids) >= 12, str(len(ids)))
    check("инструкция: id уникальны", len(ids) == len(set(ids)))
    missing = [key for key in ids if key not in faq_texts.FAQ_TEXTS]
    check("инструкция: у всех разделов есть текст", not missing, ", ".join(missing))
    empty = [key for key, text in faq_texts.FAQ_TEXTS.items() if len(text.strip()) < 80]
    check("инструкция: тексты не пустые", not empty, ", ".join(empty))
    long_sections = [
        key
        for key in ids
        if richtext.utf16_length(faq_texts.build_section_text(key)) > 4000
    ]
    check(
        "инструкция: разделы в лимите Telegram",
        not long_sections,
        ", ".join(long_sections),
    )
    check("инструкция: главный экран не пуст", bool(faq_texts.build_main_text()))
    check(
        "инструкция: неизвестный раздел пустой",
        faq_texts.build_section_text("нет-такого") == "",
    )

    buttons = [
        button for row in inline.faq_main_keyboard().inline_keyboard for button in row
    ]
    callbacks = {button.callback_data for button in buttons}
    missing_buttons = [
        key for key in ids if f"{inline.CB_FAQ}section:{key}" not in callbacks
    ]
    check(
        "инструкция: все разделы в кнопках",
        not missing_buttons,
        ", ".join(missing_buttons),
    )
    check(
        "инструкция: кнопки подписаны",
        all(button.text and button.text.strip() for button in buttons),
    )
    check(
        "инструкция: подписи в лимите",
        all(
            inline.utf16_length(button.text) <= inline.MAX_BUTTON_LENGTH
            for button in buttons
        ),
    )

    active_buttons = [
        button
        for row in inline.faq_section_keyboard(ids[0]).inline_keyboard
        for button in row
    ]
    marked = [
        button
        for button in active_buttons
        if button.text.startswith(inline.FAQ_ACTIVE_MARK)
    ]
    check("инструкция: активный раздел помечен", len(marked) == 1, str(len(marked)))
    check(
        "инструкция: экран раздела не теряет кнопки",
        len(active_buttons) == len(buttons),
        f"{len(active_buttons)} против {len(buttons)}",
    )
    admin_mentions = [
        key
        for key, text in faq_texts.FAQ_TEXTS.items()
        if "/adm" in text.lower() or "админ-панел" in text.lower()
    ]
    check("инструкция: без админ-панели", not admin_mentions, ", ".join(admin_mentions))


def check_rp_target_names() -> None:
    """Проверить, что цель РП-команды подписывается ником, а не названием.

    Регресс: реплай на сообщение персоны канала раньше подписывался названием
    канала, даже если у персоны был ник из «+ник».
    """
    import asyncio
    import tempfile

    from database import queries
    from database.db import Database
    from handlers import roleplay as rp

    async def scenario() -> dict[str, object]:
        """Прогнать сценарии целей на временной базе."""
        path = Path(tempfile.gettempdir()) / "yamochan_check_targets.db"
        try:
            path.unlink()
        except FileNotFoundError:
            pass
        db = Database(path)
        await db.connect()
        await db.init_schema()
        result: dict[str, object] = {}
        try:
            await queries.ensure_chat(db, -100500, "Чат")
            chat = SimpleNamespace(id=-100500, type="supergroup", title="Чат")
            channel = SimpleNamespace(
                id=-100777, type="channel", title="Тгк", username=None
            )
            author = SimpleNamespace(
                id=42, first_name="Вася", username="vasya", is_bot=False
            )

            # Персона канала с ником.
            await queries.ensure_user(db, -100777, None, "Тгк")
            await queries.set_user_nick(db, -100777, "Мила")
            channel_reply = SimpleNamespace(
                chat=chat, sender_chat=channel, from_user=None, author_signature=None
            )
            message = SimpleNamespace(
                chat=chat,
                sender_chat=None,
                from_user=author,
                text=".обнять",
                reply_to_message=channel_reply,
            )
            command = rp.ParsedRoleplay(name="обнять", args=[], tail="")
            target, _, _ = await rp.resolve_target(message, command, db)
            result["channel_nick"] = target[1] if target else None

            # Пользователь с ником.
            await queries.ensure_user(db, 43, "petya", "Петя")
            await queries.set_user_nick(db, 43, "Лиса")
            user_reply = SimpleNamespace(
                chat=chat,
                sender_chat=None,
                from_user=SimpleNamespace(
                    id=43, first_name="Петя", username="petya", is_bot=False
                ),
                author_signature=None,
            )
            message.reply_to_message = user_reply
            target, _, _ = await rp.resolve_target(message, command, db)
            result["user_nick"] = target[1] if target else None
            result["user_id"] = target[0] if target else None

            # Персона канала без ника — название канала.
            await queries.set_user_nick(db, -100777, "")
            message.reply_to_message = channel_reply
            target, _, _ = await rp.resolve_target(message, command, db)
            result["channel_title"] = target[1] if target else None

            # Анонимный админ — только видимая подпись.
            anon_reply = SimpleNamespace(
                chat=chat,
                sender_chat=SimpleNamespace(id=-100500, type="supergroup"),
                from_user=None,
                author_signature="Тайна",
            )
            message.reply_to_message = anon_reply
            target, _, _ = await rp.resolve_target(message, command, db)
            result["anonymous"] = target[1] if target else None

            # Обращение по нику канала.
            await queries.set_user_nick(db, -100777, "Мила")
            message.reply_to_message = None
            nick_command = rp.ParsedRoleplay(name="обнять", args=["@Мила"], tail="@Мила")
            target, _, _ = await rp.resolve_target(message, nick_command, db)
            result["by_nick"] = target[1] if target else None
        finally:
            await db.close()
        return result

    try:
        data = asyncio.run(scenario())
    except Exception as exc:  # noqa: BLE001
        check("РП: цель с ником", False, f"{type(exc).__name__}: {exc}")
        return
    check("РП: цель-канал с ником", data.get("channel_nick") == "Мила", str(data))
    check("РП: цель-человек с ником", data.get("user_nick") == "Лиса", str(data))
    check("РП: цель-человек по id", data.get("user_id") == 43, str(data))
    check(
        "РП: канал без ника — название",
        data.get("channel_title") == "Тгк",
        str(data),
    )
    check("РП: аноним — подпись", data.get("anonymous") == "Тайна", str(data))
    check("РП: цель по @нику канала", data.get("by_nick") == "Мила", str(data))


def check_slash_commands() -> None:
    """Проверить, что команды понимают `.`, `/` и `!` (а не только точку)."""
    from handlers import call as call_handler
    from handlers import moderation as mod
    from handlers import roleplay as rp
    from handlers import rules as rules_ui
    from handlers import social as social_ui
    from utils import command_filter

    check("слэш: /статус", command_filter.split_command("/статус") == ("статус", ""))
    check("слэш: /профиль", command_filter.split_command("/профиль") == ("профиль", ""))
    check(
        "слэш: /бан 1д",
        mod.parse_command("/бан 1д") == mod.ParsedCommand(name="бан", args=["1д"]),
    )
    check("слэш: /калл", getattr(call_handler.parse_call("/калл"), "text", None) == "")
    check("слэш: /обнять @user", rp.parse_roleplay("/обнять @user") is not None)
    check("слэш: /рп", rp.parse_rp_list_command("/рп"))
    check("слэш: /правила", rules_ui.parse_info_command("/правила") == "rules")
    check("слэш: /яинфо", command_filter.split_command("/яинфо") == ("яинфо", ""))

    fake = SimpleNamespace(text="/статус")
    parsed = social_ui.command("статус")(fake)
    check(
        "слэш: фильтр команды статуса",
        isinstance(parsed, dict) and parsed.get("name") == "статус",
        str(parsed),
    )

    check("закрыть: .закрыть", mod.parse_chat_lock(".закрыть") is True)
    check("закрыть: /закрыть", mod.parse_chat_lock("/закрыть") is True)
    check("закрыть: !закрыть", mod.parse_chat_lock("!закрыть") is True)
    check("закрыть: «закрыть» без префикса — не команда", mod.parse_chat_lock("закрыть") is None)
    check("закрыть: -чат по-прежнему работает", mod.parse_chat_lock("-чат") is True)
    check("открыть: +чат по-прежнему работает", mod.parse_chat_lock("+чат") is False)

    vote = social_ui.parse_rep_vote
    check("реп: «+»", vote("+") == 1)
    check("реп: +реп", vote("+реп") == 1)
    check("реп: -реп", vote("-реп") == -1)
    check("реп: .реп", vote(".реп") == 1)
    check("реп: /реп", vote("/реп") == 1)
    check("реп: !реп", vote("!реп") == 1)
    check("реп: .реп минус", vote(".реп минус") == -1)
    check("реп: .реп -", vote(".реп -") == -1)
    check("реп: .реп плюс", vote(".реп плюс") == 1)
    check("реп: обычный текст — не голос", vote("привет") is None)
    check("реп: «реп» без префикса — не команда", vote("реп") is None)


def check_farm_supercoin() -> None:
    """Проверить шанс и бонус супермонетки на ферме."""
    import config
    from services import social as social_service

    check(
        "супермонетка: шанс 10%",
        abs(config.FARM_SUPERCOIN_CHANCE - 0.10) < 1e-9,
        str(config.FARM_SUPERCOIN_CHANCE),
    )
    check(
        "супермонетка: бонус 100",
        config.FARM_SUPERCOIN_BONUS == 100,
        str(config.FARM_SUPERCOIN_BONUS),
    )
    bonus = social_service.supercoin_bonus
    check("супермонетка: 0.0 выпадает", bonus(0.0) == 100, str(bonus(0.0)))
    check("супермонетка: 0.0999 выпадает", bonus(0.0999) == 100, str(bonus(0.0999)))
    check("супермонетка: 0.1 не выпадает", bonus(0.1) == 0, str(bonus(0.1)))
    check("супермонетка: 0.5 не выпадает", bonus(0.5) == 0, str(bonus(0.5)))
    check("супермонетка: мусор не падает", bonus("мусор") == 0)
    check(
        "супермонетка: текст с бонусом",
        "100" in config.FARM_SUPERCOIN_TEXT.format(bonus=100),
        config.FARM_SUPERCOIN_TEXT,
    )


def check_status_card() -> None:
    """Проверить карточку статуса: тексты, кнопки и проверку автора."""
    from handlers import social as social_ui
    from keyboards import inline
    from services import profile as profile_service

    empty = profile_service.build_status_card_text({})
    check(
        "статус: пустая карточка",
        "не задан" in empty and ".статус" in empty,
        empty,
    )
    filled = profile_service.build_status_card_text(
        {"status_emoji": "😸", "status_text": "мур"}
    )
    check(
        "статус: карточка со статусом",
        "мур" in filled and "Изменить" in filled,
        filled,
    )
    no_buttons = profile_service.build_status_card_text(
        {"status_text": "мур"}, with_buttons=False
    )
    check(
        "статус: карточка канала без кнопок",
        "кнопк" not in no_buttons and "сброс" in no_buttons,
        no_buttons,
    )
    check(
        "статус: подсказка ввода",
        "статус" in profile_service.build_status_prompt_text().lower(),
    )
    check(
        "статус: подтверждение сохранения",
        "мур" in profile_service.build_status_saved_text({"status_text": "мур"}),
    )
    check(
        "статус: текст очистки",
        "очищен" in profile_service.build_status_cleared_text(),
    )

    check("статус: разбор «😸 мур»", social_ui.parse_status("😸 мур") == ("😸", "мур"))
    check("статус: разбор без эмодзи", social_ui.parse_status("мур") == ("", "мур"))
    check("статус: пустой ввод", social_ui.parse_status("") == ("", ""))

    keyboard = inline.status_keyboard(42, True)
    callbacks = {
        button.callback_data
        for row in keyboard.inline_keyboard
        for button in row
    }
    check(
        "статус: кнопки несут id автора",
        {"stat:edit:42", "stat:del:42", "stat:close:42"} <= callbacks,
        str(sorted(callbacks)),
    )
    empty_callbacks = {
        button.callback_data
        for row in inline.status_keyboard(42, False).inline_keyboard
        for button in row
    }
    check(
        "статус: без статуса нет «Удалить»",
        "stat:del:42" not in empty_callbacks,
        str(sorted(empty_callbacks)),
    )
    prompt_callbacks = {
        button.callback_data
        for row in inline.status_prompt_keyboard(42).inline_keyboard
        for button in row
    }
    check(
        "статус: в подсказке только отмена",
        prompt_callbacks == {"stat:cancel:42"},
        str(sorted(prompt_callbacks)),
    )

    owner = SimpleNamespace(from_user=SimpleNamespace(id=42), data="stat:del:42")
    stranger = SimpleNamespace(from_user=SimpleNamespace(id=7), data="stat:del:42")
    anonymous = SimpleNamespace(from_user=None, data="stat:del:42")
    check("статус: автор может нажать", social_ui._is_status_owner(owner, 42))
    check("статус: чужой не может нажать", not social_ui._is_status_owner(stranger, 42))
    check("статус: без автора не может", not social_ui._is_status_owner(anonymous, 42))


def check_settings_roundtrip() -> None:
    """Проверить запись настроек: ключи не теряются, старые имена читаются."""
    import asyncio
    import json
    import tempfile

    import config
    from database import queries
    from database.db import Database

    async def scenario() -> tuple[bool, bool, bool]:
        """Прогнать сценарий на временной базе."""
        path = Path(tempfile.gettempdir()) / "yamochan_check_settings.db"
        try:
            path.unlink()
        except FileNotFoundError:
            pass
        db = Database(path)
        await db.connect()
        await db.init_schema()
        try:
            await queries.ensure_chat(db, -100777, "Проверочный чат", 3)
            await queries.update_chat_setting(db, -100777, "call_enabled", True)
            after = await queries.get_chat_settings(db, -100777)
            chat = await queries.get_chat(db, -100777)
            allowed = (
                set(config.DEFAULT_CHAT_SETTINGS)
                | set(queries.ALIASED_SETTING_KEYS)
                | set(queries.ALIASED_SETTING_KEYS.values())
            )
            clean = set(chat.settings or {}) <= allowed
            await db.execute(
                "UPDATE chats SET settings = ? WHERE chat_id = ?",
                (json.dumps({"call_mode": True, "call_enabled": False}), -100777),
            )
            legacy = await queries.get_chat_settings(db, -100777)
            return (
                bool(after.get("call_enabled")),
                clean,
                bool(legacy.get("call_enabled")),
            )
        finally:
            await db.close()

    try:
        enabled, clean, legacy = asyncio.run(scenario())
    except Exception as exc:  # noqa: BLE001
        check("настройки: запись/чтение", False, f"{type(exc).__name__}: {exc}")
        return
    check("настройки: call_enabled сохраняется", enabled)
    check("настройки: служебные ключи не пишутся в JSON чата", clean)
    check("настройки: старый ключ call_mode читается как включённый", legacy)


def main() -> int:
    """Прогнать все проверки и вернуть код возврата."""
    print("🔎 Самопроверка YamoChan\n")
    deps_ok = True
    try:
        import aiogram  # noqa: F401
    except Exception:  # noqa: BLE001
        deps_ok = False
        print(
            "⚠️ Не нашла aiogram. Установи зависимости: "
            "pip install -r requirements.txt\n"
            "Будут выполнены только проверки синтаксиса и файлов.\n"
        )

    check_syntax()
    check_service_cleanup()
    if deps_ok:
        check_config()
        check_quiet_hours_logic()
        check_rp_logic()
        check_time_words()
        check_command_parsing()
        check_antispam()
        check_screens()
        check_call_logic()
        check_privacy()
        check_nicknames()
        check_rp_target_names()
        check_slash_commands()
        check_farm_supercoin()
        check_status_card()
        check_instruction()
        check_settings_roundtrip()
        check_duel_engine()
        check_shop_and_pets()
        check_relationships()
        check_imports()

    print()
    if FAILURES:
        print(f"❌ Провалено проверок: {len(FAILURES)}")
        for item in FAILURES:
            print(f"   • {item}")
        return 1
    print(f"✅ Все проверки пройдены (успешных: {PASSED}).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
