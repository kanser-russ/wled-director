"""Read-only views of loaded config.

The loaded config is frozen once: maps become FrozenDict and lists become
tuples. Any accidental write raises straight away instead of quietly
changing the next scene. merge() and resolve() build new structures and
reuse untouched parts, which is safe because nothing writes to them.
"""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any


class FrozenDict(dict):
    """A dict that refuses writes. Subclasses dict so json/yaml dumping and
    isinstance(x, dict) checks keep working."""

    __slots__ = ()

    def _readonly(self, *a, **k):
        raise TypeError("config is read-only (loaded config is frozen)")

    __setitem__ = __delitem__ = _readonly
    clear = pop = popitem = setdefault = update = _readonly

    def __repr__(self) -> str:
        return f"FrozenDict({dict.__repr__(self)})"

    def __reduce__(self):
        return (FrozenDict, (dict(self),))


def freeze(value: Any) -> Any:
    if isinstance(value, FrozenDict):
        return value
    if isinstance(value, Mapping):
        return FrozenDict((k, freeze(v)) for k, v in value.items())
    if isinstance(value, (list, tuple)):
        return tuple(freeze(v) for v in value)
    return value


def thaw(value: Any) -> Any:
    """Plain, mutable copy (dicts and lists) for output."""
    if isinstance(value, Mapping):
        return {k: thaw(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [thaw(v) for v in value]
    return value
