#!/usr/bin/env python3
"""One-time converter: old `wled:` / `seg: [{...}]` config -> flat keys.

    python scripts/flatten_config.py [config_dir] [--write]

Without --write it only prints what it would change. Values are copied
verbatim (including `black` padding in col: lists, which matters when a zone
override lands on a look's slots), so the scene output stays identical. The
one deliberate change: `bri` on a strip zone used to replace the node's MASTER
brightness; it is now SEGMENT brightness, so it is rescaled by the node's
master (seg = bri x 255 / master) to look the same. Floods are untouched.

What it leaves alone: looks with several seg entries (the angel looks: they
keep seg: with n:), `seg: { i: [...] }`, and anything it can't read with
confidence. Run `wled-director check` and compare dry-runs afterwards.
"""
from __future__ import annotations

import os
import re
import sys
from pathlib import Path

NOTES: list[str] = []


def _skip_str(s: str, i: int) -> int:
    q = s[i]
    i += 1
    while i < len(s) and s[i] != q:
        i += 1
    return i


def split_top(s: str) -> list[str]:
    """Split a flow body on top-level commas (brackets, braces and quotes respected)."""
    out, depth, cur, i = [], 0, [], 0
    while i < len(s):
        c = s[i]
        if c in "\"'":
            j = _skip_str(s, i)
            cur.append(s[i:j + 1])
            i = j + 1
            continue
        if c in "[{":
            depth += 1
        elif c in "]}":
            depth -= 1
        if c == "," and depth == 0:
            out.append("".join(cur).strip())
            cur = []
        else:
            cur.append(c)
        i += 1
    tail = "".join(cur).strip()
    if tail:
        out.append(tail)
    return out


def match_close(s: str, i: int) -> int:
    """Index of the bracket that closes the one at s[i]."""
    depth = 0
    while i < len(s):
        c = s[i]
        if c in "\"'":
            i = _skip_str(s, i)
        elif c in "[{":
            depth += 1
        elif c in "]}":
            depth -= 1
            if depth == 0:
                return i
        i += 1
    return -1


class Masters:
    """zone -> the node master brightness its targets share (None = flood or unknown)."""

    def __init__(self, config_dir: str):
        self.zone_master: dict[str, int | None] = {}
        self.flood_zones: set[str] = set()
        try:
            sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
            from wled_director.config import load_config

            cfg = load_config(config_dir)
            for zname, z in cfg.zones.items():
                masters = set()
                flood = False
                for t in z.targets:
                    try:
                        tg = cfg.target(t)
                    except Exception:  # noqa: BLE001
                        continue
                    if tg.kind == "flood":
                        flood = True
                        continue
                    for n in tg.nodes:
                        b = cfg.nodes[n].bri
                        masters.add(255 if b is None else int(b))
                if flood and not masters:
                    self.flood_zones.add(zname)
                self.zone_master[zname] = masters.pop() if len(masters) == 1 else None
        except Exception as e:  # noqa: BLE001
            NOTES.append(f"could not read the config to learn node master brightness ({e}); bri left as is")

    def convert(self, zone: str | None, bri: str, where: str) -> str:
        if zone in self.flood_zones:
            return bri
        try:
            n = int(bri)
        except ValueError:
            NOTES.append(f"{where}: bri {bri!r} isn't a plain number, left as is - check by hand")
            return bri
        master = self.zone_master.get(zone) if zone else None
        if master is None:
            NOTES.append(f"{where}: zone {zone!r} spans nodes with different master bri; bri {n} is now SEGMENT brightness - check by hand")
            return bri
        seg = min(255, round(n * 255 / master))
        if round(master * seg / 255) != n:
            NOTES.append(f"{where}: bri {n} on master {master} -> segment {seg} (not exactly representable)")
        if seg != n:
            NOTES.append(f"{where}: bri {n} on node master {master} becomes segment bri {seg}")
        return str(seg)


def expand_wled_items(inner: str) -> list[str] | None:
    """Items of a `wled: { ... }` body with a one-entry seg: [{...}] spread out; None if not possible."""
    items = []
    for it in split_top(inner):
        m = re.match(r"seg:\s*\[(.*)\]\s*$", it, re.S)
        if m:
            entries = split_top(m.group(1))
            if len(entries) == 1 and entries[0].startswith("{") and entries[0].endswith("}"):
                items += split_top(entries[0][1:-1])
                continue
            return None
        if re.match(r"seg:", it):
            return None
        items.append(it)
    return items


