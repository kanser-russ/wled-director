"""Nested groups in looks, menus, lists and colors (names.py)."""
import random

import pytest

from wled_director.scene import Scene
from wled_director.tags import ConfigError

from .conftest import make_config

BASE = """
settings: { default_show_type: xmas }
knobs: { cooldown: 0, hue_memory: 0, matrix_2d: 0 }
defaults: { seg: [{ fx: Solid, col: [black] }] }
nodes:
  wled:
    a: { host: a.local }
    b: { host: b.local }
zones:
  one: { targets: [a] }
  two: { targets: [b] }
colors:
  red: [255, 0, 0]
  orange: [255, 170, 0]
  black: [0, 0, 0]
  halloween:
    orange: [240, 150, 0]
lists:
  plain: [red]
  halloween:
    trio: [orange, red]
looks:
  solid: { seg: [{ fx: Solid, col: [orange] }] }
  xmas:
    angel:
      wings: { seg: [{ fx: Twinklefox, col: [red] }] }
      other: { seg: [{ fx: Solid }], companions: { two: wings } }
  halloween:
    glow: { busyness: 10, seg: [{ fx: Solid, col: [orange, !pick trio] }] }
menus:
  xmas:
    angel:
      still: { wings: 50, other: 50 }
show_types:
  xmas:
    group: xmas
    scenes:
      s1: { zones: { one: { look: angel.wings }, two: angel.still } }
      s2: { zones: { one: xmas.angel.other } }
  halloween:
    scenes:
      h1: { zones: { one: { look: glow, wled: { seg: [{ col: [orange] }] } }, two: solid } }
%s
"""


def cfg(extra: str = ""):
    return make_config(BASE % extra)


def test_groups_flatten_to_dotted_names():
    c = cfg()
    assert "xmas.angel.wings" in c.looks
    assert "halloween.glow" in c.looks
    assert "xmas.angel.still" in c.menus
    assert list(c.colors["halloween.orange"]) == [240, 150, 0]
    assert "halloween.trio" in c.lists
    assert "xmas" not in c.looks


def test_short_names_resolve_in_own_group_then_up():
    c = cfg()
    # a menu inside xmas.angel finds its siblings
    assert set(c.menus["xmas.angel.still"]) == {"xmas.angel.wings", "xmas.angel.other"}
    assert c.looks["xmas.angel.other"]["companions"]["two"] == "xmas.angel.wings"
    # a list in the halloween group gets halloween.orange, red from the top
    assert list(c.lists["halloween.trio"]) == ["halloween.orange", "red"]
    # a look in the halloween group: colours and !pick lists by short name
    seg = c.looks["halloween.glow"]["seg"][0]
    assert seg["col"][0] == "halloween.orange"
    assert seg["col"][1].source == "halloween.trio"
    # a top-level look keeps the top-level orange
    assert list(c.looks["solid"]["seg"][0]["col"]) == ["orange"]


def test_show_type_group():
    c = cfg()
    s1 = c.scenes("xmas")["s1"]["zones"]
    assert s1["one"]["look"] == "xmas.angel.wings"
    assert s1["two"] == "xmas.angel.still"
    assert c.scenes("xmas")["s2"]["zones"]["one"] == "xmas.angel.other"
    # show type key is the default group
    h1 = c.scenes("halloween")["h1"]["zones"]
    assert h1["one"]["look"] == "halloween.glow"
    assert list(h1["one"]["wled"]["seg"][0]["col"]) == ["halloween.orange"]
    assert h1["two"] == "solid"


def test_scenes_build_with_grouped_names():
    c = cfg()
    s = Scene(c, "xmas", "s1", rng=random.Random(1))
    assert s.plans["one"].look_name == "xmas.angel.wings"
    assert s.plans["two"].look_name in ("xmas.angel.wings", "xmas.angel.other")
    h = Scene(c, "halloween", "h1", rng=random.Random(1))
    assert h.plans["one"].look_name == "halloween.glow"


def test_no_sideways_search_and_did_you_mean():
    with pytest.raises(ConfigError, match=r"unknown look or menu 'wings'.*xmas.angel.wings"):
        cfg("""
  extra:
    scenes:
      s3: { zones: { one: wings } }""")


def test_unknown_dotted_colour_is_an_error():
    with pytest.raises(ConfigError, match="unknown colour 'halloween.orang'"):
        cfg("""
  bad:
    scenes:
      x: { zones: { one: { look: solid, wled: { seg: [{ col: [halloween.orang] }] } } } }""")


def test_group_depth_cap():
    deep = BASE.replace("looks:\n", "looks:\n  a: { b: { c: { d: { seg: [{ fx: Solid }] } } } }\n", 1)
    make_config(deep % "")  # 3 groups deep is fine
    deeper = BASE.replace("looks:\n", "looks:\n  a: { b: { c: { d: { e: { seg: [] } } } } }\n", 1)
    with pytest.raises(ConfigError, match="at most 3 deep"):
        make_config(deeper % "")


def test_dots_in_names_and_look_menu_clash():
    with pytest.raises(ConfigError, match="can't contain dots"):
        make_config(BASE.replace("  solid:", '  "so.lid":', 1) % "")
    with pytest.raises(ConfigError, match="both a look and a menu"):
        make_config(BASE.replace("menus:\n", "menus:\n  solid: { solid: 1 }\n", 1) % "")


def test_dim_color_names_get_full_scoped_names():
    from wled_director.names import apply_groups
    from wled_director.tags import load_string
    tree = load_string("""
colors: { xmas: { red: [255, 0, 0] } }
lists: { xmas: { warm: [xmas.red] } }
looks: { xmas: { a: { col: [!dim [red, 128], !dim {color: warm, by: 9}] } } }
""")
    out = apply_groups(tree, set())
    a, b = out["looks"]["xmas.a"]["col"]
    assert a.color == "xmas.red" and b.color == "xmas.warm" and b.by == 9
