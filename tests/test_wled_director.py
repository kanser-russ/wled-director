from datetime import datetime, timedelta

from wled_director.scene import Scene
import json
import random

import httpx
import pytest
import respx

from wled_director.catalog import BUILTIN_EFFECTS, BUILTIN_PALETTES
from wled_director.director import DISABLED, Director, hms
from wled_director.wled import WledNodes

from .conftest import make_config

HOSTS = {"a": "http://a.local", "b": "http://b.local", "duo": "http://duo.local",
         "mat": "http://mat.local", "angel": "http://angel.local"}


def mock_node(router, host, effects=None, fail=False):
    if fail:
        router.route(host=host.split("//")[1]).mock(side_effect=httpx.ConnectError("down"))
        return
    router.get(f"{host}/json/effects").respond(json=effects or BUILTIN_EFFECTS)
    router.get(f"{host}/json/palettes").respond(json=BUILTIN_PALETTES)
    router.get(f"{host}/json/info").respond(json={"ver": "0.15.0", "leds": {}})
    router.get(f"{host}/json/state").respond(json={"seg": [{"id": 0}]})
    router.get(f"{host}/json/fxdata").respond(json=[])
    router.post(f"{host}/json/state").mock(side_effect=lambda req: httpx.Response(200, json={"seg": []}))


@pytest.fixture
def router():
    with respx.mock(assert_all_called=False) as r:
        yield r


async def test_send_all_at_once_and_backoff(router):
    cfg = make_config()
    for n, h in HOSTS.items():
        mock_node(router, h, fail=(n == "b"))
    nodes = WledNodes(cfg)
    await nodes.ensure_catalogs()
    assert nodes.status["a"].catalog.version == "0.15.0"
    assert nodes.status["b"].online is False
    res = await nodes.send(lambda n: {"seg": [{"id": 0, "fx": 0}]})
    assert res.get("a") is True and "b" not in res          # b is backing off
    assert nodes.status["b"].pending
    assert "spare" not in nodes.status                       # disabled: never contacted
    sent = [c.request for c in router.calls if c.request.method == "POST"]
    assert sent and all(json.loads(r.content)["v"] is True for r in sent)
    await nodes.close()


async def test_latest_state_wins_on_retry(router):
    cfg = make_config()
    for h in HOSTS.values():
        mock_node(router, h)
    nodes = WledNodes(cfg)
    nodes.status["a"].pending = True
    nodes.status["a"].next_try = 0
    nodes._build = lambda n: {"marker": "new"}
    nodes.status["a"].catalog = None
    await nodes.retry_due()
    posts = [c.request for c in router.calls if c.request.method == "POST"]
    assert posts and b"new" in posts[-1].content
    await nodes.close()


async def test_director_scene_cycle_and_mqtt_status(router, tmp_path, monkeypatch):
    for h in HOSTS.values():
        mock_node(router, h)
    import shutil
    from .conftest import MINI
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
            published[topic] = data

        def announce(self, show_types):
            published["announced"] = True

    d.mqtt = FakeMqtt()
    await d.step()                          # first scene
    assert d.scene is not None and d.scene_ends is not None
    assert published["status/show_type"] == "xmas"
    assert "T" in published["status/scene_ends_at"]       # ISO timestamp
    assert "floods/f1" in published
    d.handle("wildness", "35")
    assert d.wildness == 35 and published["status/wildness"] == 35
    assert d.effective_drift() == 35                       # follows wildness until set
    d.handle("drift", "10")
    assert d.drift == 10 and d.effective_drift() == 10 and published["status/drift"] == 10
    d.handle("drift", "")
    assert d.drift is None and d.effective_drift() == 35
    d.handle("bri_scale", "50")
    assert d.bri_scale == 50 and published["status/bri_scale"] == 50 and d.payload_builder().bri_scale == 0.5
    d.handle("bri_scale", "100")
    d.handle("pick_show", "anim")
    await d.step()
    assert d.scene.key == "anim" and d.next_animate is not None
    d.handle("animate", "")
    await d.step()
    assert d.scene.tick_count == 1
    d.handle("show_type", DISABLED)
    await d.step()
    assert d.off_sent and published["status/show_name"] == "OFF"
    def offs():
        return [c for c in router.calls if c.request.method == "POST"
                and json.loads(c.request.content).get("on") is False]
    assert len(offs()) == 5
    await d.step()                          # off is only sent once
    assert len(offs()) == 5
    await d.nodes.close()


def test_hms():
    assert hms(3725.25) == "01:02:05.2"


