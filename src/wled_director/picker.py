"""Weighted picks, one syntax everywhere: a plain list means equal odds, a
map of name -> weight means weights, weight 0 removes an entry, a missing
weight means the default (50)."""
from __future__ import annotations

import random
from collections import deque
from collections.abc import Callable, Iterable, Mapping
from typing import Any

DEFAULT_WEIGHT = 50


def weights_of(options: Any) -> list[tuple[Any, float]]:
    """Normalise a list or map of options to [(option, weight)]."""
    if isinstance(options, Mapping):
        out = []
        for k, v in options.items():
            if isinstance(v, Mapping):
                w = v.get("weight", DEFAULT_WEIGHT)
            elif v is None:
                w = DEFAULT_WEIGHT
            else:
                w = v
            try:
                w = float(w)
            except (TypeError, ValueError):
                w = DEFAULT_WEIGHT
            out.append((k, w))
        return out
    if isinstance(options, (list, tuple)):
        return [(o, 1.0) for o in options]
    return [(options, 1.0)]


def _key(o: Any) -> Any:
    return tuple(o) if isinstance(o, list) else o


def weighted_choice(
    rng: random.Random,
    options: Any,
    exclude: Iterable = (),
    factor: Callable[[Any], float] | None = None,
) -> Any:
    """Pick one option. `exclude` drops options (falls back to all of them
    if that leaves nothing); `factor` scales each weight (cooldown, wildness)."""
    pairs = [(o, w) for o, w in weights_of(options) if w > 0]
    if not pairs:
        return None
    ex = {_key(e) for e in exclude}
    pool = [(o, w) for o, w in pairs if _key(o) not in ex] or pairs
    if factor is not None:
        scaled = [(o, w * max(0.0, factor(o))) for o, w in pool]
        if sum(w for _, w in scaled) > 0:
            pool = scaled
    total = sum(w for _, w in pool)
    r = rng.uniform(0, total)
    acc = 0.0
    for o, w in pool:
        acc += w
        if r <= acc:
            return o
    return pool[-1][0]


class Cooldown:
    """Recently played things get a weight penalty that fades over the next
    `length` picks, so favourites still come up most but never back-to-back.
    length 0 = off (plain weights)."""

    def __init__(self, length: int = 3):
        self.length = max(0, int(length))
        self.recent: deque = deque(maxlen=max(1, self.length))

    def note(self, item: Any) -> None:
        if self.length:
            self.recent.appendleft(item)

    def factor(self, item: Any) -> float:
        if not self.length:
            return 1.0
        for age, r in enumerate(self.recent):
            if r == item:
                # just played: x0.1, then recovering linearly
                return 0.1 + 0.9 * age / self.length
        return 1.0
