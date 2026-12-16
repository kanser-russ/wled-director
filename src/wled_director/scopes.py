"""Scopes for looks, menus, schemes and lists: scene > show > shared.

A show type file may hold `looks:`, `menus:`, `schemes:` and `lists:` (show
scope: only that show type's scenes see them without a dotted name) and each
scene may hold the same four (scene scope: only that scene). The widest scope,
`shared:` in _config.yaml (shows/_shared.yaml), holds the ones everything uses.

Everything is turned into the dotted groups the loader already understands
(names.py), before the groups are flattened:

    shared                 solid                 (top level, no prefix)
    show   xmas_v2         xmas_v2.warm_twinkle  (a group named after the show type's group:)
    scene  porch_glow      xmas_v2.porch_glow.slow_pulse

A bare name falls through scene > show (its sub-groups first) > shared, the
same "own group first, then each group above" rule groups already follow.
`shared.name` always reaches the shared one. A scene's own looks can't be
named from another scene or from Studio (`scene_private`).

A name defined in a narrower scope that also exists in a wider one shadows it
and warns, unless the block says so:  overrides: [name, ...]
"""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from .tags import ConfigError

SECTIONS = ("looks", "menus", "schemes", "lists")
SCOPE_KEYS = SECTIONS + ("overrides",)


class ScopeInfo:
    """What scopes.apply() learned, for the Config to keep."""

    def __init__(self) -> None:
        self.warnings: list[str] = []
        self.scene_prefixes: list[str] = []  # "xmas_v2.porch_glow." for each scene with locals
        self.notes: list[str] = []  # deprecation notices


def _check_map(v: Any, at: str) -> Mapping:
    if v is None:
        return {}
    if not isinstance(v, Mapping):
        raise ConfigError(f"{at}: must be a map of names")
    return v


def _add(dst: dict, key: str, value: Any, at: str) -> None:
    if key in dst:
        raise ConfigError(f"{at}: {key!r} is already defined there; rename or merge the two")
    dst[key] = value


def _overrides(block: Mapping, at: str) -> set[str]:
    ov = block.get("overrides")
    if ov is None:
        return set()
    if isinstance(ov, str) or not isinstance(ov, (list, tuple)):
        raise ConfigError(f"{at}.overrides: must be a list of names, e.g. [solid, fade]")
    return {str(x) for x in ov}


def apply(tree: Mapping) -> tuple[dict, ScopeInfo]:
    """Fold shared:, show-level and scene-level sections into the top-level
    looks/menus/schemes/lists, as groups. Returns (new tree, info)."""
    info = ScopeInfo()
    out = dict(tree)
    sections: dict[str, dict] = {s: dict(_check_map(tree.get(s), s)) for s in SECTIONS}

    # -- shared: ---------------------------------------------------------------
    shared = tree.get("shared")
    if shared is not None:
        shared = _check_map(shared, "shared")
        bad = [k for k in shared if k not in SECTIONS]
        if bad:
            raise ConfigError(f"shared: unknown key {bad[0]!r} (it holds {', '.join(SECTIONS)})")
        for s in SECTIONS:
            for k, v in _check_map(shared.get(s), f"shared.{s}").items():
                _add(sections[s], k, v, f"shared.{s}")
        if any(tree.get(s) for s in SECTIONS):
            info.notes.append("looks/menus/schemes/lists at the top of _config.yaml still load "
                              "(merged into shared:); move them into shared: when convenient")
    for s in SECTIONS:
        if isinstance(sections[s].get("shared"), Mapping) and s != "schemes":
            raise ConfigError(f"{s}: a group can't be called 'shared' (shared.name means the shared scope)")
    shared_names = {s: set(sections[s]) for s in SECTIONS}

    # -- show types and scenes -------------------------------------------------
    types = tree.get("show_types")
    if isinstance(types, Mapping):
        new_types = {}
        for key, st in types.items():
            if not isinstance(st, Mapping):
                new_types[key] = st
                continue
            new_types[key] = _show(key, st, sections, shared_names, info)
        out["show_types"] = new_types
    for s in SECTIONS:
        if tree.get(s) is not None or sections[s]:
            out[s] = sections[s]
    out.pop("shared", None)
    return out, info


