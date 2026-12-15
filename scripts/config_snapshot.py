#!/usr/bin/env python3
"""Snapshot a config for before/after comparison (no lights touched).

    python scripts/config_snapshot.py [config_dir] [--seeds N] > before.json

Writes canonical JSON: the loaded looks, menus, lists, schemes and colors, then
for every show type, scene and seed the payloads each node and flood would get
at scene start and after one animate tick. Run it before and after a config
change and diff the two files; an empty diff means the lights play the same.
Use --rename old=new (repeatable) on the BEFORE file's names when a converter
renamed things on purpose.
"""
from __future__ import annotations

import argparse
import json
import random
import sys

from wled_director.config import load_config
from wled_director.dryrun import Collect
from wled_director.payload import PayloadBuilder
from wled_director.scene import Scene, scene_wildness
from wled_director.tags import ConfigError


def plain(x):
    if isinstance(x, dict) or hasattr(x, "items"):
        return {str(k): plain(v) for k, v in x.items()}
    if isinstance(x, (list, tuple)):
        return [plain(v) for v in x]
    if isinstance(x, (str, int, float, bool)) or x is None:
        return x
    return repr(x)


def snapshot(config_dir: str, seeds: int) -> dict:
    config = load_config(config_dir)
    out: dict = {
        "looks": plain(config.looks), "menus": plain(config.menus), "lists": plain(config.lists),
        "schemes": plain(config.schemes), "colors": plain(config.colors), "scenes": {},
    }
    for st in config.show_types:
        for key in config.scenes(st):
            name = f"{st}.{key}"
            try:
                out["scenes"][name] = {"wildness": scene_wildness(config, st, key)}
            except ConfigError as e:
                out["scenes"][name] = {"error": str(e)}
                continue
            for seed in range(seeds):
                warn = Collect()
                try:
                    scene = Scene(config, st, key, rng=random.Random(seed), warn=warn)
                    pb = PayloadBuilder(config, {}, warn)
                    frames = [{"nodes": pb.node_payloads(scene, scene_start=True, tb=0),
                               "floods": pb.flood_payloads(scene)}]
                    if scene.animate_every:
                        scene.tick()
                        frames.append({"nodes": pb.node_payloads(scene, scene_start=False),
                                       "floods": pb.flood_payloads(scene)})
                    out["scenes"][name][f"seed{seed}"] = {"frames": plain(frames), "warnings": warn.msgs}
                except ConfigError as e:
                    out["scenes"][name][f"seed{seed}"] = {"error": str(e)}
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("config_dir", nargs="?", default="config")
    ap.add_argument("--seeds", type=int, default=6)
    ap.add_argument("--only", choices=["payloads", "all"], default="all",
                    help="payloads: leave out the loaded looks/menus/lists/schemes/colors")
    a = ap.parse_args()
    snap = snapshot(a.config_dir, a.seeds)
    if a.only == "payloads":
        snap = {"scenes": snap["scenes"]}
    json.dump(snap, sys.stdout, indent=1, sort_keys=True, default=str)
    return 0


if __name__ == "__main__":
    sys.exit(main())
