"""Turns a scene's per-target states into one WLED request per node and one
MQTT message per flood.

This is where names become ids (per node, from its own catalog), colour
names become RGB, geometry from nodes.yaml is added, parts become WLED's
individual-LED array, and a missing effect falls back:
  look fallback > node fallback > show type defaults.fallback > Solid in the scene's colours
"""
from __future__ import annotations

import logging
import time
from collections.abc import Mapping
from typing import Any, Callable

from .catalog import Catalog
from .colors import hue_shift, to_hex, to_rgb
from .config import Config, Node
from .scene import Scene, TargetState

# Fallback merges these keys from the fallback look's segment.
FALLBACK_KEYS = ("fx", "pal", "sx", "ix", "c1", "c2", "c3", "o1", "o2", "o3", "col")
GEOMETRY_KEYS = ("start", "stop", "startY", "stopY")
# Never sent to WLED (director-only or handled here).
DROP_TOP = {"parts", "col", "seg", "chance", "bri"}   # bri: master is nodes.yaml bri x Brightness Scale only
DEFAULT_MAX_SEGMENTS = 10


class RateLimitedWarnings:
    """Logs each distinct warning at most once per `period` seconds."""

    def __init__(self, log: logging.Logger | Callable[[str], None] | None = None, period: float = 3600):
        self.log = log
        self.period = period
        self.last: dict[str, float] = {}

    def __call__(self, key: str, msg: str) -> None:
        now = time.monotonic()
        if now - self.last.get(key, -1e12) < self.period:
            return
        self.last[key] = now
        if isinstance(self.log, logging.Logger):
            self.log.warning(msg)
        elif callable(self.log):
            self.log(msg)


def geometry(geom: Any) -> dict:
    """nodes.yaml segment geometry to WLED keys. [start, stop] for strips,
    {x: [a, b], y: [c, d]} for matrix rectangles, ~ to leave it to the node."""
    if geom is None:
        return {}
    if isinstance(geom, Mapping):
        out = {}
        if "x" in geom:
            out["start"], out["stop"] = int(geom["x"][0]), int(geom["x"][1])
        if "y" in geom:
            out["startY"], out["stopY"] = int(geom["y"][0]), int(geom["y"][1])
        for k in GEOMETRY_KEYS:
            if k in geom:
                out[k] = int(geom[k])
        return out
    if isinstance(geom, (list, tuple)) and len(geom) == 2:
        return {"start": int(geom[0]), "stop": int(geom[1])}
    raise ValueError(f"segment geometry must be [start, stop] or {{x: [..], y: [..]}}, not {geom!r}")


def parse_leds(spec: Any) -> list[tuple[int, int]]:
    """[0-8, 15] -> [(0, 9), (15, 16)]: inclusive ranges as WLED start/stop."""
    items = spec if isinstance(spec, (list, tuple)) else [spec]
    out = []
    for it in items:
        if isinstance(it, int):
            out.append((it, it + 1))
        else:
            s = str(it).strip()
            if "-" in s:
                a, b = s.split("-", 1)
                out.append((int(a), int(b) + 1))
            else:
                out.append((int(s), int(s) + 1))
    return out


def parts_to_i(parts: Mapping, node: Node, colors: Mapping, warn, lut=None) -> list:
    """{skirt: red, wings: [0,0,255]} -> WLED "i" array using the node's named parts."""
    out: list = []
    for name, col in parts.items():
        if name not in node.parts:
            warn(f"parts:{node.name}:{name}", f"{node.name}: no part called {name!r} in nodes.yaml")
            continue
        rgb = to_rgb(col, colors)
        if rgb is None:
            warn(f"color:{col}", f"unknown colour {col!r}, using black")
            rgb = [0, 0, 0]
        if lut:
            rgb = lut.apply_rgb(rgb)
        for start, stop in parse_leds(node.parts[name]):
            if stop - start == 1:
                out += [start, to_hex(rgb)]
            else:
                out += [start, stop, to_hex(rgb)]
    return out


SOURCE_RANK = {"scene": 0, "companion": 1, "follow": 2, "type": 3, "zone": 4}


def stack_order(claims: list, scene: Scene) -> list:
    """Claims on one node or flood, winner first. Scene-named zones beat
    companions, follows, show-type defaults and zones.yaml defaults. Among
    scene-named zones the one written LAST under the scene's `zones:` is on
    top and paints over the earlier ones; other sources keep zone order."""
    spec = getattr(scene, "spec", None) or {}   # Studio's View has none: zone order
    pos = {z: i for i, z in enumerate(spec.get("zones") or {})}
    return sorted(claims, key=lambda ts: (
        SOURCE_RANK.get(ts.plan.source, 9),
        -pos.get(ts.zone, 0) if ts.plan.source == "scene" else 0))


