"""The Studio side file (config/studio.yaml by default, git-ignored): looks,
schemes and scenes captured in Studio mode (studio.py).

The director owns the file but Russ may edit it. Each capture sits between
marker comments:

    looks:
      # >>> look trees_warm_glitter
      trees_warm_glitter:
        name: Trees Warm Glitter
        seg: ...
      # <<< look trees_warm_glitter

Saving a capture with the same key replaces only what's between its
markers; Delete removes the block. Anything written outside the blocks is
kept as it is. Entries are plain YAML (no ~, no !copy) so they can be moved
into looks.yaml / schemes.yaml / a show file by hand once vetted.

At load (config.py) the sections become:
  looks    -> the "studio" look group (studio.<key>)
  schemes  -> schemes studio.<key>
  scenes   -> show type "studio" (settings.studio.show_type, on by default)
"""
from __future__ import annotations

import os
import re
import shutil
from collections.abc import Mapping
from typing import Any

import yaml

SECTIONS = ("looks", "schemes", "scenes")
KIND_OF = {"looks": "look", "schemes": "scheme", "scenes": "scene"}
SECTION_OF = {v: k for k, v in KIND_OF.items()}

HEADER = """\
## =====================================================================
## studio.yaml  -  written by WLED Director's Studio mode (git-ignored).
##
## Each capture sits between "# >>> <kind> <key>" and "# <<< <kind> <key>"
## lines. Studio replaces (same name) or deletes (Delete button) only what's
## between those lines; anything you write outside them is kept.
## Looks load as studio.<key>, schemes as studio.<key>, scenes as the
## "studio" show type. Vet a capture, add busyness/motion, then move it into
## looks.yaml / schemes.yaml / a show file by hand and Delete it here.
## =====================================================================
"""

_START = re.compile(r"^\s*# >>> (look|scheme|scene) (\S+)\s*$")
_END = re.compile(r"^\s*# <<< (look|scheme|scene) (\S+)\s*$")
_TOP = re.compile(r"^[A-Za-z_][\w.-]*\s*:")


def slug(name: str) -> str:
    """'Trees - Warm Glitter' -> 'trees_warm_glitter'"""
    s = re.sub(r"[^a-z0-9]+", "_", str(name).strip().lower()).strip("_")
    return s


class _Dumper(yaml.SafeDumper):
    pass


def _repr_list(dumper: yaml.SafeDumper, data: list) -> Any:
    def scalar(x: Any) -> bool:
        return not isinstance(x, (dict, list, tuple))

    flow = all(scalar(x) or (isinstance(x, (list, tuple)) and all(scalar(y) for y in x)) for x in data)
    return dumper.represent_sequence("tag:yaml.org,2002:seq", data, flow_style=flow)


def _repr_dict(dumper: yaml.SafeDumper, data: dict) -> Any:
    return dumper.represent_mapping("tag:yaml.org,2002:map", data.items())


_Dumper.add_representer(list, _repr_list)
_Dumper.add_representer(tuple, _repr_list)
_Dumper.add_representer(dict, _repr_dict)


def dump_entry(key: str, body: Any) -> str:
    return yaml.dump({key: body}, Dumper=_Dumper, default_flow_style=False, sort_keys=False,
                     width=120, allow_unicode=True)


def block(kind: str, key: str, body: Any, comment: str | None = None) -> list[str]:
    lines = [f"  # >>> {kind} {key}\n"]
    if comment:
        lines += [f"  # {c}\n" for c in comment.splitlines()]
    lines += ["  " + ln + "\n" for ln in dump_entry(key, body).splitlines()]
    lines.append(f"  # <<< {kind} {key}\n")
    return lines


def _read(path: str) -> list[str]:
    if not os.path.isfile(path):
        return []
    with open(path, encoding="utf-8") as fh:
        return fh.readlines()


def _find(lines: list[str], kind: str, key: str) -> tuple[int, int] | None:
    """(first, last) line index of a block, markers included."""
    for i, ln in enumerate(lines):
        m = _START.match(ln)
        if m and m.group(1) == kind and m.group(2) == key:
            for j in range(i + 1, len(lines)):
                e = _END.match(lines[j])
                if e and e.group(1) == kind and e.group(2) == key:
                    return i, j
            return None
    return None


def _section_end(lines: list[str], section: str) -> int | None:
    """Index to insert a new block at the end of a section (None: no section)."""
    start = next((i for i, ln in enumerate(lines) if re.match(rf"^{section}\s*:", ln)), None)
    if start is None:
        return None
    end = len(lines)
    for j in range(start + 1, len(lines)):
        if _TOP.match(lines[j]):
            end = j
            break
    while end > start + 1 and not lines[end - 1].strip():
        end -= 1
    return end


