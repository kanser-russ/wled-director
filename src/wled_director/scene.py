"""Builds one scene: per-target WLED/flood state from the config.

  1. roll the scheme's roles lazily (first !pick primary rolls it)
  2. order zones so leads (follows / copy / !copy) come before followers
  3. choose each zone's look: scene > lead's companions > show type default
     > zone default > follow the lead's look > off
  4. merge layers per target:
       defaults > copy > look > on_strip/on_matrix > scene global > zone wled > animate
  5. resolve tags with this scene's PickMemory and the target's Context
  6. (payload.py) turn target states into one request per node

On each animate tick, `reroll:` slots are forgotten, the base layers are
re-resolved (unchanged picks and rolls come back the same), and the animate
layer is resolved fresh and merged on top.
"""
from __future__ import annotations

import random
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Callable

from .colors import to_hex, to_rgb
from .config import ENTRY_META, LOOK_META, Config, Target
from .flat import flatten, strip_bri, unknown_keys
from .frozen import FrozenDict
from .merge import merge, merge_all
from .picker import Cooldown, weighted_choice, weights_of
from .resolve import Context, PickMemory, has_random_tags, resolve
from .tags import Copy, ConfigError, Tag, parse_band

SCHEME_ROLES = ("primary", "secondary", "tertiary", "accent", "neutral")


def busyness_of(look: Mapping | None) -> float:
    if not look or look.get("busyness") is None:
        return 0.0
    try:
        return float(parse_band(look["busyness"]).nominal)
    except ConfigError:
        return 0.0


def _find_copy_zones(value: Any, out: set[str]) -> set[str]:
    if isinstance(value, Copy):
        out.add(value.zone)
    elif isinstance(value, Tag):
        for sub in (getattr(value, "base", None), getattr(value, "over", None), getattr(value, "arg", None)):
            if sub is not None and sub is not value:
                _find_copy_zones(sub, out)
    elif isinstance(value, Mapping):
        for v in value.values():
            _find_copy_zones(v, out)
    elif isinstance(value, (list, tuple)):
        for v in value:
            _find_copy_zones(v, out)
    return out


@dataclass
class ZonePlan:
    zone: str
    source: str  # scene | companion | type | zone | follow | off
    entry: Mapping = field(default_factory=FrozenDict)
    look_name: str | None = None
    look: Mapping | None = None
    copy: str | None = None
    scope: str = ""
    vary: bool = False
    knobs: tuple = ()
    rules_on: bool = True
    note: str = ""

    @property
    def active(self) -> bool:
        return self.source != "off"


@dataclass
class TargetState:
    zone: str
    target: Target
    kind: str  # string | strip | matrix | flood
    plan: ZonePlan
    pre_copy: tuple  # layers below the copy layer
    post_copy: tuple  # layers above it
    animate: Mapping | None = None
    state: dict = field(default_factory=dict)  # resolved, names not ids
    fallbacks: list = field(default_factory=list)  # [(look name, resolved seg)]

    def base_tree(self, copy_state: Mapping | None) -> Any:
        return merge_all(*self.pre_copy, copy_state, *self.post_copy)


