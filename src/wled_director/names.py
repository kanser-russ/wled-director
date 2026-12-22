"""Nested groups for looks, menus, lists and colors.

In those four sections a key can hold a group of items instead of one item:

    looks:
      xmas:
        angel:
          wings_effect: { seg: [...] }

The item's full name is its dotted path (``xmas.angel.wings_effect``).
A reference can use the full name or a short one. A short name is looked up
in the referrer's own group first, then each group above it, then the top
level (like nested folders). So inside ``xmas.angel`` ``wings_effect``
means ``xmas.angel.wings_effect``; from a Christmas scene (show type
group ``xmas``) ``angel.wings_effect`` is enough; anywhere else it's
``xmas.angel.wings_effect``. Nothing searches sideways into other groups.

All of this happens once, when the config loads: the four sections are
flattened to {full name: item} and every reference is rewritten to its full
name, so the rest of the engine only ever sees full names. An unknown look or
menu name stops the load with a "did you mean" hint.

Group or item? The loader decides from the content:
  looks   a map with any look or WLED key (seg, fx, col, busyness, parts...) is a look
  menus   a list, or a map with numeric weights, is a menu
  lists   a list, or a map with numeric weights, is a list
  colors  [r, g, b(, w)] or a hex string is a colour
Anything else that is a map is a group. Groups nest at most MAX_GROUP_DEPTH deep.
"""
from __future__ import annotations

import difflib
from collections.abc import Mapping
from typing import Any

from .frozen import freeze
from .tags import ConfigError, Copy, Dim, Pick, Tag

MAX_GROUP_DEPTH = 3
SECTIONS = ("colors", "lists", "looks", "menus")

# Top-level WLED state keys: a map holding any of these is a look, not a group.
WLED_KEYS = {
    "on", "bri", "transition", "tt", "ps", "psave", "pl", "nl", "udpn", "v", "rb",
    "live", "lor", "time", "mainseg", "seg", "playlist", "tb", "ledmap", "rmcpal",
    "fx", "col", "pal", "sx", "ix", "c1", "c2", "c3", "o1", "o2", "o3",
}
# Keys whose plain-string value is never one of our names (segment, layout,
# effect, palette, zone or scheme names, text).
OTHER_NAME_KEYS = {
    "n", "layout", "fx", "pal", "copy", "vary", "scheme", "zone", "into", "follows",
    "as", "motion", "name", "description", "dims", "targets", "host", "topic", "group",
}


