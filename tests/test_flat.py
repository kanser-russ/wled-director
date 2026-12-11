"""Flat look keys (fx, col, sx, bri ... written straight on looks, zones, global, animate)."""
import importlib.util
import random
import sys
from pathlib import Path

import pytest

from wled_director.flat import flatten, strip_bri
from wled_director.payload import PayloadBuilder
from wled_director.scene import Scene
from wled_director.tags import ConfigError

from .conftest import MINI, make_config


def build(text, scene_key, seed=1):
    cfg = make_config(text)
    warns = []
    sc = Scene(cfg, "xmas", scene_key, rng=random.Random(seed), warn=warns.append)
    return cfg, sc, warns


def first_seg(cfg, sc, node="a"):
    return PayloadBuilder(cfg).node_payload(cfg.nodes[node], sc)["seg"][0]


def test_flatten_basics():
    assert flatten({"look": "x", "col": "red", "sx": 5, "transition": 40}) == {
        "look": "x", "transition": 40, "seg": ({"col": ("red",), "sx": 5},)}
    assert flatten({"col": "red"}, "flood") == {"col": "red"}          # floods stay flat
    assert flatten({"seg": [{"sx": 1}, {"sx": 2}], "fx": "Solid"})["seg"][1] == {"sx": 2, "fx": "Solid"}
    assert flatten({"look": "x"}) == {"look": "x"}


def test_flat_look_equals_seg_look():
    flat = MINI.replace("busy: { busyness: 90, motion: chase, seg: [{ fx: Rolling Balls, sx: 200 }] }",
                        "busy: { busyness: 90, motion: chase, fx: Rolling Balls, sx: 200 }")
    assert flat != MINI
    base = MINI.replace("eaves: { look: twinkle }", "eaves: { look: busy }")
    f = flat.replace("eaves: { look: twinkle }", "eaves: { look: busy }")
    c1, s1, _ = build(base, "basic")
    c2, s2, _ = build(f, "basic")
    assert first_seg(c1, s1) == first_seg(c2, s2)
    assert c2.looks["busy"]["seg"][0]["fx"] == "Rolling Balls"


def test_flat_zone_override_equals_wled_form():
    old = MINI
    new = MINI.replace("trees: { look: plain, wled: { seg: [{ col: [!pick secondary] }] } }",
                       "trees: { look: plain, col: !pick secondary }")
    assert new != old
    c1, s1, _ = build(old, "basic")
    c2, s2, w2 = build(new, "basic")
    assert first_seg(c1, s1, "duo") == first_seg(c2, s2, "duo")
    assert not w2


def test_zone_bri_is_segment_brightness_never_master():
    text = MINI.replace("eaves: { look: twinkle }", "eaves: { look: twinkle, bri: 60 }")
    cfg, sc, _ = build(text, "basic")
    p = PayloadBuilder(cfg).node_payload(cfg.nodes["b"], sc)
    assert p["bri"] == 120                       # the node's own master, untouched
    assert p["seg"][0]["bri"] == 60              # the zone's bri went to the segment


def test_master_is_node_bri_times_scale_and_255_without_one():
    cfg, sc, _ = build(MINI, "basic")
    pb = PayloadBuilder(cfg)
    assert pb.node_payload(cfg.nodes["a"], sc)["bri"] == 255      # no bri: in nodes.yaml
    assert pb.node_payload(cfg.nodes["b"], sc)["bri"] == 120
    pb.bri_scale = 0.5
    assert pb.node_payload(cfg.nodes["a"], sc)["bri"] == 128 or pb.node_payload(cfg.nodes["a"], sc)["bri"] == 127
    assert pb.node_payload(cfg.nodes["b"], sc)["bri"] == 60


def test_flood_bri_unchanged_and_look_bri_reaches_flood():
    cfg, sc, _ = build(MINI, "basic")
    f = PayloadBuilder(cfg).flood_payloads(sc)["f1"]
    assert f["state"] == "ON" and f["brightness"] == (200 * 128) >> 8


def test_animate_cannot_change_bri():
    out, found = strip_bri({"bri": 5, "seg": [{"bri": 9, "sx": 3}]})
    assert found and out == {"seg": ({"sx": 3},)}
    text = MINI.replace("      stack_seg_last:", """      anim_bri:
        zones:
          eaves: { look: plain }
        animate: { every: 30, zones: { eaves: { bri: 10, sx: 7 } } }
      stack_seg_last:""", 1)
    cfg, sc, warns = build(text, "anim_bri")
    assert any("animate can't change bri" in w for w in warns)
    sc.tick()
    seg = first_seg(cfg, sc)
    assert seg["sx"] == 7 and "bri" not in seg


