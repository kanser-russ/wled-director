import random

import pytest

from wled_director.frozen import freeze
from wled_director.merge import Layered, merge, merge_all
from wled_director.resolve import Context, PickMemory, resolve
from wled_director.tags import Band, ConfigError, Rand, Replace, load_string, parse_band, roll_band

from .conftest import make_config


def ctx(cfg=None, **kw):
    cfg = cfg or make_config()
    return Context(config=cfg, rng=random.Random(kw.pop("seed", 1)), memory=PickMemory(),
                   knob_layers=(cfg.knobs,), **kw)


# ---- merge ------------------------------------------------------------------

def test_maps_merge_and_null_deletes():
    assert merge({"a": 1, "b": {"x": 1, "y": 2}}, {"b": {"y": 3}, "a": None}) == {"b": {"x": 1, "y": 3}}


def test_col_merges_slot_by_slot():
    out = merge({"seg": [{"col": ["red", "green", "black"]}]}, {"seg": [{"col": ["blue"]}]})
    assert list(out["seg"][0]["col"]) == ["blue", "green", "black"]


def test_one_entry_seg_applies_to_every_segment():
    base = {"seg": [{"n": "A", "fx": 1}, {"n": "B", "fx": 2}]}
    out = merge(base, {"seg": [{"sx": 9}]})
    assert [s["sx"] for s in out["seg"]] == [9, 9]
    assert [s["fx"] for s in out["seg"]] == [1, 2]


def test_seg_merges_by_name_when_both_sides_name_them():
    base = {"seg": [{"n": "A", "fx": 1}, {"n": "B", "fx": 2}]}
    out = merge(base, {"seg": [{"n": "B", "fx": 5}, {"n": "C", "fx": 6}]})
    assert [(s["n"], s["fx"]) for s in out["seg"]] == [("A", 1), ("B", 5), ("C", 6)]


def test_seg_merges_by_position():
    out = merge({"seg": [{"fx": 1}, {"fx": 2}]}, {"seg": [{"sx": 1}, {"sx": 2}, {"sx": 3}]})
    assert [dict(s) for s in out["seg"]] == [{"fx": 1, "sx": 1}, {"fx": 2, "sx": 2}, {"sx": 3}]


def test_replace_swaps_whole():
    out = merge({"seg": [{"fx": 1, "sx": 2}]}, {"seg": Replace([{"fx": 9}])})
    assert out["seg"] == ({"fx": 9},)


def test_merge_never_changes_inputs():
    base = freeze({"seg": [{"col": ["red", "green"]}], "x": {"y": 1}})
    over = freeze({"seg": [{"col": ["blue"]}], "x": {"z": 2}})
    merge(base, over)
    assert base == freeze({"seg": [{"col": ["red", "green"]}], "x": {"y": 1}})


def test_map_over_tag_becomes_layered():
    tag = Rand("80~40")
    out = merge({"seg": [tag]}, {"seg": [{"n": "X"}]})
    assert isinstance(out["seg"][0], Layered)


def test_frozen_config_refuses_writes(cfg):
    with pytest.raises(TypeError):
        cfg.looks["plain"]["busyness"] = 5


# ---- bands and !rand ------------------------------------------------------

@pytest.mark.parametrize("spec,expected", [
    ("80~40", Band(80, 40)),
    ([40, 120], Band(80.0, 40.0)),
    (80, Band(80, 0)),
    ({"nominal": 80, "by": 40, "min": 50}, Band(80, 40, lo=50)),
    ({"range": [10, 20]}, Band(15.0, 5.0)),
])
def test_parse_band(spec, expected):
    b = parse_band(spec)
    assert (b.nominal, b.by, b.lo) == (expected.nominal, expected.by, expected.lo)


def test_band_errors():
    with pytest.raises(ConfigError):
        parse_band([1, 2, 3])
    with pytest.raises(ConfigError):
        parse_band("fast")


def test_rand_stays_in_band_and_is_int():
    c = ctx(path=("seg", 0, "ix"))
    vals = {roll_band(parse_band("80~40"), c) for _ in range(300)}
    assert min(vals) >= 40 and max(vals) <= 120 and all(isinstance(v, int) for v in vals)


