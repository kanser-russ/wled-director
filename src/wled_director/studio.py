"""Studio mode: find looks that go together, from Home Assistant.

Hold the current scene, then try looks zone by zone, or design a look on a
reference WLED node in its own web UI and have the director mirror it live
onto whole zones (through the normal per-node fitting: effect names looked
up per node, fallbacks, geometry, flood LUT). Good combinations are
captured into config/studio.yaml (studio_file.py).

Everything goes through the director's own MQTT topics, announced to Home
Assistant by discovery (mqtt.py announce_studio):

  wled_director/studio/set             ON / OFF     switch "Studio"
  wled_director/studio/reference       node name    select "Studio reference WLED" (Disabled = no reference)
  wled_director/studio/ref_scale       ON / OFF     switch "Studio scale reference brightness" (default off)
  wled_director/studio/name            text         text "Studio name"
  wled_director/studio/ref_look        look name    select "Studio reference look" (load a capture onto the reference)
  wled_director/studio/next_ref_look   any          button "Next reference look"
  wled_director/studio/capture_look    any          button "Capture look"
  wled_director/studio/capture_colors  any          button "Capture colors"
  wled_director/studio/zone            zone name    select "Studio zone"
  wled_director/studio/look            look name    select "Studio look" (Disabled / Scene / Off /
                                                    Mirror Reference / Hold Mirror / Color / a look)
  wled_director/studio/next_look       any          button "Next look"
  wled_director/studio/flood_light     HA JSON      light "Studio flood color" (flood zones)
  wled_director/studio/flood_slot      slot         select "Studio flood color slot"
  wled_director/studio/clear           any          button "Clear all"
  wled_director/studio/save_scene      any          button "Save as scene"
  wled_director/studio/delete          any          button "Delete named capture"

Studio on: the scene and animate timers pause and the current scene becomes
the baseline. Every zone starts Disabled: Studio doesn't touch it, so zones
that overlap can't walk on each other. A zone is taken over deliberately,
by picking its Look (a look, Scene, Off, Mirror Reference) or a flood
colour, and handed back by picking Disabled (or Clear all). The reference node is left alone
entirely (the director never sends to it) so it can be edited in WLED.
Look "Mirror Reference" on a zone: the director listens to the reference's /ws
websocket (WLED pushes every change, nothing is polled) and sends the
reference's main segment to that zone. Several zones can mirror at once.
Look "Hold Mirror" keeps the zone at the last mirrored state (frozen), so
one zone can be built, then the next zone built against it.
Clear all: mirrors off, picks dropped, every zone back to the baseline.
Studio off (or settings.studio.timeout minutes with no Studio control
touched and no change on the reference): a fresh scene of whatever the show
type is by then starts (disabled = lights off). Show type changes from HA
while Studio is on are kept and apply when it ends. With the show type
disabled, Studio starts from a blank baseline (every zone off).
"""
from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import datetime
from typing import TYPE_CHECKING, Any

from . import studio_file
from .calibrate import light_state, parse_light
from .colors import to_rgb
from .config import LOOK_META
from .frozen import FrozenDict, freeze, thaw
from .scene import TargetState, ZonePlan, _find_copy_zones
from .tags import Dim, Tag
from .tags import Pick as _Pick

if TYPE_CHECKING:
    from .director import Director

PIXEL, FLOOD = "pixel", "flood"
DISABLED_OPT = "Disabled"  # Look: Studio doesn't touch the zone / Reference WLED: no node held
COLOR_OPT = "Color"        # Look of a flood zone given its own colour
# under a look picked in Studio: template looks (no col of their own) get the
# held scene's colours (see Studio._colors_layer)
COLORS_LAYER = FrozenDict({"seg": (FrozenDict({"col": (_Pick("primary"), _Pick("secondary"), _Pick("accent"))}),)})
SCENE_OPT, OFF_OPT, MIRROR_OPT, HOLD_OPT = "Scene", "Off", "Mirror Reference", "Hold Mirror"
SLOTS = ("Primary", "Secondary", "Tertiary")
# reference segment keys a mirror (and Capture look) carries over by default
MIRROR_KEYS = ("fx", "pal", "col", "sx", "ix", "c1", "c2", "c3", "o1", "o2", "o3", "si")


@dataclass
class Pick:
    """A zone's Studio override. kind: look | off | state (frozen mirror) | flood."""
    kind: str
    look: str | None = None
    state: dict | None = None
    label: str = ""


@dataclass
class View:
    """What PayloadBuilder needs from a scene: just its targets."""
    targets: list


