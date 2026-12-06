"""Mark for Review: one press snapshots the exact state of the scene.

The Home Assistant "Mark for Review" button appends one YAML document (a
"---" separated entry) to config/review_log.yaml: a local timestamp with
timezone, the scene, and a per-zone resolution trail (how the scene YAML became
what is playing: look choice and odds, layers in merge order, color picks,
random rolls, fallbacks, resolved state), wildness/drift, brightness scale and
Studio state if active. The file is append-only and git-ignored; the director never reads it.

Knob: settings.review_log: { discovery: true, file: review_log.yaml }
  file: off          no button, nothing written
  discovery: false   no HA button (file still written if the topic is sent)
"""
from __future__ import annotations

import os
from datetime import datetime
from typing import TYPE_CHECKING, Any

import yaml

from . import __version__
from .scene import scene_wildness, wildness_cap

if TYPE_CHECKING:
    from .director import Director

DEFAULT_FILE = "review_log.yaml"


def settings(d: "Director") -> dict:
    s = d.config.setting("review_log")
    return s if isinstance(s, dict) else {}


def log_path(d: "Director") -> str | None:
    """Full path of the review log, or None when settings.review_log.file is off."""
    f = settings(d).get("file", DEFAULT_FILE)
    if f in (None, False, "off", ""):
        return None
    return str(f) if os.path.isabs(str(f)) else os.path.join(d.config_dir, str(f))


def enabled(d: "Director") -> bool:
    return log_path(d) is not None


def _plain(x: Any) -> Any:
    """Frozen config containers and odd types to plain YAML-safe data."""
    if isinstance(x, dict) or hasattr(x, "items"):
        return {str(k): _plain(v) for k, v in x.items()}
    if isinstance(x, (list, tuple, set)):
        return [_plain(v) for v in x]
    if isinstance(x, (str, int, float, bool)) or x is None:
        return x
    return str(x)


def snapshot(d: "Director") -> dict:
    now = datetime.now().astimezone()
    s = d.scene
    entry: dict[str, Any] = {
        "marked_at": now.isoformat(timespec="seconds"),
        "timezone": now.tzname(),
        "show_type": d.show_type,
    }
    if s is not None:
        entry["scene"] = {
            "key": s.key, "name": s.name, "from": f"{s.origin_type}.{s.origin_key}", "seed": s.seed,
            "ends_at": d.scene_ends.astimezone().isoformat(timespec="seconds") if d.scene_ends else None,
        }
        entry["looks"] = s.looks_info()
        entry["colors"] = s.roles()
        entry["scene_spec"] = _plain(s.spec)
        entry["scheme"] = _plain(s.scheme)
        entry["color_picks"] = {k: _plain(v) for k, v in s.memory.slots.items()}  # every pick per scheme slot, in order
        entry["random_rolls"] = [{"scope": k[0], "at": ".".join(str(x) for x in k[1]), "result": _plain(v)}
                                 for k, v in s.rolls.items()]
        entry["scene_wildness"] = {"rating": round(scene_wildness(d.config, s.show_type_key, s.key), 1),
                                   "wildness_used": s.wildness, "drift_used": s.drift,
                                   "busyness_cap": wildness_cap(d.config, s.wildness, s.knob("max_busyness"))}
        entry["warnings"] = list(s.warnings)
        entry["resolution_trail"] = _plain(s.trail())
        entry["zones_off"] = {z: p.note for z, p in s.plans.items() if not p.active}
    entry["dials"] = {
        "wildness": d.wildness, "drift": d.drift, "drift_in_use": d.effective_drift(),
        "brightness_scale_percent": d.bri_scale, "duration_scale_percent": round(d.duration_scale * 100, 1),
    }
    st = d.studio
    if st.active:
        entry["studio"] = {
            "reference": st.reference, "zone": st.zone, "mirrors": list(st.mirrors),
            "looks": {z: st.current_look(z) for z in st.zones()},
        }
    entry["director"] = {
        "version": __version__, "scene_started_forced": d.scene_forced,
        "next_animate_at": d.next_animate.astimezone().isoformat(timespec="seconds") if d.next_animate else None,
        "config_dir": d.config_dir, "recent_hues": list(d.recent_hues),
        "luts_enabled": bool(d.config.lut_pairs), "flood_held_by_calibration": sorted(d.flood_held),
    }
    entry["node_status"] = {n: {"online": ns.online, "pending_delivery": ns.pending, "failures": ns.failures,
                                "last_error": ns.last_error} for n, ns in d.nodes.status.items()}
    entry["last_error"] = _plain(d.last_error)
    if d.dry_run:
        entry["dry_run"] = True
    return entry


def mark(d: "Director") -> str | None:
    """Append the snapshot. Returns the path written, or None if off or failed."""
    path = log_path(d)
    if path is None:
        d.log.info("mark for review ignored: settings.review_log.file is off")
        return None
    try:
        entry = snapshot(d)
        text = "---\n" + yaml.safe_dump(entry, sort_keys=False, default_flow_style=False, allow_unicode=True)
        with open(path, "a", encoding="utf-8") as f:
            f.write(text)
    except Exception as e:  # noqa: BLE001 - never take the director down for a log line
        d.log.error(f"mark for review failed: {e}")
        d.pub("status/review_marked", f"Failed: {e}")
        return None
    d.log.info(f"marked for review: {entry['marked_at']} -> {path}")
    d.pub("status/review_marked", entry["marked_at"])
    return path
