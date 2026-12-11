import json

from wled_director import studio_file
from wled_director.catalog import BUILTIN_EFFECTS, BUILTIN_PALETTES, Catalog
from wled_director.director import Director
from wled_director.payload import PayloadBuilder, check_2d_looks
from wled_director.scene import Scene

from .conftest import MINI, make_config
from .test_wled_director import HOSTS, mock_node, router  # noqa: F401

TWINKLEFOX = BUILTIN_EFFECTS.index("Twinklefox")
SPIRAL = BUILTIN_EFFECTS.index("DNA Spiral")


# ---- side file -------------------------------------------------------------
def test_side_file_blocks_keep_hand_edits(tmp_path):
    path = str(tmp_path / "studio.yaml")
    assert studio_file.save(path, "look", "warm", {"name": "Warm", "seg": [{"fx": "Solid", "col": [[1, 2, 3]]}]}) is False
    text = open(path).read()
    assert "# >>> look warm" in text and "col: [[1, 2, 3]]" in text
    # a hand edit outside the block, and a hand-written look
    open(path, "a").write("# my note\n")
    text = open(path).read().replace("looks:\n", "looks:\n  mine: { seg: [{ fx: Solid }] }\n")
    open(path, "w").write(text)
    assert studio_file.save(path, "look", "warm", {"name": "Warm", "seg": [{"fx": "Glitter"}]}) is True
    studio_file.save(path, "scheme", "warm", {"primary": "red"})
    data = studio_file.load(path)
    assert data["looks"]["warm"]["seg"][0]["fx"] == "Glitter"
    assert "mine" in data["looks"] and data["schemes"]["warm"]["primary"] == "red"
    assert "# my note" in open(path).read()
    assert studio_file.delete(path, "warm") == ["look", "scheme"]
    data = studio_file.load(path)
    assert "warm" not in data["looks"] and "mine" in data["looks"] and not data["schemes"]
    assert studio_file.slug("Trees - Warm Glitter") == "trees_warm_glitter"


def test_side_file_loads_into_config(tmp_path):
    (tmp_path / "_config.yaml").write_text(MINI)
    studio_file.save(str(tmp_path / "studio.yaml"), "look", "warm", {"name": "Warm", "seg": [{"fx": "Glitter", "col": ["red"]}]})
    studio_file.save(str(tmp_path / "studio.yaml"), "scheme", "warm", {"primary": "red"})
    studio_file.save(str(tmp_path / "studio.yaml"), "scene", "pair",
                     {"name": "Pair", "fixed": True, "zones": {"eaves": {"look": "studio.warm"}, "trees": {"look": "plain"}}})
    from wled_director.config import load_config

    cfg = load_config(str(tmp_path))
    assert cfg.studio_error is None
    assert "studio.warm" in cfg.looks and "studio.warm" in cfg.schemes
    assert "pair" in cfg.scenes("studio")
    s = Scene(cfg, "studio", "pair")
    assert s.plans["eaves"].look_name == "studio.warm"


def test_broken_side_file_is_left_out(tmp_path):
    (tmp_path / "_config.yaml").write_text(MINI)
    (tmp_path / "studio.yaml").write_text("looks:\n  bad: { seg: [{ fx: Solid, col: [no_such_colour] }] }\n  : : :\n")
    from wled_director.config import load_config

    cfg = load_config(str(tmp_path))
    assert cfg.studio_error and "plain" in cfg.looks and not any(k.startswith("studio.") for k in cfg.looks)


