"""YAML tags: !pick, !rand, !chance, !hue, !drift, !copy, !replace, !include.

A tag object is built when the YAML loads and holds only its arguments.
Its resolve(ctx) is called later, by the resolver, after all layers are
merged. ctx (see resolve.Context) tells it where it sits (ctx.path,
ctx.key, ctx.zone, ctx.target) and carries the scene's random generator
and PickMemory, so tags never need class-level state.
"""
from __future__ import annotations

import os
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

import yaml

from .frozen import freeze, thaw


class ConfigError(Exception):
    """A problem in the YAML config that the user has to fix."""


class _Drop:
    """Returned by a tag that wants its key left out (e.g. !drift with
    nothing to drift from yet)."""

    def __repr__(self) -> str:
        return "DROP"


DROP = _Drop()

# Keys WLED stores as one byte. Rolled values on these are clamped to 0..255.
BYTE_KEYS = {"sx", "ix", "c1", "c2", "c3", "bri", "pal", "grp", "spc", "of", "cct"}
# Hue-like keys wrap round the wheel instead of clamping.
HUE_KEYS = {"hue", "shift"}
# Default wildness mode per key (when the key is opted in at all).
INVERSE_KEYS = {"transition", "every", "duration"}

# ---------------------------------------------------------------------------
# Bands: "nominal~by"
# ---------------------------------------------------------------------------

_BAND_RE = re.compile(r"^\s*(-?\d+(?:\.\d+)?)\s*~\s*(\d+(?:\.\d+)?)\s*$")


def _num(v: Any) -> float | int:
    if isinstance(v, bool):
        raise ConfigError(f"expected a number, got {v!r}")
    if isinstance(v, (int, float)):
        return v
    try:
        s = str(v).strip()
        return int(s) if re.fullmatch(r"-?\d+", s) else float(s)
    except ValueError:
        raise ConfigError(f"expected a number, got {v!r}") from None


@dataclass(frozen=True)
class Band:
    """A value that may wander: `nominal` plus or minus `by`."""

    nominal: float
    by: float = 0.0
    lo: float | None = None
    hi: float | None = None
    integer: bool = True

    def clamp(self, v: float) -> float:
        if self.lo is not None:
            v = max(self.lo, v)
        if self.hi is not None:
            v = min(self.hi, v)
        return v


def parse_band(spec: Any) -> Band:
    """80 | "80~40" | [40, 120] | {nominal|around: 80, by: 40, min, max} | {range: [a, b]}"""
    if isinstance(spec, Band):
        return spec
    if isinstance(spec, (int, float)) and not isinstance(spec, bool):
        return Band(spec, 0, integer=isinstance(spec, int))
    if isinstance(spec, str):
        m = _BAND_RE.match(spec)
        if m:
            a, b = m.group(1), m.group(2)
            return Band(_num(a), _num(b), integer=("." not in a and "." not in b))
        n = _num(spec)
        return Band(n, 0, integer=isinstance(n, int))
    if isinstance(spec, (list, tuple)):
        if len(spec) != 2:
            raise ConfigError(f"a range needs two numbers [min, max], got {list(spec)!r}")
        a, b = _num(spec[0]), _num(spec[1])
        if a > b:
            a, b = b, a
        return Band((a + b) / 2, (b - a) / 2, integer=isinstance(a, int) and isinstance(b, int))
    if isinstance(spec, Mapping):
        if "range" in spec:
            base = parse_band(list(spec["range"]))
        elif "nominal" in spec or "around" in spec:
            n = _num(spec.get("nominal", spec.get("around")))
            by = _num(spec.get("by", 0))
            base = Band(n, by, integer=isinstance(n, int) and isinstance(by, int))
        elif "min" in spec and "max" in spec:
            base = parse_band([spec["min"], spec["max"]])
        else:
            raise ConfigError(f"a band needs nominal/by, range or min/max: {dict(spec)!r}")
        lo = _num(spec["min"]) if "min" in spec else None
        hi = _num(spec["max"]) if "max" in spec else None
        integer = base.integer if "int" not in spec else bool(spec["int"])
        return Band(base.nominal, base.by, lo, hi, integer)
    raise ConfigError(f"can't read {spec!r} as a number or band")


