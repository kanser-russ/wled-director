"""The real config in config/ must load and build every scene cleanly."""
import random

from wled_director.dryrun import check
from wled_director.payload import PayloadBuilder
from wled_director.scene import Scene

from .conftest import REPO


def test_check_passes(capsys):
    assert check(str(REPO / "config"), seeds=3) == 0


def test_every_old_scene_was_ported(shipped):
    from wled_director.tags import load_file
    import yaml
    old_xmas = yaml.safe_load(open(REPO / "config/legacy/shows/christmas.yaml"))
    old_hw = yaml.safe_load(open(REPO / "config/legacy/shows/halloween.yaml"))
    assert set(old_xmas) <= set(shipped.scenes("xmas"))
    assert set(old_hw) - {"defaults"} <= set(shipped.scenes("halloween"))


def test_halloween_trio_colours_are_distinct(shipped):
    for seed in range(10):
        s = Scene(shipped, "halloween", "solid_hw_split_trio", rng=random.Random(seed))
        assert len(set(s.memory.slots["hw_trio"])) == len(s.memory.slots["hw_trio"])


def test_angel_dark_at_halloween(shipped):
    s = Scene(shipped, "halloween", "phased_hw_trio_sngl_red", rng=random.Random(1))
    assert not s.plans["angel"].active


def test_pixel_tree_geometry(shipped):
    s = Scene(shipped, "xmas", "rainbow_tree", rng=random.Random(1))
    p = PayloadBuilder(shipped).node_payload(shipped.nodes["pixel-tree"], s)
    assert (p["seg"][0]["stop"], p["seg"][0]["stopY"]) == (16, 25)
