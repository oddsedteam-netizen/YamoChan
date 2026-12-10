"""Пошаговая дуэль на выстрелах. Чистая логика без Telegram и базы.

Базовый шанс попасть — 40 %, попадание убивает. Бусты:

* ``armor``  — Броня: +30 % к промаху соперника, срабатывает один раз
  (на первом же выстреле по владельцу);
* ``sight``  — Прицел: +15 % к шансу попасть, действует всю дуэль;
* ``medkit`` — Аптечка: один раз не даёт убить владельца;
* ``uno``    — UNO: меняет ход местами — стреляет владелец, а не соперник;
* ``second`` — Второй шанс: после промаха шанс выстрелить ещё раз.

Буст считается потраченным, когда он сработал (Прицел — когда дуэль
состоялась), так что неиспользованные остаются в рюкзаке.
"""

from __future__ import annotations

import random
from dataclasses import dataclass, field
from typing import Final, Optional

ARMOR: Final[str] = "armor"
SIGHT: Final[str] = "sight"
MEDKIT: Final[str] = "medkit"
UNO: Final[str] = "uno"
SECOND: Final[str] = "second"

BASE_HIT: Final[float] = 0.40
SIGHT_BONUS: Final[float] = 0.15
ARMOR_PENALTY: Final[float] = 0.30
SECOND_CHANCE: Final[float] = 0.40
MIN_HIT: Final[float] = 0.05
MAX_HIT: Final[float] = 0.95
MAX_SHOTS: Final[int] = 14


@dataclass
class Fighter:
    uid: int
    boosts: set[str] = field(default_factory=set)
    spent: set[str] = field(default_factory=set)

    def has(self, boost: str) -> bool:
        return boost in self.boosts and boost not in self.spent


@dataclass
class Duel:
    a: Fighter
    b: Fighter
    turn: int
    shots: int = 0
    finished: bool = False
    winner: Optional[int] = None
    version: int = 0

    def fighter(self, uid: int) -> Fighter:
        return self.a if self.a.uid == uid else self.b

    def opponent(self, uid: int) -> Fighter:
        return self.b if self.a.uid == uid else self.a


def start(a: Fighter, b: Fighter, rng: random.Random) -> Duel:
    """Новая дуэль: кто стреляет первым, решает жребий."""
    return Duel(a=a, b=b, turn=rng.choice((a.uid, b.uid)))


def hit_chance(shooter: Fighter, target: Fighter) -> float:
    """Шанс попасть без побочных эффектов (для показа и тестов)."""
    chance = BASE_HIT + (SIGHT_BONUS if shooter.has(SIGHT) else 0.0)
    if target.has(ARMOR):
        chance -= ARMOR_PENALTY
    return min(MAX_HIT, max(MIN_HIT, chance))


def shoot(duel: Duel, rng: random.Random) -> list[tuple]:
    """Выстрел игрока, чей сейчас ход. Возвращает события для показа.

    События: ``("armor", uid)``, ``("miss", s, t)``, ``("hit", s, t)``,
    ``("medkit", s, t)``, ``("again", s)``, ``("draw",)``.
    """
    events: list[tuple] = []
    if duel.finished:
        return events
    shooter = duel.fighter(duel.turn)
    target = duel.opponent(duel.turn)
    while True:
        duel.shots += 1
        chance = hit_chance(shooter, target)
        if target.has(ARMOR):
            target.spent.add(ARMOR)
            events.append(("armor", target.uid))
        if rng.random() < chance:
            if target.has(MEDKIT):
                target.spent.add(MEDKIT)
                events.append(("medkit", shooter.uid, target.uid))
            else:
                events.append(("hit", shooter.uid, target.uid))
                duel.finished = True
                duel.winner = shooter.uid
                break
        else:
            events.append(("miss", shooter.uid, target.uid))
            if (
                shooter.has(SECOND)
                and duel.shots < MAX_SHOTS
                and rng.random() < SECOND_CHANCE
            ):
                shooter.spent.add(SECOND)
                events.append(("again", shooter.uid))
                continue
        break
    if not duel.finished:
        if duel.shots >= MAX_SHOTS:
            duel.finished = True
            events.append(("draw",))
        else:
            duel.turn = target.uid
    duel.version += 1
    return events


def play_uno(duel: Duel, uid: int) -> bool:
    """UNO: ход переходит к тому, кто ждал. Возвращает, получилось ли."""
    fighter = duel.fighter(uid)
    if duel.finished or duel.turn == uid or not fighter.has(UNO):
        return False
    fighter.spent.add(UNO)
    duel.turn = uid
    duel.version += 1
    return True


def used_boosts(duel: Duel, uid: int) -> set[str]:
    """Что списать из рюкзака игрока после дуэли."""
    fighter = duel.fighter(uid)
    used = set(fighter.spent)
    if duel.finished and fighter.has(SIGHT):
        used.add(SIGHT)
    return used
