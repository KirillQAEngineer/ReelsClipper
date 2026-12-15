"""Выбор вариантов спинтакса при подготовке Reel (#132).

Выбор случайный, но без повтора прошлого варианта той же группы на том же аккаунте.
Выбранное запоминается по клипу: повторная подготовка того же Reel даёт тот же текст.
"""

from __future__ import annotations

import random
from collections.abc import Sequence
from typing import Protocol

from reelsclipper.core.template import SpinChooser


class SpinStore(Protocol):
    def spin_get(self, job_id: str, clip: int, field: str, key: str) -> int | None: ...

    def spin_last(self, account_key: str, field: str, key: str) -> int | None: ...

    def spin_put(
        self, job_id: str, clip: int, field: str, key: str, account_key: str, idx: int
    ) -> None: ...


def pick_index(n: int, last: int | None, rng: random.Random) -> int:
    """Случайный индекс из ``n``, не равный ``last`` (если вариантов больше одного)."""
    candidates = [i for i in range(n) if i != last] or list(range(n))
    return rng.choice(candidates)


def clip_chooser(
    store: SpinStore | None,
    account_key: str,
    job_id: str,
    clip: int,
    field: str,
    rng: random.Random | None = None,
    readonly: bool = False,
) -> SpinChooser:
    """Выбор для одного клипа; без хранилища выбор стабильно зависит от задачи и клипа."""

    def choose(key: str, options: Sequence[str]) -> int:
        n = len(options)
        if store is None:
            seeded = random.Random(f"{job_id}:{clip}:{field}:{key}")
            return pick_index(n, None, seeded)
        memo = store.spin_get(job_id, clip, field, key)
        if memo is not None and memo < n:
            return memo
        idx = pick_index(n, store.spin_last(account_key, field, key), rng or random.Random())
        if not readonly:  # предпросмотр ничего не фиксирует
            store.spin_put(job_id, clip, field, key, account_key, idx)
        return idx

    return choose


def sample_choosers(count: int, rng: random.Random | None = None) -> list[SpinChooser]:
    """Независимые выборы для предпросмотра формулы: без памяти, разные между собой."""
    rng = rng or random.Random()
    chosen: dict[str, list[int]] = {}

    def make() -> SpinChooser:
        def choose(key: str, options: Sequence[str]) -> int:
            used = chosen.setdefault(key, [])
            idx = pick_index(len(options), used[-1] if used else None, rng)
            used.append(idx)
            return idx

        return choose

    return [make() for _ in range(count)]