# ---------------------------------------------------------------------------
# Tags
# ---------------------------------------------------------------------------


class Tag:
    yaml_tag = "!tag"
    #: random tags; a fixed scene warns when one of these survives the merge
    random = True

    def __init__(self, arg: Any):
        self.arg = freeze(arg)

    def resolve(self, ctx) -> Any:  # pragma: no cover - abstract
        raise NotImplementedError

    def __repr__(self) -> str:
        return f"{self.yaml_tag} {self.arg!r}"

    def __eq__(self, other: object) -> bool:
        return type(self) is type(other) and self.arg == other.arg  # type: ignore[attr-defined]

    def __hash__(self) -> int:
        return id(self)

    # Option helper for mapping-or-scalar arguments
    def opt(self, name: str, default: Any = None) -> Any:
        return self.arg.get(name, default) if isinstance(self.arg, Mapping) else default


def _wild_mode(v: Any) -> str | None:
    """Normalise a `wild:` value: None (not set), 'off', 'on', 'spread', 'inverse'."""
    if v is None:
        return None
    if v is True:
        return "on"
    if v is False:
        return "off"
    v = str(v).lower()
    if v not in ("on", "off", "spread", "inverse"):
        raise ConfigError(f"wild: must be on, off, spread or inverse, not {v!r}")
    return v


class Rand(Tag):
    """!rand 80~40 | !rand [40, 120] | !rand {nominal: 80, by: 40, wild: on, as: slot, min, max}
    | !rand {nominal: 250, by: 40, follow: slot}

    With `as:` the roll is kept scene-wide, along with where it landed in
    its band (-1 bottom .. +1 top). `follow: slot` lands at that same place
    in this band instead of rolling: 128~40 rolled 148 (+0.5), so a
    follower 250~40 gives 270 (clamped to 255). It moves when the slot is
    rerolled.
    """

    yaml_tag = "!rand"

    def __init__(self, arg: Any):
        super().__init__(arg)
        spec = self.arg
        self.band = parse_band(spec)
        self.wild = _wild_mode(self.opt("wild"))
        self.slot = self.opt("as")
        self.follow = self.opt("follow")
        if self.follow is not None and (not isinstance(self.follow, str) or self.follow == self.slot):
            raise ConfigError(f"follow: must name another !rand's as: slot, not {self.follow!r}")

    def roll(self, ctx) -> float:
        return roll_band(self.band, ctx, self.wild)

    def resolve(self, ctx) -> Any:
        if self.follow is not None:
            mem = ctx.memory
            if self.slot:
                return mem.slot_value(str(self.slot), lambda: self._followed(ctx))
            return self._followed(ctx)
        if self.slot:
            def make() -> Any:
                v = self.roll(ctx)
                ctx.memory.positions[str(self.slot)] = band_position(self.band, v)
                return v

            return ctx.rolled(self, self.slot, make)
        return ctx.rolled(self, None, lambda: self.roll(ctx))

    def _followed(self, ctx) -> Any:
        mem = ctx.memory
        src = str(self.follow)
        mem._note_read(src)
        pos = mem.positions.get(src) if mem.has(src) else None
        if pos is None:
            ctx.warn(f"!rand follow: {src}: no !rand with as: {src} has rolled yet "
                     "(it must come earlier in the scene); rolled on its own")
            return ctx.rolled(self, None, lambda: self.roll(ctx))
        v = band_at(self.band, pos, ctx.key)
        if self.slot:
            mem.positions[str(self.slot)] = pos
        return v


def band_position(band: Band, v: float) -> float:
    """Where v sits in the band: -1 bottom, 0 nominal, +1 top."""
    if band.by <= 0:
        return 0.0
    return max(-1.0, min(1.0, (float(v) - band.nominal) / band.by))


def band_at(band: Band, pos: float, key: Any = None) -> float | int:
    """The value at position pos (-1..+1) of a band, clamped like a roll."""
    v = band.nominal + pos * band.by
    if isinstance(key, str) and key in HUE_KEYS:
        v = v % 360
    v = band.clamp(v)
    if isinstance(key, str) and key in BYTE_KEYS:
        v = max(0, min(255, v))
    if band.integer:
        v = round(v)
    return v


