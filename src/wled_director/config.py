"""Loads config/_config.yaml (and everything it !includes) into a frozen,
read-only Config with typed views of nodes, spans, floods and zones.

Layers, each file only refers to the ones above it:
  nodes.yaml > zones.yaml > colors/lists/schemes > looks/menus > shows/*.yaml
"""
from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from . import studio_file
from .flood_lut import DEFAULT_REACH, DEFAULT_REPLACE_WITHIN, FloodLut, distance, load_lut_file
from .flat import ROOT_KEYS, SEG_KEYS
from .frozen import FrozenDict, freeze
from .merge import merge
from . import scopes
from .names import apply_groups
from .tags import ConfigError, load_file

# Director-only keys on a look; everything else is WLED JSON state.
LOOK_META = {
    "busyness", "motion", "dims", "wild_keys", "companions", "on_strip", "on_matrix",
    "own_palette", "fallback", "layout", "parts", "name", "description", "weight", "tags", "zones",
}
# Director-only keys on a zone entry (scene, show-type default or zones.yaml default).
ENTRY_META = {
    "look", "copy", "wled", "vary", "chance", "knobs", "rules", "parts", "on_strip",
    "on_matrix", "name", "description",
}
# Director-only keys on a scene.
SCENE_META = {
    "name", "description", "weight", "duration", "scheme", "zones", "animate", "global",
    "knobs", "fixed", "rules", "wildness", "looks", "menus", "schemes", "lists", "overrides",
}
NODE_KINDS = ("string", "strip", "matrix")


@dataclass(frozen=True)
class Node:
    name: str
    host: str
    kind: str = "string"
    bri: int | None = None
    disabled: bool = False
    segments: Mapping = field(default_factory=FrozenDict)  # default layout: name -> geometry
    layouts: Mapping = field(default_factory=FrozenDict)  # extra named layouts
    parts: Mapping = field(default_factory=FrozenDict)  # named LED groups
    matrix: Mapping | None = None
    fallback: Any = None  # look name used when an effect is missing on this node
    lut: str | None = None  # LUT group for the whole node (colours sent to it are corrected); None = none
    luts: Mapping = field(default_factory=FrozenDict)  # segment name -> LUT group (or off), beats lut:
    all_segment: str | None = None  # name of the full-range segment (id 0), off unless a zone targets it
    node_uses_all: bool = False  # a zone on the bare node name drives all_segment (parts off) instead of every part
    extra: Mapping = field(default_factory=FrozenDict)  # other top-level WLED keys (ledmap, ...)

    def lut_of(self, segment: str | None) -> str | None:
        """LUT group a segment's colours go through (luts: beats lut:)."""
        if segment is not None and segment in self.luts:
            return _lut_name(self.luts[segment])
        return self.lut

    def layout(self, name: str | None) -> Mapping:
        if name and name in self.layouts:
            return self.layouts[name]
        return self.segments


def _lut_name(v: Any) -> str | None:
    return None if v in (None, False, "off") else str(v)


@dataclass(frozen=True)
class LutMember:
    """One thing a LUT group corrects: a flood, a node or one node segment."""

    name: str  # flood name, node name or node.Segment
    kind: str  # 'flood' | 'node' | 'segment'
    group: str
    node: str | None = None
    segment: str | None = None


@dataclass(frozen=True)
class Flood:
    name: str
    topic: str
    correct: Mapping = field(default_factory=FrozenDict)
    disabled: bool = False
    lut: str | None = None  # its LUT group = table in flood_lut.yaml; None = no LUT

    @property
    def state_topic(self) -> str:
        """Where ESPHome reports the light's state (.../command -> .../state)."""
        t = self.topic
        return (t[: -len("/command")] if t.endswith("/command") else t) + "/state"


@dataclass(frozen=True)
class Target:
    """One thing a zone drives. kind: 'node' (whole node), 'segment' (one
    named segment of a node), 'span' (several nodes as one strip) or 'flood'."""

    name: str
    kind: str
    nodes: tuple[str, ...] = ()
    segment: str | None = None
    flood: str | None = None


@dataclass(frozen=True)
class Zone:
    name: str
    targets: tuple[str, ...]
    follows: str | None = None
    default: Mapping | None = None
    wled: Mapping | None = None
    vary: str | None = None