def test_discovery_entities():
    """HA discovery: one device, stable unique_ids, controls on the old input topics."""
    from wled_director.mqtt import DirectorMqtt

    sent = {}

    class Client:
        def publish(self, topic, payload, retain=False):
            sent[topic] = (payload, retain)

    m = DirectorMqtt.__new__(DirectorMqtt)
    m.base, m.publish_enabled, m.client = "wled_director", True, Client()
    m.announce(["xmas", "halloween", "disabled"])
    import json as _json

    def cfg(component, key):
        payload, retain = sent[f"homeassistant/{component}/wled_director/{key}/config"]
        assert retain
        return _json.loads(payload)

    # unique_ids that HA already has in its registry must never change
    for comp, key in (("sensor", "show_type"), ("sensor", "show_name"),
                      ("sensor", "scene_ends_at"), ("sensor", "next_animate_at")):
        c = cfg(comp, key)
        assert c["unique_id"] == f"wled_director_{key}" and "object_id" not in c
        assert c["device"]["identifiers"] == ["wled_director"]
    assert sent["homeassistant/sensor/wled_director/wildness/config"] == ("", True)  # removed
    sel = cfg("select", "show_type")
    assert sel["command_topic"] == "wled_director/show_type" and sel["retain"] is True
    assert sel["options"] == ["xmas", "halloween", "disabled"]
    assert sel["state_topic"] == "wled_director/status/show_type"
    w = cfg("number", "wildness")
    assert w["command_topic"] == "wled_director/wildness" and (w["min"], w["max"]) == (0, 100)
    dr = cfg("number", "drift")
    assert dr["command_topic"] == "wled_director/drift" and (dr["min"], dr["max"]) == (0, 100)
    d = cfg("number", "duration_scale")
    assert d["command_topic"] == "wled_director/duration_scale"
    for key in ("pick_show", "animate", "pull_config"):
        b = cfg("button", key)
        assert b["command_topic"] == f"wled_director/{key}" and b["retain"] is False
    on = cfg("binary_sensor", "online")
    assert "availability_topic" not in on and on["payload_off"] == "offline"


async def test_show_types_reannounced(tmp_path):
    from .conftest import MINI
    (tmp_path / "_config.yaml").write_text(MINI + "\n")
    d = Director(str(tmp_path))
    announced = []
    published = {}

    class FakeMqtt:
        def announce_review(self, *a):
            pass

        def announce_hold(self, *a):
            pass

        def announce_studio(self, *a):
            pass

        def publish(self, topic, data, retain=True, absolute=False):
            published[topic] = data

        def announce(self, show_types):
            announced.append(list(show_types))

        def announce_calibration(self, *a):
            pass

    d.mqtt = FakeMqtt()
    d.publish_all()
    assert len(announced) == 1 and published["status/duration_scale"] == 100
    d.handle("pull_config", "")
    assert len(announced) == 1          # same show types: no re-announce
    d.announced_types = ["old"]
    d.handle("pull_config", "")
    assert len(announced) == 2
    d.handle("duration_scale", "50")
    assert published["status/duration_scale"] == 50


async def test_wildness_only_swaps_when_lowered_past_the_cut(router, tmp_path):
    from .conftest import MINI
    (tmp_path / "_config.yaml").write_text(MINI.replace(
        "      basic:\n", "      frantic:\n        wildness: 90\n        zones: { eaves: { look: busy } }\n      basic:\n"))
    d = Director(str(tmp_path))
    d.show_type = "xmas"
    d.scene = Scene(d.config, "xmas", "frantic", rng=random.Random(1))
    d.scene_forced = False
    d.scene_ends = sentinel = datetime.now() + timedelta(hours=1)
    d.handle("wildness", "30")                      # dragging up from low values...
    d.handle("wildness", "100")
    assert d.wild_due is not None
    await d.enforce_wildness()                      # ...settled at 100: 100 vs seen 100, no swap
    assert d.scene_ends == sentinel
    d.handle("wildness", "70")                      # lowered, scene rated 90 > 80
    await d.enforce_wildness()
    assert d.scene_ends < sentinel


async def test_bri_scale_sends_only_bri_to_nodes(router, tmp_path):
    for h in HOSTS.values():
        mock_node(router, h)
    from .conftest import MINI
    (tmp_path / "_config.yaml").write_text(MINI)
    d = Director(str(tmp_path))
    d.show_type = "xmas"
    d.scene = Scene(d.config, "xmas", "basic", rng=random.Random(1))
    await d.nodes.ensure_catalogs()
    d.handle("bri_scale", "50")
    assert d.bri_due is not None
    router.calls.reset()
    await d.send_bri()
    posts = [json.loads(c.request.content) for c in router.calls if c.request.method == "POST"]
    assert posts and all(set(p) - {"v"} == {"bri"} for p in posts)
    await d.nodes.close()


async def test_show_type_matches_case_and_friendly_name_and_warns_when_unknown(tmp_path):
    from .conftest import MINI
    (tmp_path / "_config.yaml").write_text(MINI)
    d = Director(str(tmp_path))
    warned = []
    d.log.warning = warned.append
    d.show_type = DISABLED
    d.handle("show_type", "XMAS")
    assert d.show_type == "xmas"
    d.show_type = DISABLED
    d.handle("show_type", "nonsense")
    assert d.show_type == DISABLED
    assert warned and "isn't a show type" in warned[0]


