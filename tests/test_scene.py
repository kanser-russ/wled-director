import pickle
import random

import pytest

from wled_director.payload import PayloadBuilder
from wled_director.scene import Scene, pick_scene
from wled_director.tags import ConfigError

from .conftest import make_config


def build(cfg, key, seed=1, **kw):
    return Scene(cfg, "xmas", key, rng=random.Random(seed), **kw)


def target(scene, name):
    return next(t for t in scene.targets if t.target.name == name)


def test_layer_order_and_scheme(cfg):
    s = build(cfg, "basic")
    eaves = target(s, "run").state
    assert eaves["seg"][0]["fx"] == "Twinklefox"
    assert eaves["transition"] == 20                      # from defaults
    t1 = target(s, "duo.T1").state
    assert t1["seg"][0]["col"][0] == s.memory.slots["secondary"][0]   # zone wled beats the look


def test_disabled_nodes_are_skipped(cfg):
    s = build(cfg, "basic")
    assert "spare" not in [t.target.name for t in s.targets]


def test_follow_shares_look_and_rolls(cfg):
    s = build(cfg, "basic")
    assert s.plans["tree2d"].source == "follow"
    assert s.plans["tree2d"].look_name == "plain"


def test_zone_default_and_type_default(cfg):
    s = build(cfg, "basic")
    assert s.plans["star"].source == "zone" and s.plans["star"].look_name == "plain"
    assert s.plans["up"].source == "type"


def test_companions_win_over_zone_default():
    cfg = make_config()
    from wled_director.tags import load_string
    from wled_director.config import Config
    import textwrap
    from .conftest import MINI
    text = MINI.replace("      basic:\n", "      spiral_scene:\n        zones: { tree2d: { look: spiral } }\n      basic:\n")
    cfg = Config(load_string(textwrap.dedent(text)), "t")
    s = Scene(cfg, "xmas", "spiral_scene", rng=random.Random(1))
    assert s.plans["star"].source == "companion" and s.plans["star"].look_name == "twinkle"


def test_copy_zone_mirrors_resolved_state(cfg):
    s = build(cfg, "copy_scene")
    eaves = target(s, "run").state
    t1 = target(s, "duo.T1").state
    assert t1["seg"] == eaves["seg"] and t1["transition"] == 50


def test_animate_reroll_changes_only_named_slots(cfg):
    s = build(cfg, "anim", seed=3)
    sx_before = target(s, "duo.T1").state["seg"][0]["sx"]
    assert s.animate_every == 30
    s.tick()
    st = target(s, "duo.T1").state
    assert st["seg"][0]["sx"] == sx_before            # rolls not in reroll stay put
    assert st["seg"][0]["rev"] is True               # animate layer applied


def test_fixed_plays_nominals_and_no_animate(cfg):
    s = build(cfg, "fixedone")
    assert target(s, "run").state["seg"][0]["sx"] == 80
    assert s.animate_every is None


def test_wildness_cap_filters_menu_picks():
    import textwrap
    from wled_director.config import Config
    from wled_director.tags import load_string
    from .conftest import MINI
    text = MINI.replace("      basic:\n", "      menu:\n        zones: { eaves: { look: { busy: 50, plain: 50 } } }\n      basic:\n")
    cfg = Config(load_string(textwrap.dedent(text)), "t")
    picks = {Scene(cfg, "xmas", "menu", rng=random.Random(i), wildness=10).plans["eaves"].look_name for i in range(30)}
    assert picks == {"plain"}


def test_scene_leaves_config_untouched(shipped):
    before = pickle.dumps(shipped.tree)
    for st in shipped.show_types:
        for key in shipped.scenes(st):
            s = Scene(shipped, st, key, rng=random.Random(2))
            PayloadBuilder(shipped).node_payloads(s)
            if s.animate_every:
                s.tick()
    assert pickle.dumps(shipped.tree) == before


def test_unknown_scene(cfg):
    with pytest.raises(ConfigError):
        build(cfg, "nope")


def test_pick_scene_respects_weights(cfg):
    keys = {pick_scene(cfg, "xmas", random.Random(i)) for i in range(50)}
    assert keys <= set(cfg.scenes("xmas"))


def test_scene_wildness_gates_scene_picks():
    import textwrap
    from wled_director.config import Config
    from wled_director.scene import pick_scene, scene_wildness
    from wled_director.tags import load_string
    from .conftest import MINI
    text = MINI.replace("      basic:\n", "      calm:\n        zones: { eaves: { look: plain } }\n"
                        "      frantic:\n        wildness: 90\n        zones: { eaves: { look: busy } }\n"
                        "      basic:\n")
    cfg = Config(load_string(textwrap.dedent(text)), "t")
    assert scene_wildness(cfg, "xmas", "calm") == 0
    assert scene_wildness(cfg, "xmas", "frantic") == 90          # manual rating wins
    picks = {pick_scene(cfg, "xmas", random.Random(i), wildness=10) for i in range(60)}
    assert "frantic" not in picks and "calm" in picks
    picks = {pick_scene(cfg, "xmas", random.Random(i), wildness=100) for i in range(60)}
    assert "frantic" in picks                                     # 100 = un-gated


def test_repick_wild_looks_only_changes_hot_menu_zones():
    import textwrap
    from wled_director.config import Config
    from wled_director.tags import load_string
    from .conftest import MINI
    text = MINI.replace("      basic:\n", "      menu:\n        zones: { eaves: { look: { busy: 50, plain: 50 } } }\n      basic:\n")
    cfg = Config(load_string(textwrap.dedent(text)), "t")
    for i in range(40):
        s = Scene(cfg, "xmas", "menu", rng=random.Random(i), wildness=100)
        if s.plans["eaves"].look_name != "busy":
            continue
        assert s.repick_wild_looks() == []            # dial still 100: nothing to do
        s.wildness = 10
        assert s.repick_wild_looks() == ["eaves"]
        assert s.plans["eaves"].look_name == "plain"
        assert len([t for t in s.targets if t.zone == "eaves"]) >= 1
        s.tick()
        break
    else:
        raise AssertionError("never rolled busy")
