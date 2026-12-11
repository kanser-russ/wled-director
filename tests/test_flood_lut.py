import json

import pytest

from wled_director.calibrate import parse_light
from wled_director.director import Director
from wled_director.flood_lut import FloodLut, Pair, load_luts, normalize, save_luts
from wled_director.payload import PayloadBuilder
from wled_director.tags import ConfigError

from .conftest import MINI, make_config
from .test_wled_director import HOSTS, mock_node, router  # noqa: F401 - fixture


def P(px, fl, name=None):
    return Pair(tuple(px), tuple(fl), name)


def test_normalize():
    assert normalize([135, 0, 0]) == ((255, 0, 0), pytest.approx(135 / 255))
    assert normalize([0, 0, 0]) == ((0, 0, 0), 0.0)
    assert normalize([100, 50, 0])[0][1] in (127, 128)


def test_no_pairs_is_no_correction():
    lut = FloodLut(())
    assert lut.lookup([255, 128, 0]) == (255, 128, 0)


def test_exact_pair_and_dim_colour_land_on_pair():
    lut = FloodLut([P([255, 0, 0], [255, 20, 0]), P([0, 0, 255], [10, 0, 255])])
    assert lut.lookup([255, 0, 0]) == (255, 20, 0)
    rgb, bri = lut.apply([135, 0, 0], 200)        # red_dim: same pair, level into brightness
    assert rgb == [255, 20, 0] and bri == round(200 * 135 / 255)
    assert lut.apply([0, 0, 0], 200) == ([0, 0, 0], 0)


def test_blend_between_pairs_and_reach_fade():
    pairs = [P([255, 0, 0], [255, 40, 0]), P([255, 255, 0], [255, 215, 0])]
    lut = FloodLut(pairs, reach=None)
    mid = lut.lookup([255, 128, 0])                # halfway: both corrections, equal weight
    assert mid == (255, 128, 0)                    # +40 and -40 on green cancel
    near_red = lut.lookup([255, 30, 0])
    assert 30 < near_red[1] < 70                   # mostly red's +40
    far = FloodLut([P([255, 0, 0], [255, 40, 0])], reach=60).lookup([0, 0, 255])
    nofade = FloodLut([P([255, 0, 0], [255, 40, 0])], reach=None).lookup([0, 0, 255])
    assert far[1] < nofade[1]                      # far from every pair: fades towards none


def test_add_replaces_near_and_same_name():
    pairs, gone = FloodLut.add((), [255, 0, 0], [255, 20, 0], "red")
    assert len(pairs) == 1 and not gone
    pairs, gone = FloodLut.add(pairs, [255, 10, 0], [255, 25, 0], None, replace_within=24)
    assert len(pairs) == 1 and len(gone) == 1     # close: replaced
    pairs, gone = FloodLut.add(pairs, [0, 0, 255], [0, 0, 255], "blue")
    assert len(pairs) == 2
    pairs, gone = FloodLut.add(pairs, [10, 0, 255], [0, 5, 255], "blue", replace_within=0)
    assert len(pairs) == 2 and gone[0].name == "blue"
    pairs, gone = FloodLut.remove_nearest(pairs, [0, 0, 200])
    assert len(pairs) == 1 and gone.name == "blue"
    with pytest.raises(ValueError):
        FloodLut.add(pairs, [0, 0, 0], [1, 1, 1])


def test_save_load_roundtrip(tmp_path):
    path = str(tmp_path / "flood_lut.yaml")
    save_luts(path, {"f1": (Pair((255, 0, 0), (255, 20, 0), "red", "2026-12-03T10:00:00"),), "x": ()})
    got = load_luts(path)
    assert got["f1"][0] == Pair((255, 0, 0), (255, 20, 0), "red", "2026-12-03T10:00:00")
    assert got["x"] == ()
    (tmp_path / "bad.yaml").write_text("f1:\n  - {pixel: [1, 2]}\n")
    with pytest.raises(ConfigError):
        load_luts(str(tmp_path / "bad.yaml"))