async def test_last_error_sensor_dedupes_and_publishes(tmp_path):
    from wled_director.logger import WLDLogger
    from .conftest import MINI
    (tmp_path / "_config.yaml").write_text(MINI)
    d = Director(str(tmp_path))
    published = {}

    class FakeMqtt:
        def publish(self, topic, data, retain=True, absolute=False):
            published.setdefault(topic, []).append(data)

    d.mqtt = FakeMqtt()
    WLDLogger.capture.drain()
    log = WLDLogger.get("wled")
    log.warning("porch: unreachable")
    log.warning("porch: unreachable")
    log.info("not an error")
    d.publish_errors()
    assert published["status/last_error"] == ["porch: unreachable"]       # state published once
    assert published["status/last_error_info"][-1]["count"] == 2
    assert published["status/last_error_info"][-1]["level"] == "WARNING"
    log.error("zone star: no look")
    d.publish_errors()
    assert published["status/last_error"][-1] == "zone star: no look"
    assert published["status/last_error_info"][-1]["count"] == 1


async def test_reload_on_scene_setting(tmp_path):
    from .conftest import MINI
    for val, expect in (("true", 1), ("false", 0)):
        (tmp_path / "_config.yaml").write_text(MINI.replace("settings: {", "settings: { reload_on_scene: " + val + ",", 1) + "\n")
        d = Director(str(tmp_path))
        calls = []
        d.reload = lambda: calls.append(1) or True
        try:
            await d.start_scene()
        except Exception:
            pass
        assert len(calls) == expect


async def test_hold_scene(router, tmp_path):
    for h in HOSTS.values():
        mock_node(router, h)
    from .conftest import MINI
    (tmp_path / "_config.yaml").write_text(MINI)
    d = Director(str(tmp_path))
    published, announced = {}, []

    class FakeMqtt:
        def announce_review(self, *a):
            pass

        def announce_studio(self, *a):
            pass

        def announce_calibration(self, *a):
            pass

        def announce_hold(self, options):
            announced.append(list(options))

        def publish(self, topic, data, retain=True, absolute=False):
            published[topic] = data

        def announce(self, show_types):
            pass

    d.mqtt = FakeMqtt()
    d.publish_all()
    assert announced[-1][0] == "--Auto--" and "anim" in announced[-1]
    assert published["status/hold_scene"] == "--Auto--"
    d.handle("hold_scene", "anim")
    assert published["status/hold_scene"] == "anim"
    for _ in range(3):                       # replays every time it ends
        await d.step()
        assert d.scene.key == "anim"
        d.scene_ends = datetime.now()
    d.handle("hold_scene", "nope")           # unknown: ignored, hold stays
    assert d.hold_scene == "anim"
    d.handle("hold_scene", "--Auto--")
    assert d.hold_scene is None and published["status/hold_scene"] == "--Auto--"
    d.handle("hold_scene", "anim")
    d.handle("show_type", DISABLED)         # held scene belongs to the old show type
    assert d.hold_scene is None and announced[-1][0] == "--Auto--"
    d.handle("show_type", "xmas")
    d.handle("hold_scene", "anim")
    d.hold_scene = "gone"                    # scene vanished after a reload
    d.announce_hold()
    assert d.hold_scene is None
    await d.nodes.close()


def test_scene_named_auto_rejected(tmp_path):
    import pytest
    from wled_director.config import ConfigError
    from .conftest import MINI
    (tmp_path / "_config.yaml").write_text(MINI.replace("      basic:\n", "      --Auto--:\n", 1))
    with pytest.raises(ConfigError, match="--Auto--"):
        Director(str(tmp_path))


async def test_hold_scene_lists_studio_scenes(router, tmp_path):
    for h in HOSTS.values():
        mock_node(router, h)
    from wled_director import studio_file
    from .conftest import MINI
    (tmp_path / "_config.yaml").write_text(MINI)
    studio_file.save(str(tmp_path / "studio.yaml"), "scene", "pair",
                     {"name": "Pair", "fixed": True, "zones": {"eaves": {"look": "plain"}}})
    d = Director(str(tmp_path))
    assert d.hold_options()[-1] == "studio.pair"          # saved Studio scenes sit at the bottom
    d.set_hold("studio.pair")
    await d.step()
    assert d.scene.show_type_key == "studio" and d.scene.key == "pair"
    d.scene_ends = datetime.now()
    await d.step()                                         # replays
    assert d.scene.key == "pair"
    d.set_hold("--Auto--")
    d.scene_ends = datetime.now()
    await d.step()
    assert d.scene.show_type_key == "xmas"
    await d.nodes.close()


async def test_hold_scene_that_fails_to_build_says_so(router, tmp_path):
    for h in HOSTS.values():
        mock_node(router, h)
    from .conftest import MINI
    (tmp_path / "_config.yaml").write_text(MINI.replace(
        "      anim:\n", "      broken:\n        scheme: nothere\n        zones:\n          eaves: { look: plain }\n      anim:\n", 1))
    d = Director(str(tmp_path))
    errors = []
    d.pub = lambda topic, data: errors.append(data) if topic == "status/last_error" else None
    d.set_hold("broken")
    await d.step()
    assert d.scene.key != "broken"                       # a random scene filled in...
    d.publish_errors()                                   # ...and Last Error says why
    assert any("Hold Scene broken" in m and "nothere" in m for m in errors)
    assert d.hold_scene == "broken"                      # still held: fix the config and Reload Config
    await d.nodes.close()