class Scene:
    def __init__(
        self,
        config: Config,
        show_type: str,
        key: str,
        rng: random.Random | None = None,
        wildness: float | None = None,
        drift: Any = "follow",
        avoid_hues: tuple = (),
        look_cooldown: Cooldown | None = None,
        warn: Callable[[str], None] | None = None,
    ):
        self.config = config
        self.show_type_key = show_type
        scenes = config.scenes(show_type)
        if key not in scenes:
            raise ConfigError(f"show type {show_type!r} has no scene {key!r}")
        # an included scene (halloween.candle in xmas) keeps its own show
        # type's defaults, scheme and knobs
        self.origin_type, self.origin_key = config.origin(show_type, key)
        self.show_type: Mapping = config.show_type(self.origin_type)
        self.key = key
        self.spec: Mapping = scenes[key] or FrozenDict()
        self.name = str(self.spec.get("name") or key)
        self.description = self.spec.get("description") or ""
        self.seed = rng.getrandbits(32) if rng is not None else random.SystemRandom().getrandbits(32)
        self.rng = random.Random(self.seed)
        self.wildness = wildness
        # drift not given = it follows wildness (the old single-dial behaviour)
        self.drift = wildness if drift == "follow" else drift
        self.warnings: list[str] = []
        self._warn_cb = warn
        self.look_cooldown = look_cooldown
        self.memory = PickMemory()
        self.fixed = bool(self.spec.get("fixed", False))
        self.type_defaults: Mapping = self.show_type.get("defaults") or FrozenDict()

        scheme = self.spec.get("scheme")
        if isinstance(scheme, str):
            if scheme not in config.schemes:
                raise ConfigError(f"{show_type}.{key}: unknown scheme {scheme!r}")
            scheme = config.schemes[scheme]
        self.scheme: Mapping | None = scheme
        self.scene_knobs = self.spec.get("knobs") or FrozenDict()
        self.knob_layers = (self.scene_knobs, self.show_type.get("knobs") or FrozenDict(), config.knobs)
        if self.fixed:
            self.knob_layers = (FrozenDict({"freedom": 0, "animate": False, "matrix_2d": 0}),) + self.knob_layers
        self.rolls: dict = {}
        fallback_schemes = []
        for sch in (self.type_defaults.get("scheme"), config.defaults.get("scheme")):
            if isinstance(sch, str):
                if sch not in config.schemes:
                    raise ConfigError(f"default scheme {sch!r} isn't a scheme (shows/_shared.yaml or the show's schemes:)")
                sch = config.schemes[sch]
            if sch:
                fallback_schemes.append(sch)
        self.ctx = Context(
            config=config,
            rng=self.rng,
            memory=self.memory,
            scheme=self.scheme,
            wildness=wildness,
            drift=self.drift,
            fixed=self.fixed,
            knob_layers=self.knob_layers,
            rolls=self.rolls,
            avoid_hues=tuple(avoid_hues),
            fallback_schemes=tuple(fallback_schemes),
            warn=self.warn,
        )
        self.plans: dict[str, ZonePlan] = {}
        self.order: list[str] = []
        self._unknown_seen: set = set()
        self.targets: list[TargetState] = []
        self.zone_states: dict[str, dict] = {}
        self.duration = float(self._resolve_number(self.spec.get("duration"), "duration",
                                                    config.setting("default_duration", 150)))
        self.tick_count = 0
        self._build()
        self.animate_every = self._animate_every()

    # ------------------------------------------------------------------
    def warn(self, msg: str) -> None:
        full = f"{self.show_type_key}.{self.key}: {msg}"
        if full not in self.warnings:
            self.warnings.append(full)
            if self._warn_cb:
                self._warn_cb(full)

    def knob(self, name: str, default: Any = None, extra: tuple = ()) -> Any:
        for layer in extra + self.knob_layers:
            if layer and name in layer:
                return layer[name]
        return default

    def _resolve_number(self, value: Any, key: str, default: Any) -> Any:
        if value is None:
            return default
        return resolve(value, self.ctx.at(path=(key,)), (key,))

    # ---- zone order --------------------------------------------------------
    def _zone_entry(self, zone: str) -> tuple[Any, str]:
        zones = self.spec.get("zones") or FrozenDict()
        if zone in zones:
            return zones[zone], "scene"
        return None, ""

    def _deps(self, zone: str) -> set[str]:
        z = self.config.zones[zone]
        deps: set[str] = set()
        if z.follows:
            deps.add(z.follows)
        candidates = [self._zone_entry(zone)[0], (self.type_defaults.get("zones") or {}).get(zone), z.default]
        for e in candidates:
            if isinstance(e, Mapping):
                if e.get("copy"):
                    deps.add(str(e["copy"]))
                _find_copy_zones(e, deps)
                look = e.get("look")
                for name in self._look_candidates(look):
                    _find_copy_zones(self.config.looks.get(name), deps)
        deps.discard(zone)
        return {d for d in deps if d in self.config.zones}

    def _ordered_zones(self) -> list[str]:
        names = list(self.config.zones)
        deps = {z: self._deps(z) for z in names}
        done: list[str] = []
        visiting: set[str] = set()

        def visit(z: str) -> None:
            if z in done:
                return
            if z in visiting:
                self.warn(f"zones {sorted(visiting)} depend on each other (follows/copy loop)")
                return
            visiting.add(z)
            for d in sorted(deps[z], key=names.index):
                visit(d)
            visiting.discard(z)
            done.append(z)

        for z in names:
            visit(z)
        return done

    # ---- look choice -------------------------------------------------------
    def _look_candidates(self, look: Any) -> list[str]:
        if look is None:
            return []
        if isinstance(look, str):
            if look in self.config.menus:
                return [k for k, _ in weights_of(self.config.menus[look])]
            return [look]
        if isinstance(look, Mapping) or isinstance(look, (list, tuple)):
            out = []
            for k, _ in weights_of(look):
                out.extend(self._look_candidates(k))
            return out
        return []

    def _look_options(self, look: Any) -> list[tuple[str, float]]:
        return look_options(self.config, look)

    def _choose_look(self, zone: str, look: Any, rules_on: bool) -> str | None:
        options = [(n, w) for n, w in self._look_options(look) if w > 0]
        if not options:
            return None
        # a look's zones: list limits where it plays: menus skip it elsewhere,
        # a look named outright plays anyway with a warning
        fits = [(n, w) for n, w in options if self._look_fits(n, zone)]
        if len(options) == 1 or not fits:
            for n, _ in options:
                if not self._look_fits(n, zone):
                    self.warn(f"zone {zone}: look {n} is limited to zones "
                              f"{list(self.config.looks[n].get('zones'))}")
            if len(options) == 1:
                return options[0][0]
        else:
            options = fits
        cap = wildness_cap(self.config, self.wildness, self.knob("max_busyness"))
        rules = self.config.rules if (rules_on and self.knob("rules", True)) else {}
        chosen = [self.config.looks.get(p.look_name) or {} for p in self.plans.values() if p.active and p.look_name]

        def factor(name: str) -> float:
            look_spec = self.config.looks.get(name) or {}
            f = 1.0
            b = busyness_of(look_spec)
            if cap is not None:
                if b > cap + 10:
                    return 0.0
                if b > cap:
                    f *= 0.5
            if rules:
                if b > 60 and "max_busy_zones" in rules:
                    if sum(1 for c in chosen if busyness_of(c) > 60) >= int(rules["max_busy_zones"]):
                        return 0.0
                if look_spec.get("own_palette") and "own_palette_max" in rules:
                    if sum(1 for c in chosen if c.get("own_palette")) >= int(rules["own_palette_max"]):
                        return 0.0
                motion = look_spec.get("motion")
                for pair in rules.get("avoid") or ():
                    a, b2 = list(pair)[:2]
                    for c in chosen:
                        cm = c.get("motion")
                        if (motion, cm) in ((a, b2), (b2, a)):
                            return 0.0
            if self.look_cooldown is not None:
                f *= self.look_cooldown.factor(name)
            return f

        return weighted_choice(self.rng, dict(options), factor=factor)

    def _look_fits(self, name: str, zone: str) -> bool:
        zs = (self.config.looks.get(name) or {}).get("zones")
        return not zs or zone in zs

    def _matrix_swap(self, plan: ZonePlan) -> None:
        """matrix_2d: a chance the pixel tree swaps in a matching 2D look."""
        if plan.source not in ("follow", "type", "zone") or not plan.look_name:
            return
        targets = [self.config.target(t) for t in self.config.zones[plan.zone].targets]
        nodes = [self.config.nodes[t.nodes[0]] for t in targets if t.kind in ("node", "segment")]
        if not nodes or not all(n.kind == "matrix" for n in nodes):
            return
        chance = float(self.knob("matrix_2d", 0, plan.knobs) or 0)
        if chance <= 0 or self.rng.uniform(0, 100) >= chance:
            return
        base = self.config.looks.get(plan.look_name) or {}
        motion = base.get("motion")
        busy = busyness_of(base)
        cands = {}
        for name, lk in self.config.looks.items():
            dims = tuple(lk.get("dims") or ())
            if dims != ("2d",) or name == plan.look_name or not self._look_fits(name, plan.zone):
                continue
            if motion and lk.get("motion") not in (motion, None):
                continue
            if busyness_of(lk) > busy + 15:
                continue
            cands[name] = 1
        if cands:
            plan.look_name = weighted_choice(self.rng, cands)
            plan.look = self.config.looks[plan.look_name]
            plan.note = f"matrix_2d swapped in {plan.look_name}"

    def _plan(self, zone: str) -> ZonePlan:
        z = self.config.zones[zone]
        entry, source = self._zone_entry(zone)
        if source == "scene" and (entry is None or entry is False):
            return ZonePlan(zone, "off", note="off in this scene")
        lead = self.plans.get(z.follows) if z.follows else None
        if not source and lead and lead.active and lead.look:
            comp = (lead.look.get("companions") or {}).get(zone)
            if comp:
                entry, source = FrozenDict({"look": comp}), "companion"
        if not source:
            td = (self.type_defaults.get("zones") or {}).get(zone)
            if td is not None:
                entry, source = td, "type"
        if not source and z.default is not None:
            entry, source = z.default, "zone"
        if not source and lead and lead.active:
            entry, source = lead.entry, "follow"
        if not source or entry is None or entry is False:
            return ZonePlan(zone, "off", note="no look for this zone")
        if not isinstance(entry, Mapping):
            # shorthand: zone: look_name
            entry = FrozenDict({"look": entry})

        knobs = tuple(x for x in (entry.get("knobs"),) if x)
        rules_on = entry.get("rules", True) is not False
        plan = ZonePlan(zone, source, entry, knobs=knobs, rules_on=rules_on)
        plan.vary = str(entry.get("vary", z.vary or "")).lower() in ("target", "node")
        plan.scope = zone
        if source == "follow" and lead:
            plan.scope = lead.scope
            plan.look_name, plan.look = lead.look_name, lead.look
            plan.copy = lead.copy
            plan.vary = lead.vary
            plan.note = f"follows {lead.zone}"

        chance = entry.get("chance")
        if chance is not None:
            c = float(resolve(chance, self.ctx.at(zone=zone, path=("chance",)), ("chance",)))
            if c <= 0 or self.rng.uniform(0, 100) >= c:
                return ZonePlan(zone, "off", note=f"sat out (chance {c:g})")

        if source != "follow":
            if entry.get("copy"):
                plan.copy = str(entry["copy"])
            if entry.get("look") is not None:
                plan.look_name = self._choose_look(zone, entry["look"], rules_on)
                plan.look = self.config.looks.get(plan.look_name) if plan.look_name else None
                if plan.look_name and self.look_cooldown is not None:
                    self.look_cooldown.note(plan.look_name)
        self._matrix_swap(plan)
        return plan

    # ---- targets -----------------------------------------------------------
    def _target_kind(self, t: Target) -> str:
        if t.kind == "flood":
            return "flood"
        node = self.config.nodes[t.nodes[0]]
        if node.kind != "matrix":
            return node.kind
        if t.kind == "segment":
            geom = node.segments.get(t.segment)
            if geom is None:
                for lay in node.layouts.values():
                    if t.segment in lay:
                        geom = lay[t.segment]
            return "matrix" if isinstance(geom, Mapping) else "string"
        return "matrix"

    def _target_enabled(self, t: Target) -> bool:
        if t.kind == "flood":
            return not self.config.floods[t.flood].disabled
        return any(not self.config.nodes[n].disabled for n in t.nodes)

    def _labeled_layers(self, plan: ZonePlan, kind: str) -> list[tuple[str, Any]]:
        """The layers in merge order (later wins), each labeled, empty ones included.
        `copy` sits between the first (defaults) and the rest; see _layers."""
        look = plan.look or FrozenDict()
        body = FrozenDict({k: v for k, v in look.items() if k not in LOOK_META})
        entry = plan.entry or FrozenDict()
        implicit = FrozenDict({k: v for k, v in entry.items() if k not in ENTRY_META and k != "animate"})
        per_kind = "on_matrix" if kind == "matrix" else ("on_strip" if kind == "strip" else None)
        zone_cfg = self.config.zones[plan.zone]
        parts = merge(look.get("parts"), entry.get("parts")) if (look.get("parts") or entry.get("parts")) else None
        fl = lambda layer: flatten(layer, kind)  # noqa: E731 - flat keys -> seg (floods keep them flat)
        self._warn_unknown_keys(plan, implicit, entry.get("wled"), zone_cfg.wled, self.spec.get("global"))
        return [
            ("defaults", None if kind == "flood" else self.config.default_state),
            ("look", body),
            (f"look {per_kind}" if per_kind else "look on_strip/on_matrix", look.get(per_kind) if per_kind else None),
            (f"zone entry {per_kind}" if per_kind else "zone entry on_strip/on_matrix",
             fl(entry.get(per_kind)) if per_kind else None),
            ("scene global", fl(self.spec.get("global"))),
            ("zone wled (zones.yaml)", fl(zone_cfg.wled)),
            ("zone entry keys", fl(implicit)),
            ("zone entry wled", fl(entry.get("wled"))),
            ("parts", FrozenDict({"parts": parts}) if parts else None),
        ]

    def _warn_unknown_keys(self, plan: ZonePlan, *layers: Any) -> None:
        for layer in layers:
            for k in unknown_keys(layer):
                tag = (plan.zone, k)
                if tag not in self._unknown_seen:
                    self._unknown_seen.add(tag)
                    self.warn(f"zone {plan.zone}: unknown key {k!r} (not a flat WLED key like fx, col, sx, bri; ignored)")

    def _layers(self, plan: ZonePlan, kind: str) -> tuple[tuple, tuple]:
        labeled = self._labeled_layers(plan, kind)
        pre = (labeled[0][1],) if labeled[0][1] else ()
        return pre, tuple(v for _, v in labeled[1:] if v)

    def _menus_in(self, look: Any) -> list[str]:
        """Names of the menus a zone's `look:` goes through (it may nest menus)."""
        if isinstance(look, str):
            if look in self.config.menus:
                return [look] + [m for k, _ in weights_of(self.config.menus[look]) for m in self._menus_in(k)]
            return []
        if isinstance(look, (Mapping, list, tuple)):
            return [m for k, _ in weights_of(look) for m in self._menus_in(k)]
        return []

    def trail(self) -> dict:
        """How the scene YAML became what's playing, per zone (for the review log):
        the plan (where the look came from, the choice and its odds), the layers that
        applied in order, copy, animate, fallbacks, and the final resolved state."""
        out: dict = {}
        cap = wildness_cap(self.config, self.wildness, self.knob("max_busyness"))
        for ts in self.targets:
            plan = ts.plan
            z = out.setdefault(ts.zone, {
                "source": plan.source, "note": plan.note, "look": plan.look_name,
                "look_options": [{"look": n, "weight": w, "busyness": round(busyness_of(self.config.looks.get(n) or {}), 1),
                                  "fits_zone": self._look_fits(n, ts.zone),
                                  "look_limited_to_zones": list((self.config.looks.get(n) or {}).get("zones") or []) or None,
                                  "picked": n == plan.look_name}
                                 for n, w in self._look_options((plan.entry or {}).get("look"))]
                if (plan.entry or {}).get("look") is not None and plan.source != "follow" else None,
                "menus_used": list(dict.fromkeys(self._menus_in((plan.entry or {}).get("look")))) or None,
                "picked_from_menu": plan.look_name if self._menus_in((plan.entry or {}).get("look")) else None,
                "busyness_cap": cap, "copy": plan.copy, "knobs": [dict(k) for k in plan.knobs] or None,
                "targets": {},
            })
            layers = []
            for label, tree in self._labeled_layers(plan, ts.kind):
                if tree:
                    layers.append({label: tree})
                if label == "defaults" and plan.copy:
                    layers.append({f"copy of zone {plan.copy}": "(its resolved state, minus parts)"})
            if ts.animate:
                layers.append({"animate": ts.animate})
            z["targets"][ts.target.name] = {
                "kind": ts.kind, "layers_in_order": layers,
                "fallbacks_ready": [n for n, _ in ts.fallbacks],
                "resolved_state": ts.state,
            }
        return out

    def _build(self) -> None:
        for name in (self.spec.get("zones") or {}):
            if name not in self.config.zones:
                self.warn(f"zones: {name!r} is not a zone in zones.yaml, ignored "
                          "(scenes drive zones; to use a node or segment, define a one-target zone)")
        self.order = self._ordered_zones()
        for zone in self.order:
            self._build_zone(zone)

    def _build_zone(self, zone: str) -> None:
        plan = self._plan(zone)
        self.plans[zone] = plan
        if not plan.active:
            return
        first = True
        for tname in self.config.zones[zone].targets:
            try:
                t = self.config.target(tname)
            except ConfigError as e:
                self.warn(f"zone {zone}: {e}")
                continue
            if not self._target_enabled(t):
                continue
            kind = self._target_kind(t)
            pre, post = self._layers(plan, kind)
            animate = None
            anim_spec = self.spec.get("animate")
            if isinstance(anim_spec, Mapping):
                animate = merge((anim_spec.get("global") or None), (anim_spec.get("zones") or {}).get(zone)) or None
                if animate:
                    animate, had_bri = strip_bri(flatten(animate, kind))
                    if had_bri:
                        self.warn(f"zone {zone}: animate can't change bri (brightness isn't animated); removed")
            ts = TargetState(zone, t, kind, plan, pre, post, animate if animate else None)
            self._resolve_target(ts, first=first)
            self.targets.append(ts)
            if first:
                self.zone_states[zone] = ts.state
                first = False
        if self.fixed and plan.source == "scene":
            for ts in self.targets:
                if ts.zone == zone:
                    found = has_random_tags(ts.base_tree(None))
                    if found:
                        self.warn(f"fixed scene, zone {zone} still has random tags {found[:3]} (played at nominal)")
                    break

    def repick_wild_looks(self) -> list[str]:
        """Wildness was lowered: re-pick the look of every zone whose menu-picked
        look is now past the hard cut (busyness > cap + 10), and of the zones
        following it. The scene, its colours and the other zones stay. Returns
        the zones that changed."""
        cap = wildness_cap(self.config, self.wildness)
        if cap is None:
            return []
        hot = []
        for zone in self.order:
            p = self.plans.get(zone)
            if p is None or not p.active or p.source == "follow" or not p.look_name:
                continue
            entry = p.entry if isinstance(p.entry, Mapping) else {}
            if entry.get("look") is None or busyness_of(p.look) <= cap + 10:
                continue
            try:
                opts = [n for n, w in self._look_options(entry["look"]) if w > 0]
            except ConfigError:
                continue
            if len(opts) > 1:
                hot.append(zone)
        redo = set(hot)
        for zone in self.order:  # followers of a changed zone follow its new look
            p = self.plans.get(zone)
            z = self.config.zones[zone]
            if p is not None and z.follows in redo and p.source in ("follow", "companion"):
                redo.add(zone)
        if not redo:
            return []
        self.targets = [ts for ts in self.targets if ts.zone not in redo]
        for zone in self.order:
            if zone in redo:
                self.zone_states.pop(zone, None)
                self._build_zone(zone)
        return [z for z in self.order if z in redo]

    def _target_ctx(self, ts: TargetState, rolls: dict | None = None) -> Context:
        plan = ts.plan
        look = plan.look or {}
        wk = look.get("wild_keys")
        scope = plan.scope + (f"/{ts.target.name}" if plan.vary else "")
        knob_layers = plan.knobs + self.knob_layers
        return self.ctx.at(
            zone=ts.zone,
            target=ts.target.name,
            look=plan.look_name,
            look_wild_keys=tuple(wk) if wk is not None else None,
            scope=scope,
            knob_layers=knob_layers,
            rolls=self.rolls if rolls is None else rolls,
            zone_states=self.zone_states,
            prev_state=ts.state or None,
        )

    def _resolve_target(self, ts: TargetState, first: bool, animate: bool = False,
                        tick_rolls: dict | None = None) -> None:
        ctx = self._target_ctx(ts)
        copy_state = None
        if ts.plan.copy:
            copy_state = self.zone_states.get(ts.plan.copy)
            if copy_state is None:
                self.warn(f"zone {ts.zone}: copy: {ts.plan.copy} isn't lit in this scene; nothing copied")
            else:
                copy_state = {k: v for k, v in copy_state.items() if k != "parts"}
        tree = ts.base_tree(copy_state)
        try:
            state = resolve(tree, ctx)
            if animate and ts.animate:
                actx = self._target_ctx(ts, rolls=tick_rolls if tick_rolls is not None else {})
                state = merge(state, resolve(ts.animate, actx))
                state = _thaw_merge(state)
        except ConfigError as e:
            self.warn(f"zone {ts.zone}, target {ts.target.name}: {e}")
            state = resolve(merge_all(*ts.pre_copy), ctx) if ts.pre_copy else {}
        ts.state = state
        if not ts.fallbacks and ts.kind != "flood":
            ts.fallbacks = self._fallbacks(ts, ctx)

    def _fallbacks(self, ts: TargetState, ctx: Context) -> list:
        names = []
        look = ts.plan.look or {}
        if look.get("fallback"):
            names.append(look["fallback"])
        for n in ts.target.nodes:
            nf = self.config.nodes[n].fallback
            if nf:
                names.append(nf)
        tf = self.type_defaults.get("fallback")
        if isinstance(tf, Mapping) and tf.get("look"):
            names.append(tf["look"])
        elif isinstance(tf, str):
            names.append(tf)
        out = []
        for name in names:
            lk = self.config.looks.get(name)
            if lk is None:
                self.warn(f"fallback look {name!r} doesn't exist")
                continue
            body = {k: v for k, v in lk.items() if k not in LOOK_META}
            try:
                st = resolve(merge_all(self.config.default_state, body), ctx.at(look=name))
            except ConfigError as e:
                self.warn(f"fallback look {name}: {e}")
                continue
            segs = st.get("seg") or [{}]
            out.append((name, segs[0]))
        return out

    # ---- animate -----------------------------------------------------------
    def _animate_every(self) -> float | None:
        spec = self.spec.get("animate")
        if spec is None or not self.knob("animate", True):
            return None
        if isinstance(spec, (int, float)) and not isinstance(spec, bool):
            every: Any = spec
        elif isinstance(spec, Mapping):
            every = spec.get("every")
        else:
            every = None
        if every is None:
            return None
        v = float(resolve(every, self.ctx.at(path=("every",)), ("every",)))
        return v if v > 0 else None

    def tick(self) -> None:
        """One animate tick: forget `reroll:` slots, re-resolve, lay animate on top."""
        spec = self.spec.get("animate")
        reroll = spec.get("reroll") if isinstance(spec, Mapping) else None
        if reroll:
            self.memory.reroll([str(s) for s in reroll])
        self.tick_count += 1
        tick_rolls: dict = {}
        firsts: set[str] = set()
        for ts in self.targets:
            first = ts.zone not in firsts
            firsts.add(ts.zone)
            self._resolve_target(ts, first, animate=True, tick_rolls=tick_rolls)
            if first:
                self.zone_states[ts.zone] = ts.state

    # ---- reporting ---------------------------------------------------------
    def roles(self) -> dict[str, str]:
        """Scheme roles picked so far, as #rrggbb (for MQTT status/show)."""
        out = {}
        for role, values in self.memory.slots.items():
            if not values:
                continue
            rgb = to_rgb(values[0], self.config.colors)
            if rgb is not None and (role in SCHEME_ROLES or (self.scheme and role in self.scheme)):
                out[role] = "#" + to_hex(rgb).lower()
        return out

    def looks(self) -> dict[str, str]:
        out = {}
        for z in self.order:
            p = self.plans[z]
            if p.active:
                out[z] = p.look_name or (f"copy of {p.copy}" if p.copy else "custom")
        return out

    def looks_info(self) -> dict[str, str]:
        """Per zone: the look key and its busyness, like "xmas.candy_cane_chase - W55"."""
        out = {}
        for z in self.order:
            p = self.plans[z]
            if not p.active:
                continue
            if not p.look_name:
                out[z] = f"copy of {p.copy}" if p.copy else "custom"
                continue
            out[z] = f"{p.look_name} - W{round(busyness_of(p.look)):g}"
        return out

    def primary_hue(self) -> float | None:
        from .colors import rgb_to_hue

        vals = self.memory.slots.get("primary")
        if not vals:
            return None
        rgb = to_rgb(vals[0], self.config.colors)
        if rgb is None or max(rgb) - min(rgb) < 40:
            return None  # white-ish, no hue to remember
        return rgb_to_hue(rgb)