def roll_band(band: Band, ctx, wild: str | None = None, key: str | None = None) -> float | int:
    """Roll a band with freedom (static knob) and drift (live dial)."""
    key = key if key is not None else ctx.key
    freedom = 0.0 if ctx.fixed else float(ctx.knob("freedom", 1.0))
    by = band.by * freedom
    centre = band.nominal
    mode = ctx.wild_mode_for(wild, key)
    d = ctx.drift
    if mode not in (None, "off") and d is not None and by > 0:
        f = max(0.0, min(1.0, d / 100.0))
        by = by * f                       # drift 0 = nominal, 100 = the whole band
        lean = 0.0 if mode == "spread" else (f - 0.5) * by
        if mode == "inverse":
            lean = -lean
        centre = centre + lean
    v = ctx.rng.uniform(centre - by, centre + by) if by > 0 else centre
    if isinstance(key, str) and key in HUE_KEYS:
        v = v % 360
    v = band.clamp(v)
    if isinstance(key, str) and key in BYTE_KEYS:
        v = max(0, min(255, v))
    if band.integer:
        v = int(round(v))
    return v


class Chance(Tag):
    """!chance 50  ->  true 50% of the time (OLD: $rand_bool).
    !chance {percent: 50, as: dir, invert: true}  ->  the opposite of the `dir`
    roll (the slot keeps the plain roll; only this spot is flipped)."""

    yaml_tag = "!chance"

    def __init__(self, arg: Any):
        super().__init__(arg)
        self.percent = float(_num(self.opt("percent", arg) if isinstance(self.arg, Mapping) else arg))
        self.slot = self.opt("as")
        neg = self.opt("invert", False)
        if not isinstance(neg, bool):
            raise ConfigError(f"!chance invert: must be true or false, not {neg!r}")
        self.negate = neg

    def resolve(self, ctx) -> Any:
        v = ctx.rolled(self, self.slot, lambda: ctx.rng.uniform(0, 100) < self.percent)
        return (not v) if self.negate else v


class Pick(Tag):
    """!pick list_or_role | !pick {from: x, next: true, unique: true, nth: 2, as: slot}"""

    yaml_tag = "!pick"

    def __init__(self, arg: Any):
        super().__init__(arg)
        if isinstance(self.arg, Mapping):
            if "from" not in self.arg:
                raise ConfigError(f"!pick needs from: ({dict(self.arg)!r})")
            self.source = self.arg["from"]
            self.next = bool(self.arg.get("next", False))
            self.unique = self.arg.get("unique")
            self.nth = self.arg.get("nth")
            self.slot = self.arg.get("as")
        else:
            if not isinstance(self.arg, str):
                # !pick [a, b] or !pick {a: 1, b: 2} written inline is ambiguous
                # with the option form, so only lists are accepted here.
                self.source = self.arg
            else:
                self.source = self.arg
            self.next = False
            self.unique = None
            self.nth = None
            self.slot = None

    def resolve(self, ctx) -> Any:
        def make() -> Any:
            return ctx.memory.pick(
                ctx, self.source, next_=self.next, unique=self.unique, nth=self.nth, slot=self.slot
            )

        if self.next:
            # a new pick, but shared by the zone (or target with vary: target)
            # like a roll, so every eaves node gets the same second colour
            return ctx.rolled(self, None, make)
        return make()


class Hue(Tag):
    """!hue random | !hue 210~20 | !hue {hue: random, from: slot, shift: 120~60,
    dir: cw|ccw, away_from: slot, sat: 255, val: 255, as: slot}

    Returns an RGB colour. Without `as:` it is rolled like !rand (shared by
    the zone, or per target with vary: target). With `as:` the hue is a
    scene-wide memory slot that animate `reroll:` can clear.
    """

    yaml_tag = "!hue"

    def __init__(self, arg: Any):
        super().__init__(arg)
        self.spec = self.arg if isinstance(self.arg, Mapping) else {"hue": self.arg}
        self.slot = self.spec.get("as")

    def resolve(self, ctx) -> Any:
        from .colors import resolve_hue_spec

        return ctx.rolled(self, self.slot, lambda: resolve_hue_spec(self.spec, ctx))


