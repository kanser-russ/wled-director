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
        def publish(self, topic, data, retain=True, absolute=False):
            published[topic] = data

        def announce(self):
            published["announced"] = True

    d.mqtt = FakeMqtt()
    await d.step()                          # first scene
    assert d.scene is not None and d.scene_ends is not None
    assert published["status/show_type"] == "xmas"
    assert "T" in published["status/scene_ends_at"]       # ISO timestamp
    assert "floods/f1" in published
    d.handle("wildness", "35")
    assert d.wildness == 35 and published["status/wildness"] == 35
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
