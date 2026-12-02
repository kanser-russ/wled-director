"""The real config in config/ must load and build every scene cleanly."""
import random

from wled_director.dryrun import check
from wled_director.payload import PayloadBuilder
from wled_director.scene import Scene

from .conftest import REPO


def test_check_passes(capsys):
    assert check(str(REPO / "config"), seeds=3) == 0


OLD_SCENES = {  # scene keys in main's config/shows (the pre-2.0 engine)
    "xmas": """white_eves_hue_trees_floods white_eves_redgrn_trees_floods sparkle_eves_xmas_trees
        ripple_w_hue ripple_w_rgb ripple_hue_w ripple_all_hue_w ripple_all_hue_rand_cycle ripple_rgb_w
        rolling_balls_rgb_w rolling_balls_w_rgb rgb_glitter rainbow_cane pride candle matched_hue_cane_dup
        matched_hue_cane_dub zoned_hue_cane_dup zoned_hue_cane_dub multi_hue_cane_dup multi_hue_cane_dub
        hue_single rgw_single rgb rand_xmas red_green_accents red_green_white red_green_yellow all_crazy
        solid_white solid_colorful solid_xmas solid_rgb tf_glitter hue_eves_crazy_trees
        crazy_eves_hue_trees""",
    "halloween": """phased_hw_trio_sngl_red phased_hw_trio_sngl_tri phased_hw_trio_sngl_tri_match
        phased_hw_trio_dual_red phased_hw_trio_dual_match_comp phased_hw_trio_dual_comp colorful_hw_dual_all
        colorful_hw_dual_split colorful_hw_trio_all solid_hw_all solid_hw_split_trio solid_hw_split_dual""",
    "fireworks": "1d_trees",
    "warm_white": "solid_white",
    "uv": "solid_uv",
}


def test_every_old_scene_was_ported(shipped):
    for show_type, keys in OLD_SCENES.items():
        assert set(keys.split()) <= set(shipped.scenes(show_type)), show_type


def test_halloween_trio_colours_are_distinct(shipped):
    for seed in range(10):
        s = Scene(shipped, "halloween", "solid_hw_split_trio", rng=random.Random(seed))
        assert len(set(s.memory.slots["halloween.trio"])) == len(s.memory.slots["halloween.trio"])


def test_angel_dark_at_halloween(shipped):
    s = Scene(shipped, "halloween", "phased_hw_trio_sngl_red", rng=random.Random(1))
    assert not s.plans["angel"].active


def test_pixel_tree_geometry(shipped):
    s = Scene(shipped, "xmas", "rainbow_tree", rng=random.Random(1))
    p = PayloadBuilder(shipped).node_payload(shipped.nodes["pixel-tree"], s)
    assert (p["seg"][0]["stop"], p["seg"][0]["stopY"]) == (16, 25)