# ---- 2D --------------------------------------------------------------------
def test_2d_effect_on_strings_falls_back():
    cfg = make_config()
    cat = Catalog(list(BUILTIN_EFFECTS), list(BUILTIN_PALETTES), "node", "0.15", {"DNA Spiral"})
    pb = PayloadBuilder(cfg, {"duo": cat, "mat": cat})
    scene = Scene(cfg, "xmas", "basic")
    for ts in scene.targets:
        if ts.zone in ("trees", "tree2d"):
            ts.state = {"seg": [{"fx": "DNA Spiral"}]}
            ts.fallbacks = [("plain", {"fx": "Solid"})]
    duo = pb.node_payload(cfg.nodes["duo"], scene)
    assert {s["fx"] for s in duo["seg"] if "start" in s} == {0}
    mat = pb.node_payload(cfg.nodes["mat"], scene)
    assert mat["seg"][0]["fx"] == SPIRAL  # the matrix keeps its 2D effect


def test_2d_tag_assert():
    cfg = make_config()
    cat = Catalog(list(BUILTIN_EFFECTS), list(BUILTIN_PALETTES), "node", "0.15", {"Twinklefox"})
    msgs = check_2d_looks(cfg, {"mat": cat, "duo": cat})
    assert any("spiral" in m and "isn't a 2D effect on mat" in m for m in msgs)
    assert not any("duo" in m for m in msgs)  # only matrix nodes


# ---- Studio flow -------------------------------------------------------------
def posts_to(router, host):  # noqa: F811
    return [json.loads(c.request.content) for c in router.calls
            if c.request.method == "POST" and c.request.url.host == host]