class Studio:
    def __init__(self, director: "Director"):
        self.d = director
        self.active = False
        self.baseline = None  # the Scene held when Studio started
        self.ref_scale = False  # apply Brightness Scale to the reference node too (switch, default off)
        self.last_active = 0.0  # last Studio control or reference change (inactivity timeout)
        # selections (survive leaving Studio, not restarts)
        self.reference: str | None = None
        self.ref_off = False  # Reference WLED = None
        self._ref_init = False
        self.zone: str | None = None
        self.name = ""
        self.ref_look_name: str | None = None  # last look loaded onto the reference
        self.slot = SLOTS[0]
        # per Studio session
        self.mirrors: list[str] = []
        self.picks: dict[str, Pick] = {}
        self.recent: list[str] = []  # zones, most recently changed first (wins on overlaps)
        self.ref_state: dict | None = None
        self.ref_connected = False
        self.message = ""
        self.warnings: list[str] = []
        self.last_capture: dict | None = None
        self.dirty = False
        self._ws_task: asyncio.Task | None = None
        self._link_server = None
        self._push_task: asyncio.Task | None = None
        self._lock = asyncio.Lock()
        self._ws_warned = False
        self._warn_changed = False

    # ---- settings / choices --------------------------------------------------
    @property
    def cfg(self):
        return self.d.config.setting("studio") or {}

    def nodes(self) -> list[str]:
        return [n.name for n in self.d.config.enabled_nodes()]

    def zones(self) -> list[str]:
        return list(self.d.config.zones)

    def zone_kind(self, zone: str | None) -> str:
        z = self.d.config.zones.get(zone) if zone else None
        if z is None or not z.targets:
            return PIXEL
        return FLOOD if all(t in self.d.config.floods for t in z.targets) else PIXEL

    def looks(self) -> list[str]:
        private = self.d.config.scene_private  # one scene's own looks: not for Studio
        return sorted(n for n in self.d.config.looks if n not in private)

    def zone_looks(self, zone: str | None) -> list[str]:
        """Looks offered for a zone: a look's `zones:` list limits where it
        shows up, and 2D-only looks need a matrix in the zone."""
        if zone is None:
            return self.looks()
        flat = not self._matrix_zone(zone)
        out = []
        for n in self.looks():
            lk = self.d.config.looks[n]
            if flat and tuple(lk.get("dims") or ()) == ("2d",):
                continue
            zs = lk.get("zones")
            if zs and zone not in zs:
                continue
            out.append(n)
        return out

    def look_options(self) -> list[str]:
        """The Look select (re-announced when the Zone select changes)."""
        base = [DISABLED_OPT, SCENE_OPT, OFF_OPT, MIRROR_OPT, HOLD_OPT]
        if self.zone_kind(self.zone) == FLOOD:
            return base + [COLOR_OPT]  # floods take a colour, not a look
        return base + self.zone_looks(self.zone)

    def selections(self) -> None:
        nodes, zones = self.nodes(), self.zones()
        if not self._ref_init:
            self._ref_init = True
            # Disabled unless settings.studio.reference names a node
            self.ref_off = self.cfg.get("reference") not in self.nodes()
        if self.ref_off:
            self.reference = None
        else:
            for want in (self.reference, self.cfg.get("reference"), nodes[0] if nodes else None):
                if want in nodes:
                    self.reference = want
                    break
            else:
                self.reference = None
        for want in (self.zone, self.cfg.get("zone"), zones[0] if zones else None):
            if want in zones:
                self.zone = want
                break
        else:
            self.zone = None
        slot = str(self.cfg.get("flood_slot", "")).title()
        if self.slot not in SLOTS:
            self.slot = slot if slot in SLOTS else SLOTS[0]

    def _matrix_zone(self, zone: str) -> bool:
        """True when any of the zone's targets is a 2D matrix area."""
        from types import SimpleNamespace

        from .scene import Scene

        if zone not in self.d.config.zones:
            return False
        probe = SimpleNamespace(config=self.d.config)
        for tname in self.d.config.zones[zone].targets:
            try:
                t = self.d.config.target(tname)
            except Exception:  # noqa: BLE001
                continue
            if t.kind != "flood" and Scene._target_kind(probe, t) == "matrix":
                return True
        return False

    # ---- MQTT ------------------------------------------------------------------
    def handle(self, topic: str, payload: str) -> list:
        """Handle a studio/* topic. Returns coroutines to await."""
        sub = topic.split("/", 1)[1] if "/" in topic else ""
        todo: list = []
        self.selections()
        self.last_active = time.monotonic()
        if sub == "set":
            on = payload.strip().upper() in ("ON", "1", "TRUE")
            if on and not self.active:
                todo.append(self.enter())
            elif not on and self.active:
                todo.append(self.leave("switched off"))
        elif sub == "reference" and (payload in self.nodes() or payload == DISABLED_OPT):
            target = None if payload == DISABLED_OPT else payload
            if target != self.reference:
                todo.append(self.set_reference(target))
        elif sub == "ref_scale":
            on = payload.strip().upper() in ("ON", "1", "TRUE")
            if on != self.ref_scale:
                self.ref_scale = on
                if self.active and self.reference and self.ref_look_name and self._have_ref():
                    todo.append(self.load_ref_look(self.ref_look_name))
        elif sub == "name":
            self.name = payload.strip()
        elif sub == "zone" and payload in self.zones():
            if payload != self.zone:
                self.zone = payload
                self.d.announce_studio()  # the Look select lists this zone's looks
        elif sub == "flood_slot" and payload in SLOTS:
            self.slot = payload
            if self.active and any(self.zone_kind(z) == FLOOD for z in self.mirrors):
                self.dirty = True
        elif not self.active:
            if sub in ("look", "next_look", "ref_look", "next_ref_look", "flood_light", "clear", "capture_look",
                       "capture_colors", "save_scene"):
                self.message = "Turn Studio on first"
        elif sub == "look" and self.zone:
            self.pick_look(self.zone, payload)
        elif sub == "next_look" and self.zone:
            self.next_look(self.zone)
        elif sub == "ref_look" and payload in self.ref_looks():
            todo.append(self.load_ref_look(payload))
        elif sub == "next_ref_look":
            names = self.ref_looks() if self._have_ref() else []
            if not names:
                if self.reference:
                    self.message = "No captured looks in studio.yaml yet"
            else:
                cur = self.ref_look_name
                todo.append(self.load_ref_look(names[(names.index(cur) + 1) % len(names) if cur in names else 0]))
        elif sub == "flood_light" and self.zone:
            self.flood_light(self.zone, payload)
        elif sub == "clear":
            todo.append(self.clear())
        elif sub == "capture_look":
            todo.append(self.capture_look())
        elif sub == "capture_colors":
            todo.append(self.capture_colors())
        elif sub == "save_scene":
            todo.append(self.save_scene())
        if sub == "delete":
            self.delete()
        self.publish()
        return todo

    async def bri_changed(self) -> None:
        """Brightness Scale moved while Studio is on: picked and mirrored zones re-send, and
        the reference follows if its switch is on and a look is loaded on it."""
        self.dirty = True  # picked and mirrored zones re-send at the new level
        if self.ref_scale and self.reference and self.ref_look_name and self._have_ref():
            await self.load_ref_look(self.ref_look_name)

    # ---- enter / leave -----------------------------------------------------------
    async def enter(self) -> None:
        if self.d.cal.active:
            await self.d.cal.leave("Studio started")
        self.selections()
        self.active = True
        self.last_active = time.monotonic()
        self.baseline = self.d.scene or self._blank_scene()
        if self.baseline is None:
            self.active = False
            self.message = "No show type has a scene to start from"
            self.d.log.error(f"studio: {self.message}")
            self.publish()
            return
        self.mirrors, self.picks, self.recent, self.warnings = [], {}, [], []
        if self.reference:
            self.d.nodes.skip.add(self.reference)
        self.message = f"Holding {self.baseline.name}"
        self.d.log.info(f"studio ON: holding {self.baseline.show_type_key}.{self.baseline.key}, "
                        f"reference {self.reference or 'disabled'}; scene timers paused")
        self.publish()

    def _blank_scene(self):
        """Neutral baseline when no scene is playing (show type disabled):
        every zone off, colour picks from the default show type's scheme."""
        from .scene import Scene

        types = list(self.d.config.show_types)
        for st in (self.d.show_type, self.d.config.setting("default_show_type"), *types):
            if st in self.d.config.show_types and self.d.config.scenes(st):
                break
        else:
            return None
        try:
            scene = Scene(self.d.config, st, next(iter(self.d.config.scenes(st))), rng=self.d.rng)
        except Exception as e:  # noqa: BLE001
            self.d.log.error(f"studio: couldn't build a blank baseline: {e}")
            return None
        scene.targets = []
        scene.zone_states = {}
        scene.plans = {z: ZonePlan(z, "off", note="blank") for z in scene.order}
        scene.key, scene.name = "blank", "Blank (show type was off)"
        # colours (Colors: Scene) come from the show type's default scheme,
        # not from whichever scene the blank was built from
        scene.scheme = None
        scene.ctx = scene.ctx.at(scheme=None)
        self.dirty = True  # take the nodes now (they were off)
        return scene

    async def leave(self, why: str) -> None:
        if not self.active:
            return
        self.active = False
        await self._stop_ws()
        self.d.nodes.skip.discard(self.reference)
        self.mirrors, self.picks, self.recent, self.warnings = [], {}, [], []
        self.baseline = None
        self.message = f"Off ({why})"
        self.d.log.info(f"studio OFF ({why}); show type {self.d.show_type} resumes")
        self.d.resume_after_calibration()
        self.publish()

    async def tick(self) -> None:
        minutes = self.cfg.get("timeout", 120)
        if minutes not in (None, False, "off", 0) and time.monotonic() - self.last_active > float(minutes) * 60:
            await self.leave(f"nothing touched for {minutes} min")

    async def flush(self) -> None:
        """Once per loop pass: one send for everything that changed."""
        if self.active and self.dirty:
            self.dirty = False
            await self.push()

    async def set_reference(self, name: str | None) -> None:
        old = self.reference
        self.ref_off = name is None
        self.reference = name
        if not self.active:
            return
        if old:
            self.d.nodes.skip.discard(old)
            if old in self.d.nodes.status:
                self.d.nodes.status[old].last_sent = None  # gets the Studio state back
        self.ref_state = None
        if name is None:
            for zone in list(self.mirrors):
                self.set_mirror(zone, False)  # keep each zone's last mirrored state
            await self._stop_ws()
            self.message = "Reference disabled"
            self.dirty = True
            return
        self.d.nodes.skip.add(name)
        if self._ws_task is not None:
            await self._stop_ws()
            self._start_ws()
        self.message = f"Reference {name}"
        self.dirty = True

    def _have_ref(self) -> bool:
        if self.reference:
            return True
        self.message = "Pick a Reference WLED first"
        return False

    # ---- picks -------------------------------------------------------------------
    def _touch(self, zone: str) -> None:
        if zone in self.recent:
            self.recent.remove(zone)
        self.recent.insert(0, zone)
        self.dirty = True

    def set_mirror(self, zone: str, on: bool) -> None:
        if on and zone not in self.mirrors:
            self.mirrors.append(zone)
            self._touch(zone)
            self.message = f"Mirroring {self.reference} onto {zone}"
            if self._ws_task is None:
                self._start_ws()
        elif not on and zone in self.mirrors:
            frozen = self._mirror_state(zone)
            self.mirrors.remove(zone)
            if frozen is not None:
                self.picks[zone] = Pick("flood" if self.zone_kind(zone) == FLOOD else "state",
                                        state=frozen, label="frozen mirror")
            self._touch(zone)
            self.message = f"{zone} keeps the last mirrored state"
            if not self.mirrors:
                asyncio.ensure_future(self._stop_ws())

    def _manual(self, zone: str) -> None:
        """A manual pick replaces a mirror on that zone."""
        if zone in self.mirrors:
            self.mirrors.remove(zone)
            if not self.mirrors:
                asyncio.ensure_future(self._stop_ws())

    def pick_look(self, zone: str, look: str) -> None:
        flood = self.zone_kind(zone) == FLOOD
        if look == MIRROR_OPT:
            if zone not in self.mirrors and self._have_ref():
                self.set_mirror(zone, True)
            return
        if look == HOLD_OPT:
            if zone in self.mirrors:
                self.set_mirror(zone, False)
            elif not (self.picks.get(zone) and self.picks[zone].label == "frozen mirror"):
                self.message = f"{zone} isn't mirroring: pick Mirror Reference first"
            return
        if look == DISABLED_OPT:
            self._manual(zone)
            self.picks.pop(zone, None)
            if zone in self.recent:
                self.recent.remove(zone)
            self.message = f"{zone} is back to the scene (Studio isn't touching it)"
            self.dirty = True
            return
        if look == SCENE_OPT or (look == COLOR_OPT and flood):
            # take the zone over, playing the held scene's look
            self._manual(zone)
            self.picks[zone] = Pick("scene", label=SCENE_OPT)
        elif look == OFF_OPT:
            self._manual(zone)
            self.picks[zone] = Pick("off", label=OFF_OPT)
        elif look in self.d.config.looks:
            if flood:
                self.message = "Floods take a colour, not a look"
                return
            self._manual(zone)
            self.picks[zone] = Pick("look", look=look, label=look)
        else:
            return
        self._touch(zone)

    def next_look(self, zone: str) -> None:
        if self.zone_kind(zone) == FLOOD:
            self.message = "Floods take a colour, not a look"
            return
        names = self.zone_looks(zone)
        if not names:
            return
        cur = self.current_look(zone)
        i = (names.index(cur) + 1) % len(names) if cur in names else 0
        self.pick_look(zone, names[i])

    def flood_light(self, zone: str, payload: str) -> None:
        if self.zone_kind(zone) != FLOOD:
            self.message = f"{zone} isn't a flood zone"
            return
        rgb, bri = self.flood_color(zone)
        cmd = parse_light(payload)
        if "rgb" in cmd:
            rgb = cmd["rgb"]
        if "bri" in cmd:
            bri = cmd["bri"]
        if cmd.get("state") == "OFF":
            bri = 0
        elif cmd.get("state") == "ON" and bri == 0:
            bri = 255
        self._manual(zone)
        self.picks[zone] = Pick("flood", state={"col": list(rgb[:3]), "bri": int(bri)}, label="colour")
        self._touch(zone)

    # ---- "Open reference" link ------------------------------------------------------
    async def start_link_server(self) -> None:
        """A tiny HTTP redirect (settings.studio.link_port, off = none): any
        request answers 302 to the reference node's web UI, so one static
        link in Home Assistant always opens whichever node is the reference."""
        port = self.cfg.get("link_port", 8089)
        if port in (None, False, "off", 0):
            return
        try:
            self._link_server = await asyncio.start_server(self._link, host=None, port=int(port))
        except OSError as e:
            self.d.log.error(f"studio: reference link port {port} unavailable: {e!r}")
            return
        self.d.log.info(f"studio: reference link on port {port} (redirects to the reference's web UI)")

    async def _link(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 5)
            self.selections()
            node = self.d.config.nodes.get(self.reference or "")
            if node is not None:
                head = f"HTTP/1.1 302 Found\r\nLocation: {node.host}/\r\nCache-Control: no-store\r\n"
                body = f"Opening {node.name}: {node.host}/"
            else:
                head = "HTTP/1.1 503 Service Unavailable\r\n"
                body = "No reference WLED selected"
            data = body.encode()
            writer.write((head + f"Content-Type: text/plain\r\nContent-Length: {len(data)}\r\n"
                          "Connection: close\r\n\r\n").encode() + data)
            await writer.drain()
        except (asyncio.TimeoutError, asyncio.IncompleteReadError, asyncio.LimitOverrunError, OSError):
            pass
        finally:
            writer.close()

    # ---- reference look ------------------------------------------------------------
    def ref_looks(self) -> list[str]:
        """Studio captures (studio.yaml) the reference can show (2D-only looks
        only on a matrix node)."""
        node = self.d.config.nodes.get(self.reference or "")
        flat = node is None or node.kind != "matrix"
        return [n for n in self.looks() if n.startswith("studio.")
                and not (flat and tuple(self.d.config.looks[n].get("dims") or ()) == ("2d",))]

    async def load_ref_look(self, name: str) -> None:
        """Send a look to the reference node (fitted to it, scene colours) so it
        can be tweaked in WLED, and fill in Name from it for the next capture."""
        scene, look = self.baseline, self.d.config.looks.get(name)
        if not self._have_ref():
            return
        if scene is None or look is None:
            return
        t = self.d.config.target(self.reference)
        kind = scene._target_kind(t)
        per_kind = "on_matrix" if kind == "matrix" else ("on_strip" if kind == "strip" else None)
        body = FrozenDict({k: v for k, v in look.items() if k not in LOOK_META})
        post = tuple(x for x in (body, look.get(per_kind) if per_kind else None) if x)
        plan = ZonePlan("_reference", "scene", FrozenDict(), name, look, scope="_reference")
        ts = TargetState("_reference", t, kind, plan, (self.d.config.default_state,), post)
        scene._resolve_target(ts, first=False)
        if not self.d.dry_run:
            await self.d.nodes.ensure_catalogs()
        payload = self.d.payload_builder(scaled=self.ref_scale, luts=False).node_payload(self.d.config.nodes[self.reference], View([ts]),
                                                       scene_start=False)
        payload["on"] = True
        self.ref_look_name = name
        self.name = str(look.get("name") or name.rsplit(".", 1)[-1].replace("_", " ").title())
        self.message = f"{self.reference} shows {name}"
        if self.d.dry_run:
            self.d.log.info(f"[dry-run] studio reference {self.reference} <- {json.dumps(payload)}")
        else:
            await self.d.nodes.post(self.reference, payload)
        self.publish()

    async def clear(self) -> None:
        await self._stop_ws()
        self.mirrors, self.picks, self.recent, self.warnings = [], {}, [], []
        self.message = f"Back to {self.baseline.name}" if self.baseline else "Cleared"
        self.d.log.info("studio: cleared, every zone back to the held scene")
        self.dirty = True

    # ---- reference / mirror state ------------------------------------------------
    def _ref_catalog(self):
        st = self.d.nodes.status.get(self.reference or "")
        from .catalog import Catalog

        return (st.catalog if st and st.catalog else None) or Catalog.builtin()

    def _ref_seg(self, state: dict | None) -> dict | None:
        if not isinstance(state, dict):
            return None
        segs = [s for s in state.get("seg") or [] if isinstance(s, dict)]
        if not segs:
            return None
        main = state.get("mainseg", 0)
        return next((s for s in segs if s.get("id") == main), segs[0])

    def ref_look(self, state: dict | None = None) -> dict | None:
        """The reference's main segment as a look body (names, not ids)."""
        state = self.ref_state if state is None else state
        seg = self._ref_seg(state)
        if seg is None:
            return None
        cat = self._ref_catalog()
        keys = self.cfg.get("mirror_keys") or MIRROR_KEYS
        out: dict[str, Any] = {}
        for k in keys:
            if k not in seg:
                continue
            v = seg[k]
            if k == "fx":
                v = cat.effect_name(v)
            elif k == "pal":
                v = cat.palette_name(v)
            elif k == "col":
                v = [list(c) for c in v][:3] if isinstance(v, list) else v
            out[k] = v
        if self.cfg.get("mirror_bri", False) and "bri" in state:
            out["bri"] = state["bri"]   # a look's bri is segment brightness now (master is the node's)
        return {"seg": [out]}

    def _ref_color(self) -> list[int] | None:
        seg = self._ref_seg(self.ref_state)
        if seg is None:
            return None
        cols = seg.get("col") or []
        i = SLOTS.index(self.slot) if self.slot in SLOTS else 0
        c = cols[i] if i < len(cols) else None
        return list(c[:3]) if isinstance(c, list) and len(c) >= 3 else None

    def _mirror_state(self, zone: str) -> dict | None:
        if self.zone_kind(zone) == FLOOD:
            rgb = self._ref_color()
            if rgb is None:
                return None
            _, bri = self.flood_color(zone, baseline_only=True)
            if self.cfg.get("mirror_bri", False) and self.ref_state and "bri" in self.ref_state:
                bri = int(self.ref_state["bri"])
            return {"col": rgb, "bri": bri or 255}
        return self.ref_look()

    # ---- what each zone shows ----------------------------------------------------
    def override(self, zone: str) -> Pick | None:
        if zone in self.mirrors:
            st = self._mirror_state(zone)
            if st is None:
                return self.picks.get(zone)  # until the reference answers
            return Pick("flood" if self.zone_kind(zone) == FLOOD else "state", state=st, label=MIRROR_OPT)
        return self.picks.get(zone)

    def current_look(self, zone: str) -> str:
        """For the Look select: Disabled / Scene / Off / Mirror / Color / a look name."""
        if zone in self.mirrors:
            return MIRROR_OPT
        p = self.picks.get(zone)
        if p is None:
            return DISABLED_OPT
        if p.kind == "off":
            return OFF_OPT
        if p.kind == "look":
            return p.look
        if p.kind == "flood":
            return HOLD_OPT if p.label == "frozen mirror" else COLOR_OPT
        return HOLD_OPT if p.kind == "state" else SCENE_OPT

    def label(self, zone: str) -> str:
        o = self.override(zone)
        if o is not None and o.kind != "scene":
            return o.label
        if zone in self.mirrors:
            return "mirror (waiting for the reference)"
        if self.baseline is None:
            return ""
        plan = self.baseline.plans.get(zone)
        if plan is None or not plan.active:
            return "off (scene)"
        what = plan.look_name or (('copy of ' + plan.copy) if plan.copy else 'custom')
        return f"{what} (scene{'' if o is not None else ', disabled'})"

    def _ts_for(self, scene, zone: str, look_name: str | None, look: Any,
                colors: bool = False) -> list[TargetState]:
        plan = ZonePlan(zone, "scene", FrozenDict(), look_name, look, scope=zone)
        out = []
        for tname in self.d.config.zones[zone].targets:
            try:
                t = self.d.config.target(tname)
            except Exception:  # noqa: BLE001 - zones.yaml problems are reported elsewhere
                continue
            if not scene._target_enabled(t):
                continue
            kind = scene._target_kind(t)
            pre, post = scene._layers(plan, kind)
            if colors and kind != "flood":
                pre = pre + (self._colors_layer(scene),)  # under the look: a look's own col wins
            out.append(TargetState(zone, t, kind, plan, pre, post))
        return out

    def view(self) -> View:
        """The baseline scene's targets with every Studio override laid on top."""
        scene = self.baseline
        if scene is None:
            return View([])
        overrides = {z: o for z in self.recent if (o := self.override(z)) is not None}
        new: list[TargetState] = []
        zone_states = dict(scene.zone_states)
        warnings: list[str] = []
        saved = scene.zone_states
        scene.zone_states = zone_states
        try:
            for zone in [z for z in scene.order if z in overrides] + [z for z in overrides if z not in scene.order]:
                o = overrides[zone]
                base = self._studio_base(scene) if self.zone_kind(zone) != FLOOD else None
                if o.kind == "scene" and base is None:  # taken over, playing the held scene's own look
                    new.extend(ts for ts in scene.targets if ts.zone == zone)
                    continue
                zone_states.pop(zone, None)
                if o.kind == "off":
                    continue
                if o.kind == "scene":  # blank canvas: the show type's studio: base
                    tss = self._ts_for(scene, zone, None, base)
                elif o.kind == "look":
                    look = self.d.config.looks.get(o.look)
                    if look is None:
                        continue
                    tss = self._ts_for(scene, zone, o.look, look, colors=True)
                else:
                    tss = self._ts_for(scene, zone, None, freeze(o.state))
                for i, ts in enumerate(tss):
                    scene._resolve_target(ts, first=(i == 0))
                    if i == 0:
                        zone_states[zone] = ts.state
                warnings += self._check_2d(zone, o, tss)
                new.extend(tss)
            # baseline zones that copy an overridden zone follow it: copy: on
            # the zone, or !copy inside its look (the angel's match_trees)
            kept = []
            deps: dict[str, set] = {}
            for ts in scene.targets:
                if ts.zone in overrides:
                    continue
                if ts.zone not in deps:
                    d = _find_copy_zones(ts.plan.look, set())
                    _find_copy_zones(ts.plan.entry, d)
                    if ts.plan.copy:
                        d.add(ts.plan.copy)
                    deps[ts.zone] = d
                if deps[ts.zone] & set(overrides):
                    ts = replace(ts, state={}, fallbacks=[])
                    scene._resolve_target(ts, first=False)
                kept.append(ts)
        finally:
            scene.zone_states = saved
        # most recent override first: it wins where zones overlap
        order = {z: i for i, z in enumerate(self.recent)}
        new.sort(key=lambda ts: order.get(ts.zone, 99))
        if warnings != self.warnings:
            for w in warnings:
                if w not in self.warnings:
                    self.d.log.warning(f"studio: {w}")
            self.warnings = warnings
            self._warn_changed = True
        return View(new + kept)

    def _studio_base(self, scene) -> Mapping | None:
        """On the blank canvas: the show type's `studio:` layer (WLED JSON like
        a look), played when a zone is taken over and under any look picked."""
        if scene is None or scene.key != "blank":
            return None
        base = self.d.config.show_type(scene.show_type_key).get("studio")
        if not isinstance(base, Mapping) or not base:
            return None
        return FrozenDict({k: v for k, v in base.items() if k not in LOOK_META})

    def _colors_layer(self, scene) -> Mapping:
        """Under a look picked in Studio, for template looks with no colours of
        their own: the show type's `studio:` base on the blank canvas, else the
        held scene's primary/secondary/accent."""
        return self._studio_base(scene) or COLORS_LAYER

    def _check_2d(self, zone: str, o: Pick, tss: list[TargetState]) -> list[str]:
        """A 2D effect on a zone with 1D targets: they play their fallback."""
        if o.kind not in ("look", "state"):
            return []
        flat = [ts for ts in tss if ts.kind != "matrix" and ts.kind != "flood"]
        if not flat:
            return []
        look = self.d.config.looks.get(o.look) if o.kind == "look" else None
        segs = (ts.state.get("seg") for ts in tss[:1])
        fxs = {s.get("fx") for seg in segs for s in (seg if isinstance(seg, (list, tuple)) else [seg] if seg else [])
               if isinstance(s, dict) and s.get("fx") is not None}
        is2d = bool(look and tuple(look.get("dims") or ()) == ("2d",))
        cats = self.d.nodes.catalogs()
        if o.kind == "state":
            cats = {**cats, "_ref": self._ref_catalog()}
        for fx in fxs:
            if any(c.is_2d(fx) for c in cats.values()):
                is2d = True
        if not is2d:
            return []
        what = o.look if o.kind == "look" else ", ".join(str(f) for f in fxs)
        return [f"{zone}: {what} is 2D; the 1D strings play their fallback"]

    def flood_color(self, zone: str, baseline_only: bool = False) -> tuple[list[int], int]:
        """The zone's flood colour (pixel space, before the LUT) and brightness."""
        if not baseline_only:
            o = self.override(zone)
            if o is not None and o.kind == "flood" and o.state:
                return list(o.state["col"]), int(o.state.get("bri", 255))
            if o is not None and o.kind == "off":
                return [255, 255, 255], 0
        if self.baseline is not None:
            for ts in self.baseline.targets:
                if ts.zone == zone:
                    col = ts.state.get("col")
                    if col is None:
                        seg = (ts.state.get("seg") or [{}])
                        seg = seg[0] if isinstance(seg, (list, tuple)) else seg
                        col = ((seg or {}).get("col") or [None])[0]
                    if isinstance(col, (list, tuple)) and col and isinstance(col[0], (list, tuple)):
                        col = col[0]
                    rgb = to_rgb(thaw(col), self.d.config.colors) if col is not None else None
                    return (rgb or [255, 255, 255])[:3], int(ts.state.get("bri", 255))
        return [255, 255, 255], 0

    # ---- output --------------------------------------------------------------------
    async def push(self) -> None:
        async with self._lock:
            if not self.active:
                return
            view = self.view()
            pb = self.d.payload_builder()
            tr = self.cfg.get("transition", 5)
            sbri = self.cfg.get("bri")  # brightness for nodes without nodes.yaml bri (blank = leave WLED's)

            def build(name: str) -> dict:
                p = pb.node_payload(self.d.config.nodes[name], view, scene_start=False)
                p["on"] = True
                if self.d.config.nodes[name].bri is None and isinstance(sbri, int) and not isinstance(sbri, bool):
                    p["bri"] = max(1, min(255, sbri))
                if tr not in (None, False, "off"):
                    p["transition"] = int(tr)
                return p

            floods = pb.flood_payloads(view)
            if self.d.dry_run:
                for name in self.d.nodes.status:
                    if name not in self.d.nodes.skip:
                        self.d.log.info(f"[dry-run] studio {name} <- {json.dumps(build(name))}")
                for name, p in floods.items():
                    self.d.log.info(f"[dry-run] studio flood {name} <- {json.dumps(p)}")
                self._warn_changed = False
                return
            await self.d.nodes.send(build, skip_unchanged=True)
            if floods != self.d.last_floods:
                self.d.send_floods(floods)
        if self._warn_changed:
            self._warn_changed = False
            self.publish()

    def _schedule_push(self) -> None:
        """Mirror: at most one send per settings.studio.mirror_interval."""
        if self._push_task is not None and not self._push_task.done():
            return
        interval = float(self.cfg.get("mirror_interval", 0.25) or 0)

        async def later() -> None:
            await asyncio.sleep(interval)
            await self.d.nodes.ensure_catalogs()
            await self.push()

        self._push_task = asyncio.ensure_future(later())

    # ---- websocket -------------------------------------------------------------------
    def _start_ws(self) -> None:
        if self.d.dry_run or self.reference is None:
            return
        self._ws_task = asyncio.ensure_future(self._ws_loop(self.reference))

    async def _stop_ws(self) -> None:
        task, self._ws_task = self._ws_task, None
        self.ref_connected = False
        if task is not None:
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass

    def ref_changed(self, state: dict) -> None:
        self.ref_state = state
        self.last_active = time.monotonic()  # editing in WLED counts as using Studio
        if self.active and self.mirrors:
            self._schedule_push()

    async def _ws_loop(self, node_name: str) -> None:
        try:
            from websockets.asyncio.client import connect
        except ImportError:
            self.message = "Mirror needs the websockets package: pip install -e . in the venv"
            self.d.log.error(f"studio: {self.message}")
            self.publish()
            return
        node = self.d.config.nodes[node_name]
        url = "ws" + node.host[len("http"):] + "/ws"
        backoff = 1.0
        while True:
            try:
                async with connect(url, open_timeout=5, ping_interval=20, max_size=2 ** 22) as ws:
                    backoff = 1.0
                    self.ref_connected = True
                    self._ws_warned = False
                    self.d.log.info(f"studio: listening to {node_name} ({url})")
                    self.publish()
                    async for msg in ws:
                        try:
                            data = json.loads(msg)
                        except (TypeError, ValueError):
                            continue
                        st = data.get("state") if isinstance(data, dict) else None
                        if isinstance(st, dict):
                            self.ref_changed(st)
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001 - reconnect quietly
                if not self._ws_warned:
                    self.d.log.warning(f"studio: {node_name} websocket: {e!r}; retrying")
                    self._ws_warned = True
            self.ref_connected = False
            self.publish()
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, 30.0)

    async def _read_ref(self) -> dict | None:
        if self.ref_connected and self.ref_state:
            return self.ref_state
        if self.d.dry_run:
            return self.ref_state
        await self.d.nodes.ensure_catalogs()
        st = await self.d.nodes.read_state(self.reference) if self.reference else None
        if st:
            self.ref_state = st
        return st

    # ---- captures ----------------------------------------------------------------------
    def _color_value(self, rgb: Any) -> Any:
        """[r,g,b] -> a top-level colour name when one matches exactly."""
        if not isinstance(rgb, (list, tuple)) or len(rgb) < 3:
            return rgb
        rgb = [int(c) for c in rgb[:3]] + ([int(rgb[3])] if len(rgb) > 3 and rgb[3] else [])
        for name, v in self.d.config.colors.items():
            if "." not in name and to_rgb(v, self.d.config.colors) == rgb:
                return name
        return rgb

    def _key(self) -> str | None:
        key = studio_file.slug(self.name)
        if not key:
            self.message = "Type a Name first"
        return key or None

    def _save(self, kind: str, key: str, body: Any, comment: str) -> bool:
        path = self.d.config.studio_path
        if self.d.dry_run:
            self.d.log.info(f"[dry-run] studio: not writing {kind} {key} to {path}")
            self.message = f"Dry run: {kind} {key} not saved"
            return False
        try:
            replaced = studio_file.save(path, kind, key, body, comment)
        except OSError as e:
            self.message = f"Couldn't write {path}: {e}"
            self.d.log.error(f"studio: {self.message}")
            return False
        full = f"studio.{key}" if kind in ("look", "scheme") else key
        self.last_capture = {"kind": kind, "key": full, "replaced": replaced,
                             "at": datetime.now().astimezone().isoformat(timespec="seconds")}
        self.message = f"{'Replaced' if replaced else 'Saved'} {kind} {full}"
        self.d.log.info(f"studio: {self.message} in {path}")
        self.d.reload()
        if self.d.config.studio_error:
            self.message += f" (but: {self.d.config.studio_error})"
            self.d.log.error(f"studio: {self.d.config.studio_error}")
        self.d.announce_studio()
        return True

    def _stamp(self, what: str) -> str:
        cat = self._ref_catalog()
        when = datetime.now().strftime("%Y-%m-%d %H:%M")
        return f"{what} {when}" + (f" (WLED {cat.version})" if cat.version else "")

    async def capture_look(self) -> None:
        if not self._have_ref():
            return
        key = self._key()
        if key is None:
            return
        state = await self._read_ref()
        look = self.ref_look(state)
        if not look:
            self.message = f"Couldn't read {self.reference}"
            return
        seg = look["seg"][0]
        if "col" in seg and isinstance(seg["col"], list):
            seg["col"] = [self._color_value(c) for c in seg["col"]]
        body: dict[str, Any] = {"name": self.name}
        fx = seg.get("fx")
        if fx is not None and self._ref_catalog().is_2d_only(fx):
            body["dims"] = ["2d"]
        body.update(seg)   # written flat: fx, pal, col, sx ... straight on the look
        self._save("look", key, body,
                   self._stamp(f"captured from {self.reference}") + "; add busyness/motion before moving it")

    async def capture_colors(self) -> None:
        if not self._have_ref():
            return
        key = self._key()
        if key is None:
            return
        seg = self._ref_seg(await self._read_ref())
        cols = (seg or {}).get("col") or []
        body: dict[str, Any] = {}
        for role, c in zip(("primary", "secondary", "tertiary"), cols):
            if isinstance(c, list) and len(c) >= 3 and (role == "primary" or any(c[:3])):
                body[role] = self._color_value(c)
        if not body:
            self.message = f"Couldn't read colours from {self.reference}"
            return
        self._save("scheme", key, body, self._stamp(f"colours from {self.reference}"))

    def scene_entry(self, zone: str, view: View) -> Any:
        """One zone of a saved scene: plain YAML that replays what's showing."""
        tss = [ts for ts in view.targets if ts.zone == zone]
        if not tss:
            return False
        ts = tss[0]
        st = thaw(ts.state)
        if ts.kind == "flood":
            rgb, bri = self.flood_color(zone)
            o = self.override(zone)
            if o is None:  # baseline: the resolved colour
                col = st.get("col")
                if col is None:
                    seg = st.get("seg") or [{}]
                    col = ((seg[0] if isinstance(seg, list) else seg).get("col") or [None])[0]
                rgb = to_rgb(col, self.d.config.colors) or rgb
                bri = st.get("bri", bri)
            return {"col": self._color_value(rgb), "bri": int(bri)}
        plan = ts.plan
        entry: dict[str, Any] = {}
        if plan.copy and plan.copy != zone and not plan.look_name:
            return {"copy": plan.copy}
        if plan.copy:
            entry["copy"] = plan.copy
        if plan.look_name and plan.look_name in self.d.config.looks:
            entry["look"] = plan.look_name
            look = self.d.config.looks[plan.look_name]
            wled = _resolved_tags(look, st)
            segs = wled.get("seg")
            if isinstance(segs, list) and len(segs) == 1 and len(wled) == 1:
                entry.update(segs[0])   # a one-segment look: flat keys right on the zone
            elif wled:
                entry["wled"] = wled
            return entry
        # mirrored / inline: the WLED state itself
        segs = st.get("seg") or []
        seg = segs[0] if isinstance(segs, list) and segs else (segs or {})
        keys = self.cfg.get("mirror_keys") or MIRROR_KEYS
        out = {k: seg[k] for k in keys if k in seg}
        if "col" in out:
            out["col"] = [self._color_value(c) for c in out["col"]]
        entry.update(out)   # flat keys: fx, pal, col, sx ...
        return entry

    async def save_scene(self) -> None:
        key = self._key()
        if key is None:
            return
        view = self.view()
        zones = {z: self.scene_entry(z, view) for z in self.d.config.zones}
        base = self.baseline
        body = {
            "name": self.name,
            "description": f"Saved in Studio from {base.name if base else '?'}",
            "fixed": True,
            "zones": zones,
        }
        self._save("scene", key, body,
                   f"saved {datetime.now().strftime('%Y-%m-%d %H:%M')} from {base.show_type_key}.{base.key}"
                   if base else None)

    def delete(self) -> None:
        key = studio_file.slug(self.name)
        if not key:
            self.message = "Type the Name of the capture to delete"
            return
        path = self.d.config.studio_path
        if self.d.dry_run:
            self.message = f"Dry run: {key} not deleted"
            return
        try:
            gone = studio_file.delete(path, key)
        except OSError as e:
            self.message = f"Couldn't write {path}: {e}"
            return
        if not gone:
            self.message = f"Nothing called {key} in studio.yaml"
            return
        self.message = f"Deleted {', '.join(gone)} {key}"
        self.d.log.info(f"studio: {self.message}")
        self.picks = {z: p for z, p in self.picks.items() if not (p.kind == "look" and p.look == f"studio.{key}")}
        self.d.reload()
        self.d.announce_studio()
        self.dirty = self.active

    # ---- status ------------------------------------------------------------------------
    def publish(self) -> None:
        self.selections()
        pub = self.d.pub
        zone = self.zone
        kind = self.zone_kind(zone)
        pub("status/studio", "ON" if self.active else "OFF")
        pub("status/studio_reference", self.reference or DISABLED_OPT)
        node = self.d.config.nodes.get(self.reference or "")
        pub("status/studio_reference_url", node.host if node else "")
        pub("status/studio_name", self.name)
        pub("status/studio_ref_scale", "ON" if self.ref_scale else "OFF")
        pub("status/studio_ref_look", self.ref_look_name or "")
        pub("status/studio_zone", zone or "")
        pub("status/studio_zone_kind", kind)
        pub("status/studio_look", self.current_look(zone) if (zone and self.active) else DISABLED_OPT)
        pub("status/studio_flood_slot", self.slot)
        # the selected zone's current look, described (Look info row)
        lname = None
        cur = self.current_look(zone) if (zone and self.active) else DISABLED_OPT
        if zone and kind == PIXEL:
            if cur in self.d.config.looks:
                lname = cur
            elif cur in (SCENE_OPT, DISABLED_OPT) and self.baseline is not None:
                plan = self.baseline.plans.get(zone)
                lname = plan.look_name if plan is not None and plan.active else None
        look = self.d.config.looks.get(lname) if lname else None
        if look is not None:
            text = str(look.get("description") or summarize_look(look))
            pub("status/studio_look_info", text[:250])
            pub("status/studio_look_attrs", {
                "look": lname, "name": look.get("name") or lname.rsplit(".", 1)[-1].replace("_", " ").title(),
                "description": look.get("description") or "", "summary": summarize_look(look),
                "busyness": str(look.get("busyness", "")), "motion": look.get("motion"),
                "dims": list(look.get("dims") or ()), "zones": list(look.get("zones") or ())})
        else:
            pub("status/studio_look_info", {
                OFF_OPT: "Off", MIRROR_OPT: f"Mirroring {self.reference}",
                HOLD_OPT: "Holding the last mirrored state", COLOR_OPT: "Flood color",
                DISABLED_OPT: "Studio isn't touching this zone",
                SCENE_OPT: ("The show type's Studio base layer" if self._studio_base(self.baseline)
                            else "The held scene's look"),
            }.get(cur, "No look"))
            pub("status/studio_look_attrs", {})
        if self.active and zone and kind == FLOOD:
            rgb, bri = self.flood_color(zone)
            pub("status/studio_flood_light", light_state(rgb, bri))
        else:
            pub("status/studio_flood_light", {"state": "OFF"})
        mirroring = ", ".join(z.replace("_", " ").title() for z in self.mirrors) if self.mirrors else "None"
        pub("status/studio_mirroring", mirroring if self.active else "Off")
        status = self.warnings[0] if self.warnings else (self.message or ("Ready" if self.active else "Off"))
        pub("status/studio_status", status[:250])
        base = self.baseline
        pub("status/studio_info", {
            "active": self.active,
            "scene": f"{base.show_type_key}.{base.key}" if base else None,
            "scene_name": base.name if base else None,
            "reference": self.reference,
            "reference_connected": self.ref_connected,
            "mirrors": list(self.mirrors),
            "zones": {z: self.label(z) for z in self.zones()} if self.active else {},
            "warnings": list(self.warnings),
            "message": self.message,
            "last_capture": self.last_capture,
            "file": self.d.config.studio_path,
            "file_error": self.d.config.studio_error,
            "captures": self.d.config.studio_counts,
        })