def _thaw_merge(v: Any) -> Any:
    from .frozen import thaw

    return thaw(v)


def look_options(config: Config, look: Any) -> list[tuple[str, float]]:
    """Flatten a look/menu/inline map to [(look, weight)]."""
    if isinstance(look, str):
        if look in config.menus:
            return look_options(config, config.menus[look])
        if look not in config.looks:
            raise ConfigError(f"unknown look or menu {look!r}")
        return [(look, 1.0)]
    out: list[tuple[str, float]] = []
    pairs = weights_of(look)
    total = sum(w for _, w in pairs) or 1.0
    for k, w in pairs:
        if w <= 0:
            continue
        sub = look_options(config, k)
        sub_total = sum(sw for _, sw in sub) or 1.0
        out.extend((name, w / total * sw / sub_total) for name, sw in sub)
    return out


def scene_wildness(config: Config, show_type: str, key: str) -> float:
    """How busy a scene is, 0..100: its own `wildness:` rating, else the busiest
    zone's weighted-average look busyness (scene looks, then the show type's
    default looks). Colour-only scenes rate 0."""
    origin_type, _ = config.origin(show_type, key)
    spec = config.scenes(show_type).get(key) or {}
    manual = spec.get("wildness")
    if manual is not None:
        try:
            return float(manual)
        except (TypeError, ValueError):
            raise ConfigError(f"{show_type}.{key}: wildness {manual!r} isn't a number 0..100")
    defaults = ((config.show_type(origin_type).get("defaults") or {}).get("zones")) or {}
    zones = dict(defaults)
    for zone, entry in (spec.get("zones") or {}).items():
        merged = dict(zones.get(zone) or {})
        if isinstance(entry, Mapping):
            merged.update(entry)
        zones[zone] = merged
    best = 0.0
    for entry in zones.values():
        look = entry.get("look") if isinstance(entry, Mapping) else None
        if look is None:
            continue
        try:
            opts = [(n, w) for n, w in look_options(config, look) if w > 0]
        except ConfigError:
            continue
        total = sum(w for _, w in opts)
        if total > 0:
            best = max(best, sum(w * busyness_of(config.looks.get(n)) for n, w in opts) / total)
    return best