async def test_studio_flow(router, tmp_path):  # noqa: F811
    for h in HOSTS.values():
        mock_node(router, h)
    ref_state = {"on": True, "bri": 128, "mainseg": 0,
                 "seg": [{"id": 0, "fx": TWINKLEFOX, "pal": 5, "sx": 90, "ix": 70,
                          "col": [[255, 0, 0], [0, 255, 0], [0, 0, 0]]}]}
    router.get("http://angel.local/json/state").respond(json=ref_state)
    (tmp_path / "_config.yaml").write_text(MINI)
    d = Director(str(tmp_path))
    published = {}
    announced = []

    class FakeMqtt:
        def publish(self, topic, data, retain=True, absolute=False):
            published[topic] = data

        def announce(self, *a):
            pass

        def announce_calibration(self, *a):
            pass

        def announce_review(self, *a):

            pass


        def announce_hold(self, *a):

            pass


        def announce_studio(self, *a):
            announced.append(a)

    d.mqtt = FakeMqtt()
    d.studio._start_ws = lambda: None  # the websocket is simulated with ref_changed()
    d.publish_all()
    assert announced and "Scene" in announced[-1][2] and "plain" in announced[-1][2]
    d.handle("pick_show", "basic")
    await d.step()
    ends = d.scene_ends

    # Studio on, reference = angel
    for t, p in (("studio/reference", "angel"), ("studio/set", "ON")):
        d.queue.put_nowait((t, p))
    await d.step()
    assert d.studio.active and published["status/studio"] == "ON"
    assert published["status/studio_reference_url"] == "http://angel.local"
    assert "angel" in d.nodes.skip
    before = len(router.calls)

    # Look pick on trees
    d.queue.put_nowait(("studio/zone", "trees"))
    d.queue.put_nowait(("studio/look", "twinkle"))
    await d.step()
    assert published["status/studio_look"] == "twinkle" and published["status/studio_zone_kind"] == "pixel"
    assert published["status/studio_look_info"].startswith("Twinklefox") and \
        published["status/studio_look_attrs"]["look"] == "twinkle"
    assert posts_to(router, "duo.local")[-1]["seg"][0]["fx"] == TWINKLEFOX
    assert not [c for c in router.calls[before:] if c.request.url.host == "angel.local"
                and c.request.method == "POST"]

    # Mirror the reference onto eaves (span a + b)
    d.queue.put_nowait(("studio/zone", "eaves"))
    d.queue.put_nowait(("studio/look", "Mirror Reference"))
    await d.step()
    d.studio.ref_changed(ref_state)
    await d.studio._push_task
    seg = posts_to(router, "a.local")[-1]["seg"][0]
    assert seg["fx"] == TWINKLEFOX and seg["sx"] == 90 and seg["col"][0] == [255, 0, 0]
    assert published["status/studio_mirroring"] == "Eaves"

    # flood zone mirrors the reference's colour slot
    d.queue.put_nowait(("studio/zone", "up"))
    d.queue.put_nowait(("studio/flood_slot", "Secondary"))
    d.queue.put_nowait(("studio/look", "Mirror Reference"))
    await d.step()
    assert published["status/studio_zone_kind"] == "flood"
    flood = published["floods/f1"]
    assert flood["color"] == {"r": 0, "g": 255, "b": 0}

    # mirror off keeps the zone frozen at the last state
    d.queue.put_nowait(("studio/zone", "eaves"))
    d.queue.put_nowait(("studio/look", "Hold Mirror"))
    await d.step()
    assert d.studio.picks["eaves"].kind == "state" and "eaves" not in d.studio.mirrors

    # Captures
    d.queue.put_nowait(("studio/name", "Red Twinkle"))
    d.queue.put_nowait(("studio/capture_look", "PRESS"))
    d.queue.put_nowait(("studio/capture_colors", "PRESS"))
    await d.step()
    assert "studio.red_twinkle" in d.config.looks and "studio.red_twinkle" in d.config.schemes
    look = d.config.looks["studio.red_twinkle"]
    assert look["seg"][0]["fx"] == "Twinklefox" and look["seg"][0]["col"][0] == "red"
    assert "studio.red_twinkle" in announced[-1][2]
    # Next reference look: cycles the captures, loads onto the reference, fills Name
    d.queue.put_nowait(("studio/name", "Something Else"))
    d.queue.put_nowait(("studio/next_ref_look", "PRESS"))
    await d.step()
    assert posts_to(router, "angel.local")[-1]["seg"][0]["fx"] == TWINKLEFOX
    assert d.studio.name == "Red Twinkle" and published["status/studio_ref_look"] == "studio.red_twinkle"
    d.studio.name = "Red Twinkle"

    d.queue.put_nowait(("studio/save_scene", "PRESS"))
    await d.step()
    saved = d.config.scenes("studio")["red_twinkle"]
    assert saved["zones"]["trees"]["look"] == "twinkle"
    assert saved["zones"]["eaves"]["wled"]["seg"][0]["fx"] == "Twinklefox"
    Scene(d.config, "studio", "red_twinkle")  # builds

    # Clear all: every zone back to the held scene
    d.queue.put_nowait(("studio/clear", "PRESS"))
    await d.step()
    assert not d.studio.picks and not d.studio.mirrors and d.studio.active
    assert published["floods/f1"] == d.payload_builder().flood_payloads(d.scene)["f1"]

    # Delete, then Studio off: fresh scene, reference released
    d.queue.put_nowait(("studio/delete", "PRESS"))
    await d.step()
    assert "studio.red_twinkle" not in d.config.looks and "studio" not in d.config.show_types
    d.queue.put_nowait(("studio/set", "OFF"))
    await d.step()
    assert not d.studio.active and "angel" not in d.nodes.skip and d.scene_ends != ends


async def test_reference_link_redirects(tmp_path):
    import asyncio
    (tmp_path / "_config.yaml").write_text(MINI.replace("settings: {", "settings: { studio: { link_port: 18089, reference: mat },"))
    d = Director(str(tmp_path), dry_run=True)
    await d.studio.start_link_server()
    r, w = await asyncio.open_connection("127.0.0.1", 18089)
    w.write(b"GET / HTTP/1.1\r\nHost: x\r\n\r\n")
    got = (await r.read()).decode()
    w.close()
    d.studio._link_server.close()
    assert got.startswith("HTTP/1.1 302") and "Location: http://mat.local/" in got