def test_payload_uses_lut_instead_of_rgb_hue(tmp_path):
    (tmp_path / "_config.yaml").write_text(MINI)
    (tmp_path / "flood_lut.yaml").write_text("f1:\n  - {pixel: [255, 0, 0], flood: [255, 30, 0]}\n")
    from wled_director.config import load_config
    cfg = load_config(str(tmp_path))
    fl = cfg.floods["f1"]
    assert fl.lut == "f1" and fl.state_topic == "floods/f1/state"
    pb = PayloadBuilder(cfg, {}, lambda *a: None)

    class TS:
        state = {"col": [128, 0, 0], "bri": 255}
    p = pb.flood_payload(fl, TS())
    assert p["color"] == {"r": 255, "g": 30, "b": 0}
    assert p["brightness"] == (128 * 128) >> 8     # level 128/255 of 255, then correct.bri 128
    # no LUT file: old behaviour unchanged
    assert make_config().flood_lut("f1") is None


def test_parse_light():
    assert parse_light('{"state":"ON","color":{"r":1,"g":2,"b":3},"brightness":9}') == \
        {"state": "ON", "rgb": [1, 2, 3], "bri": 9}
    assert parse_light("OFF") == {"state": "OFF"}


async def test_calibration_flow(router, tmp_path):  # noqa: F811
    for h in HOSTS.values():
        mock_node(router, h)
    router.get("http://a.local/json/state").respond(json={"seg": [{"id": 0, "col": [[255, 0, 0], [0, 0, 0]]}]})
    (tmp_path / "_config.yaml").write_text(MINI)
    d = Director(str(tmp_path))
    published = {}

    class FakeMqtt:
        def announce_review(self, *a):
            pass

        def announce_hold(self, *a):
            pass

        def announce_studio(self, *a):
            pass

        def publish(self, topic, data, retain=True, absolute=False):
            published.setdefault(topic, []).append(data)

        def announce(self, show_types):
            pass

        def announce_calibration(self, *a):
            published["cal_announced"] = a

    d.mqtt = FakeMqtt()
    d.publish_all()
    assert published["cal_announced"][0] == ["f1"] and published["cal_announced"][1] == ["f1"]
    assert "custom" in published["cal_announced"][3]
    await d.step()                                   # a scene is running
    ends = d.scene_ends
    d.queue.put_nowait(("calibrate/node", "a"))
    d.queue.put_nowait(("calibrate/color", "red"))
    d.queue.put_nowait(("calibrate/set", "ON"))
    await d.step()
    assert d.cal.active and published["status/calibrate"][-1] == "ON"
    posts = [json.loads(c.request.content) for c in router.calls
             if c.request.method == "POST" and c.request.url.host == "a.local"]
    assert posts[-1]["seg"]["fx"] == 0 and posts[-1]["seg"]["col"][0] == [255, 0, 0]
    assert "a" in d.nodes.held
    # a burst of picker moves -> one flood send with the latest colour
    n_before = len(published["floods/f1"])
    for g in (10, 20, 30):
        d.queue.put_nowait(("calibrate/flood_light", json.dumps({"color": {"r": 255, "g": g, "b": 0}})))
    await d.step()
    assert len(published["floods/f1"]) == n_before + 1
    assert published["floods/f1"][-1]["color"] == {"r": 255, "g": 30, "b": 0}
    # scene timers paused
    d.scene_ends = ends.replace(year=2000)
    key = d.scene.key
    d.queue.put_nowait(("calibrate/capture", "PRESS"))
    await d.step()
    assert d.scene.key == key
    pairs = d.config.lut_pairs["f1"]
    assert pairs[0].pixel == (255, 0, 0) and pairs[0].flood == (255, 30, 0) and pairs[0].name == "red"
    assert (tmp_path / "flood_lut.yaml").exists()
    assert published["status/flood_lut"][-1] == 1
    # Next LUT pair: reference and flood go to a saved pair
    d.queue.put_nowait(("calibrate/next", "PRESS"))          # move away first
    await d.step()
    d.queue.put_nowait(("calibrate/next_pair", "PRESS"))
    await d.step()
    assert d.cal.state.pixel == [255, 0, 0] and d.cal.state.flood_rgb == [255, 30, 0]
    assert published["floods/f1"][-1]["color"] == {"r": 255, "g": 30, "b": 0}
    # leaving: holds released, fresh scene next pass
    d.queue.put_nowait(("calibrate/set", "OFF"))
    await d.step()
    assert not d.cal.active and "a" not in d.nodes.held and "f1" not in d.flood_held
    await d.step()
    assert d.scene_ends > ends.replace(year=2000)
    # the scene's red flood now goes through the LUT
    assert d.config.flood_lut("f1") is not None
    await d.nodes.close()