def test_unknown_flat_key_warns():
    text = MINI.replace("eaves: { look: twinkle }", "eaves: { look: twinkle, sxx: 5 }")
    _, _, warns = build(text, "basic")
    assert any("unknown key 'sxx'" in w for w in warns)


def test_multi_segment_look_needs_names():
    bad = MINI.replace("wings: { layout: wings, seg: [{ n: Skirt, fx: Solid }, !copy { zone: trees, keys: [fx, col], into: Wings }, { n: Top, fx: Solid }] }",
                       "wings: { layout: wings, seg: [{ n: Skirt, fx: Solid }, { fx: Solid }] }")
    assert bad != MINI
    with pytest.raises(ConfigError, match="needs n:"):
        make_config(bad)
    wrong = MINI.replace("{ n: Top, fx: Solid }", "{ n: Nope, fx: Solid }")
    with pytest.raises(ConfigError, match="isn't in layout 'wings'"):
        make_config(wrong)
    make_config(MINI)   # the shipped shape is fine


def test_no_positional_fallback_for_named_entries():
    from wled_director.payload import _pick_seg
    segs = [{"n": "Skirt", "fx": 1}, {"n": "Top", "fx": 2}]
    default = {"fx": 0}
    assert _pick_seg(segs, "Top", 0, default) == {"n": "Top", "fx": 2}
    assert _pick_seg(segs, "Wings", 1, default) == default       # was segs[1] by position
    assert _pick_seg([{"fx": 5}], "Anything", 3, default) == {"fx": 5}   # one unnamed entry = flat form


def test_zone_level_flat_keys_in_zones_yaml():
    text = MINI.replace("  eaves: { targets: [run] }", "  eaves: { targets: [run], bri: 100 }")
    cfg, sc, _ = build(text, "basic")
    assert cfg.zones["eaves"].wled == {"bri": 100}
    assert first_seg(cfg, sc, "b")["bri"] == 100


def _converter():
    path = Path(__file__).resolve().parent.parent / "scripts" / "flatten_config.py"
    spec = importlib.util.spec_from_file_location("flatten_config", path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["flatten_config"] = mod
    spec.loader.exec_module(mod)
    return mod


class FakeMasters:
    flood_zones = {"floods"}

    def __init__(self, masters):
        self.zone_master = masters

    def convert(self, zone, bri, where):
        from flatten_config import Masters
        return Masters.convert(self, zone, bri, where)


def test_converter_rewrites_looks_and_wled_blocks():
    fc = _converter()
    looks = "a:\n  busyness: 0\n  seg:\n    - { fx: Solid, col: [red, black, black] }\n  on_strip:\n    seg: [{ spc: 1 }]\n"
    out = fc.convert_looks_text(looks)
    assert "  fx: Solid\n  col: [red, black, black]\n" in out and "on_strip: { spc: 1 }" in out and "seg" not in out
    multi = "w:\n  layout: wings\n  seg:\n    - { n: A, fx: Solid }\n    - { n: B, fx: Solid }\n"
    assert fc.convert_looks_text(multi) == multi.rstrip("\n") or fc.convert_looks_text(multi) == multi
    m = FakeMasters({"eaves": 255, "aux": 92})
    line = "      eaves: { look: phase, wled: { transition: 75, seg: [{ col: [red, black, black], sx: 5 }] } }"
    assert fc.convert_line(line, m, "t") == "      eaves: { look: phase, transition: 75, col: [red, black, black], sx: 5 }"
    assert fc.convert_line("      eaves: { look: u, wled: { bri: 100 } }", m, "t").endswith("{ look: u, bri: 100 }")
    assert fc.convert_line("  wled: { bri: 60 }", m, "t", "aux") == "  bri: 166"          # 60 x 255 / 92
    assert fc.convert_line("      floods: { col: red, bri: 128 }", m, "t") == "      floods: { col: red, bri: 128 }"
    assert fc.convert_line("      eaves: { seg: [{ rev: !chance 50 }] }", m, "t") == "      eaves: { rev: !chance 50 }"
