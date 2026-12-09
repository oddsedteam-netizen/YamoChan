"""Кулдаун команд (3 секунды) и приоритет наказаний. Состояние в памяти."""

from __future__ import annotations

import time
from typing import Final

import config

FUN: Final[int] = 0
PRIORITY: Final[dict[str, int]] = {
    config.COMMAND_WARN: 1,
    config.COMMAND_UNWARN: 1,
    config.COMMAND_MUTE: 2,
    config.COMMAND_UNMUTE: 2,
    config.COMMAND_KICK: 3,
    config.COMMAND_BAN: 4,
    config.COMMAND_UNBAN: 4,
}

_actors: dict[tuple[int, int], tuple[float, int]] = {}
_targets: dict[tuple[int, int], tuple[float, int]] = {}


def acquire(chat_id: int, actor_id: int, priority: int = FUN, target_id: int | None = None) -> float:
    """Занять слот команды.

    * один автор — не чаще раза в COMMAND_COOLDOWN_SECONDS (но модерацию
      не блокирует его же предыдущая развлекательная команда);
    * одну цель в то же окно можно наказать повторно только командой выше
      по приоритету (бан перебивает мут, мут бан — нет).

    :returns: 0, если можно выполнять, иначе сколько секунд подождать.
    """
    now = time.monotonic()
    window = config.COMMAND_COOLDOWN_SECONDS
    actor = _actors.get((chat_id, actor_id))
    if actor and now - actor[0] < window and not (actor[1] == FUN and priority > FUN):
        return window - (now - actor[0])
    if target_id is not None:
        target = _targets.get((chat_id, target_id))
        if target and now - target[0] < window and priority <= target[1]:
            return window - (now - target[0])
        _targets[(chat_id, target_id)] = (now, priority)
    _actors[(chat_id, actor_id)] = (now, priority)
    for store in (_actors, _targets):
        if len(store) > 5000:
            for key in [k for k, v in store.items() if now - v[0] >= window]:
                del store[key]
    return 0.0


def reset() -> None:
    _actors.clear()
    _targets.clear()
