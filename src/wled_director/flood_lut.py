"""Flood colour LUT: a short list of matched pairs per flood, "this pixel
colour looks like that flood colour", and the maths that bends any other
colour by the pairs near it.

How a colour is corrected (`FloodLut.apply`):
  1. Split the colour into its hue part and its level: the colour is scaled
     so its brightest channel is 255 (normalised), and the level (0..1)
     moves into the brightness. Pairs are stored normalised too, so a pair
     for red also covers red_dim. (ESPHome normalises light colours the
     same way, so a dim RGB never reached the flood anyway.)
  2. Every pair has a correction (flood - pixel). The corrections are
     blended by inverse squared distance to the colour, so the closest
     pair dominates. A colour exactly on a pair gets exactly that pair's
     flood colour (named colours land on their pair).
  3. `reach` adds a "no correction" pull with the weight of a pair `reach`
     away, so colours far from every pair fade back towards uncorrected.
     reach: off = no pull (every colour gets some blend of the pairs).
  4. The result is normalised again; brightness carries the level.

Zero pairs = no correction at all.

Pairs live in config/flood_lut.yaml (git-ignored; written by calibration,
fine to hand-edit while the director is stopped). Each write goes to a temp
file that is fsynced and renamed over the old one; the previous version is
kept as flood_lut.yaml.bak. `_selected` remembers the calibration choices
across restarts (keys starting with _ are not tables):

    _selected: { flood: rgb-1, node: porch, color: red }
    rgb-1:
      - { pixel: [255, 0, 0], flood: [255, 18, 0], name: red, at: "2026-12-03T19:02:11" }
"""
from __future__ import annotations

import math
import os
import shutil
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import yaml

from .tags import ConfigError

DEFAULT_REACH = 120.0
DEFAULT_REPLACE_WITHIN = 24.0

HEADER = (
    "## flood_lut.yaml - flood colour pairs written by calibration mode (git-ignored).\n"
    "## pixel = colour on the reference WLED node, flood = raw colour the flood (or pixel node) needed to match it.\n"
    "## Both are stored normalised (brightest channel 255). Hand-edit only while the director is stopped.\n"
)


def normalize(rgb: Sequence[float]) -> tuple[tuple[int, int, int], float]:
    """(colour scaled so its brightest channel is 255, level 0..1).
    Black gives ((0, 0, 0), 0.0)."""
    r, g, b = (max(0.0, min(255.0, float(c))) for c in list(rgb)[:3])
    m = max(r, g, b)
    if m <= 0:
        return (0, 0, 0), 0.0
    k = 255.0 / m
    return (round(r * k), round(g * k), round(b * k)), m / 255.0


def distance(a: Sequence[float], b: Sequence[float]) -> float:
    return math.sqrt(sum((float(x) - float(y)) ** 2 for x, y in zip(a[:3], b[:3])))


@dataclass(frozen=True)
class Pair:
    pixel: tuple[int, int, int]
    flood: tuple[int, int, int]
    name: str | None = None
    at: str | None = None

    def as_yaml(self) -> dict:
        d: dict[str, Any] = {"pixel": list(self.pixel), "flood": list(self.flood)}
        if self.name:
            d["name"] = self.name
        if self.at:
            d["at"] = self.at
        return d


class FloodLut:
    def __init__(self, pairs: Sequence[Pair] = (), reach: float | None = DEFAULT_REACH):
        self.pairs: tuple[Pair, ...] = tuple(pairs)
        self.reach = reach

    def __len__(self) -> int:
        return len(self.pairs)

    def lookup(self, rgb: Sequence[float]) -> tuple[int, int, int]:
        """Normalised colour in, normalised flood colour out."""
        p, level = normalize(rgb)
        if level == 0 or not self.pairs:
            return p
        dsum = [0.0, 0.0, 0.0]
        wsum = 0.0
        for pair in self.pairs:
            d = distance(p, pair.pixel)
            if d < 0.5:
                return pair.flood
            w = 1.0 / (d * d)
            for i in range(3):
                dsum[i] += w * (pair.flood[i] - pair.pixel[i])
            wsum += w
        if self.reach:
            wsum += 1.0 / (float(self.reach) ** 2)
        out = [p[i] + dsum[i] / wsum for i in range(3)]
        n, lvl = normalize(out)
        return n if lvl > 0 else p

    def apply(self, rgb: Sequence[float], bri: int) -> tuple[list[int], int]:
        """Scene colour + brightness -> (flood colour, flood brightness)."""
        _p, level = normalize(rgb)
        if level == 0:
            return [0, 0, 0], 0
        out = self.lookup(rgb)
        return list(out), int(round(max(0, min(255, bri)) * level))

    def apply_rgb(self, rgb: Sequence[float]) -> list[int]:
        """Pixel colour -> corrected colour for a WLED node: the hue is
        bent by the pairs, the level stays in the colour (WLED takes the
        brightness from the colour itself)."""
        _p, level = normalize(rgb)
        if level == 0:
            return [0, 0, 0]
        return [max(0, min(255, int(round(c * level)))) for c in self.lookup(rgb)]

    # ---- editing (returns new pair tuples; a FloodLut is never changed) ----
    @staticmethod
    def add(pairs: Sequence[Pair], pixel: Sequence[float], flood: Sequence[float],
            name: str | None = None, replace_within: float | None = DEFAULT_REPLACE_WITHIN,
            at: str | None = None) -> tuple[tuple[Pair, ...], list[Pair]]:
        """Add a pair. Pairs closer than replace_within to the new pixel colour,
        or with the same name, are replaced. Returns (new pairs, replaced)."""
        p, lp = normalize(pixel)
        f, lf = normalize(flood)
        if lp == 0 or lf == 0:
            raise ValueError("a pair can't be black")
        within = float(replace_within or 0)
        keep, gone = [], []
        for old in pairs:
            if (name and old.name == name) or distance(old.pixel, p) <= max(within, 0.5):
                gone.append(old)
            else:
                keep.append(old)
        at = at or datetime.now().isoformat(timespec="seconds")
        keep.append(Pair(p, f, name, at))
        return tuple(keep), gone

    @staticmethod
    def remove_nearest(pairs: Sequence[Pair], pixel: Sequence[float]) -> tuple[tuple[Pair, ...], Pair | None]:
        if not pairs:
            return tuple(pairs), None
        p, _ = normalize(pixel)
        nearest = min(pairs, key=lambda q: distance(q.pixel, p))
        return tuple(q for q in pairs if q is not nearest), nearest