class PayloadBuilder:
    def __init__(self, config: Config, catalogs: Mapping[str, Catalog] | None = None,
                 warn: RateLimitedWarnings | None = None):
        self.config = config
        self.catalogs = catalogs or {}
        self.warn = warn or RateLimitedWarnings()
        self.bri_scale = 1.0  # global brightness dial, 0..1, applied to the final bri
        self.use_luts = True  # False: colours go out uncorrected (Studio's reference node)

    def _scale_bri(self, bri: int) -> int:
        if self.bri_scale >= 1.0:
            return bri
        if self.bri_scale <= 0:
            return 0
        return max(1, int(round(bri * self.bri_scale)))

    def catalog(self, node: str) -> Catalog:
        return self.catalogs.get(node) or Catalog.builtin()

    # ---- colours -----------------------------------------------------------
    def _color(self, value: Any) -> list[int]:
        rgb = to_rgb(value, self.config.colors)
        if rgb is None:
            self.warn(f"color:{value!r}", f"unknown colour {value!r}, using black")
            return [0, 0, 0]
        return rgb

    def _finish_seg(self, seg: dict, node: Node, ts: TargetState | None, flat: bool = False,
                    lut=None) -> dict:
        """flat: the segment is 1D (a string, strip or the matrix's star), so
        a 2D effect (per the node's /json/fxdata) plays the fallback instead."""
        cat = self.catalog(node.name)
        seg = dict(seg)
        if "fx" in seg:
            fid = cat.effect_id(seg["fx"])
            if fid is not None and flat and cat.is_2d_only(fid):
                fid = self._fallback(seg, node, ts, cat, flat=True)
            elif fid is None:
                fid = self._fallback(seg, node, ts, cat)
            seg["fx"] = fid
        if "pal" in seg:
            pid = cat.palette_id(seg["pal"])
            if pid is None:
                self.warn(f"pal:{node.name}:{seg['pal']}",
                          f"{node.name}: palette {seg['pal']!r} not on this node "
                          f"(WLED {cat.version or '?'}), using Default")
                pid = 0
            seg["pal"] = pid
        if "col" in seg:
            cols = seg["col"]
            if isinstance(cols, (str,)) or (isinstance(cols, (list, tuple)) and cols and isinstance(cols[0], int)):
                cols = [cols]
            seg["col"] = [lut.apply_rgb(c) if lut else c for c in (self._color(c) for c in list(cols)[:3])]
        return seg

    def _fallback(self, seg: dict, node: Node, ts: TargetState | None, cat: Catalog, flat: bool = False) -> int:
        fx = seg["fx"]
        where = f" on segment {seg['n']!r}" if seg.get("n") else ""
        why = f"is a 2D-only effect, this segment is 1D{where}" if flat else "not on this node"
        tried = []
        for name, fseg in (ts.fallbacks if ts else []):
            tried.append(name)
            fid = cat.effect_id(fseg.get("fx"))
            if fid is not None and not (flat and cat.is_2d_only(fid)):
                for k in FALLBACK_KEYS:
                    if k in fseg:
                        seg[k] = fseg[k]
                if "pal" in seg and cat.palette_id(seg["pal"]) is None:
                    seg["pal"] = 0
                self.warn(f"fx:{node.name}:{seg.get('n')}:{fx}:{flat}",
                          f"{node.name}: effect {fx!r} {why} (WLED {cat.version or '?'}), "
                          f"using fallback look {name!r}")
                return fid
        self.warn(f"fx:{node.name}:{seg.get('n')}:{fx}:{flat}",
                  f"{node.name}: effect {fx!r} {why} (WLED {cat.version or '?'})"
                  + (f", fallbacks {tried} missing too" if tried else "")
                  + ", playing Solid in the scene's colours")
        return 0

    # ---- WLED nodes -------------------------------------------------------
    def node_payloads(self, scene: Scene | None, scene_start: bool = True, tb: int | None = None) -> dict[str, dict]:
        out = {}
        for node in self.config.enabled_nodes():
            out[node.name] = self.node_payload(node, scene, scene_start, tb)
        return out

    def _claims(self, node: Node, scene: Scene | None) -> list[TargetState]:
        if scene is None:
            return []
        claims = [ts for ts in scene.targets if ts.kind != "flood" and node.name in ts.target.nodes]
        return stack_order(claims, scene)

    def node_payload(self, node: Node, scene: Scene | None, scene_start: bool = True, tb: int | None = None) -> dict:
        claims = self._claims(node, scene)
        whole = next((ts for ts in claims if ts.target.kind in ("node", "span")), None)
        layout_name = None
        for ts in claims:
            lay = (ts.plan.look or {}).get("layout")
            if lay and (ts is whole):
                layout_name = lay
                break
        layout = node.layout(layout_name)
        defaults_state = _plain(self.config.default_state)
        default_seg = (defaults_state.get("seg") or [{}])[0]

        payload: dict = {}
        # master brightness: the node's own balance (nodes.yaml bri:, 255 if none) x the
        # Brightness Scale %. Looks, zones, scenes and animate set segment bri, never this.
        payload["bri"] = self._scale_bri(node.bri if node.bri is not None else 255)
        for k, v in node.extra.items():
            if k != "bri":
                payload[k] = v
        for k, v in defaults_state.items():
            if k not in DROP_TOP:
                payload[k] = v

        # top-level keys: whole-node claim first, then segment claims (lowest rank last wins)
        for ts in reversed(claims):
            for k, v in ts.state.items():
                if k not in DROP_TOP:
                    payload[k] = v

        # all_segment: the full-range segment (id 0, for HA). It is off unless a
        # zone targets it by name; then parts are off unless a zone targets them too.
        all_name = node.all_segment if node.all_segment in layout else None
        all_claimed = all_name is not None and any(
            ts.target.kind == "segment" and ts.target.segment == all_name for ts in claims)
        node_all = None   # node_uses_all: the bare-node claim drives All, not the parts
        if all_name is not None and node.node_uses_all and not all_claimed:
            node_all = next((ts for ts in claims if ts.target.kind in ("node", "span")), None)
            all_claimed = node_all is not None
        segs = []
        for i, (segname, geom) in enumerate(layout.items()):
            # The stack: the first claim that covers this segment wins (a
            # named segment, or a whole-node claim), so the zone written
            # last in the scene is on top.
            owner = next((ts for ts in claims if ts.target.kind in ("node", "span")
                          or (ts.target.kind == "segment" and ts.target.segment == segname)), None)
            if owner is not None and owner.target.kind != "segment" and segname == all_name and node_all:
                owner = node_all
            own = owner is not None and owner.target.kind == "segment"
            # All is off unless claimed; once it is, a part stays on only if a
            # zone targets that part by name (drawn over All, blend mode `bm`).
            hidden = all_name is not None and (
                (segname == all_name and not all_claimed) or (segname != all_name and all_claimed and not own))
            if hidden:
                owner = None
            seg_state = dict(default_seg)
            parts = None
            if owner is not None:
                seg_state = _pick_seg(owner.state.get("seg"), segname, i, default_seg)
                if owner.state.get("parts") and (owner is whole and i == 0 or owner.target.kind == "segment"):
                    parts = owner.state["parts"]
            seg = {"id": i, "n": segname, **geometry(geom)}
            seg.update({k: v for k, v in seg_state.items() if k not in ("n", "id", *GEOMETRY_KEYS)})
            if hidden:
                seg["on"] = False
            flat = not (node.kind == "matrix" and (geom is None or isinstance(geom, Mapping)))
            lut = self.config.node_lut(node.name, segname) if self.use_luts else None
            seg = self._finish_seg(seg, node, owner, flat=flat, lut=lut)
            if parts:
                seg["fx"] = 0
                seg["i"] = parts_to_i(parts, node, self.config.colors, self.warn, lut)
            segs.append(seg)

        # Spans: the spacing overlay segments fix_segments() used to add for
        # porch/garage only (ported as-is: a black segment over the gaps).
        if whole is not None and whole.target.kind == "span":
            for seg in list(segs):
                spc = seg.get("spc") or 0
                if spc and "stop" in seg:
                    segs.append({"id": len(segs), "start": seg.get("start", 0), "stop": seg["stop"],
                                 "fx": 0, "pal": 0, "col": [[0, 0, 0]] * 3, "spc": 1, "of": 1, "grp": spc})

        # Delete leftover segments from an earlier layout (stop: 0 removes a segment).
        if scene_start and all("stop" in s for s in segs):
            cat = self.catalogs.get(node.name)
            top = max(DEFAULT_MAX_SEGMENTS, (cat.segment_count or 0) if cat else 0)
            for j in range(len(segs), top):
                segs.append({"id": j, "stop": 0})
        payload["seg"] = segs
        if scene_start:
            payload["on"] = True
            if tb is not None:
                payload["tb"] = tb
        return payload

    # ---- floods ------------------------------------------------------------
    def flood_payloads(self, scene: Scene | None) -> dict[str, dict]:
        out = {}
        for name, flood in self.config.floods.items():
            if flood.disabled:
                continue
            claim = None
            if scene is not None:
                claims = [ts for ts in scene.targets if ts.kind == "flood" and ts.target.flood == name]
                claims = stack_order(claims, scene)
                claim = claims[0] if claims else None
            out[name] = self.flood_payload(flood, claim)
        return out

    def flood_payload(self, flood, ts: TargetState | None) -> dict:
        if ts is None:
            return {"brightness": 0}
        st = ts.state
        col = st.get("col")
        if col is None:
            segs = st.get("seg") or []
            if segs and isinstance(segs[0], Mapping):
                cols = segs[0].get("col") or []
                col = cols[0] if cols else None
        if isinstance(col, (list, tuple)) and col and not isinstance(col[0], (int, float)):
            col = col[0]  # a list of colour slots (a look pushed to a flood): take the first
        rgb = self._color(col) if col is not None else [255, 255, 255]
        bri = st.get("bri")
        if bri is None:   # a look pushed to a flood carries its bri on the segment
            segs = st.get("seg") or []
            bri = segs[0].get("bri", 255) if segs and isinstance(segs[0], Mapping) else 255
        bri = int(max(0, min(255, bri)))
        corr = flood.correct or {}
        rgb = list(rgb[:3])
        lut = self.config.flood_lut(flood.name)
        if lut is not None:
            # the LUT replaces correct: r/g/b/hue; the colour's level moves into brightness
            rgb, bri = lut.apply(rgb, bri)
        else:
            for i, ch in enumerate("rgb"):
                if ch in corr:
                    rgb[i] = (rgb[i] * int(corr[ch])) >> 8
            if corr.get("hue"):
                rgb = hue_shift(rgb, float(corr["hue"]))
        if "bri" in corr:
            bri = (bri * int(corr["bri"])) >> 8
        payload = {"state": "ON", "brightness": bri, "color": {"r": rgb[0], "g": rgb[1], "b": rgb[2]}}
        if sum(rgb) == 0:
            payload["brightness"] = 0
        else:
            payload["brightness"] = self._scale_bri(payload["brightness"])
        return payload

    def off_payloads(self) -> tuple[dict[str, dict], dict[str, dict]]:
        """Show type 'disabled': on:false once to every enabled node, floods to 0."""
        nodes = {n.name: {"on": False} for n in self.config.enabled_nodes()}
        floods = {f: {"brightness": 0} for f, fl in self.config.floods.items() if not fl.disabled}
        return nodes, floods