# ---- scenes from other show types ----------------------------------------------
INCLUDE = MINI.replace("""show_types:
  xmas:
""", """show_types:
  spooky:
    defaults: { scheme: trad, zones: { up: { col: red, bri: 50 } } }
    scenes:
      boo: { weight: 40, zones: { eaves: { look: plain } } }
      eek: { zones: { eaves: { look: busy } } }
  xmas:
    include: { spooky.boo: 50, studio: 100 }
""")


def test_include_scenes_from_other_show_types():
    import pytest
    from wled_director.tags import ConfigError

    cfg = make_config(INCLUDE)
    scenes = cfg.scenes("xmas")
    assert "spooky.boo" in scenes and "spooky.eek" not in scenes and "basic" in scenes
    assert scenes["spooky.boo"]["weight"] == 20
    s = Scene(cfg, "xmas", "spooky.boo")
    assert s.origin_type == "spooky" and s.show_type_key == "xmas"
    up = [ts for ts in s.targets if ts.zone == "up"][0]
    assert up.state["bri"] == 50                      # spooky's own defaults
    whole = make_config(INCLUDE.replace("spooky.boo: 50", "spooky.*: 100"))
    assert {"spooky.boo", "spooky.eek"} <= set(whole.scenes("xmas"))
    with pytest.raises(ConfigError):
        make_config(INCLUDE.replace("spooky.boo", "spooky.nope"))


async def test_studio_and_show_type_changes(tmp_path):
    (tmp_path / "_config.yaml").write_text(MINI)
    d = Director(str(tmp_path), dry_run=True)
    d.handle("show_type", "disabled")
    await d.step()
    assert d.scene is None and d.off_sent
    d.queue.put_nowait(("studio/set", "ON"))
    await d.step()
    assert d.studio.active and d.studio.baseline.key == "blank" and not d.studio.baseline.targets
    d.queue.put_nowait(("studio/zone", "eaves"))
    d.queue.put_nowait(("studio/look", "twinkle"))
    await d.step()
    assert d.studio.view().targets and d.scene is None       # Studio drives, the show stays paused
    d.handle("show_type", "xmas")
    await d.step()
    assert d.studio.active and d.scene is None and "when Studio ends" in d.studio.message
    d.studio.last_active -= 3 * 3600                        # inactivity timeout (120 min)
    await d.step()
    assert not d.studio.active
    await d.step()
    assert d.scene is not None and d.scene.show_type_key == "xmas"


def test_look_zones_limit():
    import pytest
    from wled_director.tags import ConfigError

    text = MINI.replace("busy: { busyness: 90,", "busy: { zones: [angel], busyness: 90,")
    cfg = make_config(text)
    s = Scene(cfg, "xmas", "basic")
    assert s._look_fits("busy", "angel") and not s._look_fits("busy", "eaves")
    named = make_config(text.replace("eaves: { look: twinkle }\n          trees: { look: plain, wled",
                                     "eaves: { look: busy }\n          trees: { look: plain, wled"))
    s = Scene(named, "xmas", "basic")
    assert s.plans["eaves"].look_name == "busy" and any("limited to zones" in w for w in s.warnings)
    with pytest.raises(ConfigError):
        make_config(MINI.replace("busy: { busyness: 90,", "busy: { zones: [nowhere], busyness: 90,"))


def test_studio_look_list_follows_zone(tmp_path):
    (tmp_path / "_config.yaml").write_text(MINI.replace("busy: { busyness: 90,", "busy: { zones: [angel], busyness: 90,"))
    d = Director(str(tmp_path), dry_run=True)
    d.studio.zone = "eaves"
    assert "busy" not in d.studio.look_options() and "spiral" not in d.studio.look_options()
    d.studio.zone = "angel"
    assert "busy" in d.studio.look_options()
    d.studio.zone = "tree2d"
    assert "spiral" in d.studio.look_options()


