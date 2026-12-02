"""One recursive merge for every layer.

    merge(base, over) -> new value; neither input is changed.

Rules (from the design):
  - maps merge key by key, recursing into nested maps
  - plain values replace
  - `seg` merges by segment name when both sides name their segments (n),
    otherwise by position; a one-entry `seg` override applies to every
    segment (today's i % len loop)
  - `col` merges slot by slot: col: [red] changes only the first colour
  - ~ (null) removes a key; !replace swaps a value whole
  - tags are merged as objects and resolved last. A map laid over a tag
    (e.g. a zone override on a !copy segment) becomes a Layered tag that
    resolves the tag first and then merges the map onto it.
"""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from .tags import Replace, Tag


class Layered(Tag):
    """A tag with more layers merged on top, resolved in order."""

    yaml_tag = "!layered"
    random = False

    def __init__(self, base: Any, over: Any, key: str | None = None):
        self.arg = (base, over)
        self.base = base
        self.over = over
        self.key = key

    def resolve(self, ctx) -> Any:
        base = ctx.resolve_value(self.base)
        over = ctx.resolve_value(self.over)
        return merge(base, over, self.key)

    def __repr__(self) -> str:
        return f"Layered({self.base!r} <- {self.over!r})"


def _is_list(v: Any) -> bool:
    return isinstance(v, (list, tuple))


def merge(base: Any, over: Any, key: str | None = None) -> Any:
    if isinstance(over, Replace):
        return over.arg
    if over is None:
        return base
    if isinstance(base, Tag) and not isinstance(base, Replace):
        if isinstance(over, Mapping) or (key == "col" and _is_list(over)):
            return Layered(base, over, key)
        return over
    if isinstance(base, Replace):
        base = base.arg
    if isinstance(over, Mapping) and isinstance(base, Mapping):
        return merge_maps(base, over)
    if key == "seg" and _is_list(over):
        if _is_list(base):
            return merge_segs(base, over)
        return tuple(over)
    if key == "col" and _is_list(over) and _is_list(base):
        return merge_cols(base, over)
    return over


def merge_maps(base: Mapping, over: Mapping) -> dict:
    out = dict(base)
    for k, v in over.items():
        if v is None:
            out.pop(k, None)
        elif k in out:
            out[k] = merge(out[k], v, k)
        else:
            out[k] = v.arg if isinstance(v, Replace) else v
    return out


def merge_cols(base, over) -> tuple:
    out = list(base)
    for i, c in enumerate(over):
        if i < len(out):
            if c is not None:
                out[i] = c
        else:
            out.append(c)
    return tuple(out)


def _seg_name(s: Any) -> str | None:
    return s.get("n") if isinstance(s, Mapping) else None


def merge_segs(base, over) -> tuple:
    base = list(base)
    over = list(over)
    if not base:
        return tuple(over)
    base_names = [_seg_name(s) for s in base]
    over_names = [_seg_name(s) for s in over]
    if all(over_names) and any(n in base_names for n in over_names):
        out = list(base)
        for o in over:
            n = _seg_name(o)
            if n in base_names:
                i = base_names.index(n)
                out[i] = merge(out[i], o)
            else:
                out.append(o)
        return tuple(out)
    if len(over) == 1 and not over_names[0]:
        return tuple(merge(b, over[0]) for b in base)
    out = list(base)
    for i, o in enumerate(over):
        if i < len(out):
            out[i] = merge(out[i], o)
        else:
            out.append(o)
    return tuple(out)


def merge_all(*layers: Any) -> Any:
    result: Any = {}
    for layer in layers:
        if layer is not None:
            result = merge(result, layer)
    return result
