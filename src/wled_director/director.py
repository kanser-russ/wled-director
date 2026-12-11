"""The 2.0 director: an asyncio loop that picks scenes, runs animate ticks,
sends to every node at once and talks to Home Assistant over MQTT.

It has no clock or mood logic of its own: Home Assistant decides the show
type and how wild things are, the director only executes.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import random
import time
from collections import deque
from datetime import datetime, timedelta
from typing import Any, Callable

from .calibrate import Calibrator
from .config import Config, load_config
from .logger import WLDLogger
from .payload import PayloadBuilder, RateLimitedWarnings
from .picker import Cooldown
from .payload import check_2d_looks
from .scene import Scene, pick_scene, scene_wildness, wildness_cap
from .studio import Studio
from .tags import ConfigError
from .wled import WledNodes

DISABLED = "disabled"


def iso(dt: datetime | None) -> str:
    return dt.astimezone().isoformat(timespec="seconds") if dt else ""


def hms(seconds: float) -> str:
    """OLD status/*_timer format, HH:MM:SS.F"""
    seconds = max(0.0, seconds)
    h = int(seconds // 3600)
    m = int((seconds - h * 3600) // 60)
    s = seconds - h * 3600 - m * 60
    return f"{h:02}:{m:02}:{s:04.1f}"


class Director:
    def __init__(self, config_dir: str = "config", dry_run: bool = False,
                 log: logging.Logger | None = None, watchdog: Callable[[], Any] | None = None):
        self.log = log or WLDLogger.get("Director")
        self.config_dir = config_dir
        self.dry_run = dry_run
        self.watchdog = watchdog or (lambda: None)
        self.config: Config = load_config(config_dir)  # ConfigError here is fatal (exit 78)
        self.rng = random.Random()
        self.warn = RateLimitedWarnings(self.log)
        self.nodes = WledNodes(self.config, WLDLogger.get("wled"))
        self.mqtt = None
        self.queue: asyncio.Queue = asyncio.Queue()

        self.show_type: str = str(self.config.setting("default_show_type", DISABLED))
        self.scene: Scene | None = None
        self.scene_ends: datetime | None = None
        self.next_animate: datetime | None = None
        self.force_scene: str | None = None
        self.hold_scene: str | None = None   # Hold Scene select: replay this scene (rerolled) until Auto
        self.announced_hold: list[str] | None = None
        self.wildness: float | None = self._default_wildness()
        self.bri_scale: float = self._default_bri_scale()  # percent, 100 = off
        self.bri_due: float | None = None  # monotonic time to push a changed Brightness Scale
        self.last_error: dict | None = None   # what Home Assistant's Last Error sensor shows
        self.wild_due: float | None = None   # monotonic time to act on a lowered wildness
        self.wild_seen: float = 100.0        # wildness the playing scene was last checked against
        self.scene_forced = False
        self.drift: float | None = self._default_drift()  # None = follows wildness
        self.duration_scale = 1.0
        self.announced_types: list[str] | None = None  # show types in the HA select
        self.off_sent = False
        self.flood_repeats = 0
        self.flood_next: float | None = None
        self.last_floods: dict = {}
        self.flood_resend: dict = {}  # what the flood_retry resends next
        self.flood_held: dict = {}    # calibration: payloads that win over the scene
        self.cal = Calibrator(self)
        self.studio = Studio(self)
        self.announced_studio: tuple | None = None  # what the Studio selects offer
        self.announced_cal: tuple | None = None  # what the calibration selects offer
        self.checked_2d: set[str] = set()  # matrix nodes whose 2D look tags were checked
        lut_file = os.path.abspath(self.config.lut_path)
        for note in self.config.lut_migrated:
            self.log.info(f"flood LUT: {note} (written on the next save)")
        if self.config.lut_pairs:
            tables = ", ".join(f"{k} {len(v)}" for k, v in self.config.lut_pairs.items())
            self.log.info(f"flood LUT pairs from {lut_file}: {tables}")
        else:
            self.log.info(f"no flood LUT pairs yet ({lut_file})")
        self._reset_memory()

    def _reset_memory(self) -> None:
        cd = int(self.config.knobs.get("cooldown", 3) or 0)
        self.scene_cooldown = Cooldown(cd)
        self.look_cooldown = Cooldown(cd)
        self.recent_hues: deque = deque(maxlen=4)

    # ---- config --------------------------------------------------------------
    def reload(self) -> bool:
        try:
            cfg = load_config(self.config_dir)
        except ConfigError as e:
            self.log.error(f"config not reloaded, keeping the old one: {e}")
            return False
        self.config = cfg
        self.nodes.set_config(cfg)
        return True

    def _default_bri_scale(self) -> float:
        """settings.default_bri_scale: percent used until HA sends one (default 100 = no scaling)."""
        v = self.config.setting("default_bri_scale")
        if v is None or v == "":
            return 100.0
        try:
            return max(0.0, min(100.0, float(v)))
        except (TypeError, ValueError):
            self.log.error(f"default_bri_scale {v!r} isn't a number 0..100; using 100")
            return 100.0

    def _default_drift(self) -> float | None:
        """settings.default_drift: used until HA sends one. Blank = follow wildness
        (the old single-dial behaviour)."""
        v = self.config.setting("default_drift")
        if v is None or v == "":
            return None
        try:
            return max(0.0, min(100.0, float(v)))
        except (TypeError, ValueError):
            self.log.error(f"default_drift {v!r} isn't a number 0..100; ignoring it")
            return None

    def effective_drift(self) -> float | None:
        return self.drift if self.drift is not None else self.wildness

    def _default_wildness(self) -> float | None:
        """settings.default_wildness: used until HA sends one. Blank = none (plain bands)."""
        v = self.config.setting("default_wildness")
        if v is None or v == "":
            return None
        try:
            return max(0.0, min(100.0, float(v)))
        except (TypeError, ValueError):
            self.log.error(f"default_wildness {v!r} isn't a number 0..100; ignoring it")
            return None

    def publish_errors(self) -> None:
        """Last Error sensor: the newest WARNING/ERROR. A repeat of the same message
        only bumps the count and last-seen time (attributes), so the state, and HA's
        last-changed, stay at when it first happened."""
        for rec in WLDLogger.capture.drain():
            msg = rec["message"][:250]
            when = datetime.fromtimestamp(rec["time"]).astimezone().isoformat(timespec="seconds")
            le = self.last_error
            if le is not None and le["message"] == msg and le["level"] == rec["level"]:
                le["count"] += 1
                le["last_seen"] = when
            else:
                self.last_error = le = {"message": msg, "level": rec["level"], "source": rec["source"],
                                        "time": when, "last_seen": when, "count": 1}
                self.pub("status/last_error", msg)
            self.pub("status/last_error_info", {
                "level": le["level"], "source": le["source"], "time": le["time"],
                "last_seen": le["last_seen"], "count": le["count"],
                "show_type": self.show_type, "scene": self.scene.key if self.scene else "",
            })

    # ---- Hold Scene (testing a scene without Studio) ---------------------------
    HOLD_AUTO = "--Auto--"   # can't be mistaken for a scene key (the config check rejects such a key)

    def hold_options(self) -> list[str]:
        if self.show_type not in self.config.show_types:
            return [self.HOLD_AUTO]
        own = list(self.config.scenes(self.show_type))
        saved = [f"studio.{k}" for k in self.config.scenes("studio")] if "studio" in self.config.show_types else []
        # Studio's saved scenes are always a manual pick, at the bottom (not in Auto's pool)
        return [self.HOLD_AUTO, *own, *[k for k in saved if k not in own]]

    def hold_target(self, key: str) -> tuple[str, str] | None:
        """(show type, scene key) a Hold Scene option plays."""
        if key in self.config.scenes(self.show_type):
            return self.show_type, key
        if key.startswith("studio.") and "studio" in self.config.show_types \
                and key[7:] in self.config.scenes("studio"):
            return "studio", key[7:]
        return None

    def set_hold(self, value: str) -> None:
        """Hold Scene select. A scene key replays that scene (rerolled each time)
        until --Auto--; Auto leaves the playing scene to finish, then picks as usual."""
        value = (value or "").strip()
        if value != self.HOLD_AUTO and value in self.hold_options():
            self.hold_scene = value
            self.log.info(f"hold scene {value}: it replays until set back to {self.HOLD_AUTO}")
            self.scene_ends = datetime.now()  # start it now (like pick_show)
        elif value.casefold() in ("", "auto", self.HOLD_AUTO.casefold()):
            if self.hold_scene:
                self.log.info(f"hold scene {self.hold_scene} released (Auto)")
            self.hold_scene = None
        else:
            self.log.warning(f"hold_scene {value!r} isn't a scene of show type {self.show_type!r}, ignored")
        self.publish_hold()

    def publish_hold(self) -> None:
        self.pub("status/hold_scene", self.hold_scene or self.HOLD_AUTO)

    def announce_hold(self) -> None:
        """(Re)announce the Hold Scene select when its options changed (show type or
        config change). A held scene that no longer exists falls back to Auto."""
        if self.hold_scene and self.hold_scene not in self.hold_options():
            self.log.warning(f"held scene {self.hold_scene!r} is gone, back to Auto")
            self.hold_scene = None
        if self.mqtt is not None and self.config.mqtt.get("discovery", True):
            opts = self.hold_options()
            if opts != self.announced_hold:
                self.mqtt.announce_hold(opts)
                self.announced_hold = opts
        self.publish_hold()

    def warn_weight_test(self) -> None:
        for st in self.config.show_types:
            for k, sc in self.config.scenes(st).items():
                if str((sc or {}).get("weight", "")).strip().casefold() == "test":
                    msg = (f"{st}.{k}: weight: test isn't supported in 2.0 (it counts as 50); "
                           f"pick the scene with the Hold Scene select instead")
                    self.warn(msg, msg)

    def match_show_type(self, value: str) -> str | None:
        """A show type sent in a different case, or by its friendly name ("Christmas")."""
        want = value.strip().casefold()
        for key in self.show_types():
            name = (self.config.show_types.get(key) or {}).get("name") if key in self.config.show_types else None
            if want == key.casefold() or (name and want == str(name).casefold()):
                return key
        return None

    def show_types(self) -> list[str]:
        return list(self.config.show_types) + [DISABLED]

    # ---- MQTT input ----------------------------------------------------------
    def handle(self, topic: str, payload: str) -> list:
        """Handle one MQTT message. Returns coroutines to await (calibration I/O)."""
        if topic == "connected":
            self.publish_all()
            return []
        if topic.startswith("calibrate/"):
            return self.cal.handle(topic, payload)
        if topic.startswith("studio/"):
            return self.studio.handle(topic, payload)
        for name, f in self.config.floods.items():
            if topic == f.state_topic:
                self.cal.flood_reported(name, payload)
                return []
        if topic == "show_type":
            if not payload:
                return
            if payload == self.show_type:
                return
            if payload not in self.show_types():
                match = self.match_show_type(payload)
                if match is None:
                    self.log.warning(f"show_type {payload!r} from Home Assistant isn't a show type, "
                                     f"ignored (the current one, {self.show_type!r}, keeps playing). "
                                     f"Valid: {self.show_types()}")
                    return
                self.log.info(f"show_type {payload!r} taken as {match!r}")
                payload = match
                if payload == self.show_type:
                    return
            self.log.info(f"show type -> {payload}")
            self.show_type = payload
            self.hold_scene = None  # a held scene belongs to the old show type
            self.announce_hold()
            self.scene_ends = datetime.now()  # change now
            if self.studio.active:
                self.studio.message = f"Show type {payload} starts when Studio ends"
                self.log.info(f"show type {payload} waits until Studio ends")
                self.studio.publish()
        elif topic == "pick_show":
            # Any payload works like before (HA buttons send PRESS, ON, ...);
            # a scene key of the current show type forces that scene.
            if payload and self.show_type in self.config.show_types and payload in self.config.scenes(self.show_type):
                self.force_scene = payload
            self.scene_ends = datetime.now()
        elif topic == "hold_scene":
            self.set_hold(payload)
        elif topic == "animate":
            if self.scene is not None and self.scene.animate_every:
                self.next_animate = datetime.now()
        elif topic in ("duration_scale", "show_duration"):
            try:
                v = float(payload)
            except ValueError:
                return
            self.duration_scale = max(0.05, v / 100.0)
            self.log.info(f"duration scale {self.duration_scale:g}")
            self.pub("status/duration_scale", round(self.duration_scale * 100, 1))
        elif topic == "wildness":
            if payload == "":
                self.wildness = self._default_wildness()
            else:
                try:
                    self.wildness = max(0.0, min(100.0, float(payload)))
                except ValueError:
                    self.log.error(f"wildness {payload!r} isn't a number 0..100")
                    return
            self.log.info(f"wildness {self.wildness}")
            self.pub("status/wildness", "" if self.wildness is None else round(self.wildness, 1))
            # act only once the dial has been still for a moment, so dragging the
            # slider doesn't act on every value it passes through
            self.wild_due = time.monotonic() + float(self.config.setting("wildness_settle", 3))
        elif topic == "bri_scale":
            if payload == "":
                self.bri_scale = self._default_bri_scale()
            else:
                try:
                    self.bri_scale = max(0.0, min(100.0, float(payload)))
                except ValueError:
                    self.log.error(f"bri_scale {payload!r} isn't a number 0..100")
                    return
            self.log.info(f"brightness scale {self.bri_scale:g}%")
            self.pub("status/bri_scale", round(self.bri_scale, 1))
            self.bri_due = time.monotonic() + float(self.config.setting("bri_settle", 0.5))
        elif topic == "drift":
            if payload == "":
                self.drift = self._default_drift()
            else:
                try:
                    self.drift = max(0.0, min(100.0, float(payload)))
                except ValueError:
                    self.log.error(f"drift {payload!r} isn't a number 0..100")
                    return
            self.log.info(f"drift {self.drift} (in use: {self.effective_drift()})")
            self.pub("status/drift", "" if self.drift is None else round(self.drift, 1))
        elif topic == "mark_review":
            from . import review
            review.mark(self)
        elif topic == "pull_config":
            self.reload()
            self.publish_show_types()
            self.announce_studio()
            self.announce_hold()
        return []

    def pub(self, topic: str, data: Any) -> None:
        if self.mqtt is not None:
            self.mqtt.publish(topic, data)

    def publish_all(self) -> None:
        if self.mqtt is None:
            return
        self.announced_types = None
        self.announced_hold = None
        self.publish_show_types()
        self.announce_hold()
        if self.config.mqtt.get("discovery", True):
            self.announce_calibration()
            self.announce_studio()
            self.announce_review()
        self.pub("status/wildness", "" if self.wildness is None else round(self.wildness, 1))
        self.pub("status/drift", "" if self.drift is None else round(self.drift, 1))
        self.pub("status/bri_scale", round(self.bri_scale, 1))
        self.pub("status/duration_scale", round(self.duration_scale * 100, 1))
        self.publish_scene()
        self.cal.publish()
        self.studio.publish()

    def publish_show_types(self) -> None:
        """status/show_types, and (re)announce discovery when the list changed,
        so the HA Show type select always offers the configured show types."""
        if self.mqtt is None:
            return
        types = self.show_types()
        self.pub("status/show_types", types)
        if types != self.announced_types and self.config.mqtt.get("discovery", True):
            self.mqtt.announce(types)
            self.announced_types = types

    def publish_scene(self) -> None:
        self.pub("status/show_type", self.show_type)
        s = self.scene
        if self.show_type == DISABLED or s is None:
            self.pub("status/show_name", "OFF" if self.show_type == DISABLED else "")
            self.pub("status/show", {})
            self.pub("status/scene_ends_at", "")
            self.pub("status/next_animate_at", "")
            return
        # state stays the scene key (as the old engine), so automations keep working;
        # the friendly name is an attribute. HA drops a JSON attribute called
        # "name", so it's published as scene_name too.
        self.pub("status/show_name", s.key)
        self.pub("status/show", {
            "id": s.key,
            "scene_name": s.name,
            "name": s.name,
            "description": s.description,
            "show_type": s.show_type_key,
            "show_type_name": (self.config.show_types.get(s.show_type_key) or {}).get("name") or s.show_type_key,
            "from_show_type": s.origin_type,
            "colors": s.roles(),
            "looks": s.looks_info(),
            "seed": s.seed,
            "wildness": round(scene_wildness(self.config, s.show_type_key, s.key), 1),
            "wildness_source": "manual" if s.spec.get("wildness") is not None else "looks",
            "ends_at": iso(self.scene_ends),
        })
        self.pub("status/scene_ends_at", iso(self.scene_ends))
        self.pub("status/next_animate_at", iso(self.next_animate))
        if self.config.mqtt.get("legacy_timers", True):
            now = datetime.now()
            self.pub("status/pick_show_timer", hms((self.scene_ends - now).total_seconds()) if self.scene_ends else hms(0))
            self.pub("status/animate_timer", hms((self.next_animate - now).total_seconds()) if self.next_animate else hms(0))

    # ---- scenes ----------------------------------------------------------------
    def build_scene(self) -> Scene | None:
        for attempt in range(5):
            key = self.force_scene if (self.force_scene and attempt == 0) else None
            st = self.show_type
            if not key and self.hold_scene and attempt == 0:
                key = self.hold_scene
                st, key = self.hold_target(key) or (st, key)
            forced = bool(key)
            if key and key not in self.config.scenes(st):
                if self.hold_scene and key in (self.hold_scene, self.hold_scene[7:]):
                    self.log.error(f"Hold Scene {self.hold_scene!r} isn't in the loaded config (the last reload "
                                   f"may have failed, check the log), back to Auto")
                else:
                    self.log.error(f"pick_show: no scene {key!r} in {self.show_type}")
                if self.hold_scene and key in (self.hold_scene, self.hold_scene[7:]):
                    self.hold_scene = None
                    self.announce_hold()
                key, st = None, self.show_type
            key = key or pick_scene(self.config, self.show_type, self.rng, self.scene_cooldown,
                                     wildness=self.wildness)
            if key is None:
                self.log.error(f"show type {self.show_type} has no scenes with weight > 0")
                return None
            try:
                scene = Scene(self.config, st, key, rng=self.rng, wildness=self.wildness,
                              drift=self.effective_drift(), avoid_hues=tuple(self.recent_hues), look_cooldown=self.look_cooldown,
                              warn=lambda m: self.warn(m, m))
            except ConfigError as e:
                if attempt == 0 and (forced or key == self.hold_scene):
                    self.log.error(f"Hold Scene {key} can't be built, a random scene plays instead "
                                   f"(fix it and press Reload Config): {e}")
                else:
                    self.log.error(f"{st}.{key}: {e}")
                continue
            self.force_scene = None
            self.scene_forced = forced
            self.wild_seen = 100.0 if self.wildness is None else float(self.wildness)
            self.scene_cooldown.note(key)
            hue = scene.primary_hue()
            if hue is not None:
                self.recent_hues.append(hue)
            return scene
        return None

    def payload_builder(self, scaled: bool = True, luts: bool = True) -> PayloadBuilder:
        pb = PayloadBuilder(self.config, self.nodes.catalogs(), self.warn)
        pb.use_luts = luts
        if scaled:
            pb.bri_scale = self.bri_scale / 100.0
        return pb

    async def start_scene(self) -> None:
        if self.config.setting("reload_on_scene", True) not in (False, "off"):
            self.reload()     # settings.reload_on_scene: off = only the Reload config button or a restart
        if self.announced_types is not None and self.show_types() != self.announced_types:
            self.publish_show_types()  # a show type was added/removed in the config
        if self.announced_hold is not None and (
                self.hold_options() != self.announced_hold):
            self.announce_hold()  # scenes or show type changed
        self.warn_weight_test()
        if self.announced_cal is not None and self.announced_cal != self._cal_options():
            self.announce_calibration()  # LUT groups / their members / nodes changed in the config
        if self.announced_studio is not None and self.announced_studio != (
                self.studio.nodes(), self.studio.zones(), self.studio.look_options()):
            self.announce_studio()  # looks/zones/nodes changed in the config
        now = datetime.now()
        if self.show_type == DISABLED:
            self.scene = None
            self.next_animate = None
            self.scene_ends = None
            if not self.off_sent:
                await self.send_off()
                self.off_sent = True
            self.publish_scene()
            return
        if self.show_type not in self.config.show_types:
            self.log.error(f"show type {self.show_type!r} isn't in the config; using {DISABLED}")
            self.show_type = DISABLED
            return await self.start_scene()
        self.off_sent = False
        scene = self.build_scene()
        if scene is None:
            self.log.warning("no scene could be built, retrying in 10 s")
            self.scene_ends = now + timedelta(seconds=10)
            return
        self.scene = scene
        self.log.info(f"SCENE {scene.show_type_key}.{scene.key} ({scene.name}) seed {scene.seed} "
                      f"looks {scene.looks()} colours {scene.roles()}")
        self.scene_ends = now + timedelta(seconds=scene.duration * self.duration_scale)
        self.schedule_animate(now)
        if not self.dry_run:
            await self.nodes.ensure_catalogs()
            self.check_2d()
        await self.send(scene_start=True)
        self.publish_scene()

    def schedule_animate(self, now: datetime) -> None:
        s = self.scene
        if s is None or not s.animate_every:
            self.next_animate = None
            return
        nxt = now + timedelta(seconds=s.animate_every * self.duration_scale)
        self.next_animate = nxt if (self.scene_ends is None or nxt < self.scene_ends) else None

    async def enforce_wildness(self) -> None:
        """Wildness was lowered past the hard cut of what's playing: pick a new
        scene now, or (scene fine) re-pick just the too-busy menu looks. Half-weight
        band scenes and looks play out; raising the dial changes nothing. A scene
        forced with pick_show plays out as asked."""
        s = self.scene
        previous = self.wild_seen
        self.wild_seen = 100.0 if self.wildness is None else float(self.wildness)
        if self.wild_seen >= previous:
            return  # raised (or same): nothing to enforce
        if s is None or self.scene_forced or self.show_type == DISABLED:
            return
        cap = wildness_cap(self.config, self.wildness)
        if cap is None:
            return
        s.wildness = self.wildness
        s.ctx = s.ctx.at(wildness=self.wildness)
        if scene_wildness(self.config, self.show_type, s.key) > cap + 10:
            self.log.info(f"wildness {self.wildness:g}: scene {s.key} is past the cut, picking a new one")
            self.scene_ends = datetime.now()
            return
        zones = s.repick_wild_looks()
        if zones:
            self.log.info(f"wildness {self.wildness:g}: new looks for {zones}")
            await self.send(scene_start=False)
            self.publish_scene()

    async def animate(self) -> None:
        s = self.scene
        if s is None:
            return
        if s.wildness != self.wildness or s.drift != self.effective_drift():
            s.wildness = self.wildness
            s.drift = self.effective_drift()
            s.ctx = s.ctx.at(wildness=self.wildness, drift=s.drift)
        s.tick()
        self.schedule_animate(datetime.now())
        await self.send(scene_start=False)
        self.pub("status/next_animate_at", iso(self.next_animate))
        if self.config.mqtt.get("legacy_timers", True) and self.next_animate:
            self.pub("status/animate_timer", hms((self.next_animate - datetime.now()).total_seconds()))

    # ---- output ----------------------------------------------------------------
    async def send(self, scene_start: bool) -> None:
        pb = self.payload_builder()
        tb = 0 if (scene_start and self.config.setting("sync_timebase", True)) else None
        scene = self.scene

        def build(name: str) -> dict:
            node = self.config.nodes[name]
            return pb.node_payload(node, scene, scene_start=scene_start, tb=tb)

        floods = pb.flood_payloads(scene)
        if self.dry_run:
            for name in self.nodes.status:
                self.log.info(f"[dry-run] {name} <- {json.dumps(build(name))}")
            for name, p in floods.items():
                self.log.info(f"[dry-run] flood {name} <- {json.dumps(p)}")
            return
        await self.nodes.send(build, skip_unchanged=not scene_start)
        if scene_start or floods != self.last_floods:
            self.send_floods(floods)

    async def send_bri(self) -> None:
        """Brightness Scale moved: every node gets just its scaled master {"bri": N}
        at once (effects keep running, nodes stay in step); floods get their full
        payload as usual, a partial one can glitch them."""
        pb = self.payload_builder()
        scene = self.scene

        def build(name: str) -> dict:
            return pb.node_payload(self.config.nodes[name], scene, scene_start=False)

        floods = pb.flood_payloads(scene)
        if self.dry_run:
            for name in self.nodes.status:
                p = build(name)
                self.log.info(f"[dry-run] {name} <- {json.dumps({'bri': p['bri']} if 'bri' in p else p)}")
            for name, p in floods.items():
                self.log.info(f"[dry-run] flood {name} <- {json.dumps(p)}")
            return
        await self.nodes.send(build, wire=lambda p: {"bri": p["bri"]} if "bri" in p else p)
        self.send_floods(floods)

    def send_floods(self, floods: dict) -> None:
        self.last_floods = floods
        self._publish_floods({**floods, **{k: v for k, v in self.flood_held.items() if k in floods}})

    def _publish_floods(self, floods: dict) -> None:
        """Publish now, then flood_retry resends the same (BLE floods miss some)."""
        for name, p in floods.items():
            if self.mqtt is not None and name in self.config.floods:
                self.mqtt.publish(self.config.floods[name].topic, p)
        self.flood_resend = dict(floods)
        retry = self.config.setting("flood_retry") or {}
        self.flood_repeats = int(retry.get("count", 1))
        self.flood_next = time.monotonic() + float(retry.get("seconds", 1))

    # ---- calibration hooks (calibrate.py) ----------------------------------------
    def hold_flood(self, name: str, payload: dict) -> None:
        self.flood_held[name] = payload
        if self.dry_run:
            self.log.info(f"[dry-run] calibration flood {name} <- {json.dumps(payload)}")
            return
        self._publish_floods({name: payload})
        self.flood_resend = dict(self.flood_held)  # resend every held flood

    def release_flood(self, name: str | None) -> None:
        self.flood_held.pop(name, None)

    def restore_flood(self, name: str | None) -> None:
        """Release a held flood and put its scene state back now."""
        self.release_flood(name)
        p = self.last_floods.get(name)
        if p is not None and not self.dry_run:
            self._publish_floods({name: p})
            self.flood_resend = {**self.flood_held, name: p}

    def announce_review(self) -> None:
        from . import review
        if (self.mqtt is None or not review.enabled(self)
                or review.settings(self).get("discovery", True) in (False, "off")):
            return
        self.mqtt.announce_review()

    def announce_calibration(self) -> None:
        if (self.mqtt is None or not self.config.mqtt.get("discovery", True)
                or not (self.config.setting("calibration") or {}).get("discovery", True)):
            return
        self.cal.selections()
        self.announced_cal = self._cal_options()
        self.mqtt.announce_calibration(*self.announced_cal)

    def _cal_options(self) -> tuple:
        return (list(self.cal.groups()), self.cal.targets(), self.cal.nodes(), list(self.cal.colors()) + ["custom"])

    def announce_studio(self) -> None:
        if (self.mqtt is None or not self.config.mqtt.get("discovery", True)
                or (self.config.setting("studio") or {}).get("discovery", True) in (False, "off")):
            return
        self.studio.selections()
        opts = (self.studio.nodes(), self.studio.zones(), self.studio.look_options())
        self.mqtt.announce_studio(*opts)
        self.announced_studio = opts
        self.studio.publish()

    def check_2d(self) -> None:
        """The 2D tag assert, once per matrix node after its catalog arrives."""
        cats = self.nodes.catalogs()
        new = [n for n in cats if n not in self.checked_2d]
        if not new:
            return
        self.checked_2d.update(new)
        for msg in check_2d_looks(self.config, cats, new):
            self.warn(f"2d:{msg}", msg)

    async def resend_node(self, name: str | None) -> None:
        if name and not self.dry_run:
            await self.nodes.resend(name)

    def resume_after_calibration(self) -> None:
        """Fresh scene on the next loop pass (it re-sends every node and flood)."""
        self.scene_ends = datetime.now()
        self.off_sent = False

    async def send_off(self) -> None:
        nodes, floods = self.payload_builder().off_payloads()
        self.log.info("show type disabled: sending on:false once and releasing the nodes")
        if self.dry_run:
            self.log.info(f"[dry-run] all nodes <- {{\"on\": false}}; floods <- brightness 0")
            return
        await self.nodes.send(lambda n: nodes[n])
        for name in self.nodes.status:
            self.nodes.status[name].pending = False  # don't keep retrying an off
        self.send_floods(floods)

    # ---- loop ------------------------------------------------------------------
    async def step(self) -> None:
        """One pass of the main loop (about once a second)."""
        # Everything queued since the last pass is handled together, so a burst
        # (an HA colour picker being dragged) collapses to its latest value.
        while not self.queue.empty():
            topic, payload = self.queue.get_nowait()
            try:
                for job in self.handle(topic, payload) or ():
                    await job
            except Exception:  # noqa: BLE001 - one bad message must not stop the show
                self.log.exception(f"error handling {topic}")
        self.publish_errors()
        await self.cal.flush()
        await self.studio.flush()
        now = datetime.now()
        if self.wild_due is not None and time.monotonic() >= self.wild_due:
            self.wild_due = None
            if not self.cal.active and not self.studio.active:
                await self.enforce_wildness()
        if self.bri_due is not None and time.monotonic() >= self.bri_due:
            self.bri_due = None
            if self.studio.active:
                await self.studio.bri_changed()
            elif self.scene is not None and not self.cal.active:
                await self.send_bri()
        if self.cal.active:
            await self.cal.tick()  # scene and animate timers are paused
        elif self.studio.active:
            await self.studio.tick()  # paused too: Studio holds the scene
        elif self.scene_ends is None and self.show_type != DISABLED:
            await self.start_scene()
        elif self.scene_ends is not None and self.scene_ends <= now:
            await self.start_scene()
        elif self.show_type == DISABLED and not self.off_sent:
            await self.start_scene()
        elif self.next_animate is not None and self.next_animate <= now:
            await self.animate()
        if not self.dry_run:
            await self.nodes.retry_due()
        if self.flood_next is not None and time.monotonic() >= self.flood_next:
            if self.flood_repeats > 0 and self.flood_resend:
                self.flood_repeats -= 1
                for name, p in self.flood_resend.items():
                    if self.mqtt is not None and name in self.config.floods:
                        self.mqtt.publish(self.config.floods[name].topic, p)
                retry = self.config.setting("flood_retry") or {}
                self.flood_next = time.monotonic() + float(retry.get("seconds", 1))
            else:
                self.flood_next = None

    async def run(self, mqtt_settings: dict | None, tick: float = 1.0) -> None:
        loop = asyncio.get_running_loop()
        if mqtt_settings is not None:
            from .mqtt import DirectorMqtt

            base = str(self.config.mqtt.get("base_topic", "wled_director"))
            mqtt_settings = {**mqtt_settings, "client_id": self.config.mqtt.get("client_id")}
            self.mqtt = DirectorMqtt(mqtt_settings, base, self.queue, loop, WLDLogger.get("mqtt"),
                                     publish=not self.dry_run)
            self.mqtt.extra_topics = ["calibrate/#", "studio/#"] + sorted({f.state_topic for f in self.config.floods.values()})
            self.mqtt.start()
            # Give the retained show_type/wildness a moment to arrive before the first scene.
            await asyncio.sleep(2.0)
        await self.studio.start_link_server()
        try:
            while True:
                await self.step()
                self.watchdog()
                await asyncio.sleep(tick)
        finally:
            await self.studio._stop_ws()
            if self.mqtt is not None:
                self.mqtt.stop()
            await self.nodes.close()
