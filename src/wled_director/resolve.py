"""The resolver: walks a merged tree top-down and replaces every tag with
its value, telling each tag where it sits through a Context.

PickMemory holds the scene's picks, keyed by list name (or `as:` slot). It
lives for one scene and is wiped when the next one starts. Because it is an
object passed in through ctx (not class-level data), a dry-run or a preview
can build a scene with its own memory while the live scene keeps running.
"""
from __future__ import annotations

import random
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from typing import Any, Callable

from .colors import resolve_hue_spec
from .picker import weighted_choice
from .tags import DROP, HUE_KEYS, INVERSE_KEYS, ConfigError, Tag


ROLE_FALLBACKS = {
    "secondary": ("primary",),
    "tertiary": ("secondary", "primary"),
    "accent": ("secondary", "primary"),
}


class PickMemory:
    def __init__(self) -> None:
        self.slots: dict[str, list] = {}
        # slot -> where a !rand {as:} roll landed in its band (-1..+1), for follow:
        self.positions: dict[str, float] = {}
        # slot -> slots whose value was derived from it (secondary from primary)
        self.dependents: dict[str, set[str]] = {}
        self._evaluating: list[str] = []

    # ---- low level -----------------------------------------------------
    def _note_read(self, slot: str) -> None:
        for s in self._evaluating:
            if s != slot:
                self.dependents.setdefault(slot, set()).add(s)

    def has(self, slot: str) -> bool:
        return bool(self.slots.get(slot))

    def store(self, slot: str, value: Any) -> Any:
        self.slots.setdefault(slot, []).append(value)
        return value

    def slot_value(self, slot: str, make: Callable[[], Any]) -> Any:
        self._note_read(slot)
        if self.has(slot):
            return self.slots[slot][0]
        self._evaluating.append(slot)
        try:
            value = make()
        finally:
            self._evaluating.pop()
        return self.store(slot, value)

    def reroll(self, slots) -> None:
        """Forget these slots and everything derived from them, so the next
        use picks again (animate `reroll:`)."""
        todo = list(slots)
        seen: set[str] = set()
        while todo:
            s = todo.pop()
            if s in seen:
                continue
            seen.add(s)
            self.slots.pop(s, None)
            self.positions.pop(s, None)
            todo.extend(self.dependents.pop(s, ()))

    def snapshot(self) -> dict:
        return {k: list(v) for k, v in self.slots.items()}

    # ---- !pick -------------------------------------------------------------
    def recall(self, ctx: "Context", name: Any) -> Any:
        return self.pick(ctx, name)

    def pick(self, ctx: "Context", source: Any, next_: bool = False, unique: Any = None,
             nth: Any = None, slot: str | None = None) -> Any:
        if isinstance(source, str):
            name = source
            slot = slot or name
            if not next_ and nth is None:
                # recall / first pick
                role = ctx.scheme_role(name) if slot == name else None
                if role is not None or self.has(slot):
                    return self.slot_value(slot, lambda: ctx.evaluate_role(name, role))
                options = ctx.list_options(name)
                return self.slot_value(slot, lambda: weighted_choice(ctx.rng, options))
            options = ctx.list_options(name)
        else:
            options = source
            slot = slot or f"inline:{source!r}"

        def new_pick() -> Any:
            uniq = True if unique is None else bool(unique)
            exclude = self.slots.get(slot, []) if uniq else ()
            value = weighted_choice(ctx.rng, options, exclude=exclude)
            self._note_read(slot)
            return self.store(slot, value)

        if nth is not None:
            n = int(nth)
            if n < 1:
                raise ConfigError(f"!pick nth: starts at 1 (got {n})")

            def nth_pick() -> Any:
                while len(self.slots.get(slot, [])) < n:
                    new_pick()
                self._note_read(slot)
                return self.slots[slot][n - 1]

            return nth_pick()
        # next: true is shared by the zone (or target with vary: target), like a roll
        return new_pick()