def put(lines: list[str], kind: str, key: str, body: Any, comment: str | None = None) -> tuple[list[str], bool]:
    """Add or replace one block. Returns (new lines, replaced?)."""
    lines, _ = repair(lines)
    new = block(kind, key, body, comment)
    found = _find(lines, kind, key)
    if found:
        a, b = found
        return lines[:a] + new + lines[b + 1:], True
    section = SECTION_OF[kind]
    # "looks: {}" or "looks: null" can't take children: make it a plain header
    for i, ln in enumerate(lines):
        if re.match(rf"^{section}\s*:\s*(\{{\}}|null|~)?\s*(#.*)?$", ln):
            lines[i] = f"{section}:\n"
    at = _section_end(lines, section)
    if at is None:
        if lines and not lines[-1].endswith("\n"):
            lines[-1] += "\n"
        lines += [f"{section}:\n"]
        at = len(lines)
    return lines[:at] + new + lines[at:], False


def remove(lines: list[str], kind: str, key: str) -> tuple[list[str], bool]:
    found = _find(lines, kind, key)
    if not found:
        return list(lines), False
    a, b = found
    return lines[:a] + lines[b + 1:], True


def blank() -> list[str]:
    # one list item per line: the section finders match line by line
    return (HEADER + "\nlooks:\n\nschemes:\n\nscenes:\n").splitlines(keepends=True)


def repair(lines: list[str]) -> tuple[list[str], list[str]]:
    """Merge a section that appears more than once (looks: ... looks: ...)
    into its first occurrence; YAML would silently keep only the last one.
    Returns (lines, names of sections that were merged)."""
    lines = [ln for item in lines for ln in item.splitlines(keepends=True)]
    merged: list[str] = []
    for section in SECTIONS:
        heads = [i for i, ln in enumerate(lines) if re.match(rf"^{section}\s*:\s*(\{{\}}|null|~)?\s*(#.*)?$", ln)]
        if len(heads) < 2:
            continue
        merged.append(section)

        def body(h: int) -> list[str]:
            end = next((j for j in range(h + 1, len(lines)) if _TOP.match(lines[j])), len(lines))
            return lines[h + 1:end]

        bodies = [body(h) for h in heads]
        extra = [ln for b in bodies[1:] for ln in b if ln.strip()]
        drop = set()
        for h, b in zip(heads[1:], bodies[1:]):
            drop.update(range(h, h + 1 + len(b)))
        first_end = heads[0] + 1 + len(bodies[0])
        while first_end > heads[0] + 1 and not lines[first_end - 1].strip():
            first_end -= 1
        lines = [ln for i, ln in enumerate(lines) if i not in drop]
        lines[first_end:first_end] = extra
    return lines, merged


def write(path: str, lines: list[str]) -> None:
    """temp file, fsync, old file kept as .bak, rename (like flood_lut.yaml)."""
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write("".join(lines))
        fh.flush()
        os.fsync(fh.fileno())
    if os.path.exists(path):
        try:
            shutil.copy2(path, path + ".bak")
        except OSError:
            pass
    os.replace(tmp, path)


def save(path: str, kind: str, key: str, body: Any, comment: str | None = None) -> bool:
    """Write one capture. Returns True if it replaced an older one."""
    lines = _read(path) or blank()
    lines, replaced = put(lines, kind, key, body, comment)
    write(path, lines)
    return replaced


def delete(path: str, key: str) -> list[str]:
    """Remove every block called `key`. Returns the kinds removed."""
    lines, _ = repair(_read(path))
    gone = []
    for kind in KIND_OF.values():
        lines, ok = remove(lines, kind, key)
        if ok:
            gone.append(kind)
    if gone:
        write(path, lines)
    return gone


def load(path: str) -> dict[str, Mapping]:
    """{looks: {...}, schemes: {...}, scenes: {...}} (empty when no file).
    Raises ConfigError if the file can't be read."""
    from .tags import ConfigError, load_file, load_string

    if not os.path.isfile(path):
        return {s: {} for s in SECTIONS}
    lines, merged = repair(_read(path))
    if merged:
        import logging

        logging.getLogger(__name__).warning(
            "%s: section(s) %s appeared more than once; merged (the file is fixed at the next Studio save)",
            path, ", ".join(merged))
        data = load_string("".join(lines), path)
    else:
        data = load_file(path)
    if data is None:
        data = {}
    if not isinstance(data, Mapping):
        raise ConfigError(f"{path}: top level must be a map")
    out = {}
    for s in SECTIONS:
        v = data.get(s) or {}
        if not isinstance(v, Mapping):
            raise ConfigError(f"{path}: {s}: must be a map")
        out[s] = v
    return out
