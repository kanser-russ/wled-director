"""Flat look keys: write `fx`, `col`, `sx`, `bri`... straight on a look, a zone
entry, a scene `global:` or an `animate:` step, instead of
`wled: { seg: [{ ... }] }`.

A flat set is rewritten into the one-segment form the resolver already
understands (`seg: [ {...} ]`), so merge order, wildness, picks, fallbacks,
LUTs and the 2D checks all see what they always saw. The old forms still load.

  flat keys    fx pal col sx ix c1 c2 c3 o1 o2 o3 mi rev bm si spc grp bri, and the
               rest of WLED's segment keys (of frz cct set sel rY mY tp m12 rpt fxdef lx ly)
               (segment keys; `bri` is the SEGMENT brightness)
  root keys    transition on ps ... stay at the node root; master brightness is
               never set from a look, zone, scene or animate (nodes.yaml bri:
               times the Brightness Scale %).

Floods have no segments: a flood entry keeps its flat `col` and `bri` as they
are (see payload.flood_payload).
"""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

SEG_KEYS = (
    "fx", "pal", "col", "sx", "ix", "c1", "c2", "c3", "o1", "o2", "o3",
    "mi", "rev", "bm", "si", "spc", "grp", "bri",
    # the rest of WLED's segment keys (JSON API "seg" object), passed straight through
    "of", "frz", "cct", "set", "sel", "rY", "mY", "tp", "m12", "rpt", "fxdef", "lx", "ly",
)
# Node-root WLED keys a layer may carry (anything else flat is flagged). Root
# `bri` (master) is never sent from a layer: nodes.yaml bri x Brightness Scale.
ROOT_KEYS = ("transition", "on", "ps", "pl", "nl", "tt", "lor", "mainseg", "udpn", "ledmap", "tb", "v",
             "psave", "pdel", "playlist", "rb", "live", "time", "rmcpal", "np", "ccnf")
# Allowed alongside the flat keys in a segment entry (not flat keys themselves).
SEG_ENTRY_KEYS = ("n", "id", "i", "start", "stop", "startY", "stopY", "sel", "frz", "cct", "on")


def _col(value: Any) -> Any:
    """A lone colour (name, hex, tag) becomes slot 0; lists stay lists."""
    if isinstance(value, (list, tuple)):
        return value
    return (value,)


def split(layer: Mapping) -> tuple[dict, dict]:
    """(flat segment keys, everything else)."""
    flat = {k: v for k, v in layer.items() if k in SEG_KEYS}
    rest = {k: v for k, v in layer.items() if k not in SEG_KEYS}
    if "col" in flat and flat["col"] is not None:
        flat["col"] = _col(flat["col"])
    return flat, rest


def flatten(layer: Any, kind: str | None = None) -> Any:
    """Rewrite flat keys in one layer into `seg`. Floods (kind "flood") and
    non-maps are returned as they are. Flat keys win over an old-style `seg`
    in the same layer, entry by entry."""
    if kind == "flood" or not isinstance(layer, Mapping):
        return layer
    flat, rest = split(layer)
    if not flat:
        return layer
    from .merge import merge

    seg = rest.get("seg")
    if isinstance(seg, (list, tuple)) and seg:
        rest["seg"] = tuple(merge(e, flat) if isinstance(e, Mapping) else e for e in seg)
    elif isinstance(seg, Mapping):
        rest["seg"] = merge(seg, flat)
    else:
        rest["seg"] = (flat,)
    return rest


def flatten_look(look: Any) -> Any:
    """A look: the body, and its on_strip / on_matrix layers."""
    if not isinstance(look, Mapping):
        return look
    out = dict(look)
    # only the effect keys belong to the segment; director keys stay put
    out = dict(flatten(out))
    for k in ("on_strip", "on_matrix"):
        if isinstance(out.get(k), Mapping):
            out[k] = flatten(out[k])
    return out


def strip_bri(layer: Any) -> tuple[Any, bool]:
    """animate never moves brightness. Returns (layer without bri, found)."""
    if not isinstance(layer, Mapping):
        return layer, False
    found = False
    out = dict(layer)
    if "bri" in out:
        out.pop("bri")
        found = True
    seg = out.get("seg")
    if isinstance(seg, (list, tuple)):
        segs = []
        for s in seg:
            if isinstance(s, Mapping) and "bri" in s:
                s = {k: v for k, v in s.items() if k != "bri"}
                found = True
            segs.append(s)
        out["seg"] = tuple(segs)
    elif isinstance(seg, Mapping) and "bri" in seg:
        out["seg"] = {k: v for k, v in seg.items() if k != "bri"}
        found = True
    return out, found


def unknown_keys(layer: Any, extra: tuple = ()) -> list[str]:
    """Keys in a layer that are neither flat keys, root keys, `seg` nor known director keys."""
    if not isinstance(layer, Mapping):
        return []
    ok = set(SEG_KEYS) | set(ROOT_KEYS) | {"seg", "parts"} | set(extra)
    return [str(k) for k in layer if k not in ok]