@dataclass
class Context:
    config: Any
    rng: random.Random
    memory: PickMemory
    scheme: Mapping | None = None
    wildness: float | None = None
    drift: float | None = None
    fixed: bool = False
    knob_layers: tuple = ()  # most specific first
    rolls: dict = field(default_factory=dict)
    zone: str | None = None
    target: str | None = None
    look: str | None = None
    look_wild_keys: tuple | None = None
    scope: str = "scene"
    path: tuple = ()
    prev_state: Mapping | None = None
    zone_states: dict = field(default_factory=dict)
    avoid_hues: tuple = ()
    fallback_schemes: tuple = ()
    warn: Callable[[str], None] = lambda msg: None

    @property
    def key(self) -> Any:
        return self.path[-1] if self.path else None

    def at(self, **changes) -> "Context":
        return replace(self, **changes)

    # ---- knobs -----------------------------------------------------------
    def knob(self, name: str, default: Any = None) -> Any:
        for layer in self.knob_layers:
            if layer and name in layer:
                return layer[name]
        return default

    def wild_mode_for(self, tag_mode: str | None, key: Any) -> str | None:
        if tag_mode is not None:
            return tag_mode
        if not isinstance(key, str):
            return None
        if self.look_wild_keys is not None:
            opted = key in self.look_wild_keys
        else:
            opted = key in (self.knob("wild_keys", ()) or ())
        if not opted:
            return None
        if key in INVERSE_KEYS:
            return "inverse"
        if key in HUE_KEYS:
            return "spread"
        return "on"

    # ---- rolls -----------------------------------------------------------
    def rolled(self, tag: Tag, slot: str | None, make: Callable[[], Any]) -> Any:
        """A random value shared by everything in the same scope (zone, or
        target with vary: target) at the same place. With `as:` it is a
        scene-wide memory slot instead."""
        if slot:
            return self.memory.slot_value(str(slot), make)
        k = (self.scope, self.path, id(tag))
        if k not in self.rolls:
            self.rolls[k] = make()
        return self.rolls[k]

    # ---- schemes and lists -------------------------------------------------
    def scheme_role(self, name: str) -> Any:
        """A role's spec: the scene's scheme first (with fallbacks: accent >
        secondary > primary, tertiary > secondary > primary), then the show
        type's default scheme, then the global default scheme."""
        chain = (name,) + ROLE_FALLBACKS.get(name, ())
        for scheme in (self.scheme,) + tuple(self.fallback_schemes):
            if not scheme:
                continue
            for role in chain:
                if role in scheme:
                    return scheme[role]
        return None

    def evaluate_role(self, name: str, spec: Any) -> Any:
        if spec is None:
            raise ConfigError(f"{name!r} isn't a scheme role, list or earlier pick")
        role_ctx = self.at(path=("role", name), scope="scene", look_wild_keys=None)
        if isinstance(spec, Tag):
            return resolve(spec, role_ctx, role_ctx.path)
        if isinstance(spec, Mapping) and ("hue" in spec or "from" in spec):
            hue = spec.get("hue", "random")
            if isinstance(hue, Mapping):
                return resolve_hue_spec({**spec, **hue, "hue": hue.get("hue", "random")}, role_ctx)
            return resolve_hue_spec(spec, role_ctx)
        return resolve(spec, role_ctx, role_ctx.path)

    def list_options(self, name: str) -> Any:
        lists = self.config.lists
        if name in lists:
            return lists[name]
        if self.scheme_role(name) is not None:
            raise ConfigError(f"{name!r} is a scheme role: use !pick {name} (next:/nth: need a list)")
        raise ConfigError(f"!pick {name}: no list, scheme role or earlier pick called {name!r}")

    # ---- other zones / previous tick --------------------------------------
    def zone_state(self, zone: str) -> Mapping:
        state = self.zone_states.get(zone)
        if state is None:
            self.warn(f"copy from zone {zone!r}: it isn't lit in this scene (or comes later); nothing copied")
            return {}
        return state

    def previous_value(self) -> Any:
        cur: Any = self.prev_state
        for p in self.path:
            if isinstance(cur, Mapping):
                cur = cur.get(p)
            elif isinstance(cur, (list, tuple)) and isinstance(p, int):
                if not cur:
                    return None
                cur = cur[min(p, len(cur) - 1)]
            else:
                return None
            if cur is None:
                return None
        return cur

    def resolve_value(self, value: Any) -> Any:
        return resolve(value, self, self.path)


def resolve(value: Any, ctx: Context, path: tuple = ()) -> Any:
    """Return a new tree with every tag replaced by its value."""
    if isinstance(value, Tag):
        tctx = ctx if ctx.path == path else ctx.at(path=path)
        out = value.resolve(tctx)
        if out is DROP:
            return DROP
        return resolve(out, ctx, path)
    if isinstance(value, Mapping):
        out = {}
        for k, v in value.items():
            r = resolve(v, ctx, path + (k,))
            if r is not DROP:
                out[k] = r
        return out
    if isinstance(value, (list, tuple)):
        items = [resolve(v, ctx, path + (i,)) for i, v in enumerate(value)]
        return [i for i in items if i is not DROP]
    return value


def has_random_tags(value: Any) -> list[str]:
    """Random tags still in a merged tree (for fixed: true scenes)."""
    found: list[str] = []

    def walk(v: Any) -> None:
        if isinstance(v, Tag):
            if getattr(v, "random", True):
                found.append(repr(v))
            for sub in (getattr(v, "base", None), getattr(v, "over", None)):
                if sub is not None:
                    walk(sub)
        elif isinstance(v, Mapping):
            for x in v.values():
                walk(x)
        elif isinstance(v, (list, tuple)):
            for x in v:
                walk(x)

    walk(value)
    return found
