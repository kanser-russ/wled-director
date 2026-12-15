"""`wled-director dry-run` and `wled-director check`: build scenes and show
what would be sent, without touching any lights."""
from __future__ import annotations

import asyncio
import json
import os
import random
import sys
from typing import Any

from .catalog import Catalog
from .colors import to_hex
from .config import Config, load_config
from .payload import PayloadBuilder
from .scene import Scene, pick_scene, scene_wildness
from .tags import ConfigError


class Collect:
    def __init__(self) -> None:
        self.msgs: list[str] = []

    def __call__(self, key: str, msg: str | None = None) -> None:
        m = msg if msg is not None else key
        if m not in self.msgs:
            self.msgs.append(m)


def _name(cat: Catalog, kind: str, idx: Any) -> str:
    names = cat.effects if kind == "fx" else cat.palettes
    if isinstance(idx, int) and 0 <= idx < len(names):
        return f"{names[idx]}({idx})"
    return str(idx)


def describe_payload(name: str, payload: dict, cat: Catalog) -> list[str]:
    top = {k: v for k, v in payload.items() if k != "seg"}
    lines = [f"  {name}: " + " ".join(f"{k}={v}" for k, v in top.items())]
    for seg in payload.get("seg") or []:
        if set(seg) <= {"id", "stop"}:
            continue
        bits = [f"[{seg.get('id')}] {seg.get('n', '')}".rstrip()]
        if "start" in seg:
            geo = f"{seg['start']}-{seg.get('stop')}"
            if "startY" in seg:
                geo += f" x {seg['startY']}-{seg.get('stopY')}"
            bits.append(geo)
        if "i" in seg:
            bits.append(f"leds {seg['i']}")
        else:
            if "fx" in seg:
                bits.append("fx " + _name(cat, "fx", seg["fx"]))
            if "pal" in seg:
                bits.append("pal " + _name(cat, "pal", seg["pal"]))
            if "col" in seg:
                bits.append("col " + " ".join("#" + to_hex(c).lower() for c in seg["col"]))
            for k in ("sx", "ix", "c1", "c2", "c3", "spc", "grp"):
                if k in seg and seg[k] not in (None,):
                    bits.append(f"{k} {seg[k]}")
            for k in ("rev", "mi"):
                if seg.get(k):
                    bits.append(k)
        lines.append("      " + "  ".join(bits))
    return lines


async def _fetch(config: Config) -> dict[str, Catalog]:
    import logging

    from .wled import WledNodes

    nodes = WledNodes(config, logging.getLogger("dry-run"))
    try:
        await nodes.ensure_catalogs()
    finally:
        await nodes.close()
    return nodes.catalogs()


def dry_run(config_dir: str, show_type: str | None, scene_key: str | None, seed: int | None,
            wildness: float | None, drift: float | None, ticks: int, as_json: bool, fetch: bool, only: list[str] | None) -> int:
    try:
        config = load_config(config_dir)
    except ConfigError as e:
        print(f"config error: {e}", file=sys.stderr)
        return 78
    show_type = show_type or str(config.setting("default_show_type", "xmas"))
    if show_type not in config.show_types:
        print(f"no show type {show_type!r}; have {list(config.show_types)}", file=sys.stderr)
        return 2
    seed = seed if seed is not None else random.SystemRandom().getrandbits(32)
    rng = random.Random(seed)
    scene_key = scene_key or pick_scene(config, show_type, rng, wildness=wildness)
    catalogs = asyncio.run(_fetch(config)) if fetch else {}
    warn = Collect()
    try:
        scene = Scene(config, show_type, scene_key, rng=rng, wildness=wildness,
                      drift=drift if drift is not None else wildness, warn=warn)
    except ConfigError as e:
        print(f"{show_type}.{scene_key}: {e}", file=sys.stderr)
        return 1
    pb = PayloadBuilder(config, catalogs, warn)
    out: dict = {"seed": seed, "show_type": show_type, "scene": scene_key, "frames": []}

    def frame(label: str, start: bool) -> None:
        nodes = {n: p for n, p in pb.node_payloads(scene, scene_start=start, tb=0 if start else None).items()
                 if not only or n in only}
        floods = {n: p for n, p in pb.flood_payloads(scene).items() if not only or n in only}
        if as_json:
            out["frames"].append({"label": label, "nodes": nodes, "floods": floods})
            return
        print(f"\n--- {label} ---")
        for n, p in nodes.items():
            cat = catalogs.get(n) or Catalog.builtin()
            print("\n".join(describe_payload(n, p, cat)))
        for n, p in floods.items():
            print(f"  flood {n}: {json.dumps(p)}")

    if not as_json:
        print(f"show type {show_type}, scene {scene_key} ({scene.name}), seed {seed}"
              + (f", wildness {wildness:g}" if wildness is not None else ", wildness not set")
              + (f", drift {drift:g}" if drift is not None else ", drift follows wildness"))
        print(f"  scene wildness rating {scene_wildness(config, show_type, scene_key):g}")
        if scene.description:
            print(f"  {scene.description}")
        print(f"  duration {scene.duration:g} s, animate "
              + (f"every {scene.animate_every:g} s" if scene.animate_every else "off"))
        print(f"  catalogs: {'from the nodes' if fetch else 'built-in effect/palette lists (use --fetch to ask the nodes)'}")
        print("  zones:")
        for z in scene.order:
            p = scene.plans[z]
            what = p.look_name or (f"copy of {p.copy}" if p.copy else ("custom" if p.active else "off"))
            if p.active and p.copy and p.look_name:
                what = f"{p.look_name} over copy of {p.copy}"
            extra = f" ({p.note})" if p.note else ""
            print(f"    {z:12} {what:28} [{p.source}]{extra}")
    frame("scene start", True)
    if not as_json:
        print(f"\n  colours: {scene.roles()}")
        print(f"  picks: { {k: v for k, v in scene.memory.snapshot().items()} }")
    for i in range(ticks):
        if not scene.animate_every:
            if not as_json:
                print("\n(no animate ticks in this scene)")
            break
        scene.tick()
        frame(f"animate tick {i + 1}", False)
    if as_json:
        out["warnings"] = warn.msgs
        print(json.dumps(out, indent=2))
    elif warn.msgs:
        print("\nwarnings:")
        for m in warn.msgs:
            print(f"  - {m}")
    return 0


