"""Overlapping zones stack: among scene-named zones the one written last
under the scene's `zones:` is on top; source priority still comes first."""
from wled_director.payload import PayloadBuilder

from .test_scene import build


def cols(cfg, key, node="duo"):
    s = build(cfg, key)
    p = PayloadBuilder(cfg).node_payload(cfg.nodes[node], s)
    return [seg["col"][0] for seg in p["seg"] if "col" in seg and seg.get("n") in ("T1", "T2")]


def test_later_segment_zone_paints_over_earlier_whole_node_zone(cfg):
    assert cols(cfg, "stack_seg_last") == [[0, 0, 255]] * 2


def test_later_whole_node_zone_paints_over_earlier_segment_zone(cfg):
    assert cols(cfg, "stack_node_last") == [[255, 0, 0]] * 2


def test_later_flood_zone_wins(cfg):
    s = build(cfg, "stack_flood_last")
    out = PayloadBuilder(cfg).flood_payloads(s)
    red = PayloadBuilder(cfg).flood_payload(cfg.floods["f1"], next(t for t in s.targets if t.zone == "up2"))
    assert out["f1"] == red


def test_scene_zone_still_beats_type_default(cfg):
    s = build(cfg, "stack_flood_last")
    assert {t.zone: t.plan.source for t in s.targets if t.kind == "flood"} == {"up": "scene", "up2": "scene"}


def test_scene_zone_key_that_matches_no_zone_warns(cfg):
    from wled_director.scene import Scene
    msgs = []
    Scene(cfg, "xmas", "basic", warn=msgs.append)
    assert not msgs
    cfg2 = __import__("tests.conftest", fromlist=["make_config"]).make_config(
        __import__("tests.conftest", fromlist=["MINI"]).MINI.replace(
            "          eaves: { look: twinkle }\n          trees: { look: plain, wled",
            "          eaves: { look: twinkle }\n          porch.Bay: { look: plain }\n          trees: { look: plain, wled", 1))
    Scene(cfg2, "xmas", "basic", warn=msgs.append)
    assert any("'porch.Bay' is not a zone" in m for m in msgs)


def test_target_naming_a_missing_segment_is_an_error_and_scene_skips_it(cfg):
    import pytest
    from wled_director.config import ConfigError
    from wled_director.scene import Scene
    with pytest.raises(ConfigError, match="no segment 'Nope'"):
        cfg.target("duo.Nope")
    from tests.conftest import MINI, make_config
    cfg2 = make_config(MINI.replace("trees: { targets: [duo.T1, duo.T2, spare] }", "trees: { targets: [duo.T1, duo.Gone, spare] }"))
    msgs = []
    s = Scene(cfg2, "xmas", "basic", warn=msgs.append)
    assert any("no segment 'Gone'" in m for m in msgs)
    assert "duo.Gone" not in [t.target.name for t in s.targets]