def _is_number(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _is_look(v: Any, look_meta: set) -> bool:
    if not isinstance(v, Mapping) or not v:
        return True
    if any(k in look_meta or k in WLED_KEYS for k in v):
        return True
    return not all(isinstance(x, Mapping) for x in v.values())


def _is_weighted(v: Any) -> bool:
    if not isinstance(v, Mapping) or not v:
        return True
    return any(_is_number(x) or x is None for x in v.values()) or not all(
        isinstance(x, (Mapping, list, tuple)) for x in v.values()
    )


def _is_color(v: Any) -> bool:
    return not isinstance(v, Mapping)


def flatten(section: str, tree: Any, is_item) -> tuple[dict, dict, set]:
    """{full name: item}, {full name: group path of the item}, {group names}."""
    items: dict[str, Any] = {}
    where: dict[str, tuple] = {}
    groups: set[str] = set()
    if tree is None:
        return items, where, groups
    if not isinstance(tree, Mapping):
        raise ConfigError(f"{section}: must be a map of names")

    def walk(node: Mapping, path: tuple) -> None:
        for key, value in node.items():
            if not isinstance(key, str):
                raise ConfigError(f"{section}.{'.'.join(path + (str(key),))}: names must be text "
                                  "(YAML reads on/off/yes/no as true/false: quote it)")
            if "." in key:
                raise ConfigError(f"{section}: {key!r}: names can't contain dots (dots separate groups)")
            full = ".".join(path + (key,))
            if is_item(value):
                items[full] = value
                where[full] = path
            else:
                if len(path) >= MAX_GROUP_DEPTH:
                    raise ConfigError(f"{section}.{full}: groups nest at most {MAX_GROUP_DEPTH} deep")
                groups.add(full)
                walk(value, path + (key,))

    walk(tree, ())
    return items, where, groups


class Names:
    """Resolves short names against the flattened sections."""

    def __init__(self, tree: Mapping, look_meta: set):
        self.items: dict[str, dict] = {}
        self.where: dict[str, dict] = {}
        self.groups: set[str] = set()
        checks = {
            "colors": _is_color,
            "lists": _is_weighted,
            "menus": _is_weighted,
            "looks": lambda v: _is_look(v, look_meta),
        }
        for section in SECTIONS:
            items, where, groups = flatten(section, tree.get(section), checks[section])
            self.items[section], self.where[section] = items, where
            self.groups |= groups
        both = set(self.items["looks"]) & set(self.items["menus"])
        if both:
            raise ConfigError(f"{sorted(both)}: the same name is both a look and a menu; rename one")

    def find(self, sections: tuple[str, ...], name: str, ctx: tuple) -> str | None:
        if name.startswith("shared."):  # explicit: the shared scope, past any show or scene name
            rest = name[len("shared."):]
            return rest if any(rest in self.items[s] for s in sections) else None
        for i in range(len(ctx), -1, -1):
            full = ".".join(ctx[:i] + (name,))
            for s in sections:
                if full in self.items[s]:
                    return full
        return None

    def suggest(self, sections: tuple[str, ...], name: str) -> str:
        names = [n for s in sections for n in self.items[s]]
        last = name.rsplit(".", 1)[-1]
        hits = [n for n in names if n.endswith("." + name) or n.rsplit(".", 1)[-1] == last]
        hits = hits or difflib.get_close_matches(name, names, n=3, cutoff=0.6)
        return f" (did you mean {', '.join(repr(h) for h in hits[:3])}?)" if hits else ""

    def _looks_grouped(self, name: str) -> bool:
        return "." in name and name.split(".", 1)[0] in self.groups


class _Rewriter:
    """Rewrites every reference in the config tree to its full name."""

    LOOKS = ("looks", "menus")

    def __init__(self, names: Names):
        self.n = names

    # -- references ----------------------------------------------------------
    def look(self, v: Any, ctx: tuple, at: str) -> Any:
        if isinstance(v, str):
            full = self.n.find(self.LOOKS, v, ctx)
            if full is None:
                raise ConfigError(f"{at}: unknown look or menu {v!r}{self.n.suggest(self.LOOKS, v)}")
            return full
        if isinstance(v, Mapping):  # inline menu {look: weight}
            return {self.look(k, ctx, at): w for k, w in v.items()}
        if isinstance(v, (list, tuple)):
            return [self.look(k, ctx, at) for k in v]
        return v  # None / False (off) or a tag

    def color(self, v: str, ctx: tuple, at: str) -> str:
        full = self.n.find(("colors",), v, ctx)
        if full is not None:
            return full
        if self.n._looks_grouped(v):
            raise ConfigError(f"{at}: unknown colour {v!r}{self.n.suggest(('colors',), v)}")
        return v

    def list_name(self, v: str, ctx: tuple, at: str) -> str:
        full = self.n.find(("lists",), v, ctx)
        if full is not None:
            return full
        if self.n._looks_grouped(v):
            raise ConfigError(f"{at}: unknown list {v!r}{self.n.suggest(('lists',), v)}")
        return v  # a scheme role or an earlier pick's slot

    # -- generic walk (strings are colours) ------------------------------------
    def value(self, v: Any, ctx: tuple, at: str) -> Any:
        if isinstance(v, Tag):
            return self.tag(v, ctx, at)
        if isinstance(v, str):
            return self.color(v, ctx, at)
        if isinstance(v, Mapping):
            out = {}
            for k, x in v.items():
                sub = f"{at}.{k}"
                if k == "look":
                    out[k] = self.look(x, ctx, sub)
                elif k == "companions" and isinstance(x, Mapping):
                    out[k] = {z: self.look(lk, ctx, f"{sub}.{z}") for z, lk in x.items()}
                elif k == "fallback" and isinstance(x, str):
                    out[k] = self.look(x, ctx, sub)
                elif k == "zones" and isinstance(x, Mapping):
                    out[k] = {z: self.entry(e, ctx, f"{sub}.{z}") for z, e in x.items()}
                elif k in OTHER_NAME_KEYS and isinstance(x, str):
                    out[k] = x
                else:
                    out[k] = self.value(x, ctx, sub)
            return out
        if isinstance(v, (list, tuple)):
            return [self.value(x, ctx, f"{at}[{i}]") for i, x in enumerate(v)]
        return v

    def show_type(self, st: Mapping, ctx: tuple, at: str) -> dict:
        """A show type; each scene resolves names from its own scope (ctx + scene key) first."""
        out = {}
        for k, v in st.items():
            if k == "scenes" and isinstance(v, Mapping):
                out[k] = {sk: (self.value(sp, ctx + (str(sk),), f"{at}.scenes.{sk}") if isinstance(sp, Mapping) else sp)
                          for sk, sp in v.items()}
            else:
                out[k] = self.value(v, ctx, f"{at}.{k}")
        return out

    def entry(self, e: Any, ctx: tuple, at: str) -> Any:
        """A zone entry: a map, or the shorthand `zone: look_name`."""
        if isinstance(e, str):
            return self.look(e, ctx, at)
        return self.value(e, ctx, at)

    def tag(self, t: Tag, ctx: tuple, at: str) -> Tag:
        if isinstance(t, Copy):
            return t
        if isinstance(t, Dim) and isinstance(t.color, str):
            # a colour name, or a role / list / pick slot read like !pick
            full = self.n.find(("colors",), t.color, ctx)
            color = full if full is not None else self.list_name(t.color, ctx, at)
            by = self.value(t.by, ctx, at)
            new = {"color": color, "by": by} if isinstance(t.arg, Mapping) else [color, by]
            return t if freeze(new) == t.arg else Dim(new)
        if isinstance(t, Pick):
            arg = t.arg
            if isinstance(arg, str):
                new = self.list_name(arg, ctx, at)
            elif isinstance(arg, Mapping):
                src = arg.get("from")
                if isinstance(src, str):
                    src = self.list_name(src, ctx, at)
                else:
                    src = self.weighted(src, ctx, at)
                new = {**arg, "from": src}
            else:
                new = self.weighted(arg, ctx, at)
        else:
            new = self.value(t.arg, ctx, at)
        return t if new == t.arg else type(t)(new)

    def weighted(self, v: Any, ctx: tuple, at: str) -> Any:
        """An inline or named list of colours (or palette names)."""
        if isinstance(v, Mapping):
            return {(self.color(k, ctx, at) if isinstance(k, str) else k): w for k, w in v.items()}
        if isinstance(v, (list, tuple)):
            return [self.value(x, ctx, at) for x in v]
        return self.value(v, ctx, at)


def apply_groups(tree: Mapping, look_meta: set) -> dict:
    """Flatten the grouped sections and rewrite every reference to full names."""
    names = Names(tree, look_meta)
    rw = _Rewriter(names)
    out = dict(tree)

    for section in SECTIONS:
        flat = {}
        for full, item in names.items[section].items():
            ctx = names.where[section][full]
            at = f"{section}.{full}"
            if section == "colors":
                flat[full] = rw.color(item, ctx, at) if isinstance(item, str) and item != full else item
            elif section == "lists":
                flat[full] = rw.weighted(item, ctx, at)
            elif section == "menus":
                flat[full] = rw.look(item, ctx, at)
            else:
                flat[full] = rw.value(item, ctx, at)
        if tree.get(section) is not None:
            out[section] = flat

    if tree.get("schemes") is not None:
        # a show's or scene's scheme (xmas_v2.blue_white or xmas_v2.scene.name) finds lists and
        # colours in its own scope first, like everything else in that show or scene
        out["schemes"] = {k: rw.value(v, tuple(str(k).split(".")[:-1]), f"schemes.{k}")
                          for k, v in tree["schemes"].items()} if isinstance(tree["schemes"], Mapping) \
            else rw.value(tree["schemes"], (), "schemes")
    if tree.get("defaults") is not None:
        out["defaults"] = rw.value(tree["defaults"], (), "defaults")
    if isinstance(tree.get("zones"), Mapping):
        zones = {}
        for z, zc in tree["zones"].items():
            zc = dict(zc) if isinstance(zc, Mapping) else zc
            if isinstance(zc, dict):
                if "default" in zc:
                    zc["default"] = rw.entry(zc["default"], (), f"zones.{z}.default")
                if "wled" in zc:
                    zc["wled"] = rw.value(zc["wled"], (), f"zones.{z}.wled")
            zones[z] = zc
        out["zones"] = zones
    nodes = tree.get("nodes")
    if isinstance(nodes, Mapping) and isinstance(nodes.get("wled"), Mapping):
        wled = {}
        for name, n in nodes["wled"].items():
            if isinstance(n, Mapping) and isinstance(n.get("fallback"), str):
                n = {**n, "fallback": rw.look(n["fallback"], (), f"nodes.wled.{name}.fallback")}
            wled[name] = n
        out["nodes"] = {**nodes, "wled": wled}
    if isinstance(tree.get("show_types"), Mapping):
        types = {}
        for key, st in tree["show_types"].items():
            if isinstance(st, Mapping):
                group = st.get("group", key)
                ctx = tuple(str(group).split(".")) if group else ()
                st = rw.show_type(st, ctx, f"show_types.{key}")
            types[key] = st
        out["show_types"] = types
    return out