def check(config_dir: str, seeds: int = 5) -> int:
    try:
        config = load_config(config_dir)
    except ConfigError as e:
        print(f"config error: {e}")
        return 78
    problems: list[str] = []
    for note in config.scope_notes:
        print(f"note: {note}")
    for w in config.scope_warnings:
        print(f"warning: {w}")
    # static checks
    for zname, z in config.zones.items():
        for t in z.targets:
            try:
                config.target(t)
            except ConfigError as e:
                problems.append(f"zones.{zname}: {e}")
        if z.follows and z.follows not in config.zones:
            problems.append(f"zones.{zname}: follows unknown zone {z.follows!r}")
    for mname, menu in config.menus.items():
        for look in menu:
            if look not in config.looks and look not in config.menus:
                problems.append(f"menus.{mname}: unknown look {look!r}")
    for lname, items in config.lists.items():
        if isinstance(items, (list, tuple)):
            from .colors import to_rgb

            for it in items:
                if isinstance(it, str) and to_rgb(it, config.colors) is None and lname.endswith(("pals",)) is False:
                    problems.append(f"lists.{lname}: {it!r} isn't a colour in shows/_colors.yaml")
    # build every scene a few times
    built = 0
    for st in config.show_types:
        for key in config.scenes(st):
            try:
                scene_wildness(config, st, key)
            except ConfigError as e:
                problems.append(str(e))
            for seed in range(seeds):
                warn = Collect()
                try:
                    scene = Scene(config, st, key, rng=random.Random(seed), warn=warn)
                    pb = PayloadBuilder(config, {}, warn)
                    pb.node_payloads(scene)
                    pb.flood_payloads(scene)
                    if scene.animate_every:
                        scene.tick()
                        pb.node_payloads(scene, scene_start=False)
                    built += 1
                except ConfigError as e:
                    warn(f"{st}.{key}: {e}")
                except Exception as e:  # noqa: BLE001 - report, don't crash the check
                    warn(f"{st}.{key}: crashed: {e!r}")
                for m in warn.msgs:
                    if m not in problems:
                        problems.append(m)
    print(f"built {built} scenes ({seeds} seeds each) across {len(config.show_types)} show types")
    print(f"nodes: {len(config.enabled_nodes())} enabled, "
          f"{len(config.nodes) - len(config.enabled_nodes())} disabled; floods: {len(config.floods)}")
    for fname, fl in config.floods.items():
        pairs = config.lut_pairs.get(fl.lut, ()) if fl.lut else ()
        if fl.lut and pairs:
            print(f"  flood {fname}: LUT {fl.lut} with {len(pairs)} pair(s) (correct: r/g/b/hue ignored)")
    for mname, m in config.lut_members().items():
        if m.kind != "flood":
            print(f"  {m.kind} {mname}: LUT {m.group} with {len(config.lut_pairs.get(m.group, ()))} pair(s)")
    all_groups = {m.group for m in config.lut_members().values()} | {f.lut for f in config.floods.values()}
    unused = sorted(set(config.lut_pairs) - all_groups)
    if unused:
        print(f"  {os.path.basename(config.lut_path)}: tables nothing uses: {', '.join(unused)}")
    if problems:
        print(f"{len(problems)} problem(s):")
        for p in problems:
            print(f"  - {p}")
        return 1
    print("no problems found")
    return 0
