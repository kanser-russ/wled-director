#!/usr/bin/env python3
"""One-time converter: separate looks/menus/schemes/lists/colors files -> scopes.

    python scripts/scope_config.py [config_dir] [--write]

Without --write it only prints the plan. With --write it:
  1. merges looks.yaml, menus.yaml, schemes.yaml and lists.yaml into
     shows/_shared.yaml (one file, four sections, comments kept),
  2. moves colors.yaml to shows/_colors.yaml,
  3. points _config.yaml at them (`shared:` and `colors:`),
  4. moves each show type's own group (looks: xmas: ..., menus: xmas: ...,
     lists: halloween: ...) out of _shared.yaml to the top of that show file as
     its show-level looks:/menus:/lists:.
Full names don't change (xmas.angel.still stays xmas.angel.still), so scenes
need no edits. Verify with scripts/config_snapshot.py before and after: the two
snapshots must be identical (diff is empty).

Leaves alone: nodes.yaml, zones.yaml, studio.yaml, secrets, scenes.
"""
from __future__ import annotations

import os
import re
import sys
from pathlib import Path

SECTIONS = ("looks", "menus", "schemes", "lists")


def indent(text: str, n: int = 2) -> str:
    pad = " " * n
    return "\n".join((pad + ln) if ln.strip() else "" for ln in text.rstrip("\n").split("\n")) + "\n"


def dedent(lines: list[str], n: int) -> list[str]:
    return [ln[n:] if ln.startswith(" " * n) else ln.lstrip() if ln.strip() == "" else ln for ln in lines]


def top_key(line: str) -> str | None:
    m = re.match(r"^([A-Za-z0-9_]+):", line)
    return m.group(1) if m else None


def split_group(lines: list[str], group: str) -> tuple[list[str], list[str]] | None:
    """Take the top-level `group:` (and the comment lines just above it) out of
    a section file's lines. Returns (body lines with the group key removed and
    de-indented, remaining lines)."""
    start = next((i for i, ln in enumerate(lines) if re.match(rf"^{re.escape(group)}:\s*(#.*)?$", ln)), None)
    if start is None:
        return None
    first = start
    while first > 0 and lines[first - 1].startswith("#"):
        first -= 1
    end = len(lines)
    for j in range(start + 1, len(lines)):
        if top_key(lines[j]) is not None:
            end = j
            break
    # comment lines right above the next key belong to it
    while end - 1 > start and lines[end - 1].startswith("#"):
        end -= 1
    body = dedent(lines[start + 1:end], 2)
    while body and not body[-1].strip():
        body.pop()
    kept = lines[:first] + lines[end:]
    return body, kept


def plan(cfg: Path, write: bool) -> int:
    files = {s: cfg / f"{s}.yaml" for s in SECTIONS}
    shows = cfg / "shows"
    if (shows / "_shared.yaml").exists():
        print("shows/_shared.yaml already exists: nothing to do")
        return 0
    missing = [str(p) for p in files.values() if not p.exists()]
    if missing:
        print("missing: " + ", ".join(missing), file=sys.stderr)
        return 2
    texts = {s: p.read_text().rstrip("\n").split("\n") for s, p in files.items()}
    cfg_text = (cfg / "_config.yaml").read_text()
    for s, p in files.items():
        if re.search(rf"^{s}:\s*!include\s+{re.escape(p.name)}", cfg_text, re.M) is None:
            print(f"_config.yaml has no `{s}: !include {p.name}` line; stopping", file=sys.stderr)
            return 2

    # groups named like a show type's group
    groups: dict[str, str] = {}
    for f in sorted(shows.glob("*.yaml")):
        if f.name.startswith("_"):
            continue
        m = re.search(r"^group:\s*([A-Za-z0-9_]+)", f.read_text(), re.M)
        groups[f.stem] = m.group(1) if m else f.stem
    moved: dict[str, dict[str, list[str]]] = {}  # show file stem -> section -> body
    for stem, group in groups.items():
        for s in ("looks", "menus", "lists"):
            got = split_group(texts[s], group)
            if got is None:
                continue
            body, texts[s] = got
            moved.setdefault(stem, {})[s] = body
            print(f"move {s}.{group} ({len([b for b in body if b.strip()])} lines) -> shows/{stem}.yaml {s}:")

    shared = ["## =====================================================================",
              "## shows/_shared.yaml  -  the widest scope: looks, menus, schemes and lists",
              "## every show and scene can use by their bare name. A show type's own",
              "## looks/menus/schemes/lists sit at the top of its show file; a scene's own",
              "## sit inside the scene. See docs/show-config-design.md (Scopes).",
              "## =====================================================================", ""]
    for s in SECTIONS:
        shared += [f"{s}:"]
        shared += [("  " + ln) if ln.strip() else "" for ln in texts[s]]
        shared += [""]
    print(f"write shows/_shared.yaml ({len(shared)} lines), move colors.yaml -> shows/_colors.yaml, "
          f"update _config.yaml, remove {', '.join(p.name for p in files.values())}")
    if not write:
        print("\n(dry run: add --write to change files)")
        return 0

    (shows / "_shared.yaml").write_text("\n".join(shared).rstrip("\n") + "\n")
    for p in files.values():
        p.unlink()
    colors = cfg / "colors.yaml"
    if colors.exists():
        colors.rename(shows / "_colors.yaml")
    new_cfg = cfg_text
    first = True
    for s, p in files.items():
        pat = re.compile(rf"^{s}:\s*!include\s+{re.escape(p.name)}[^\n]*\n", re.M)
        new_cfg = pat.sub("shared:  !include shows/_shared.yaml\n" if first else "", new_cfg, count=1)
        first = False
    new_cfg = re.sub(r"^(colors:\s*)!include\s+colors\.yaml", r"\1!include shows/_colors.yaml", new_cfg, flags=re.M)
    (cfg / "_config.yaml").write_text(new_cfg)

    for stem, secs in moved.items():
        f = shows / f"{stem}.yaml"
        lines = f.read_text().split("\n")
        at = next((i for i, ln in enumerate(lines) if ln.startswith("scenes:")), len(lines))
        block = ["## Show-level looks, menus and lists: any scene here may use them by bare name,",
                 "## other shows by the full dotted name (shows/_shared.yaml has the shared ones)."]
        for s, body in secs.items():
            block += [f"{s}:"] + [("  " + ln) if ln.strip() else "" for ln in body] + [""]
        lines[at:at] = block
        f.write_text("\n".join(lines))
    print("done. Now: wled-director check, and compare config_snapshot.py before/after (must be identical).")
    return 0


def main() -> int:
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    return plan(Path(args[0] if args else "config"), "--write" in sys.argv)


if __name__ == "__main__":
    sys.exit(main())
