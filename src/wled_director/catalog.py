"""Per-node effect and palette catalogs.

Config uses names only. Each node's own /json/effects and /json/palettes
turn names into ids, because nodes run different WLED versions and the ids
differ between them. When a node can't be asked (dry-run without --fetch,
or before it has answered once), the built-in lists below are used: they
are the effect/palette lists from the old director (WLED 0.14-era).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass
class Catalog:
    effects: list[str]
    palettes: list[str]
    source: str = "built-in"
    version: str | None = None
    fx_2d: set[str] = field(default_factory=set)
    segment_count: int | None = None
    matrix: tuple[int, int] | None = None
    fx_1d: set[str] = field(default_factory=set)  # effects whose fxdata flags say they also run on 1D

    def __post_init__(self) -> None:
        self._fx = {n.lower(): i for i, n in enumerate(self.effects) if n and n != "RSVD"}
        self._pal = {n.lower(): i for i, n in enumerate(self.palettes) if n}

    def effect_id(self, fx: Any) -> int | None:
        if isinstance(fx, int) and not isinstance(fx, bool):
            return fx if 0 <= fx < max(len(self.effects), 1) else None
        if isinstance(fx, str):
            return self._fx.get(fx.strip().lower())
        return None

    def is_2d(self, fx: Any) -> bool:
        """True when the node marks this effect (id or name) as 2D."""
        fid = self.effect_id(fx)
        return fid is not None and fid < len(self.effects) and self.effects[fid] in self.fx_2d

    def is_2d_only(self, fx: Any) -> bool:
        """True when the effect needs a 2D matrix: flags have "2" but not "1"
        (flags "12" run on both, like Ripple, and are fine on a 1D segment)."""
        fid = self.effect_id(fx)
        if fid is None or fid >= len(self.effects):
            return False
        name = self.effects[fid]
        return name in self.fx_2d and name not in self.fx_1d

    def effect_name(self, fid: Any) -> Any:
        """id -> name (what a look stores); unknown ids stay ids."""
        if isinstance(fid, int) and not isinstance(fid, bool) and 0 <= fid < len(self.effects):
            return self.effects[fid]
        return fid

    def palette_name(self, pid: Any) -> Any:
        if isinstance(pid, int) and not isinstance(pid, bool) and 0 <= pid < len(self.palettes):
            return self.palettes[pid]
        return pid

    def palette_id(self, pal: Any) -> int | None:
        if isinstance(pal, int) and not isinstance(pal, bool):
            return pal
        if isinstance(pal, str):
            if pal.strip().isdigit():
                return int(pal)
            return self._pal.get(pal.strip().lower())
        return None

    @classmethod
    def builtin(cls) -> "Catalog":
        return cls(list(BUILTIN_EFFECTS), list(BUILTIN_PALETTES))

    @classmethod
    def from_json(cls, effects: list, palettes: list, info: dict | None = None,
                  fxdata: list | None = None, state: dict | None = None) -> "Catalog":
        fx_2d: set[str] = set()
        fx_1d: set[str] = set()
        if fxdata:
            for name, data in zip(effects, fxdata):
                # fxdata: "<params>;<colors>;<palette>;<flags>;<defaults>"; flags: "1" = runs on 1D,
                # "2" = runs on 2D, "12" = both (v/f = audio volume/frequency)
                parts = str(data).split(";")
                flags = parts[3] if len(parts) > 3 else ""
                if "2" in flags:
                    fx_2d.add(name)
                if "1" in flags:
                    fx_1d.add(name)
        matrix = None
        version = None
        if info:
            version = info.get("ver")
            m = (info.get("leds") or {}).get("matrix")
            if isinstance(m, dict) and m.get("w") and m.get("h"):
                matrix = (int(m["w"]), int(m["h"]))
        seg_count = len(state.get("seg") or []) if isinstance(state, dict) else None
        return cls(list(effects), list(palettes), "node", version, fx_2d, seg_count, matrix, fx_1d)


BUILTIN_EFFECTS = [
    'Solid', 'Blink', 'Breathe', 'Wipe', 'Wipe Random', 'Random Colors', 'Sweep', 'Dynamic',
    'Colorloop', 'Rainbow', 'Scan', 'Scan Dual', 'Fade', 'Theater', 'Theater Rainbow',
    'Running', 'Saw', 'Twinkle', 'Dissolve', 'Dissolve Rnd', 'Sparkle', 'Sparkle Dark',
    'Sparkle+', 'Strobe', 'Strobe Rainbow', 'Strobe Mega', 'Blink Rainbow', 'Android', 'Chase',
    'Chase Random', 'Chase Rainbow', 'Chase Flash', 'Chase Flash Rnd', 'Rainbow Runner',
    'Colorful', 'Traffic Light', 'Sweep Random', 'Chase 2', 'Aurora', 'Stream', 'Scanner',
    'Lighthouse', 'Fireworks', 'Rain', 'Tetrix', 'Fire Flicker', 'Gradient', 'Loading',
    'Rolling Balls', 'Fairy', 'Two Dots', 'Fairytwinkle', 'Running Dual', 'RSVD', 'Chase 3',
    'Tri Wipe', 'Tri Fade', 'Lightning', 'ICU', 'Multi Comet', 'Scanner Dual', 'Stream 2',
    'Oscillate', 'Pride 2015', 'Juggle', 'Palette', 'Fire 2012', 'Colorwaves', 'Bpm',
    'Fill Noise', 'Noise 1', 'Noise 2', 'Noise 3', 'Noise 4', 'Colortwinkles', 'Lake', 'Meteor',
    'Meteor Smooth', 'Railway', 'Ripple', 'Twinklefox', 'Twinklecat', 'Halloween Eyes',
    'Solid Pattern', 'Solid Pattern Tri', 'Spots', 'Spots Fade', 'Glitter', 'Candle',
    'Fireworks Starburst', 'Fireworks 1D', 'Bouncing Balls', 'Sinelon', 'Sinelon Dual',
    'Sinelon Rainbow', 'Popcorn', 'Drip', 'Plasma', 'Percent', 'Ripple Rainbow', 'Heartbeat',
    'Pacifica', 'Candle Multi', 'Solid Glitter', 'Sunrise', 'Phased', 'Twinkleup', 'Noise Pal',
    'Sine', 'Phased Noise', 'Flow', 'Chunchun', 'Dancing Shadows', 'Washing Machine', 'RSVD',
    'Blends', 'TV Simulator', 'Dynamic Smooth', 'Spaceships', 'Crazy Bees', 'Ghost Rider',
    'Blobs', 'Scrolling Text', 'Drift Rose', 'Distortion Waves', 'Soap', 'Octopus',
    'Waving Cell', 'Pixels', 'Pixelwave', 'Juggles', 'Matripix', 'Gravimeter', 'Plasmoid',
    'Puddles', 'Midnoise', 'Noisemeter', 'Freqwave', 'Freqmatrix', 'GEQ', 'Waterfall',
    'Freqpixels', 'RSVD', 'Noisefire', 'Puddlepeak', 'Noisemove', 'Noise2D', 'Perlin Move',
    'Ripple Peak', 'Firenoise', 'Squared Swirl', 'RSVD', 'DNA', 'Matrix', 'Metaballs',
    'Freqmap', 'Gravcenter', 'Gravcentric', 'Gravfreq', 'DJ Light', 'Funky Plank', 'RSVD',
    'Pulser', 'Blurz', 'Drift', 'Waverly', 'Sun Radiation', 'Colored Bursts', 'Julia', 'RSVD',
    'RSVD', 'RSVD', 'Game Of Life', 'Tartan', 'Polar Lights', 'Swirl', 'Lissajous', 'Frizzles',
    'Plasma Ball', 'Flow Stripe', 'Hiphotic', 'Sindots', 'DNA Spiral', 'Black Hole', 'Wavesins',
    'Rocktaves', 'Akemi',
]

BUILTIN_PALETTES = [
    'Default', '* Random Cycle', '* Color 1', '* Colors 1&2', '* Color Gradient',
    '* Colors Only', 'Party', 'Cloud', 'Lava', 'Ocean', 'Forest', 'Rainbow', 'Rainbow Bands',
    'Sunset', 'Rivendell', 'Breeze', 'Red & Blue', 'Yellowout', 'Analogous', 'Splash', 'Pastel',
    'Sunset 2', 'Beach', 'Vintage', 'Departure', 'Landscape', 'Beech', 'Sherbet', 'Hult',
    'Hult 64', 'Drywet', 'Jul', 'Grintage', 'Rewhi', 'Tertiary', 'Fire', 'Icefire', 'Cyane',
    'Light Pink', 'Autumn', 'Magenta', 'Magred', 'Yelmag', 'Yelblu', 'Orange & Teal', 'Tiamat',
    'April Night', 'Orangery', 'C9', 'Sakura', 'Aurora', 'Atlantica', 'C9 2', 'C9 New',
    'Temperature', 'Aurora 2', 'Retro Clown', 'Candy', 'Toxy Reaf', 'Fairy Reaf', 'Semi Blue',
    'Pink Candy', 'Red Reaf', 'Aqua Flash', 'Yelblu Hot', 'Lite Light', 'Red Flash',
    'Blink Red', 'Red Shift', 'Red Tide', 'Candy2',
]