def convert_bri(items: list[str], zone: str | None, masters: Masters, where: str) -> list[str]:
    out = []
    for it in items:
        m = re.match(r"bri:\s*(\S+)$", it)
        if m:
            it = f"bri: {masters.convert(zone, m.group(1), where)}"
        out.append(it)
    return out


def convert_line(line: str, masters: Masters, where: str, enclosing: str | None = None) -> str:
    code, hash_, comment = line, "", ""
    # (a '#' inside these configs only ever starts a comment outside quotes)
    m = re.search(r"\s#.*$", line)
    if m and line.count('"', 0, m.start()) % 2 == 0 and line.count("'", 0, m.start()) % 2 == 0:
        code, comment = line[:m.start()], line[m.start():]
    zone_m = re.match(r"\s*([\w.]+):\s*\{", code)
    zone = enclosing or (zone_m.group(1) if zone_m else None)
    # block-level  `wled: { ... }`
    bm = re.match(r"^(\s*)wled:\s*\{(.*)\}\s*$", code)
    if bm:
        items = expand_wled_items(bm.group(2))
        if items is not None:
            items = convert_bri(items, zone, masters, where)
            pad = bm.group(1)
            first, *rest = items
            return "\n".join([f"{pad}{first}{comment}"] + [f"{pad}{r}" for r in rest])
        return line
    # inline  `wled: { ... }` inside a flow map
    out, i = [], 0
    while True:
        j = code.find("wled: {", i)
        if j < 0:
            out.append(code[i:])
            break
        k = match_close(code, j + 6)
        items = expand_wled_items(code[j + 7:k])
        out.append(code[i:j])
        if items is None:
            out.append(code[j:k + 1])
        else:
            items = convert_bri(items, zone, masters, where)
            out.append(", ".join(items))
        i = k + 1
    code = "".join(out)
    # a flow map that is nothing but one seg: [{...}]  (animate entries)
    def lone_seg(mm: re.Match) -> str:
        entries = split_top(mm.group(1))
        if len(entries) == 1 and entries[0].startswith("{") and entries[0].endswith("}"):
            return "{ " + ", ".join(split_top(entries[0][1:-1])) + " }"
        return mm.group(0)
    code = re.sub(r"\{\s*seg:\s*\[(.*)\]\s*\}", lone_seg, code)
    return code + comment


def convert_show_text(text: str, masters: Masters, name: str) -> str:
    lines = text.split("\n")
    out: list[str] = []
    i = 0
    while i < len(lines):
        line = lines[i]
        m = re.match(r"^(\s*)wled:\s*(#.*)?$", line)
        if m:  # block form
            pad = m.group(1)
            j = i + 1
            while j < len(lines) and (lines[j].strip() == "" or len(lines[j]) - len(lines[j].lstrip()) > len(pad)):
                j += 1
            block = lines[i + 1:j]
            zone = None
            for back in range(len(out) - 1, -1, -1):
                zm = re.match(r"^\s*([\w.]+):\s*(#.*)?$", out[back])
                if zm and len(out[back]) - len(out[back].lstrip()) < len(pad):
                    zone = zm.group(1)
                    break
            new = convert_wled_block(block, pad, zone, masters, f"{name}: zone {zone}")
            if new is None:
                out.append(line)
                out += block
            else:
                out += new
            i = j
            continue
        enclosing = None
        if re.match(r"^\s*wled:\s*\{", line):  # block-level wled: take the zone key above it
            for back in range(len(out) - 1, -1, -1):
                zm = re.match(r"^\s*([\w.]+):\s*(#.*)?$", out[back])
                if zm and len(out[back]) - len(out[back].lstrip()) < len(line) - len(line.lstrip()):
                    enclosing = zm.group(1)
                    break
        out.append(convert_line(line, masters, f"{name}:{i + 1}", enclosing))
        i += 1
    return "\n".join(out)


def convert_wled_block(block: list[str], pad: str, zone: str | None, masters: Masters, where: str) -> list[str] | None:
    child = len(pad) + 2
    res: list[str] = []
    i = 0
    while i < len(block):
        ln = block[i]
        if not ln.strip():
            res.append(ln)
            i += 1
            continue
        ind = len(ln) - len(ln.lstrip())
        body = ln.strip()
        if ind != child:
            return None
        sm = re.match(r"seg:\s*\[(.*)\]\s*(#.*)?$", body)
        if sm:
            entries = split_top(sm.group(1))
            if not (len(entries) == 1 and entries[0].startswith("{")):
                return None
            for it in convert_bri(split_top(entries[0][1:-1]), zone, masters, where):
                res.append(f"{pad}{it}")
            i += 1
            continue
        if re.match(r"seg:\s*$", body):
            j = i + 1
            items = []
            while j < len(block) and (not block[j].strip() or len(block[j]) - len(block[j].lstrip()) > child):
                items.append(block[j])
                j += 1
            dashes = [x for x in items if x.strip().startswith("- ") and len(x) - len(x.lstrip()) == child + 2]
            if len(dashes) != 1 or not items[0].strip().startswith("- "):
                return None
            first = items[0]
            key_col = child + 4
            res.append(pad + first.strip()[2:])
            for x in items[1:]:
                res.append(pad + x[key_col:] if x.strip() else x)
            i = j
            continue
        bm = re.match(r"bri:\s*(\S+)\s*(#.*)?$", body)
        if bm:
            res.append(f"{pad}bri: {masters.convert(zone, bm.group(1), where)}" + (f"  {bm.group(2)}" if bm.group(2) else ""))
        else:
            res.append(pad + body)
        i += 1
    return res