def test_save_keeps_selected_and_backup(tmp_path):
    from wled_director.flood_lut import load_lut_file
    path = str(tmp_path / "flood_lut.yaml")
    save_luts(path, {"f1": (Pair((255, 0, 0), (255, 20, 0)),)}, {"flood": "f1", "node": "a", "color": None})
    save_luts(path, {"f1": ()}, {"flood": "f1"})
    luts, sel = load_lut_file(path)
    assert sel == {"flood": "f1"} and luts == {"f1": ()}
    old, _ = load_lut_file(path + ".bak")
    assert len(old["f1"]) == 1


GROUPS = MINI.replace(
    "    f1: { topic: floods/f1, lut: f1, correct: { bri: 128 } }",
    "    f1: { topic: floods/f1, lut: ble }\n"
    "    f2: { topic: floods/f2, lut: ble }\n"
    "    bulb: { topic: lamps/bulb/command, lut: hue_bulb }")


def test_lut_groups_and_migration(tmp_path):
    from wled_director.config import load_config
    (tmp_path / "_config.yaml").write_text(GROUPS)
    (tmp_path / "flood_lut.yaml").write_text(
        "ble:\n  - {pixel: [255, 0, 0], flood: [255, 30, 0]}\n"
        "f2:\n  - {pixel: [255, 5, 0], flood: [255, 50, 0]}\n"      # near ble's red: skipped
        "  - {pixel: [0, 0, 255], flood: [0, 10, 255]}\n")           # new: joins ble
    cfg = load_config(str(tmp_path))
    assert cfg.lut_groups() == {"ble": ["f1", "f2"], "hue_bulb": ["bulb"]}
    assert "f2" not in cfg.lut_pairs and len(cfg.lut_pairs["ble"]) == 2
    assert cfg.lut_migrated and "1 of 2" in cfg.lut_migrated[0]
    assert cfg.flood_lut("f1").lookup([0, 0, 255]) == (0, 10, 255)    # shared table
    assert cfg.flood_lut("bulb") is None


async def test_group_select_filters_floods(router, tmp_path):  # noqa: F811
    for h in HOSTS.values():
        mock_node(router, h)
    (tmp_path / "_config.yaml").write_text(GROUPS)
    d = Director(str(tmp_path))
    published = {}

    class FakeMqtt:
        def announce_review(self, *a):
            pass

        def announce_hold(self, *a):
            pass

        def announce_studio(self, *a):
            pass

        def publish(self, topic, data, retain=True, absolute=False):
            published.setdefault(topic, []).append(data)

        def announce(self, *a):
            pass

        def announce_calibration(self, *a):
            published.setdefault("cal_announced", []).append(a)

    d.mqtt = FakeMqtt()
    d.publish_all()
    assert published["cal_announced"][-1][0] == ["ble", "hue_bulb"]
    assert published["cal_announced"][-1][1] == ["f1", "f2"]
    d.queue.put_nowait(("calibrate/lut", "hue_bulb"))
    await d.step()
    assert published["cal_announced"][-1][1] == ["bulb"]
    assert published["status/calibrate_flood"][-1] == "bulb"
    assert published["status/calibrate_lut"][-1] == "hue_bulb"
    from wled_director.flood_lut import load_lut_file
    assert load_lut_file(str(tmp_path / "flood_lut.yaml"))[1]["lut"] == "hue_bulb"   # remembered
    d.queue.put_nowait(("calibrate/flood", "f1"))            # not in the group: ignored
    await d.step()
    assert published["status/calibrate_flood"][-1] == "bulb"
    await d.nodes.close()


def test_no_lut_key_means_no_lut(tmp_path):
    from wled_director.config import load_config
    (tmp_path / "_config.yaml").write_text(MINI.replace("lut: f1, ", ""))
    (tmp_path / "flood_lut.yaml").write_text("f1:\n  - {pixel: [255, 0, 0], flood: [255, 30, 0]}\n")
    cfg = load_config(str(tmp_path))
    assert cfg.floods["f1"].lut is None and cfg.flood_lut("f1") is None
    assert cfg.lut_groups() == {}


