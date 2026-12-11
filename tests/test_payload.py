import random

from wled_director.catalog import Catalog
from wled_director.payload import PayloadBuilder, geometry, parse_leds
from wled_director.scene import Scene


def scene(cfg, key="basic", seed=1):
    return Scene(cfg, "xmas", key, rng=random.Random(seed))


def test_geometry():
    assert geometry([0, 61]) == {"start": 0, "stop": 61}
    assert geometry({"x": [0, 16], "y": [0, 25]}) == {"start": 0, "stop": 16, "startY": 0, "stopY": 25}
    assert geometry(None) == {}


def test_parse_leds():
    assert parse_leds(["0-8", 15]) == [(0, 9), (15, 16)]


def test_node_payload_ids_geometry_and_cleanup(cfg):
    pb = PayloadBuilder(cfg)
    p = pb.node_payload(cfg.nodes["duo"], scene(cfg), tb=0)
    segs = p["seg"]
    assert segs[0]["n"] == "T1" and segs[0]["start"] == 0 and segs[1]["start"] == 10
    assert segs[0]["fx"] == 0                                  # Solid by id
    assert all(isinstance(c, list) and len(c) == 3 for c in segs[0]["col"])
    assert {"id": 2, "stop": 0} in segs                        # old segments removed
    assert p["on"] is True and p["tb"] == 0


def test_node_bri_default_and_strip_layer(cfg):
    p = PayloadBuilder(cfg).node_payload(cfg.nodes["b"], scene(cfg))
    assert p["bri"] == 120


def test_effect_ids_come_from_each_nodes_catalog(cfg):
    cat = Catalog(["Solid", "Twinklefox"], ["Default"], source="node")
    pb = PayloadBuilder(cfg, {"a": cat})
    s = scene(cfg)
    assert pb.node_payload(cfg.nodes["a"], s)["seg"][0]["fx"] == 1
    assert pb.node_payload(cfg.nodes["b"], s)["seg"][0]["fx"] == Catalog.builtin().effect_id("Twinklefox")


def test_missing_effect_uses_fallback_then_solid():
    from .conftest import MINI, make_config
    cfg = make_config(MINI.replace("eaves: { look: twinkle }\n          trees: { look: plain, wled",
                                   "eaves: { look: newfx }\n          trees: { look: plain, wled"))
    warnings = []
    pb = PayloadBuilder(cfg, warn=lambda k, m: warnings.append(m))
    s = scene(cfg)
    seg = pb.node_payload(cfg.nodes["a"], s)["seg"][0]
    assert seg["fx"] == 0 and seg["pal"] == 0                  # fallback look "plain" = Solid
    assert any("Not An Effect" in w for w in warnings)


def test_parts_become_individual_leds(cfg):
    p = PayloadBuilder(cfg).node_payload(cfg.nodes["angel"], scene(cfg))
    seg = p["seg"][0]
    assert seg["i"][:3] == [0, 9, seg["i"][2]] and "FFFFFF" in seg["i"]


def test_matrix_and_linear_segments(cfg):
    p = PayloadBuilder(cfg).node_payload(cfg.nodes["mat"], scene(cfg))
    assert p["seg"][0]["startY"] == 0 and p["seg"][0]["stopY"] == 25
    assert p["seg"][1]["start"] == 400 and "startY" not in p["seg"][1]


def test_flood_payload_and_correction(cfg):
    f = PayloadBuilder(cfg).flood_payloads(scene(cfg))["f1"]
    assert f["state"] == "ON" and f["brightness"] == (200 * 128) >> 8


def test_off_payloads(cfg):
    nodes, floods = PayloadBuilder(cfg).off_payloads()
    assert nodes == {n: {"on": False} for n in ("a", "b", "duo", "mat", "angel")}
    assert floods == {"f1": {"brightness": 0}}


def test_bri_scale_multiplies_final_bri(cfg):
    pb = PayloadBuilder(cfg)
    assert pb.node_payload(cfg.nodes["b"], scene(cfg))["bri"] == 120
    pb.bri_scale = 0.5
    assert pb.node_payload(cfg.nodes["b"], scene(cfg))["bri"] == 60
    assert pb._scale_bri(200) == 100 and pb._scale_bri(1) == 1
    pb.bri_scale = 0.0
    assert pb.node_payload(cfg.nodes["b"], scene(cfg))["bri"] == 0