def wildness_cap(config: Config, wildness: float | None, max_busy: Any = None) -> float | None:
    """The busyness ceiling: the wildness dial and/or the max_busyness knob (lowest wins)."""
    cap = None if wildness is None else float(wildness)
    if max_busy is None:
        max_busy = config.knobs.get("max_busyness")
    if max_busy is not None:
        cap = float(max_busy) if cap is None else min(cap, float(max_busy))
    return cap


def pick_scene(config: Config, show_type: str, rng: random.Random, cooldown: Cooldown | None = None,
               banned: set | None = None, wildness: float | None = None) -> str | None:
    scenes = config.scenes(show_type)
    options = {}
    for k, s in scenes.items():
        w = (s or {}).get("weight", 50)
        try:
            w = float(w)
        except (TypeError, ValueError):
            w = 50.0
        if banned and k in banned:
            continue
        options[k] = w
    cap = wildness_cap(config, wildness)
    rated = {k: scene_wildness(config, show_type, k) for k in options} if cap is not None else {}

    def factor(k):
        f = 1.0
        if cap is not None:
            b = rated[k]
            if b > cap + 10:
                return 0.0
            if b > cap:
                f *= 0.5
        return f * (cooldown.factor(k) if cooldown else 1.0)

    return weighted_choice(rng, options, factor=factor)