def convert_looks_text(text: str) -> str:
    lines = text.split("\n")
    out: list[str] = []
    i = 0
    while i < len(lines):
        line = lines[i]
        m = re.match(r"^(\s*)seg:\s*(.*?)\s*$", line)
        if not m or m.group(2).startswith("{") or (m.group(2) and not m.group(2).startswith("[")):
            out.append(line)
            i += 1
            continue
        pad = m.group(1)
        rest = m.group(2)
        # find the extent of the seg value
        if rest.startswith("["):  # inline: only inside on_strip/on_matrix
            parent = next((o for o in reversed(out) if o.strip() and len(o) - len(o.lstrip()) < len(pad)), "")
            em = re.match(r"^\[\s*\{(.*)\}\s*\]$", rest)
            if parent.strip() in ("on_strip:", "on_matrix:") and em and len(split_top(em.group(1))) >= 1:
                out.pop(out.index(parent, len(out) - 6)) if False else None
                idx = len(out) - 1 - [o for o in reversed(out)].index(parent)
                out[idx] = f"{parent.rstrip()} {{ {', '.join(split_top(em.group(1)))} }}"
                i += 1
                continue
            out.append(line)
            i += 1
            continue
        j = i + 1
        while j < len(lines) and (not lines[j].strip() or len(lines[j]) - len(lines[j].lstrip()) > len(pad)
                                  or (lines[j].startswith(pad + "- ") and len(lines[j]) - len(lines[j].lstrip()) == len(pad))):
            j += 1
        # trailing blank lines belong to what follows
        while j > i + 1 and not lines[j - 1].strip():
            j -= 1
        items = lines[i + 1:j]
        dash_lines = [x for x in items if x.strip().startswith("- ") and len(x) - len(x.lstrip()) == len(pad) + 2]
        if len(dash_lines) != 1 or not items[0].strip().startswith("- "):
            out.append(line)  # several entries: a multi-part look keeps seg: (with n:)
            i += 1
            continue
        first = items[0].strip()[2:]
        if first.startswith("{"):
            # a flow map, maybe over several lines
            blob = " ".join([first] + [x.strip() for x in items[1:]])
            cm = re.search(r"\s#.*$", blob)
            end = match_close(blob, 0)
            body = blob[1:end]
            trailing = blob[end + 1:].strip()
            parts = split_top(body)
            # keep one comment-free line per key; carry end-of-line comments of the source onto the last key
            for p in parts:
                out.append(f"{pad}{p}")
            if trailing.startswith("#"):
                out[-1] += "  " + trailing
            i = j
            continue
        # block entry: dedent by 4 (the "- " and one level)
        out.append(pad + first)
        for x in items[1:]:
            out.append(pad + x[len(pad) + 4:] if x.strip() else x)
        i = j
    return "\n".join(out)


def main() -> int:
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    write = "--write" in sys.argv
    cdir = args[0] if args else "config"
    masters = Masters(cdir)
    files = {
        "looks.yaml": lambda t, n: convert_looks_text(t),
        "zones.yaml": lambda t, n: convert_show_text(t, masters, n),
    }
    changed = 0
    paths = [Path(cdir) / "looks.yaml", Path(cdir) / "zones.yaml"] + sorted((Path(cdir) / "shows").glob("*.yaml"))
    for p in paths:
        if not p.exists():
            continue
        text = p.read_text()
        new = convert_looks_text(text) if p.name == "looks.yaml" else convert_show_text(text, masters, p.name)
        if new != text:
            changed += 1
            print(f"{p}: {text.count(chr(10))} -> {new.count(chr(10))} lines")
            if write:
                p.write_text(new)
    for n in NOTES:
        print("note:", n)
    print(("wrote" if write else "would change"), changed, "file(s)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