async def test_studio_override_reaches_copy_tags(tmp_path):
    # the angel's look !copy-s the trees' effect into its Wings segment
    text = MINI.replace("""          trees: { look: plain, wled: { seg: [{ col: [!pick secondary] }] } }""",
                        """          trees: { look: plain, wled: { seg: [{ col: [!pick secondary] }] } }
          angel: { look: wings }""")
    (tmp_path / "_config.yaml").write_text(text)
    d = Director(str(tmp_path), dry_run=True)
    d.handle("pick_show", "basic")
    await d.step()
    d.queue.put_nowait(("studio/set", "ON"))
    d.queue.put_nowait(("studio/zone", "trees"))
    d.queue.put_nowait(("studio/look", "busy"))
    await d.step()
    angel = [ts for ts in d.studio.view().targets if ts.zone == "angel"][0]
    wings = [s for s in angel.state["seg"] if s.get("n") == "Wings"][0]
    assert wings["fx"] == "Rolling Balls"


async def test_studio_disabled_options(router, tmp_path):  # noqa: F811
    for h in HOSTS.values():
        mock_node(router, h)
    (tmp_path / "_config.yaml").write_text(MINI.replace("  xmas:\n", "  xmas:\n    studio: { seg: [{ fx: Chase 3, col: [red, green, white] }] }\n", 1))
    d = Director(str(tmp_path))
    published = {}

    class FakeMqtt:
        def publish(self, topic, data, retain=True, absolute=False):
            published[topic] = data

        def announce(self, *a):
            pass

        def announce_calibration(self, *a):
            pass

        def announce_review(self, *a):

            pass


        def announce_hold(self, *a):

            pass


        def announce_studio(self, *a):
            published["announced"] = a

    d.mqtt = FakeMqtt()
    d.studio._start_ws = lambda: None
    d.publish_all()
    assert published["status/studio_reference"] == "Disabled"     # default: no reference
    d.handle("show_type", "disabled")
    await d.step()
    d.queue.put_nowait(("studio/set", "ON"))
    await d.step()
    await d.step()
    # blank canvas: every node on, solid black
    post = posts_to(router, "duo.local")[-1]
    assert post["on"] is True and all(s["col"][0] == [0, 0, 0] for s in post["seg"] if "start" in s)
    assert not d.nodes.skip
    d.queue.put_nowait(("studio/zone", "trees"))
    d.queue.put_nowait(("studio/look", "Mirror Reference"))                    # no reference: refused
    await d.step()
    assert not d.studio.mirrors and "Reference" in published["status/studio_status"]
    assert published["status/studio_look"] == "Disabled"
    d.queue.put_nowait(("studio/look", "twinkle"))
    await d.step()
    assert posts_to(router, "duo.local")[-1]["seg"][0]["fx"] == TWINKLEFOX
    d.queue.put_nowait(("studio/look", "Disabled"))
    await d.step()
    assert "trees" not in d.studio.picks and published["status/studio_look"] == "Disabled"
    d.queue.put_nowait(("studio/zone", "up"))
    await d.step()
    assert published["announced"][2][:5] == ["Disabled", "Scene", "Off", "Mirror Reference", "Hold Mirror"] and "Color" in published["announced"][2]
    d.queue.put_nowait(("studio/reference", "angel"))
    await d.step()
    assert "angel" in d.nodes.skip
    d.queue.put_nowait(("studio/reference", "Disabled"))
    await d.step()
    assert not d.nodes.skip and d.studio.reference is None
    # blank canvas: taking a zone over plays the show type's studio: base
    d.queue.put_nowait(("studio/zone", "trees"))
    d.queue.put_nowait(("studio/look", "Scene"))
    await d.step()
    seg = posts_to(router, "duo.local")[-1]["seg"][0]
    assert seg["fx"] == BUILTIN_EFFECTS.index("Chase 3") and seg["col"][2] == [255, 255, 255]
    # and a template look (no col) is layered on top of it
    d.queue.put_nowait(("studio/look", "busy"))
    await d.step()
    seg = posts_to(router, "duo.local")[-1]["seg"][0]
    assert seg["col"] == [[255, 0, 0], [0, 255, 0], [255, 255, 255]]
    # a look's own colours win
    d.queue.put_nowait(("studio/look", "twinkle"))
    await d.step()
    assert posts_to(router, "duo.local")[-1]["seg"][0]["col"][1] == [255, 245, 190]