# ---- file ------------------------------------------------------------------
def _triple(v: Any, where: str) -> tuple[int, int, int]:
    if not (isinstance(v, (list, tuple)) and len(v) >= 3 and all(isinstance(c, (int, float)) for c in v[:3])):
        raise ConfigError(f"{where}: needs [r, g, b], got {v!r}")
    n, level = normalize(v)
    if level == 0:
        raise ConfigError(f"{where}: can't be black")
    return n


def parse_luts(data: Any, where: str = "flood_lut.yaml") -> dict[str, tuple[Pair, ...]]:
    if data is None:
        return {}
    if not isinstance(data, Mapping):
        raise ConfigError(f"{where}: top level must be a map of LUT name -> list of pairs")
    out: dict[str, tuple[Pair, ...]] = {}
    for lut, pairs in data.items():
        if str(lut).startswith("_"):
            continue  # _selected etc.: not a table
        items = []
        for i, item in enumerate(pairs or []):
            w = f"{where}: {lut}[{i}]"
            if not isinstance(item, Mapping):
                raise ConfigError(f"{w}: needs {{pixel: [r, g, b], flood: [r, g, b]}}")
            items.append(Pair(_triple(item.get("pixel"), f"{w}.pixel"), _triple(item.get("flood"), f"{w}.flood"),
                              item.get("name"), str(item["at"]) if item.get("at") else None))
        out[str(lut)] = tuple(items)
    return out


def load_lut_file(path: str) -> tuple[dict[str, tuple[Pair, ...]], dict[str, str]]:
    """(tables, saved calibration selections). A missing file is empty."""
    if not os.path.exists(path):
        return {}, {}
    try:
        with open(path, encoding="utf-8") as fh:
            data = yaml.safe_load(fh)
    except (OSError, yaml.YAMLError) as e:
        raise ConfigError(f"{path}: {e}") from e
    sel = data.get("_selected") if isinstance(data, Mapping) else None
    selected = {str(k): str(v) for k, v in sel.items() if v is not None} if isinstance(sel, Mapping) else {}
    return parse_luts(data, os.path.basename(path)), selected


def load_luts(path: str) -> dict[str, tuple[Pair, ...]]:
    return load_lut_file(path)[0]


def save_luts(path: str, luts: Mapping[str, Sequence[Pair]], selected: Mapping[str, Any] | None = None) -> None:
    """Write every LUT: temp file, fsync, keep the old one as .bak, rename.
    Raises OSError if the folder isn't writable."""
    lines = [HEADER]
    sel = {k: v for k, v in (selected or {}).items() if v}
    if sel:
        lines.append("_selected: " + yaml.safe_dump(dict(sel), default_flow_style=True, sort_keys=False,
                                                    width=1000).strip() + "\n")
    for name in sorted(luts):
        pairs = luts[name]
        lines.append(f"{name}:" + ("\n" if pairs else " []\n"))
        for pr in sorted(pairs, key=lambda q: (q.name or "~", q.pixel)):
            body = yaml.safe_dump(pr.as_yaml(), default_flow_style=True, sort_keys=False, width=1000).strip()
            lines.append(f"  - {body}\n")
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write("".join(lines))
        fh.flush()
        os.fsync(fh.fileno())
    if os.path.exists(path):
        try:
            shutil.copy2(path, path + ".bak")
        except OSError:
            pass  # a backup is nice to have, never a reason not to save
    os.replace(tmp, path)
    try:  # make the rename itself survive a power cut
        dfd = os.open(os.path.dirname(os.path.abspath(path)), os.O_RDONLY)
        try:
            os.fsync(dfd)
        finally:
            os.close(dfd)
    except OSError:
        pass