def _flat_looks(tree: Any) -> Any:
    """Looks written with flat keys (fx, col, sx ...) become the seg form."""
    from .flat import flatten_look

    looks = tree.get("looks") if isinstance(tree, Mapping) else None
    if not isinstance(looks, Mapping):
        return tree
    return {**tree, "looks": {k: flatten_look(v) for k, v in looks.items()}}


class Config:
    def __init__(self, tree: Mapping, path: str = "config"):
        self.path = path
        # Studio captures (studio_file.py): a broken or clashing side file is
        # reported (studio_error) and left out, never a reason not to start.
        # scopes (scopes.py): shared / show / scene looks, menus, schemes, lists become groups
        tree, scope_info = scopes.apply(tree)
        self.scope_warnings: list[str] = scope_info.warnings
        self.scope_notes: list[str] = scope_info.notes
        st_cfg = (tree.get("settings") or {}).get("studio") or {}
        self.studio_path = os.path.join(path, str(st_cfg.get("file", "studio.yaml")))
        self.studio_error: str | None = None
        self.studio_counts: dict[str, int] = {}
        with_studio = tree
        try:
            with_studio = self._add_studio(tree, studio_file.load(self.studio_path), st_cfg)
        except ConfigError as e:
            self.studio_error = str(e)
        # groups in looks/menus/lists/colors flattened to dotted names, every
        # reference rewritten to its full name (names.py)
        try:
            self.tree: FrozenDict = freeze(_flat_looks(apply_groups(with_studio, LOOK_META)))
        except ConfigError as e:
            if with_studio is tree:
                raise
            self.studio_error = f"{self.studio_path}: {e}"
            self.studio_counts = {}
            self.tree = freeze(_flat_looks(apply_groups(tree, LOOK_META)))
        t = self.tree
        self.settings: Mapping = t.get("settings") or FrozenDict()
        self.mqtt: Mapping = t.get("mqtt") or FrozenDict()
        self.knobs: Mapping = t.get("knobs") or FrozenDict()
        self.rules: Mapping = t.get("rules") or FrozenDict()
        self.defaults: Mapping = t.get("defaults") or FrozenDict()
        # the WLED part of defaults (director keys like scheme: removed)
        self.default_state: Mapping = FrozenDict({k: v for k, v in self.defaults.items() if k not in ("scheme",)})
        self.colors: Mapping = t.get("colors") or FrozenDict()
        self.lists: Mapping = t.get("lists") or FrozenDict()
        self.schemes: Mapping = t.get("schemes") or FrozenDict()
        self.looks: Mapping = t.get("looks") or FrozenDict()
        self.menus: Mapping = t.get("menus") or FrozenDict()
        self.show_types: Mapping = t.get("show_types") or FrozenDict()
        # looks and menus only one scene may use (Studio doesn't offer them)
        self.scene_private: frozenset[str] = frozenset(
            n for n in list(self.looks) + list(self.menus)
            if any(n.startswith(p) for p in scope_info.scene_prefixes)
        )

        nodes_cfg = t.get("nodes") or FrozenDict()
        self.nodes: dict[str, Node] = {}
        for name, n in (nodes_cfg.get("wled") or {}).items():
            self.nodes[name] = self._node(name, n)
        self.spans: dict[str, tuple[str, ...]] = {
            k: tuple(v) for k, v in (nodes_cfg.get("spans") or {}).items()
        }
        self.floods: dict[str, Flood] = {}
        for name, f in (nodes_cfg.get("floods") or {}).items():
            lut = f.get("lut")  # no key = no LUT (plain correct:)
            self.floods[name] = Flood(
                name, str(f["topic"]), f.get("correct") or FrozenDict(), bool(f.get("disabled", False)),
                None if lut in (None, False, "off") else str(lut),
            )
        # flood colour pairs (flood_lut.py), written by calibration mode
        lut_cfg = self.settings.get("flood_lut") or FrozenDict()
        reach = lut_cfg.get("reach", DEFAULT_REACH)
        self.lut_reach: float | None = None if reach in (None, False, "off", 0) else float(reach)
        self.lut_path = os.path.join(path, str(lut_cfg.get("file", "flood_lut.yaml")))
        self.lut_pairs, self.lut_selected = load_lut_file(self.lut_path)
        self.lut_migrated = self._migrate_luts(float(lut_cfg.get("replace_within", DEFAULT_REPLACE_WITHIN) or 0))
        self._build_scene_lists()
        self.zones: dict[str, Zone] = {}
        for name, z in (t.get("zones") or {}).items():
            targets = z.get("targets") or ()
            if isinstance(targets, str):
                targets = (targets,)
            # flat keys written on the zone itself (bri: 60) are its always-on override
            own = {k: v for k, v in z.items() if k in SEG_KEYS or k in ROOT_KEYS}
            wled = merge(z.get("wled"), own) if own else z.get("wled")
            self.zones[name] = Zone(
                name, tuple(targets), z.get("follows"), z.get("default"), wled, z.get("vary")
            )
        self._check_look_zones()
        self._check_look_segments()

    def _check_look_zones(self) -> None:
        """A look's optional `zones:` list must name real zones."""
        for name, lk in self.looks.items():
            zs = lk.get("zones") if isinstance(lk, Mapping) else None
            if zs is None:
                continue
            if isinstance(zs, str):
                raise ConfigError(f"look {name}: zones: must be a list, e.g. [trees, eaves]")
            bad = [z for z in zs if z not in self.zones]
            if bad:
                raise ConfigError(f"look {name}: zones: {bad} aren't zones in zones.yaml")

    def _check_look_segments(self) -> None:
        """A look with more than one segment entry names them: every entry has
        n: (or !copy ... into:), and the names must exist in the look's layout:
        (nodes.yaml layouts) or, without one, in some node's segments."""
        from .tags import Copy

        for name, lk in self.looks.items():
            segs = lk.get("seg") if isinstance(lk, Mapping) else None
            if not isinstance(segs, (list, tuple)) or len(segs) < 2:
                continue
            layout = lk.get("layout")
            allowed: set[str] = set()
            for node in self.nodes.values():
                if layout:
                    allowed |= set(node.layouts.get(layout) or ())
                else:
                    allowed |= set(node.segments) | {s for lay in node.layouts.values() for s in lay}
            if layout and not allowed and any(n.layouts for n in self.nodes.values()):
                raise ConfigError(f"look {name}: layout: {layout!r} isn't a layout of any node in nodes.yaml")
            if not allowed:
                continue
            for i, e in enumerate(segs):
                n = e.into if isinstance(e, Copy) else (e.get("n") if isinstance(e, Mapping) else None)
                if not n:
                    raise ConfigError(f"look {name}: seg entry {i + 1} needs n: (a look with several "
                                      "segment entries names each one; position no longer decides)")
                if n not in allowed:
                    where = f"layout {layout!r}" if layout else "any node's segments"
                    raise ConfigError(f"look {name}: seg entry n: {n!r} isn't in {where} ({sorted(allowed)})")

    def _build_scene_lists(self) -> None:
        """Each show type's playable scenes: its own, plus `include:` scenes of
        other show types under dotted keys (halloween.candle). An included scene
        keeps its own show type's defaults, scheme and knobs (origin).
          include:
            halloween.candle: 100     # one scene, % of its own weight (100 = as is)
            halloween.*: 20           # every Halloween scene at 20% of its weight (or just halloween:)
        Includes aren't transitive. `studio` (saved Studio scenes) may be
        included and is skipped quietly while it has no scenes."""
        self._scenes: dict[str, Mapping] = {}
        self.scene_origin: dict[tuple[str, str], tuple[str, str]] = {}
        own = {k: (st.get("scenes") or FrozenDict()) if isinstance(st, Mapping) else FrozenDict()
               for k, st in self.show_types.items()}
        for st_key, scs in own.items():
            if "--Auto--" in scs:
                raise ConfigError(f"show type {st_key}: a scene can't be called '--Auto--' "
                                  f"(that is the Hold Scene select's Auto choice)")
        for key, st in self.show_types.items():
            scenes = dict(own[key])
            inc = st.get("include") if isinstance(st, Mapping) else None
            if inc is not None and not isinstance(inc, Mapping):
                raise ConfigError(f"show type {key}: include: must be a map of show_type or show_type.scene to a % weight")
            for ref, pct in (inc or {}).items():
                ref = str(ref)
                src, _, scene = ref.partition(".")
                if scene == "*":
                    scene = ""  # halloween.* = every Halloween scene
                if src == key:
                    raise ConfigError(f"show type {key}: include: {ref} is its own scene")
                if src not in own:
                    if src == "studio":
                        continue
                    raise ConfigError(f"show type {key}: include: no show type {src!r}")
                if scene and scene not in own[src]:
                    raise ConfigError(f"show type {key}: include: {src} has no scene {scene!r}")
                if pct is None:
                    pct = 100
                if isinstance(pct, bool) or not isinstance(pct, (int, float)):
                    raise ConfigError(f"show type {key}: include: {ref}: weight must be a % number, not {pct!r}")
                for sk in ([scene] if scene else list(own[src])):
                    spec = own[src][sk] or FrozenDict()
                    w = spec.get("weight", 50)
                    try:
                        w = float(w) * float(pct) / 100.0
                    except (TypeError, ValueError):
                        w = 50.0 * float(pct) / 100.0
                    scenes[f"{src}.{sk}"] = FrozenDict({**spec, "weight": w})
                    self.scene_origin[(key, f"{src}.{sk}")] = (src, sk)
            self._scenes[key] = FrozenDict(scenes)

    def _add_studio(self, tree: Mapping, data: Mapping, st_cfg: Mapping) -> Mapping:
        """Studio looks -> look group 'studio', schemes -> studio.<key>,
        scenes -> show type 'studio' (settings.studio.show_type: off to leave out)."""
        if not any(data.values()):
            return tree
        out = dict(tree)
        if data["looks"]:
            looks = dict(tree.get("looks") or {})
            if "studio" in looks:
                raise ConfigError(f"{self.studio_path}: the shared looks already have a 'studio' entry; captured looks left out")
            looks["studio"] = dict(data["looks"])
            out["looks"] = looks
        if data["schemes"]:
            schemes = dict(tree.get("schemes") or {})
            for k, v in data["schemes"].items():
                schemes[f"studio.{k}"] = v
            out["schemes"] = schemes
        if data["scenes"] and st_cfg.get("show_type", True) not in (False, "off", None):
            types = dict(tree.get("show_types") or {})
            if "studio" in types:
                raise ConfigError(f"{self.studio_path}: a show type is already called 'studio'; saved scenes left out")
            types["studio"] = {"name": "Studio", "group": "studio",
                               "description": "Scenes saved in Studio mode (studio.yaml)",
                               "scenes": dict(data["scenes"])}
            out["show_types"] = types
        self.studio_counts = {k: len(v) for k, v in data.items()}
        return out

    def _migrate_luts(self, within: float) -> list[str]:
        """A flood that moved into a LUT group (lut: other name) brings the
        pairs saved under its own name along: they join the group's table,
        skipping any within replace_within of a pair the group already has.
        In memory only; the next save writes the group and drops the old table."""
        notes = []
        for name, f in self.floods.items():
            if not f.lut or f.lut == name or name not in self.lut_pairs or name in self.lut_groups():
                continue
            group = list(self.lut_pairs.get(f.lut, ()))
            old = self.lut_pairs.pop(name)
            added = 0
            for p in old:
                if all(distance(p.pixel, q.pixel) > max(within, 0.5) for q in group):
                    group.append(p)
                    added += 1
            self.lut_pairs[f.lut] = tuple(group)
            notes.append(f"{name}: {added} of {len(old)} pair(s) moved into LUT group {f.lut}")
        return notes

    def lut_members(self) -> dict[str, LutMember]:
        """Everything that uses a LUT group, enabled only, by name: floods,
        nodes (`node`) and, for a node whose segments differ, `node.Segment`."""
        out: dict[str, LutMember] = {}
        for name, f in self.floods.items():
            if f.lut and not f.disabled:
                out[name] = LutMember(name, "flood", f.lut)
        for name, n in self.nodes.items():
            if n.disabled:
                continue
            groups = {seg: n.lut_of(seg) for seg in n.segments}
            if not n.luts:
                if n.lut:
                    out[name] = LutMember(name, "node", n.lut, node=name)
                continue
            for seg, g in groups.items():
                if g:
                    out[f"{name}.{seg}"] = LutMember(f"{name}.{seg}", "segment", g, node=name, segment=seg)
        return out

    def lut_groups(self) -> dict[str, list[str]]:
        """LUT group (table) name -> its enabled members (floods, nodes, segments)."""
        out: dict[str, list[str]] = {}
        for name, m in self.lut_members().items():
            out.setdefault(m.group, []).append(name)
        return out

    @staticmethod
    def _node(name: str, n: Mapping) -> Node:
        if "host" not in n:
            raise ConfigError(f"nodes.wled.{name}: host: is missing")
        host = str(n["host"]).rstrip("/")
        if not host.startswith(("http://", "https://")):
            host = "http://" + host
        kind = str(n.get("kind", "string"))
        if kind not in NODE_KINDS:
            raise ConfigError(f"nodes.wled.{name}: kind must be one of {NODE_KINDS}, not {kind!r}")
        known = {"host", "kind", "bri", "disabled", "segments", "layouts", "parts", "matrix", "fallback", "lut", "luts", "all_segment", "node_uses_all"}
        luts = n.get("luts") or FrozenDict()
        if not isinstance(luts, Mapping):
            raise ConfigError(f"nodes.wled.{name}.luts: needs a map of segment name -> LUT group")
        all_seg = n.get("all_segment")
        if n.get("node_uses_all") and all_seg is None:
            raise ConfigError(f"nodes.wled.{name}.node_uses_all: needs all_segment")
        if all_seg is not None and all_seg not in (n.get("segments") or {}):
            raise ConfigError(f"nodes.wled.{name}.all_segment: {all_seg!r} must be one of its segments")
        return Node(
            name=name,
            host=host,
            kind=kind,
            bri=n.get("bri"),
            disabled=bool(n.get("disabled", False)),
            segments=n.get("segments") or FrozenDict({"Main": None}),
            layouts=n.get("layouts") or FrozenDict(),
            parts=n.get("parts") or FrozenDict(),
            matrix=n.get("matrix"),
            fallback=n.get("fallback"),
            lut=_lut_name(n.get("lut")),  # no key = no LUT
            luts=luts,
            all_segment=str(all_seg) if all_seg is not None else None,
            node_uses_all=bool(n.get("node_uses_all", False)),
            extra=FrozenDict({k: v for k, v in n.items() if k not in known}),
        )

    # ------------------------------------------------------------------
    def target(self, name: str) -> Target:
        if not isinstance(name, str):
            raise ConfigError(f"target {name!r} isn't a name (YAML reads on/off/yes/no as true/false: quote it)")
        if name in self.floods:
            return Target(name, "flood", flood=name)
        if name in self.spans:
            return Target(name, "span", nodes=self.spans[name])
        if name in self.nodes:
            return Target(name, "node", nodes=(name,))
        if "." in name:
            node, seg = name.split(".", 1)
            if node in self.nodes:
                n = self.nodes[node]
                known = set(n.segments or {}) | {k for lay in n.layouts.values() for k in lay}
                if seg not in known:
                    raise ConfigError(f"target {name!r}: node {node!r} has no segment {seg!r} "
                                      f"(it has {', '.join(sorted(known)) or 'none'}); target skipped")
                return Target(name, "segment", nodes=(node,), segment=seg)
        raise ConfigError(f"unknown target {name!r} (not a node, node.segment, span or flood)")

    def flood_lut(self, flood: str) -> FloodLut | None:
        """The flood's LUT, or None when it has no pairs (no correction)."""
        f = self.floods.get(flood)
        pairs = self.lut_pairs.get(f.lut) if f is not None and f.lut else None
        return FloodLut(pairs, self.lut_reach) if pairs else None

    def node_lut(self, node: str, segment: str | None = None) -> FloodLut | None:
        """The LUT for a node's segment, or None (no key, or no pairs yet)."""
        n = self.nodes.get(node)
        group = n.lut_of(segment) if n is not None else None
        pairs = self.lut_pairs.get(group) if group else None
        return FloodLut(pairs, self.lut_reach) if pairs else None

    def member_lut(self, member: str) -> FloodLut | None:
        m = self.lut_members().get(member)
        pairs = self.lut_pairs.get(m.group) if m else None
        return FloodLut(pairs, self.lut_reach) if pairs else None

    def enabled_nodes(self) -> list[Node]:
        return [n for n in self.nodes.values() if not n.disabled]

    def show_type(self, key: str) -> Mapping:
        st = self.show_types.get(key)
        if st is None:
            raise ConfigError(f"unknown show type {key!r}")
        return st

    def scenes(self, show_type: str) -> Mapping:
        self.show_type(show_type)  # unknown -> ConfigError
        return self._scenes.get(show_type) or FrozenDict()

    def origin(self, show_type: str, key: str) -> tuple[str, str]:
        """(show type, scene key) a scene really comes from (includes)."""
        return self.scene_origin.get((show_type, key), (show_type, key))

    def setting(self, name: str, default: Any = None) -> Any:
        return self.settings.get(name, default)


def load_config(config_dir: str = "config") -> Config:
    path = os.path.join(config_dir, "_config.yaml")
    tree = load_file(path)
    if not isinstance(tree, Mapping):
        raise ConfigError(f"{path}: top level must be a map")
    return Config(tree, config_dir)