def test_freedom_zero_plays_nominal():
    cfg = make_config()
    c = ctx(cfg, path=("seg", 0, "sx"))
    c = c.at(knob_layers=({"freedom": 0},))
    assert {roll_band(parse_band("80~40"), c) for _ in range(20)} == {80}


@pytest.mark.parametrize("wild,lo,hi", [(0, 80, 80), (100, 60, 140)])
def test_drift_spread_and_lean_on_opted_key(wild, lo, hi):
    c = ctx(path=("seg", 0, "sx"), drift=wild)  # sx is in knobs.wild_keys
    vals = [roll_band(parse_band("80~40"), c) for _ in range(400)]
    assert lo <= min(vals) and max(vals) <= hi
    assert max(vals) - min(vals) >= (hi - lo) * 0.6


def test_drift_ignores_keys_not_opted_in():
    c = ctx(path=("seg", 0, "ix"), drift=0)
    vals = [roll_band(parse_band("80~40"), c) for _ in range(400)]
    assert min(vals) < 50 and max(vals) > 110


def test_bytes_clamped():
    c = ctx(path=("seg", 0, "sx"))
    assert all(0 <= roll_band(parse_band("250~100"), c) <= 255 for _ in range(100))


def test_rand_shared_in_scope_and_split_by_vary():
    tag = load_string("!rand 128~127")
    c = ctx(path=("seg", 0, "sx"), scope="trees")
    a = resolve(tag, c, c.path)
    assert all(resolve(tag, c, c.path) == a for _ in range(5))
    others = {resolve(tag, c.at(scope=f"trees/t{i}"), c.path) for i in range(10)}
    assert len(others) > 1


# ---- !pick and memory ------------------------------------------------------

def test_pick_remembers_by_list_name():
    c = ctx()
    first = resolve(load_string("!pick rgb"), c)
    assert all(resolve(load_string("!pick rgb"), c) == first for _ in range(5))


def test_pick_next_is_unique():
    c = ctx()
    tree = load_string("[!pick rgb, !pick {from: rgb, next: true}, !pick {from: rgb, next: true}]")
    out = resolve(tree, c)
    assert sorted(out) == ["blue", "green", "red"]


def test_pick_nth():
    c = ctx()
    a = resolve(load_string("!pick {from: rgb, nth: 2}"), c)
    assert c.memory.slots["rgb"][1] == a and len(c.memory.slots["rgb"]) == 2
    assert resolve(load_string("!pick {from: rgb, nth: 1}"), c) == c.memory.slots["rgb"][0]


def test_pick_as_slot_is_separate():
    c = ctx()
    resolve(load_string("!pick rgb"), c)
    resolve(load_string("!pick {from: rgb, as: other}"), c)
    assert set(c.memory.slots) == {"rgb", "other"}


def test_scheme_role_and_reroll_moves_dependents():
    cfg = make_config()
    c = ctx(cfg, scheme=cfg.schemes["split"])
    p1 = resolve(load_string("!pick primary"), c)
    s1 = resolve(load_string("!pick secondary"), c)
    assert c.memory.dependents["primary"] == {"secondary"}
    c.memory.reroll(["primary"])
    assert "secondary" not in c.memory.slots
    p2 = resolve(load_string("!pick primary"), c)
    s2 = resolve(load_string("!pick secondary"), c)
    assert (p1, s1) != (p2, s2)


def test_unknown_pick_is_config_error():
    with pytest.raises(ConfigError):
        resolve(load_string("!pick nothing_here"), ctx())


def test_on_key_reads_as_string():
    assert load_string("seg: [{on: true}]")["seg"][0] == {"on": True}


def test_merge_all_skips_none():
    assert merge_all(None, {"a": 1}, None, {"b": 2}) == {"a": 1, "b": 2}


# ---- !dim ---------------------------------------------------------------------

def test_dim_shorthand_and_long_form():
    c = ctx()
    assert resolve(load_string("!dim [red, 128]"), c) == [128, 0, 0]
    assert resolve(load_string("!dim {color: [200, 100, 50, 255], by: 51}"), c) == [40, 20, 10, 51]
    assert resolve(load_string("!dim [white, 255]"), c) == [255, 255, 255]
    assert resolve(load_string("!dim ['#FF8000', 0]"), c) == [0, 0, 0]


