"""Scopes: scene > show > shared for looks, menus, schemes and lists (scopes.py)."""
import random

import pytest

from wled_director.scene import Scene
from wled_director.tags import ConfigError

from .conftest import make_config

BASE = """
settings: { default_show_type: v2 }
knobs: { cooldown: 0, hue_memory: 0, matrix_2d: 0 }
defaults: { seg: [{ fx: Solid, col: [black] }], scheme: base }
nodes:
  wled:
    a: { host: a.local }
    b: { host: b.local }
zones:
  one: { targets: [a] }
  two: { targets: [b] }
colors:
  red: [255, 0, 0]
  green: [0, 255, 0]
  blue: [0, 0, 255]
  black: [0, 0, 0]
shared:
  looks:
    solid: { fx: Solid, col: [red] }
    twinkle: { fx: Twinkle, col: [!pick primary] }
  menus:
    calm: { solid: 50, twinkle: 50 }
  schemes:
    base: { primary: red }
    porch: { primary: green }
  lists:
    rgb: [red, green, blue]
show_types:
  v2:
    name: V2
    group: v2
    looks:
      glow: { fx: Breathe, col: [blue] }
    schemes:
      porch: { primary: blue }
    %s
    scenes:
      s1:
        scheme: porch
        looks:
          pulse: { fx: Breathe, sx: 40, col: [!pick primary] }
        zones:
          one: { look: pulse }
          two: { look: glow }
      s2:
        zones:
          one: { look: solid }
          two: { look: calm }
      %s
  other:
    scenes:
      o1: { zones: { one: v2.glow } }
"""


def cfg(show: str = "", scenes: str = ""):
    return make_config(BASE % (show, scenes))


def test_shared_section_is_the_top_level():
    c = cfg()
    assert "solid" in c.looks and "calm" in c.menus and "rgb" in c.lists and "porch" in c.schemes


def test_show_and_scene_items_get_dotted_names():
    c = cfg()
    assert "v2.glow" in c.looks
    assert "v2.s1.pulse" in c.looks
    assert "v2.porch" in c.schemes
    assert c.show_types["v2"]["scenes"]["s1"]["zones"]["one"]["look"] == "v2.s1.pulse"
    assert c.show_types["v2"]["scenes"]["s1"]["zones"]["two"]["look"] == "v2.glow"
    assert c.show_types["v2"]["scenes"]["s2"]["zones"]["one"]["look"] == "solid"
    # scope keys don't stay on the scene or show
    assert "looks" not in c.show_types["v2"]["scenes"]["s1"]
    assert "looks" not in c.show_types["v2"]


def test_scheme_falls_through_scene_show_shared():
    c = cfg()
    assert c.show_types["v2"]["scenes"]["s1"]["scheme"] == "v2.porch"   # show beats shared
    s = Scene(c, "v2", "s1", rng=random.Random(1))
    assert s.scheme["primary"] == "blue"


def test_shadow_warns_unless_overrides():
    c = cfg()
    assert any("scheme 'porch' in show type v2 shadows shared" in w for w in c.scope_warnings)
    c = cfg(show="overrides: [porch]")
    assert not any("porch" in w for w in c.scope_warnings)


def test_overrides_that_shadow_nothing_warn():
    c = cfg(show="overrides: [porch, nothing_here]")
    assert any("overrides: nothing_here shadows nothing" in w for w in c.scope_warnings)


def test_shared_prefix_reaches_past_a_shadow():
    c = cfg(scenes="s3: { scheme: shared.porch, zones: { one: shared.solid } }")
    sc = c.show_types["v2"]["scenes"]["s3"]
    assert sc["scheme"] == "porch"
    assert sc["zones"]["one"] == "solid"


def test_scene_local_wins_and_is_private():
    c = cfg(scenes="s3: { looks: { glow: { fx: Solid, col: [green] } }, overrides: [glow], zones: { one: { look: glow } } }")
    assert c.show_types["v2"]["scenes"]["s3"]["zones"]["one"]["look"] == "v2.s3.glow"
    assert "v2.s3.glow" in c.scene_private and "v2.glow" not in c.scene_private
    assert not c.scope_warnings or all("v2.s3" not in w for w in c.scope_warnings)


def test_another_scenes_locals_are_not_found_by_bare_name():
    with pytest.raises(ConfigError, match="unknown look or menu 'pulse'"):
        cfg(scenes="s3: { zones: { one: { look: pulse } } }")


def test_other_show_reaches_show_level_by_dotted_name():
    c = cfg()
    assert c.show_types["other"]["scenes"]["o1"]["zones"]["one"] == "v2.glow"


def test_included_scene_keeps_its_home_names():
    c = cfg()
    text = BASE.replace("  other:\n", "  other:\n    include: { v2.s1: 100 }\n") % ("", "")
    c = make_config(text)
    s = Scene(c, "other", "v2.s1", rng=random.Random(1))
    assert s.plans["one"].look_name == "v2.s1.pulse"


def test_show_group_clash_with_shared_group_errors():
    text = BASE.replace("    twinkle:", "    v2: { x: { fx: Solid } }\n    twinkle:") % ("", "")
    with pytest.raises(ConfigError, match="already has a group called 'v2'"):
        make_config(text)


def test_scene_key_clash_with_show_name_errors():
    with pytest.raises(ConfigError, match="scene 's1' has its own looks"):
        make_config(BASE.replace("      glow: { fx: Breathe, col: [blue] }",
                                 "      glow: { fx: Breathe, col: [blue] }\n      s1: { fx: Solid }") % ("", ""))


def test_old_top_level_sections_still_load():
    c = make_config("""
nodes: { wled: { a: { host: a.local } } }
zones: { one: { targets: [a] } }
colors: { red: [255, 0, 0] }
looks: { solid: { fx: Solid, col: [red] } }
shared: { looks: { other: { fx: Solid } } }
show_types: { x: { scenes: { s: { zones: { one: solid } } } } }
""")
    assert "solid" in c.looks and "other" in c.looks
    assert c.scope_notes


def test_studio_hides_scene_private_looks():
    from wled_director.studio import Studio

    c = cfg()

    class D:
        config = c

    st = Studio.__new__(Studio)
    st.d = D()
    assert "v2.s1.pulse" not in st.looks()
    assert "v2.glow" in st.looks() and "solid" in st.looks()


def test_group_must_be_a_name():
    with pytest.raises(ConfigError, match="group: must be a plain name"):
        make_config(BASE.replace("    group: v2\n", "    group: { v2: { scenes: {} } }\n") % ("", ""))


def test_scene_scheme_finds_scene_list_by_short_name():
    c = cfg(scenes="""s3:
        scheme: duo
        lists: { pair: [red, green] }
        schemes: { duo: { primary: !pick pair, secondary: !pick { from: pair, next: true } } }
        zones: { one: { look: solid, col: [!pick primary, !pick secondary] } }""")
    sch = c.schemes["v2.s3.duo"]
    assert sch["primary"].arg == "v2.s3.pair"
    s = Scene(c, "v2", "s3", rng=random.Random(2))
    assert {s.roles()["primary"], s.roles()["secondary"]} == {"#ff0000", "#00ff00"}