def test_node_lut_corrects_colours(tmp_path):
    from wled_director.config import load_config
    (tmp_path / "_config.yaml").write_text(GROUPS)
    cfg = load_config(str(tmp_path))
    assert cfg.node_lut("a") is None
    from wled_director.config import Config
    tree = dict(cfg.tree)
    nodes = {"wled": {"a": {"host": "http://a", "lut": "px", "segments": {"Main": [0, 10], "Star": [10, 20]},
                            "luts": {"Star": "off"}}}, "floods": {}}
    tree["nodes"] = nodes
    c2 = Config(tree, str(tmp_path))
    c2.lut_pairs["px"] = load_luts_pair()
    assert c2.node_lut("a", "Main").apply_rgb([255, 0, 0]) == [255, 20, 0]
    assert c2.node_lut("a", "Main").apply_rgb([128, 0, 0]) == [128, 10, 0]   # level kept
    assert c2.node_lut("a", "Star") is None
    assert list(c2.lut_members()) == ["a.Main"] and c2.lut_groups() == {"px": ["a.Main"]}
    from wled_director.payload import PayloadBuilder
    pb = PayloadBuilder(c2)
    seg = pb._finish_seg({"col": [[255, 0, 0]]}, c2.nodes["a"], None, lut=c2.node_lut("a", "Main"))
    assert seg["col"][0] == [255, 20, 0]


def load_luts_pair():
    from wled_director.flood_lut import Pair
    return (Pair((255, 0, 0), (255, 20, 0)),)


async def test_calibrate_pixel_node_target(router, tmp_path):  # noqa: F811
    for h in HOSTS.values():
        mock_node(router, h)
    router.get("http://a.local/json/state").respond(json={"seg": [{"id": 0, "col": [[255, 0, 0], [0, 0, 0]]}]})
    cfg = MINI.replace("    b:     { host: http://b.local, bri: 120,", "    b:     { host: http://b.local, lut: px, bri: 120,")
    assert "lut: px" in cfg
    (tmp_path / "_config.yaml").write_text(cfg)
    d = Director(str(tmp_path))
    assert d.config.lut_groups().get("px") == ["b"]
    d.queue.put_nowait(("calibrate/lut", "px"))
    d.queue.put_nowait(("calibrate/node", "a"))
    d.queue.put_nowait(("calibrate/color", "red"))
    d.queue.put_nowait(("calibrate/set", "ON"))
    await d.step()
    assert d.cal.active and d.cal.state.flood == "b"
    assert "a" in d.nodes.held and "b" in d.nodes.held
    assert d.nodes.held["b"]["seg"]["col"][0] == [255, 0, 0]
    d.queue.put_nowait(("calibrate/flood_light", json.dumps({"color": {"r": 255, "g": 30, "b": 0}})))
    d.queue.put_nowait(("calibrate/capture", "PRESS"))
    await d.step()
    assert d.config.lut_pairs["px"][0].flood == (255, 30, 0)
    assert d.config.node_lut("b").apply_rgb([255, 0, 0]) == [255, 30, 0]
    d.queue.put_nowait(("calibrate/set", "OFF"))
    await d.step()
    assert "b" not in d.nodes.held
    await d.nodes.close()


def test_kelvin_tint():
    from wled_director.calibrate import tint
    assert tint([255, 255, 255], 6500) == [255, 255, 255]          # neutral = unchanged
    warm, cool = tint([255, 255, 255], 2700), tint([255, 255, 255], 9000)
    assert warm[0] == 255 and warm[2] < warm[1] < 255               # warmer: blue drops most
    assert cool[2] == 255 and cool[0] < cool[1] < 255               # cooler: red drops most
    assert tint([255, 0, 0], 2700) == [255, 0, 0]                   # no blue/green to take from red


async def test_kelvin_light_tints_base_and_wheel_resets(router, tmp_path):  # noqa: F811
    for h in HOSTS.values():
        mock_node(router, h)
    (tmp_path / "_config.yaml").write_text(MINI)
    d = Director(str(tmp_path))
    d.queue.put_nowait(("calibrate/node", "a"))
    d.queue.put_nowait(("calibrate/set", "ON"))
    await d.step()
    d.queue.put_nowait(("calibrate/flood_light", json.dumps({"color": {"r": 255, "g": 255, "b": 255}})))
    d.queue.put_nowait(("calibrate/flood_light", json.dumps({"color_temp": 2700})))
    await d.step()
    st = d.cal.state
    assert st.flood_rgb[0] == 255 and st.flood_rgb[2] < 120 and st.kelvin == 2700
    d.queue.put_nowait(("calibrate/flood_light", json.dumps({"color_temp": 6500})))
    await d.step()
    assert st.flood_rgb == [255, 255, 255]                          # slider back = base again
    d.queue.put_nowait(("calibrate/flood_light", json.dumps({"color": {"r": 0, "g": 255, "b": 0}})))
    await d.step()
    assert st.kelvin is None and st.flood_rgb == [0, 255, 0]
    await d.nodes.close()