class Drift(Tag):
    """!drift {by: 10, min: 0, max: 255}: nudge the value from where it was
    on the last tick, instead of re-rolling it. Only means something in an
    animate layer."""

    yaml_tag = "!drift"

    def __init__(self, arg: Any):
        super().__init__(arg)
        self.by = float(_num(self.opt("by", arg if not isinstance(self.arg, Mapping) else 10)))
        self.lo = self.opt("min")
        self.hi = self.opt("max")

    def resolve(self, ctx) -> Any:
        prev = ctx.previous_value()
        if not isinstance(prev, (int, float)) or isinstance(prev, bool):
            return DROP
        freedom = 0.0 if ctx.fixed else float(ctx.knob("freedom", 1.0))
        by = self.by * freedom
        v = prev + ctx.rng.uniform(-by, by)
        if self.lo is not None:
            v = max(float(self.lo), v)
        if self.hi is not None:
            v = min(float(self.hi), v)
        if ctx.key in BYTE_KEYS:
            v = max(0, min(255, v))
        return int(round(v)) if isinstance(prev, int) else v


class Copy(Tag):
    """!copy {zone: trees, keys: [fx, pal, col, sx, ix], into: Skirt, seg: 0}

    Copies keys from one segment of another zone's resolved state (its first
    target). Used as a segment entry inside a look.
    """

    yaml_tag = "!copy"
    random = False

    def __init__(self, arg: Any):
        super().__init__(arg)
        if isinstance(self.arg, str):
            self.zone, self.keys, self.into, self.seg = self.arg, None, None, 0
        elif isinstance(self.arg, Mapping) and "zone" in self.arg:
            self.zone = self.arg["zone"]
            self.keys = self.arg.get("keys")
            self.into = self.arg.get("into")
            self.seg = self.arg.get("seg", 0)
        else:
            raise ConfigError(f"!copy needs zone: ({self.arg!r})")

    def resolve(self, ctx) -> Any:
        state = ctx.zone_state(self.zone)
        segs = state.get("seg") if isinstance(state, Mapping) else None
        src: Mapping = {}
        if isinstance(segs, (list, tuple)) and segs:
            if isinstance(self.seg, str):
                src = next((s for s in segs if s.get("n") == self.seg), segs[0])
            else:
                src = segs[min(int(self.seg), len(segs) - 1)]
        keys = self.keys or [k for k in src if k not in ("n", "start", "stop", "startY", "stopY", "id")]
        out = {k: src[k] for k in keys if k in src}
        if self.into:
            out["n"] = self.into
        return out


class Replace(Tag):
    """!replace value: swap the value whole when merging, instead of merging into it."""

    yaml_tag = "!replace"
    random = False

    def resolve(self, ctx) -> Any:
        return ctx.resolve_value(self.arg)