def test_flood_takes_first_colour_slot():
    from types import SimpleNamespace
    from wled_director.payload import PayloadBuilder
    pb = PayloadBuilder(SimpleNamespace(colors={"red": [255, 0, 0]}, flood_lut=lambda n: None))
    fl = SimpleNamespace(name="f", correct={})
    for st in ({"col": ["red", [0, 0, 255]]}, {"seg": [{"col": [[255, 0, 0], [0, 0, 255]]}, {"col": [[1, 2, 3]]}]}):
        ts = SimpleNamespace(state=st)
        assert pb.flood_payload(fl, ts)["color"] == {"r": 255, "g": 0, "b": 0}


def test_all_segment_off_unless_targeted():
    from .conftest import MINI, make_config
    cfg = make_config(MINI.replace("disabled: true, all_segment", "all_segment"))
    segs = PayloadBuilder(cfg).node_payload(cfg.nodes["full"], scene(cfg, "parts_scene"))["seg"]
    by = {s["n"]: s for s in segs if "n" in s}
    assert [s["id"] for s in segs[:3]] == [0, 1, 2] and segs[0]["n"] == "All"
    assert by["All"]["on"] is False and by["All"]["stop"] == 20
    assert by["T1"]["on"] is True and by["T2"]["on"] is True


def test_all_segment_targeted_hides_parts():
    from .conftest import MINI, make_config
    cfg = make_config(MINI.replace("disabled: true, all_segment", "all_segment"))
    by = {s["n"]: s for s in PayloadBuilder(cfg).node_payload(cfg.nodes["full"], scene(cfg, "all_scene"))["seg"] if "n" in s}
    assert by["All"]["on"] is True and by["T1"]["on"] is False and by["T2"]["on"] is False


def test_nodes_without_all_segment_unchanged(cfg):
    segs = PayloadBuilder(cfg).node_payload(cfg.nodes["duo"], scene(cfg))["seg"]
    assert all(s.get("on", True) for s in segs)


def test_all_plus_parts_layers_parts_over_all_with_blend_mode():
    from .conftest import MINI, make_config
    cfg = make_config(MINI.replace("disabled: true, all_segment", "all_segment"))
    by = {s["n"]: s for s in PayloadBuilder(cfg).node_payload(cfg.nodes["full"], scene(cfg, "layer_scene"))["seg"] if "n" in s}
    assert by["All"]["on"] is True and by["T1"]["on"] is True and by["T2"]["on"] is True
    assert by["T1"]["bm"] == 2 and by["All"].get("bm") in (None, 0)


def test_node_uses_all_bare_node_drives_all_segment():
    from .conftest import MINI, make_config
    cfg = make_config(MINI.replace("disabled: true, all_segment", "all_segment"))
    by = {s["n"]: s for s in PayloadBuilder(cfg).node_payload(cfg.nodes["full"], scene(cfg, "node_scene"))["seg"] if "n" in s}
    assert by["All"]["on"] is True and by["T1"]["on"] is False and by["T2"]["on"] is False
    cfg = make_config(MINI.replace("disabled: true, all_segment", "all_segment").replace("node_uses_all: true, ", ""))
    by = {s["n"]: s for s in PayloadBuilder(cfg).node_payload(cfg.nodes["full"], scene(cfg, "node_scene"))["seg"] if "n" in s}
    assert by["All"]["on"] is False and by["T1"]["on"] is True


def test_span_drives_all_segment_when_node_uses_all():
    """A span (porch+garage) plays one effect over All, not per part."""
    from .conftest import MINI, make_config
    cfg = make_config(MINI.replace("disabled: true, all_segment", "all_segment"))
    by = {s["n"]: s for s in PayloadBuilder(cfg).node_payload(cfg.nodes["full"], scene(cfg, "span_scene"))["seg"] if "n" in s}
    assert by["All"]["on"] is True and by["T1"]["on"] is False and by["T2"]["on"] is False