def _show(key: str, st: Mapping, sections: dict, shared_names: dict, info: ScopeInfo) -> dict:
    at = f"show type {key}"
    if st.get("group") is not None and not isinstance(st.get("group"), str):
        raise ConfigError(f"{at}: group: must be a plain name like {key} (it is only the prefix of this show's own "
                          f"names); scenes:, looks: etc. go at the top level of the show file, beside group:")
    group = str(st.get("group", key) or "")
    own = {s: _check_map(st.get(s), f"{at}.{s}") for s in SECTIONS}
    scenes_in = st.get("scenes")
    scenes_out: dict = {}
    locals_: dict[str, dict[str, dict]] = {}
    scene_ov: dict[str, set[str]] = {}
    if isinstance(scenes_in, Mapping):
        for sk, spec in scenes_in.items():
            if not isinstance(spec, Mapping):
                scenes_out[sk] = spec
                continue
            loc = {s: _check_map(spec.get(s), f"{at}.scenes.{sk}.{s}") for s in SECTIONS}
            if any(loc.values()):
                locals_[sk] = loc
            scene_ov[sk] = _overrides(spec, f"{at}.scenes.{sk}")
            scenes_out[sk] = {k: v for k, v in spec.items() if k not in SCOPE_KEYS}
    show_ov = _overrides(st, at)
    used_show_ov: set[str] = set()
    used_scene_ov: dict[str, set[str]] = {sk: set() for sk in scene_ov}

    has_any = any(own.values()) or locals_
    if has_any and not group:
        raise ConfigError(f"{at}: needs a group: (or a key) to hold its own looks, menus, schemes and lists")
    if "." in group and has_any:
        raise ConfigError(f"{at}: group {group!r}: show-level looks need a group name without dots")

    for s in SECTIONS:
        items = dict(own[s])
        # scene locals live in a sub-group named after the scene
        for sk, loc in locals_.items():
            if not loc[s]:
                continue
            if sk in items:
                raise ConfigError(f"{at}: scene {sk!r} has its own {s}, but the show already has a {s} "
                                  f"entry called {sk!r} (a scene's locals live under that name); rename one")
            items[sk] = dict(loc[s])
        if not items:
            continue
        if s == "schemes":
            # schemes are one flat map with dotted names
            for name, v in own[s].items():
                _add(sections[s], f"{group}.{name}", v, f"{at}.schemes")
            for sk, loc in locals_.items():
                for name, v in loc[s].items():
                    _add(sections[s], f"{group}.{sk}.{name}", v, f"{at}.scenes.{sk}.schemes")
        else:
            if group in sections[s]:
                raise ConfigError(f"{at}: {s} already has a group called {group!r} in shared; move those into "
                                  f"{key}'s own {s}: (scripts/scope_config.py --to-show) or rename")
            sections[s][group] = items
        # shadow warnings
        for name in own[s]:
            if name in shared_names[s]:
                if name in show_ov:
                    used_show_ov.add(name)
                else:
                    info.warnings.append(f"{s[:-1]} {name!r} in show type {key} shadows shared {name!r} "
                                         f"(add overrides: [{name}] to the show if intended; shared.{name} still reaches it)")
        for sk, loc in locals_.items():
            for name in loc[s]:
                wider = name in own[s] or name in shared_names[s]
                if wider:
                    if name in scene_ov[sk]:
                        used_scene_ov[sk].add(name)
                    else:
                        where = "show type " + key if name in own[s] else "shared"
                        info.warnings.append(f"{s[:-1]} {name!r} in scene {key}.{sk} shadows {where} {name!r} "
                                             f"(add overrides: [{name}] to the scene if intended)")
    for sk in locals_:
        info.scene_prefixes.append(f"{group}.{sk}.")
    for n in sorted(show_ov - used_show_ov):
        info.warnings.append(f"show type {key}: overrides: {n} shadows nothing")
    for sk, ov in scene_ov.items():
        for n in sorted(ov - used_scene_ov[sk]):
            info.warnings.append(f"scene {key}.{sk}: overrides: {n} shadows nothing")

    # scheme references: scene > show > shared
    def scheme_ref(name: Any, scene: str | None) -> Any:
        if not isinstance(name, str):
            return name
        if name.startswith("shared."):
            return name[len("shared."):]
        schemes = sections["schemes"]
        cands = ([f"{group}.{scene}.{name}"] if scene else []) + [f"{group}.{name}"] if group else []
        for c in cands:
            if c in schemes:
                return c
        return name

    new = {k: v for k, v in st.items() if k not in SCOPE_KEYS}
    if isinstance(st.get("defaults"), Mapping) and "scheme" in st["defaults"]:
        new["defaults"] = {**st["defaults"], "scheme": scheme_ref(st["defaults"]["scheme"], None)}
    if isinstance(scenes_in, Mapping):
        for sk, spec in scenes_out.items():
            if isinstance(spec, Mapping) and "scheme" in spec:
                spec = {**spec, "scheme": scheme_ref(spec["scheme"], sk if sk in locals_ else None)}
                scenes_out[sk] = spec
        new["scenes"] = scenes_out
    return new