def test_dim_inner_tags_resolve_first():
    cfg = make_config()
    c = ctx(cfg, scheme=cfg.schemes["trad"])
    p = resolve(load_string("!pick primary"), c)
    full = cfg.colors[p]
    assert resolve(load_string("!dim [!pick primary, 128]"), c) == [round(v * 128 / 255) for v in full]
    # a bare role name reads like !pick
    assert resolve(load_string("!dim {color: primary, by: 128}"), c) == [round(v * 128 / 255) for v in full]
    # nested !dim
    assert resolve(load_string("!dim [!dim [white, 128], 128]"), c) == [64, 64, 64]


def test_dim_by_rand_rolls_in_band_and_is_random():
    tag = load_string("!dim {color: white, by: !rand 100~50}")
    assert tag.random and not load_string("!dim [white, 9]").random
    c = ctx(path=("seg", 0, "col", 0))
    out = resolve(tag, c, c.path)
    assert len(set(out)) == 1 and 50 <= out[0] <= 150


@pytest.mark.parametrize("text", ["!dim red", "!dim [red]", "!dim [red, 300]", "!dim {color: red}",
                                  "!dim {color: red, by: 9, x: 1}", "!dim [red, high]"])
def test_dim_bad_args(text):
    with pytest.raises(ConfigError):
        load_string(text)


def test_dim_unknown_color_is_config_error():
    with pytest.raises(ConfigError):
        resolve(load_string("!dim [nothing_here, 128]"), ctx())


# ---- !rand follow: --------------------------------------------------------------

def test_rand_follow_lands_at_same_place_in_its_own_band():
    c = ctx(path=("seg", 0, "sx"))
    for seed in range(20):
        c = ctx(path=("seg", 0, "sx"), seed=seed)
        a = resolve(load_string("!rand {nominal: 100, by: 40, as: speed}"), c, c.path)
        b = resolve(load_string("!rand {nominal: 200, by: 20, follow: speed}"), c, c.path)
        pos = (a - 100) / 40
        assert b == round(200 + pos * 20)
        assert resolve(load_string("!rand {range: [0, 60], follow: speed}"), c, c.path) == round(30 + pos * 30)


def test_rand_follow_clamps_and_moves_on_reroll():
    c = ctx(path=("seg", 0, "sx"), seed=3)
    src, fol = load_string("!rand {nominal: 128, by: 120, as: speed}"), load_string("!rand {nominal: 250, by: 40, follow: speed}")
    seen = set()
    for _ in range(10):
        a = resolve(src, c, c.path)
        b = resolve(fol, c, c.path)
        assert 0 <= b <= 255 and b == min(255, round(250 + (a - 128) / 120 * 40))
        seen.add(b)
        c.memory.reroll(["speed"])
    assert len(seen) > 1


def test_rand_follow_with_as_is_a_dependent():
    c = ctx(path=("seg", 0, "sx"), seed=5)
    resolve(load_string("!rand {nominal: 100, by: 50, as: speed}"), c, c.path)
    resolve(load_string("!rand {nominal: 50, by: 10, follow: speed, as: slow}"), c, c.path)
    assert c.memory.dependents["speed"] == {"slow"}
    c.memory.reroll(["speed"])
    assert "slow" not in c.memory.slots


def test_rand_follow_missing_slot_warns_and_rolls():
    msgs = []
    c = ctx(path=("seg", 0, "sx"), warn=msgs.append)
    v = resolve(load_string("!rand {nominal: 100, by: 10, follow: nope}"), c, c.path)
    assert 90 <= v <= 110 and msgs and "nope" in msgs[0]


def test_rand_follow_bad_arg():
    with pytest.raises(ConfigError):
        load_string("!rand {nominal: 1, by: 1, follow: x, as: x}")
def test_chance_invert_flips_a_shared_slot():
    c = ctx()
    for _ in range(20):
        c.memory.reroll(["dir"])
        a = resolve(load_string("!chance {percent: 50, as: dir}"), c)
        b = resolve(load_string("!chance {percent: 50, as: dir, invert: true}"), c)
        assert b is (not a)
    with pytest.raises(ConfigError):
        load_string("!chance {percent: 50, invert: maybe}")