def check_2d_looks(config: Config, catalogs: Mapping[str, Catalog], nodes: list[str] | None = None) -> list[str]:
    """The "2D tag assert": looks tagged dims: [2d] whose effect a matrix
    node's own WLED doesn't mark as 2D (/json/fxdata), and 1D-tagged looks
    whose effect it does. Only nodes whose catalog came from the node itself."""
    out = []
    for name in nodes if nodes is not None else list(catalogs):
        node = config.nodes.get(name)
        cat = catalogs.get(name)
        if node is None or node.kind != "matrix" or cat is None or cat.source != "node" or not cat.fx_2d:
            continue
        for look_name, look in config.looks.items():
            dims = tuple(look.get("dims") or ())
            if not dims or "1d" in dims and "2d" in dims:
                continue
            for seg in (look.get("seg") or ()):
                fx = seg.get("fx") if isinstance(seg, Mapping) else None
                if not isinstance(fx, str):
                    continue
                fid = cat.effect_id(fx)
                if fid is None:
                    continue
                if dims == ("2d",) and not cat.is_2d(fid):
                    out.append(f"look {look_name} is tagged dims: [2d] but {fx!r} isn't a 2D effect on {name}")
                elif dims == ("1d",) and cat.is_2d_only(fid):
                    out.append(f"look {look_name} is tagged dims: [1d] but {fx!r} is a 2D effect on {name}")
    return out


def _plain(v: Any) -> Any:
    from .frozen import thaw

    return thaw(v)


def _pick_seg(segs: Any, name: str, index: int, default: dict) -> dict:
    if isinstance(segs, Mapping):
        return dict(segs)
    if not segs:
        return dict(default)
    segs = list(segs)
    for s in segs:
        if isinstance(s, Mapping) and s.get("n") == name:
            return dict(s)
    if len(segs) == 1 and not (isinstance(segs[0], Mapping) and segs[0].get("n")):
        return dict(segs[0])   # one unnamed entry (flat keys) applies to every segment
    return dict(default)       # several entries are matched by n: only, never by position