async def test_ref_scale_switch_defaults_off(tmp_path):
    (tmp_path / "_config.yaml").write_text(MINI)
    d = Director(str(tmp_path))
    st = d.studio
    assert st.ref_scale is False
    st.handle("studio/ref_scale", "ON")
    assert st.ref_scale is True
    st.handle("studio/ref_scale", "OFF")
    assert st.ref_scale is False


def test_fxdata_flags_12_run_on_both_1d_and_2d():
    effects = ["Solid", "Ripple", "DNA Spiral", "Blink"]
    fxdata = ["", "!,!,!;!,!;!;12;m12=0", "!,!;!,!;!;2;ix=0", "!,!;!,!;!;1"]
    cat = Catalog.from_json(effects, list(BUILTIN_PALETTES), None, fxdata)
    assert cat.is_2d_only("DNA Spiral")           # flags "2": matrix only
    assert not cat.is_2d_only("Ripple")           # flags "12": fine on a 1D segment
    assert cat.is_2d("Ripple") and not cat.is_2d_only("Blink")


def test_pixel_tree_keeps_2d_effect_on_matrix_segment_and_star_falls_back():
    from wled_director.config import load_config
    from .conftest import REPO
    cfg = load_config(str(REPO / "config"))
    cat = Catalog(list(BUILTIN_EFFECTS), list(BUILTIN_PALETTES), "node", "16.0", {"DNA Spiral"})
    warned = []
    pb = PayloadBuilder(cfg, {"pixel-tree": cat}, lambda k, m: warned.append(m))
    scene = Scene(cfg, "xmas", next(iter(cfg.scenes("xmas"))), rng=__import__("random").Random(1))
    for ts in scene.targets:
        if "pixel-tree" in ts.target.nodes:
            ts.state = {"seg": [{"fx": "DNA Spiral"}]}
            ts.fallbacks = [("plain", {"fx": "Solid"})]
    p = pb.node_payload(cfg.nodes["pixel-tree"], scene)
    segs = {s["n"]: s for s in p["seg"] if "n" in s}
    assert segs["Tree"]["fx"] == SPIRAL          # the 2D matrix segment keeps its 2D effect
    assert segs["Star"]["fx"] == 0               # the 1D star segment falls back
    assert any("'Star'" in m for m in warned) and not any("'Tree'" in m for m in warned)


def test_blank_file_gets_one_section_each(tmp_path):
    path = str(tmp_path / "studio.yaml")
    studio_file.save(path, "look", "a", {"name": "a"})
    studio_file.save(path, "scheme", "a", {"primary": "red"})
    text = open(path).read()
    for s in ("looks:", "schemes:", "scenes:"):
        assert text.count("\n" + s) == 1
    data = studio_file.load(path)
    assert "a" in data["looks"] and "a" in data["schemes"]


def test_duplicate_sections_are_merged(tmp_path):
    path = str(tmp_path / "studio.yaml")
    open(path, "w").write(
        "# head\n\nlooks:\n  mine: { seg: [{ fx: Solid }] }\n\nschemes:\n\nscenes:\nlooks:\n"
        "  # >>> look cap\n  cap:\n    name: cap\n  # <<< look cap\n")
    data = studio_file.load(path)  # earlier looks no longer lost
    assert set(data["looks"]) == {"mine", "cap"}
    studio_file.save(path, "look", "new", {"name": "new"})
    text = open(path).read()
    assert text.count("\nlooks:") == 1 and "# head" in text
    assert set(studio_file.load(path)["looks"]) == {"mine", "cap", "new"}
    assert studio_file.delete(path, "cap") == ["look"]
    assert set(studio_file.load(path)["looks"]) == {"mine", "new"}