def _v(v: Any) -> str:
    """A config value for a summary: tags as their argument (pick primary, ~80)."""
    if isinstance(v, Dim):
        by = v.by if isinstance(v.by, (int, float)) else "~"
        return f"{_v(v.color)} dim {by}"
    if isinstance(v, Tag):
        a = v.arg
        name = type(v).__name__.lower()
        if isinstance(a, str):
            return a
        if isinstance(a, Mapping):
            if "zone" in a:
                return f"copy of {a['zone']}"
            if "from" in a:
                return str(a["from"])
        return "random" if name in ("rand", "chance") else name
    if isinstance(v, (list, tuple)) and v and all(isinstance(c, int) for c in v):
        return "#" + "".join(f"{int(c):02x}" for c in v[:3])
    return str(v)


def summarize_look(look: Mapping) -> str:
    """One line describing a look from its config, for when it has no
    description: "Twinklefox, Colors 1&2 palette, primary + white, speed ~80"."""
    parts: list[str] = []
    if look.get("parts"):
        parts.append("Parts: " + ", ".join(f"{k} {_v(c)}" for k, c in look["parts"].items()))
    segs = look.get("seg")
    segs = [segs] if isinstance(segs, Mapping) else list(segs or ())
    bits = []
    for sg in segs[:3]:
        if isinstance(sg, Tag):
            into = sg.opt("into")
            bits.append(f"{into + ': ' if into else ''}{_v(sg)}")
            continue
        if not isinstance(sg, Mapping):
            continue
        if "i" in sg:
            bits.append("fixed LED colors")
            continue
        b = [str(_v(sg["fx"]))] if "fx" in sg else []
        pal = sg.get("pal")
        if pal not in (None, 0, "Default"):
            b.append(f"{str(_v(pal)).lstrip('* ')} palette")
        cols = [c for c in (sg.get("col") or ()) if c not in ("black",)]
        if cols:
            b.append(" + ".join(_v(c) for c in cols))
        if "sx" in sg:
            b.append(f"speed {_v(sg['sx'])}")
        if "ix" in sg:
            b.append(f"intensity {_v(sg['ix'])}")
        if b:
            bits.append((f"{sg['n']}: " if sg.get("n") else "") + ", ".join(b))
    parts += bits
    tags = [str(look[k]) for k in ("motion",) if look.get(k)]
    if look.get("busyness") is not None:
        tags.append(f"busyness {look['busyness']}")
    if tags:
        parts.append("(" + ", ".join(tags) + ")")
    return "; ".join(parts) or "No details"


def _resolved_tags(look: Any, state: dict) -> dict:
    """The resolved values of a look's random/scheme parts (and colours), so a
    saved scene replays exactly what was showing: {seg: [{col, sx...}], bri}."""
    out: dict[str, Any] = {}
    for k, v in look.items():
        if k in LOOK_META or k == "seg":
            continue
        if isinstance(v, Tag) and k in state:
            out[k] = state[k]
    lsegs = look.get("seg")
    ssegs = state.get("seg")
    if isinstance(lsegs, (list, tuple)) and isinstance(ssegs, list):
        segs = []
        for i, ls in enumerate(lsegs):
            ss = ssegs[i] if i < len(ssegs) else {}
            if not isinstance(ls, Mapping):
                segs.append({})
                continue
            s = {}
            for k, v in ls.items():
                if k in ss and (k == "col" or isinstance(v, Tag)):
                    s[k] = ss[k]
            segs.append(s)
        if any(segs):
            out["seg"] = segs
    return out