class Dim(Tag):
    """!dim [red, 128] | !dim {color: !pick primary, by: !rand 128~40}

    Scales a colour's brightness: each channel (W too) becomes
    round(c * by / 255). The colour may be a name, [r, g, b(, w)], hex, a
    scheme role / list / earlier pick (read like !pick), or another tag;
    `by` may be a number or a tag such as !rand. Returns an RGB(W) list.
    """

    yaml_tag = "!dim"

    def __init__(self, arg: Any):
        super().__init__(arg)
        if isinstance(self.arg, Mapping):
            unknown = set(self.arg) - {"color", "by"}
            if unknown or "color" not in self.arg or "by" not in self.arg:
                raise ConfigError(f"!dim needs color: and by: ({dict(self.arg)!r})")
            self.color, self.by = self.arg["color"], self.arg["by"]
        elif isinstance(self.arg, (list, tuple)) and len(self.arg) == 2:
            self.color, self.by = self.arg
        else:
            raise ConfigError(f"!dim needs [color, by] or {{color: , by: }} ({self.arg!r})")
        if not isinstance(self.by, Tag):
            if isinstance(self.by, bool) or not isinstance(self.by, (int, float)):
                raise ConfigError(f"by: must be a number 0..255 or a tag like !rand, not {self.by!r}")
            if not 0 <= self.by <= 255:
                raise ConfigError(f"by: must be 0..255, not {self.by!r}")

    @property
    def random(self) -> bool:  # type: ignore[override]
        return _has_random(self.color) or _has_random(self.by)

    def resolve(self, ctx) -> Any:
        from .colors import to_rgb

        names = ctx.config.colors
        color = ctx.resolve_value(self.color)
        rgb = to_rgb(color, names)
        if rgb is None and isinstance(color, str):
            # a scheme role, list or earlier pick, read like !pick
            rgb = to_rgb(ctx.resolve_value(ctx.memory.recall(ctx, color)), names)
        if rgb is None:
            raise ConfigError(f"!dim: {thaw(self.color)!r} isn't a colour")
        by = ctx.resolve_value(self.by)
        if isinstance(by, bool) or not isinstance(by, (int, float)):
            raise ConfigError(f"!dim: by: must come out as a number, not {by!r}")
        by = max(0.0, min(255.0, float(by)))
        return [round(c * by / 255) for c in rgb]


def _has_random(v: Any) -> bool:
    if isinstance(v, Tag):
        return bool(v.random)
    if isinstance(v, Mapping):
        return any(_has_random(x) for x in v.values())
    if isinstance(v, (list, tuple)):
        return any(_has_random(x) for x in v)
    return False


TAGS: dict[str, type[Tag]] = {t.yaml_tag: t for t in (Rand, Chance, Pick, Hue, Drift, Copy, Replace, Dim)}

# ---------------------------------------------------------------------------
# Loader
# ---------------------------------------------------------------------------


class Loader(yaml.SafeLoader):
    """SafeLoader plus the director's tags and !include (relative to the
    including file). YAML 1.1 reads the key `on:` as true; WLED means the
    string "on", so boolean keys are turned back into "on"/"off"."""

    def construct_mapping(self, node, deep=False):
        mapping = super().construct_mapping(node, deep=deep)
        if any(isinstance(k, bool) for k in mapping):
            mapping = {("on" if k else "off") if isinstance(k, bool) else k: v for k, v in mapping.items()}
        return mapping


def _construct_any(loader: yaml.SafeLoader, node: yaml.Node) -> Any:
    if isinstance(node, yaml.ScalarNode):
        value = loader.construct_scalar(node)
        # Let plain numbers/bools through as YAML would read them.
        return yaml.safe_load(value) if value not in ("",) else None
    if isinstance(node, yaml.SequenceNode):
        return loader.construct_sequence(node, deep=True)
    return loader.construct_mapping(node, deep=True)


def _tag_constructor(cls: type[Tag]):
    def construct(loader: yaml.SafeLoader, node: yaml.Node) -> Tag:
        arg = _construct_any(loader, node)
        try:
            return cls(arg)
        except ConfigError as e:
            raise ConfigError(f"{node.start_mark}: {cls.yaml_tag}: {e}") from None

    return construct


def _include(loader: yaml.SafeLoader, node: yaml.Node) -> Any:
    rel = loader.construct_scalar(node)
    base = os.path.dirname(getattr(loader, "name", "") or ".")
    path = os.path.join(base, rel)
    return load_file(path)


for _name, _cls in TAGS.items():
    Loader.add_constructor(_name, _tag_constructor(_cls))
Loader.add_constructor("!include", _include)


def load_file(path: str) -> Any:
    if not os.path.isfile(path):
        raise ConfigError(f"{path}: file not found")
    with open(path) as f:
        try:
            return yaml.load(f, Loader=Loader)  # noqa: S506 - SafeLoader subclass
        except yaml.YAMLError as e:
            raise ConfigError(f"{path}: {e}") from None


def load_string(text: str, name: str = "<string>") -> Any:
    import io

    stream = io.StringIO(text)
    stream.name = name  # type: ignore[attr-defined]
    return yaml.load(stream, Loader=Loader)  # noqa: S506
