"""Flood calibration mode: match a flood to a WLED reference node by eye in
Home Assistant and save the pair into the flood's LUT (flood_lut.py).

Everything goes through the director's own MQTT topics, announced to Home
Assistant by discovery (mqtt.py announce_calibration):

  wled_director/calibrate/set          ON / OFF       switch "Calibrate floods"
  wled_director/calibrate/lut          group name     select "Calibration LUT group" (floods sharing one table)
  wled_director/calibrate/flood        flood name     select "Calibration reference flood" (members of the group)
  wled_director/calibrate/node         node name      select "Calibration reference WLED"
  wled_director/calibrate/color        colour name    select "Test colour" (or "custom")
  wled_director/calibrate/next         any            button "Next test colour"
  wled_director/calibrate/pixel_light  HA JSON light  light "Calibration pixel"
  wled_director/calibrate/flood_light  HA JSON light  light "Calibration flood" (raw, no LUT)
  wled_director/calibrate/next_pair    any            button "Next LUT pair" (load a saved pair to re-check)
  wled_director/calibrate/capture      any            button "Capture LUT pair"
  wled_director/calibrate/delete       any            button "Delete nearest pair"

Entering: scene and animate timers pause (other nodes keep running their
current effect), the reference node is held at Solid in the test colour, the
flood starts at the LUT's current guess for it. The user nudges the
Calibration flood light (or the flood's own HA entity: ESPHome reports it on
.../state) until it matches, presses Capture, then Next.
Leaving (switch off, or settings.calibration.timeout minutes): holds are
released and a fresh scene starts.
Flood sends are coalesced: the main loop handles all queued messages once a
second, so only the latest colour goes out, then flood_retry resends it.
"""
from __future__ import annotations

import json
import math
import os
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from .colors import to_rgb
from .flood_lut import DEFAULT_REPLACE_WITHIN, FloodLut, normalize, save_luts

if TYPE_CHECKING:
    from .director import Director

CUSTOM = "custom"


def parse_light(payload: str) -> dict:
    """HA JSON-schema light command -> {state, rgb, bri} (keys only if present)."""
    try:
        d = json.loads(payload)
    except ValueError:
        return {"state": payload.upper()} if payload.upper() in ("ON", "OFF") else {}
    if not isinstance(d, dict):
        return {}
    out: dict[str, Any] = {}
    if "state" in d:
        out["state"] = str(d["state"]).upper()
    c = d.get("color")
    if isinstance(c, dict) and all(k in c for k in "rgb"):
        out["rgb"] = [int(c["r"]), int(c["g"]), int(c["b"])]
    if d.get("color_temp") is not None:
        k = float(d["color_temp"])  # Kelvin (we ask HA for Kelvin); tolerate mireds
        out["kelvin"] = int(k if k > 1000 else 1e6 / max(k, 1))
    if "brightness" in d:
        out["bri"] = max(0, min(255, int(d["brightness"])))
    return out


NEUTRAL_K = 6500  # the Kelvin that leaves a colour as it is


def kelvin_rgb(k: float) -> tuple[float, float, float]:
    """RGB of a black-body white at k Kelvin (Tanner Helland's fit), 0..255."""
    t = max(1000.0, min(40000.0, float(k))) / 100.0
    r = 255.0 if t <= 66 else 329.698727446 * (t - 60) ** -0.1332047592
    g = 99.4708025861 * math.log(t) - 161.1195681661 if t <= 66 else 288.1221695283 * (t - 60) ** -0.0755148492
    b = 255.0 if t >= 66 else (0.0 if t <= 19 else 138.5177312231 * math.log(t - 10) - 305.0447927307)
    return tuple(max(1.0, min(255.0, c)) for c in (r, g, b))


def tint(rgb, k: float) -> list[int]:
    """rgb x (white point at k / white point at 6500 K), brightest channel back to 255.
    6500 K = no change, lower = warmer (less blue), higher = cooler (less red)."""
    w, ref = kelvin_rgb(k), kelvin_rgb(NEUTRAL_K)
    out = [c * w[i] / ref[i] for i, c in enumerate(rgb[:3])]
    return list(normalize(out)[0])


