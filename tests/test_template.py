"""config/_template.yaml mentions every key the loader knows."""
import re
from pathlib import Path

from wled_director.config import ENTRY_META, LOOK_META, SCENE_META
from wled_director.flat import ROOT_KEYS, SEG_KEYS
from wled_director.scopes import SCOPE_KEYS

REPO = Path(__file__).resolve().parents[1]
TEMPLATE = (REPO / "config" / "_template.yaml").read_text()

NODE_KEYS = {"host", "kind", "bri", "disabled", "segments", "layouts", "parts", "matrix", "fallback",
             "lut", "luts", "all_segment", "node_uses_all"}
FLOOD_KEYS = {"topic", "correct", "lut", "disabled"}
ZONE_KEYS = {"targets", "follows", "default", "vary", "wled"}
SHOW_KEYS = {"name", "description", "group", "knobs", "defaults", "studio", "include", "scenes"}
KNOBS = {"freedom", "wild_keys", "rules", "cooldown", "hue_memory", "matrix_2d", "animate", "max_busyness"}
RULES = {"max_busy_zones", "own_palette_max", "avoid"}
TOP = {"mqtt", "settings", "knobs", "rules", "defaults", "nodes", "zones", "colors", "shared", "show_types", "spans", "floods"}
ANIMATE = {"every", "reroll", "global", "zones"}


def mentioned(key: str) -> bool:
    return re.search(rf"(?<![\w.]){re.escape(key)}:", TEMPLATE) is not None


def test_template_mentions_every_key():
    keys = (LOOK_META | ENTRY_META | SCENE_META | NODE_KEYS | FLOOD_KEYS | ZONE_KEYS | SHOW_KEYS
            | KNOBS | RULES | TOP | ANIMATE | set(SCOPE_KEYS))
    missing = sorted(k for k in keys if not mentioned(k))
    assert not missing, f"_template.yaml doesn't explain: {missing}"


def test_template_lists_flat_keys_and_tags():
    for k in SEG_KEYS + ROOT_KEYS:
        assert re.search(rf"\b{k}\b", TEMPLATE), k
    for tag in ("!pick", "!rand", "!chance", "!hue", "!drift", "!copy", "!replace", "!include", "!dim"):
        assert tag in TEMPLATE


def test_template_is_not_a_show_type():
    cfg = (REPO / "config" / "_config.yaml").read_text()
    assert "_template.yaml" not in cfg.split("show_types:")[1]
