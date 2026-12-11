import random
import textwrap
from pathlib import Path

import pytest

from wled_director.config import Config, load_config
from wled_director.tags import load_string

REPO = Path(__file__).resolve().parent.parent

MINI = """
settings: { default_show_type: xmas, default_duration: 100, wled_retry: { count: 2, seconds: 1 } }
knobs: { freedom: 1.0, wild_keys: [sx], cooldown: 0, hue_memory: 0, matrix_2d: 0 }
rules: { max_busy_zones: 1 }
defaults:
  transition: 20
  scheme: base
  seg:
    - { fx: Solid, pal: 0, col: [black, black, black], sx: 128, ix: 128, on: true }
nodes:
  wled:
    a:     { host: http://a.local, segments: { Main: [0, 100] } }
    b:     { host: http://b.local, bri: 120, segments: { Main: [0, 50] } }
    duo:   { host: http://duo.local, segments: { T1: [0, 10], T2: [10, 20] } }
    mat:   { host: http://mat.local, kind: matrix, matrix: { width: 16, height: 25 },
             segments: { Tree: { x: [0, 16], y: [0, 25] }, Star: [400, 430] } }
    angel: { host: http://angel.local, segments: { Main: [0, 16] },
             layouts: { wings: { Skirt: [0, 10], Wings: [10, 14], Top: [14, 16] } },
             parts: { skirt: [0-8, 15], head: [9] } }
    full:  { host: http://full.local, disabled: true, all_segment: All, node_uses_all: true, segments: { All: [0, 20], T1: [0, 10], T2: [10, 20] } }
    spare: { host: http://spare.local, disabled: true }
  spans: { run: [a, b], fspan: [full, a] }
  floods:
    f1: { topic: floods/f1, lut: f1, correct: { bri: 128 } }
zones:
  eaves: { targets: [run] }
  trees: { targets: [duo.T1, duo.T2, spare] }
  tree2d: { targets: [mat.Tree], follows: trees }
  fulltree: { targets: [full.T1, full.T2] }
  fullnode: { targets: [full] }
  fullspan: { targets: [fspan] }
  fullall: { targets: [full.All] }
  star: { targets: [mat.Star], follows: tree2d, default: { look: plain } }
  angel: { targets: [angel], follows: trees, default: { look: angel_look } }
  up: { targets: [f1] }
  up2: { targets: [f1] }
  duo_all: { targets: [duo] }
colors: { red: [255, 0, 0], green: [0, 255, 0], blue: [0, 0, 255], white: [255, 255, 255],
          warm: [255, 245, 190], black: [0, 0, 0] }
lists: { rgb: [red, green, blue], rg: [red, green] }
schemes:
  base: { primary: { hue: random }, neutral: warm }
  split: { primary: { hue: random }, secondary: { hue: { from: primary, shift: 120 } } }
  trad: { primary: !pick rg, secondary: !pick { from: rg, next: true } }
looks:
  plain: { busyness: 0, seg: [{ fx: Solid, col: [!pick primary] }] }
  twinkle: { busyness: 30, motion: twinkle, seg: [{ fx: Twinklefox, sx: !rand 80~40, col: [!pick primary, warm] }],
             on_strip: { seg: [{ spc: 1 }] } }
  busy: { busyness: 90, motion: chase, seg: [{ fx: Rolling Balls, sx: 200 }] }
  newfx: { busyness: 10, fallback: plain, seg: [{ fx: Not An Effect, pal: Nope, col: [red] }] }
  spiral: { busyness: 50, dims: [2d], seg: [{ fx: DNA Spiral }], companions: { star: { twinkle: 1 } } }
  angel_look: { parts: { skirt: !pick primary, head: white } }
  wings: { layout: wings, seg: [{ n: Skirt, fx: Solid }, !copy { zone: trees, keys: [fx, col], into: Wings }, { n: Top, fx: Solid }] }
menus:
  calm: { plain: 50, twinkle: 50 }
show_types:
  xmas:
    defaults: { zones: { up: { col: !pick primary, bri: 200 } } }
    scenes:
      basic:
        scheme: split
        zones:
          eaves: { look: twinkle }
          trees: { look: plain, wled: { seg: [{ col: [!pick secondary] }] } }
      stack_seg_last:
        zones:
          duo_all: { look: plain, wled: { seg: [{ col: [red] }] } }
          trees: { look: plain, wled: { seg: [{ col: [blue] }] } }
      stack_node_last:
        zones:
          trees: { look: plain, wled: { seg: [{ col: [blue] }] } }
          duo_all: { look: plain, wled: { seg: [{ col: [red] }] } }
      stack_flood_last:
        zones:
          up: { col: blue }
          up2: { col: red }
      parts_scene:
        zones:
          fulltree: { look: plain }
      node_scene:
        zones:
          fullnode: { look: plain }
      span_scene:
        zones:
          fullspan: { look: plain }
      all_scene:
        zones:
          fullall: { look: plain }
      layer_scene:
        zones:
          fullall: { look: plain }
          fulltree: { look: plain, wled: { seg: [{ bm: 2 }] } }
      copy_scene:
        zones:
          eaves: { look: twinkle, wled: { transition: 50 } }
          trees: { copy: eaves }
      anim:
        scheme: trad
        zones:
          eaves: { look: plain }
          trees: { look: twinkle }
        animate:
          every: 30
          reroll: [primary]
          zones:
            trees: { seg: [{ rev: !chance 100 }] }
      fixedone:
        fixed: true
        animate: 10
        zones:
          eaves: { look: twinkle }
"""


def make_config(text: str = MINI) -> Config:
    return Config(load_string(textwrap.dedent(text)), "test")


@pytest.fixture
def cfg() -> Config:
    return make_config()


@pytest.fixture
def rng() -> random.Random:
    return random.Random(1234)


@pytest.fixture
def shipped() -> Config:
    return load_config(str(REPO / "config"))
