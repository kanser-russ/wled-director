"""Colour helpers: names to RGB, hue maths, and the hue spec used by
!hue and by scheme roles ({hue: random}, {hue: {from: primary, shift: 120~60}})."""
from __future__ import annotations

import colorsys
import re
from collections.abc import Mapping
from typing import Any

from .tags import ConfigError, parse_band, roll_band

_HEX_RE = re.compile(r"^#?([0-9a-fA-F]{6}|[0-9a-fA-F]{8})$")


def is_rgb(v: Any) -> bool:
    return (
        isinstance(v, (list, tuple))
        and len(v) in (3, 4)
        and all(isinstance(c, int) and not isinstance(c, bool) for c in v)
    )


def to_rgb(value: Any, names: Mapping) -> list[int] | None:
    """A colour name, [r, g, b(, w)] or hex string to a list of ints.
    Returns None when it can't be read."""
    if is_rgb(value):
        return [max(0, min(255, int(c))) for c in value]
    if isinstance(value, str):
        if value in names:
            return to_rgb(names[value], names)
        m = _HEX_RE.match(value)
        if m:
            h = m.group(1)
            return [int(h[i : i + 2], 16) for i in range(0, len(h), 2)]
    return None


def to_hex(rgb: list[int]) -> str:
    return "".join(f"{c:02X}" for c in rgb[:3])


def rgb_to_hue(rgb) -> float:
    r, g, b = (c / 255 for c in rgb[:3])
    h, _s, _v = colorsys.rgb_to_hsv(r, g, b)
    return h * 360.0


def hsv_to_rgb(hue: float, sat: float = 255, val: float = 255) -> list[int]:
    r, g, b = colorsys.hsv_to_rgb((hue % 360) / 360.0, sat / 255.0, val / 255.0)
    return [int(round(r * 255)), int(round(g * 255)), int(round(b * 255))]


def hue_shift(rgb, degrees: float) -> list[int]:
    r, g, b = (c / 255 for c in rgb[:3])
    h, s, v = colorsys.rgb_to_hsv(r, g, b)
    r, g, b = colorsys.hsv_to_rgb((h + degrees / 360.0) % 1.0, s, v)
    return [int(round(r * 255)), int(round(g * 255)), int(round(b * 255))]


def hue_distance(a: float, b: float) -> float:
    d = abs(a - b) % 360
    return min(d, 360 - d)


def resolve_hue_spec(spec: Mapping, ctx) -> list[int]:
    """Turn a hue spec into an RGB colour.

    hue: random | 210 | 210~20      the hue itself
    from: <slot or role>            start from another colour's hue instead
    shift: 120 | 120~60 | [60, 180] degrees away from `from`
    dir: cw | ccw                   direction of the shift (default: either way)
    away_from: <slot or role>       pick the direction that lands further from this one
    sat / val: 0..255               saturation / brightness (default 255)
    """
    sat = roll_band(parse_band(spec.get("sat", 255)), ctx, "off", key="sat")
    val = roll_band(parse_band(spec.get("val", 255)), ctx, "off", key="val")

    if "from" in spec:
        base_rgb = ctx.memory.recall(ctx, spec["from"])
        rgb = to_rgb(base_rgb, ctx.config.colors)
        if rgb is None:
            raise ConfigError(f"hue from: {spec['from']!r} isn't a colour ({base_rgb!r})")
        base = rgb_to_hue(rgb)
        shift = roll_band(parse_band(spec.get("shift", 0)), ctx, None, key="shift")
        direction = str(spec.get("dir", "")).lower()
        if direction == "cw":
            sign = 1
        elif direction == "ccw":
            sign = -1
        elif "away_from" in spec:
            other = to_rgb(ctx.memory.recall(ctx, spec["away_from"]), ctx.config.colors)
            if other is None:
                sign = ctx.rng.choice((1, -1))
            else:
                oh = rgb_to_hue(other)
                sign = 1 if hue_distance(base + shift, oh) >= hue_distance(base - shift, oh) else -1
        else:
            sign = ctx.rng.choice((1, -1))
        return hsv_to_rgb(base + sign * shift, sat, val)

    h = spec.get("hue", "random")
    if h == "random" or h is None:
        hue = ctx.rng.uniform(0, 360)
        min_gap = float(ctx.knob("hue_memory", 0) or 0)
        recent = list(getattr(ctx, "avoid_hues", ()) or ())
        if min_gap > 0 and recent:
            for _ in range(40):
                if all(hue_distance(hue, r) >= min_gap for r in recent):
                    break
                hue = ctx.rng.uniform(0, 360)
        return hsv_to_rgb(hue, sat, val)
    hue = roll_band(parse_band(h), ctx, None, key="hue")
    return hsv_to_rgb(float(hue), sat, val)