def light_state(rgb, bri: int, on: bool = True, kelvin: int | None = None) -> dict:
    d = {"state": "ON" if on and bri > 0 else "OFF", "brightness": int(bri), "color_mode": "rgb",
         "color": {"r": int(rgb[0]), "g": int(rgb[1]), "b": int(rgb[2])}}
    if kelvin is not None:  # the last adjustment was the temperature slider
        d["color_mode"], d["color_temp"] = "color_temp", int(kelvin)
    return d


@dataclass
class CalState:
    flood: str
    node: str
    color: str  # a test colour name or CUSTOM
    pixel: list[int]
    pixel_bri: int
    flood_rgb: list[int]
    flood_bri: int
    base_rgb: list[int] = field(default_factory=lambda: [255, 255, 255])  # the colour before the temperature tint
    kelvin: int | None = None  # tint of the last temperature move (None = untinted)
    started: float = field(default_factory=time.monotonic)
    flood_sent_at: float = 0.0


class Calibrator:
    def __init__(self, director: "Director"):
        self.d = director
        self.state: CalState | None = None
        # selections survive leaving calibration (not restarts)
        self.group: str | None = None  # LUT group
        self.flood: str | None = None
        self.node: str | None = None
        self.color: str | None = None
        self.last_capture: dict | None = None
        self.save_error: str | None = None
        # latest .../state reported by each flood (ESPHome): name -> (time, rgb, bri)
        self.reported: dict[str, tuple[float, list[int], int]] = {}
        # sends wait for flush(), once per loop pass: a burst of picker moves
        # becomes one send of the latest colour
        self.pixel_dirty = False
        self.flood_dirty = False

    async def flush(self) -> None:
        if self.state is None:
            self.pixel_dirty = self.flood_dirty = False
            return
        if self.flood_dirty:
            self.flood_dirty = False
            await self._send_flood()
        if self.pixel_dirty:
            self.pixel_dirty = False
            await self._send_pixel()

    # ---- settings / choices --------------------------------------------------
    @property
    def cfg(self):
        return self.d.config.setting("calibration") or {}

    def groups(self) -> dict[str, list[str]]:
        """LUT group -> its enabled floods (nodes.yaml floods `lut:`)."""
        return self.d.config.lut_groups()

    def targets(self) -> list[str]:
        """The members of the selected LUT group: floods, nodes, node.Segments
        (what the target select offers)."""
        groups = self.groups()
        self.group = self._pick(self.group, list(groups), "lut")
        return list(groups.get(self.group, ()))

    def nodes(self) -> list[str]:
        """Reference nodes: enabled WLED nodes that aren't a member of any LUT
        group (the uncorrected ones the targets are matched against)."""
        return [n.name for n in self.d.config.enabled_nodes()
                if not n.lut and not any(n.lut_of(s) for s in n.segments)]

    def colors(self) -> dict[str, list[int]]:
        """Test colours: settings.calibration.colors, or every named colour
        (black and repeats of the same normalised colour left out)."""
        names = self.d.config.colors
        wanted = self.cfg.get("colors")
        out: dict[str, list[int]] = {}
        seen = set()
        for name in (wanted or names.keys()):
            rgb = to_rgb(name, names)
            if rgb is None:
                continue
            n, level = normalize(rgb)
            if level == 0 or (not wanted and n in seen):
                continue
            seen.add(n)
            out[str(name)] = list(n)
        return out

    def _pick(self, current: str | None, options: list[str], setting: str) -> str | None:
        """Current choice, else the one saved in flood_lut.yaml (_selected),
        else settings.calibration, else the first option."""
        for want in (current, self.d.config.lut_selected.get(setting), self.cfg.get(setting)):
            if want in options:
                return want
        return options[0] if options else None

    def selections(self) -> tuple[str | None, str | None, str]:
        self.flood = self._pick(self.flood, self.targets(), "flood")
        self.node = self._pick(self.node, self.nodes(), "node")
        cols = list(self.colors())
        if self.color != CUSTOM:
            self.color = self._pick(self.color, cols, "color") or CUSTOM
        return self.flood, self.node, self.color

    @property
    def active(self) -> bool:
        return self.state is not None

    # ---- MQTT ------------------------------------------------------------------
    def handle(self, topic: str, payload: str) -> list:
        """Handle a calibrate/* topic. Returns coroutines to await (node I/O)."""
        sub = topic.split("/", 1)[1] if "/" in topic else ""
        todo: list = []
        if sub == "set":
            on = payload.strip().upper() in ("ON", "1", "TRUE")
            if on and not self.active:
                todo.append(self.enter())
            elif not on and self.active:
                todo.append(self.leave("switched off"))
        elif sub == "lut" and payload in self.groups():
            if self.group != payload:
                self.group = payload
                self.selections()  # target -> a member of the new group
                self.d.announce_calibration()  # the target select now lists this group's members
                if self.state and self.state.flood != self.flood:
                    self._set_target(self.flood, todo, old=self.state.flood)
        elif sub == "flood" and payload in self.targets():
            self._set_target(payload, todo)
        elif sub == "node" and payload in self.nodes():
            old = self.node
            self.node = payload
            if self.state and old != payload:
                self.d.nodes.release(old)
                todo.append(self.d.resend_node(old))
                self.state.node = payload
                self.pixel_dirty = True
        elif sub == "color":
            cols = self.colors()
            if payload in cols or payload == CUSTOM:
                self.color = payload
                if self.state and payload in cols:
                    self._set_pixel(cols[payload], payload)
                    self.pixel_dirty = True
                    self.flood_dirty = True
        elif sub == "next":
            cols = list(self.colors())
            if cols:
                i = (cols.index(self.color) + 1) % len(cols) if self.color in cols else 0
                self.color = cols[i]
                if self.state:
                    self._set_pixel(self.colors()[self.color], self.color)
                    self.pixel_dirty = True
                    self.flood_dirty = True
        elif sub == "next_pair" and self.state:
            self.next_pair()
        elif sub == "pixel_light" and self.state:
            cmd = parse_light(payload)
            if "rgb" in cmd:
                self._set_pixel(cmd["rgb"], None)
            if "bri" in cmd:
                self.state.pixel_bri = cmd["bri"]
            if cmd.get("state") == "OFF":
                self.state.pixel_bri = 0
            elif cmd.get("state") == "ON" and self.state.pixel_bri == 0:
                self.state.pixel_bri = 128
            self.pixel_dirty = True
            if "rgb" in cmd:
                self.flood_dirty = True
        elif sub == "flood_light" and self.state:
            cmd = parse_light(payload)
            if "rgb" in cmd:
                n, lvl = normalize(cmd["rgb"])
                if lvl > 0:
                    self._set_flood(n)
            if "kelvin" in cmd:
                # tint the colour as it stands (the wheel's, or the last prediction)
                self.state.kelvin = cmd["kelvin"]
                self.state.flood_rgb = tint(self.state.base_rgb, cmd["kelvin"])
            if "bri" in cmd:
                self.state.flood_bri = cmd["bri"]
            if cmd.get("state") == "OFF":
                self.state.flood_bri = 0
            elif cmd.get("state") == "ON" and self.state.flood_bri == 0:
                self.state.flood_bri = 255
            self.flood_dirty = True
        elif sub == "capture" and self.state:
            todo.append(self.capture())
        elif sub == "delete" and self.state:
            self.delete_nearest()
        if sub in ("lut", "flood", "node", "color", "next", "next_pair") or (sub == "pixel_light" and self.state):
            self._remember()
        self.publish()
        return todo

    def flood_reported(self, flood: str, payload: str) -> None:
        """ESPHome's .../state for a flood (either side may have changed it)."""
        cmd = parse_light(payload)
        if "rgb" not in cmd:
            return
        bri = cmd.get("bri", 255) if cmd.get("state", "ON") == "ON" else 0
        self.reported[flood] = (time.monotonic(), cmd["rgb"], bri)
        st = self.state
        if st and flood == st.flood and time.monotonic() - st.flood_sent_at > 1.5:
            # changed from the flood's own HA entity: follow it
            n, lvl = normalize(cmd["rgb"])
            if lvl > 0 and list(n) != st.flood_rgb:
                self._set_flood(n)
                st.flood_bri = bri
                self.d.flood_held[flood] = self.flood_payload()  # so a resend doesn't undo it
                self.publish()

    # ---- enter / leave -----------------------------------------------------------
    async def enter(self) -> None:
        if self.d.studio.active:
            await self.d.studio.leave("calibration started")
        flood, node, color = self.selections()
        if flood is None or node is None:
            self.d.log.error("calibration: needs at least one enabled flood and one enabled WLED node")
            return
        cols = self.colors()
        pixel = cols.get(color) or (cols[next(iter(cols))] if cols else [255, 0, 0])
        if color not in cols:
            self.color = color = next(iter(cols), CUSTOM)
        n = self.d.config.nodes[node]
        m = self.d.config.lut_members()[flood]
        if m.kind != "flood" and m.node == node:
            self.d.log.error(f"calibration: {flood} is the reference node itself; pick another reference node")
            return
        self.state = CalState(
            flood=flood, node=node, color=color, pixel=list(pixel),
            pixel_bri=int(self.cfg.get("pixel_bri") or n.bri or 128),
            flood_rgb=[255, 255, 255],
            flood_bri=0,
        )
        self.state.flood_bri = self._target_bri(flood)
        self._predict()
        self.d.log.info(f"calibration ON: flood {flood} vs node {node}, colour {color}; scene timers paused")
        self.pixel_dirty = self.flood_dirty = True
        await self.flush()
        self.publish()

    async def leave(self, why: str) -> None:
        st = self.state
        if st is None:
            return
        self.state = None
        self.d.nodes.release(st.node)
        todo: list = []
        self._release_target(st.flood, todo)
        for c in todo:
            await c
        self.d.log.info(f"calibration OFF ({why}); starting a fresh scene")
        self.d.resume_after_calibration()
        self.publish()

    async def tick(self) -> None:
        st = self.state
        if st is None:
            return
        minutes = self.cfg.get("timeout", 30)
        if minutes not in (None, False, "off", 0) and time.monotonic() - st.started > float(minutes) * 60:
            await self.leave(f"timeout after {minutes} min")

    # ---- output --------------------------------------------------------------------
    def _set_pixel(self, rgb, name: str | None) -> None:
        st = self.state
        st.pixel = list(rgb[:3])
        if name is None:
            n, _ = normalize(rgb)
            match = [k for k, v in self.colors().items() if v == list(n)]
            name = match[0] if match else CUSTOM
        st.color = self.color = name
        self._predict()

    def _set_target(self, name: str, todo: list, old: str | None = None) -> None:
        old = old or self.flood
        self.flood = name
        if self.state and old != name:
            self._release_target(old, todo)
            self.state.flood = name
            self.state.flood_bri = self._target_bri(name)
            self._predict()
            self.flood_dirty = True

    def _set_flood(self, rgb) -> None:
        """A colour set directly (wheel, prediction, saved pair): it is the new
        base and the temperature tint starts over."""
        st = self.state
        st.base_rgb = st.flood_rgb = list(rgb[:3])
        st.kelvin = None

    def _group_of(self, name: str | None) -> str | None:
        m = self._member(name) if name else None
        return m.group if m else None

    def _predict(self) -> None:
        """Start the flood at the LUT's current guess for the pixel colour."""
        st = self.state
        lut = self.d.config.member_lut(st.flood)
        self._set_flood(lut.lookup(st.pixel) if lut else normalize(st.pixel)[0])

    def pixel_payload(self) -> dict:
        st = self.state
        rgb = list(st.pixel[:3])
        # an object (not a list) for seg applies to every selected segment
        return {"on": st.pixel_bri > 0, "bri": max(1, st.pixel_bri), "transition": 0,
                "seg": {"fx": 0, "pal": 0, "col": [rgb, [0, 0, 0], [0, 0, 0]]}}

    async def _send_pixel(self) -> None:
        st = self.state
        if st is None:
            return
        p = self.pixel_payload()
        if self.d.dry_run:
            self.d.log.info(f"[dry-run] calibration {st.node} <- {json.dumps(p)}")
            return
        await self.d.nodes.hold(st.node, p)

    def flood_payload(self) -> dict:
        st = self.state
        r, g, b = st.flood_rgb
        if st.flood_bri <= 0:
            return {"brightness": 0}
        return {"state": "ON", "brightness": int(st.flood_bri), "color": {"r": r, "g": g, "b": b}}

    def _member(self, name: str):
        return self.d.config.lut_members().get(name)

    def _target_bri(self, name: str) -> int:
        """Starting brightness of the target: floods use calibration.flood_bri or
        their correct: bri, a pixel node matches the reference node's."""
        m = self._member(name)
        if m is not None and m.kind != "flood":
            return self.state.pixel_bri if self.state else int(self.cfg.get("pixel_bri") or 128)
        f = self.d.config.floods.get(name)
        return int(self.cfg.get("flood_bri") or ((f.correct or {}).get("bri", 255) if f else 255))

    def _release_target(self, name: str | None, todo: list) -> None:
        """Put a target back on the scene: a flood now, a node via a coroutine in todo."""
        m = self._member(name) if name else None
        if m is None or m.kind == "flood":
            self.d.restore_flood(name)
        else:
            self.d.nodes.release(m.node)
            todo.append(self.d.resend_node(m.node))

    def target_payload(self) -> dict:
        """Solid raw colour on a pixel target (all its segments, or just the one)."""
        st = self.state
        m = self._member(st.flood)
        seg = {"fx": 0, "pal": 0, "col": [list(st.flood_rgb), [0, 0, 0], [0, 0, 0]]}
        if m.segment is not None:
            node = self.d.config.nodes[m.node]
            seg = [{"id": list(node.segments).index(m.segment), **seg}]
        return {"on": st.flood_bri > 0, "bri": max(1, st.flood_bri), "transition": 0, "seg": seg}

    async def _send_flood(self) -> None:
        st = self.state
        if st is None:
            return
        st.flood_sent_at = time.monotonic()
        m = self._member(st.flood)
        if m is not None and m.kind != "flood":
            p = self.target_payload()
            if self.d.dry_run:
                self.d.log.info(f"[dry-run] calibration {m.node} <- {json.dumps(p)}")
            else:
                await self.d.nodes.hold(m.node, p)
            return
        self.d.hold_flood(st.flood, self.flood_payload())

    # ---- capture / delete --------------------------------------------------------------
    async def capture(self) -> None:
        st = self.state
        pixel = list(st.pixel)
        if not self.d.dry_run:
            got = await self.d.nodes.read_state(st.node)
            try:
                seg = (got or {}).get("seg") or []
                col = seg[0]["col"][0] if seg else None
                if col and normalize(col)[1] > 0:
                    pixel = list(col[:3])
            except (KeyError, IndexError, TypeError):
                pass
        flood_rgb = list(st.flood_rgb)
        rep = self.reported.get(st.flood) if self.d.config.floods.get(st.flood) else None
        if rep and rep[0] >= st.flood_sent_at and normalize(rep[1])[1] > 0:
            flood_rgb = list(rep[1])
        name = st.color if st.color != CUSTOM and self.colors().get(st.color) == list(normalize(pixel)[0]) else None
        lut_name = self._group_of(st.flood)
        if not lut_name:
            self.d.log.error(f"calibration: {st.flood} has no lut: in nodes.yaml, nothing saved")
            return
        luts = dict(self.d.config.lut_pairs)
        within = self.cfg.get("replace_within", (self.d.config.setting("flood_lut") or {}).get("replace_within",
                                                                                             DEFAULT_REPLACE_WITHIN))
        try:
            pairs, gone = FloodLut.add(luts.get(lut_name, ()), pixel, flood_rgb, name, within)
        except ValueError as e:
            self.d.log.error(f"calibration: not captured: {e}")
            return
        luts[lut_name] = pairs
        new = pairs[-1]
        self.last_capture = {"lut": lut_name, "pixel": list(new.pixel), "flood": list(new.flood),
                             "name": new.name, "replaced": len(gone), "at": new.at}
        self.d.log.info(f"calibration: captured {lut_name} {list(new.pixel)} -> {list(new.flood)}"
                        f"{' (' + new.name + ')' if new.name else ''}"
                        f"{f', replaced {len(gone)}' if gone else ''}; {len(pairs)} pairs")
        self._save(luts)

    def next_pair(self) -> None:
        """Load the next saved pair of the flood's table (file order, wraps):
        reference at its pixel colour, flood at its saved raw colour, ready to
        tweak and Capture again (which replaces it)."""
        st = self.state
        lut_name = self._group_of(st.flood)
        pairs = sorted(self.d.config.lut_pairs.get(lut_name, ()) if lut_name else (),
                       key=lambda q: (q.name or "~", q.pixel))
        if not pairs:
            self.d.log.info(f"calibration: {st.flood} has no saved pairs yet")
            return
        here = normalize(st.pixel)[0]
        at = next((i for i, q in enumerate(pairs) if q.pixel == here), -1)
        pair = pairs[(at + 1) % len(pairs)]
        self._set_pixel(list(pair.pixel), pair.name if pair.name in self.colors() else None)
        self._set_flood(pair.flood)
        self.pixel_dirty = self.flood_dirty = True
        self.d.log.info(f"calibration: loaded {lut_name} pair {list(pair.pixel)} -> {list(pair.flood)}"
                        f"{' (' + pair.name + ')' if pair.name else ''}")

    def delete_nearest(self) -> None:
        st = self.state
        lut_name = self._group_of(st.flood)
        luts = dict(self.d.config.lut_pairs)
        pairs, gone = FloodLut.remove_nearest(luts.get(lut_name, ()), st.pixel)
        if gone is None:
            return
        luts[lut_name] = pairs
        self.d.log.info(f"calibration: deleted {lut_name} pair {list(gone.pixel)} -> {list(gone.flood)}; "
                        f"{len(pairs)} left")
        self._save(luts)
        self._predict()
        self.flood_dirty = True

    def _selected(self) -> dict:
        flood, node, color = self.selections()
        return {"lut": self.group, "flood": flood, "node": node, "color": color}

    def _remember(self) -> None:
        """Save the selections (only when they changed) so a restart keeps them."""
        if self._selected() != {k: self.d.config.lut_selected.get(k) for k in ("lut", "flood", "node", "color")}:
            self._save(dict(self.d.config.lut_pairs), quiet=True)

    def _save(self, luts: dict, quiet: bool = False) -> bool:
        path = os.path.abspath(self.d.config.lut_path)
        if self.d.dry_run:
            self.d.log.info(f"[dry-run] not writing {path}")
            return False
        try:
            save_luts(path, luts, self._selected())
        except OSError as e:
            self.d.log.error(f"calibration: couldn't write {path}: {e!r}; nothing was saved")
            self.save_error = f"{path}: {e}"
            self.publish()
            return False
        self.save_error = None
        if not quiet:
            n = sum(len(v) for v in luts.values())
            self.d.log.info(f"calibration: saved {n} pair(s) to {path}")
        if not self.d.reload():
            self.d.log.error(f"calibration: {path} was written but the config didn't reload")
        self.publish()
        return True

    # ---- status --------------------------------------------------------------------------
    def publish(self) -> None:
        flood, node, color = self.selections()
        st = self.state
        pub = self.d.pub
        pub("status/calibrate", "ON" if st else "OFF")
        pub("status/calibrate_lut", self.group or "")
        pub("status/calibrate_flood", flood or "")
        pub("status/calibrate_node", node or "")
        pub("status/calibrate_color", color or CUSTOM)
        if st:
            pub("status/calibrate_pixel_light", light_state(st.pixel, st.pixel_bri))
            pub("status/calibrate_flood_light", light_state(st.flood_rgb, st.flood_bri, kelvin=st.kelvin))
        else:
            pub("status/calibrate_pixel_light", {"state": "OFF"})
            pub("status/calibrate_flood_light", {"state": "OFF"})
        lut_name = self._group_of(flood)
        pairs = self.d.config.lut_pairs.get(lut_name, ()) if lut_name else ()
        tables = {k: len(v) for k, v in self.d.config.lut_pairs.items()}
        # state = pairs in the selected group's table (every group's count is in the attributes)
        pub("status/flood_lut", len(pairs))
        pub("status/flood_lut_info", {
            "tables": tables,
            "groups": self.groups(),
            "flood": flood, "lut": lut_name or "off", "pairs": len(pairs),
            "file": os.path.abspath(self.d.config.lut_path),
            "save_error": self.save_error,
            "last_capture": self.last_capture,
            "list": [p.as_yaml() for p in pairs],
        })
