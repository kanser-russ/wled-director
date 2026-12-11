"""MQTT for the 2.0 director: paho's network thread feeds an asyncio queue.

Inputs (base topic, default wled_director/):
  show_type, pick_show, animate, duration_scale (OLD show_duration), wildness, drift, bri_scale, pull_config,
  calibrate/# (flood calibration, calibrate.py), studio/# (Studio mode, studio.py) and each flood's .../state (ESPHome)
Outputs (retained) under status/. See config/_config.yaml for the list.
"""
from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

from paho.mqtt import client as mqtt_client

from . import __version__

ORIGIN = {"name": "wled-director", "sw_version": __version__,
          "support_url": "https://github.com/kanser-russ/wled-director"}

INPUTS = ("show_type", "pick_show", "animate", "duration_scale", "show_duration", "wildness", "drift", "bri_scale", "pull_config", "mark_review", "hold_scene")


class DirectorMqtt:
    def __init__(self, settings: dict, base_topic: str, queue: asyncio.Queue,
                 loop: asyncio.AbstractEventLoop, log: logging.Logger | None = None,
                 publish: bool = True):
        self.log = log or logging.getLogger("mqtt")
        self.base = base_topic.rstrip("/")
        self.queue = queue
        self.loop = loop
        self.publish_enabled = publish
        # A different client id from the old engine ("wled_director"), so both can be
        # connected at once (the broker drops the older of two clients with the same id).
        client_id = str(settings.get("client_id") or "wled_director_v2")
        if not publish:
            client_id += "_dryrun"
        client = mqtt_client.Client(mqtt_client.CallbackAPIVersion.VERSION2, client_id=client_id)
        if settings.get("username"):
            client.username_pw_set(settings["username"], settings.get("password"))
        if publish:
            client.will_set(f"{self.base}/status/online", "offline", retain=True)
        client.on_connect = self._on_connect
        client.on_disconnect = self._on_disconnect
        client.on_message = self._on_message
        client.reconnect_delay_set(min_delay=1, max_delay=60)
        self.client = client
        self.settings = settings
        self.extra_topics: list[str] = []  # more base-relative topics to subscribe to

    def start(self) -> None:
        self.client.connect_async(self.settings["host"], int(self.settings.get("port", 1883)))
        self.client.loop_start()

    def stop(self) -> None:
        if self.publish_enabled:
            try:
                self.client.publish(f"{self.base}/status/online", "offline", retain=True).wait_for_publish(2)
            except Exception:  # noqa: BLE001 - best effort on shutdown
                pass
        self.client.loop_stop()
        self.client.disconnect()

    # paho thread -------------------------------------------------------------
    def _on_connect(self, client, userdata, flags, reason_code, properties=None) -> None:
        if reason_code.is_failure:
            self.log.error(f"MQTT connect failed: {reason_code}")
            return
        self.log.info("connected to MQTT broker")
        # Subscriptions are lost on reconnect (clean session), so redo them.
        client.subscribe([(f"{self.base}/{t}", 1) for t in (*INPUTS, *self.extra_topics)])
        if self.publish_enabled:
            client.publish(f"{self.base}/status/online", "online", retain=True)
        self.loop.call_soon_threadsafe(self.queue.put_nowait, ("connected", ""))

    def _on_disconnect(self, client, userdata, flags, reason_code, properties=None) -> None:
        if reason_code != 0:
            self.log.warning(f"MQTT disconnected ({reason_code}), reconnecting...")

    def _on_message(self, client, userdata, message) -> None:
        topic = message.topic[len(self.base) + 1:]
        try:
            payload = message.payload.decode().strip()
        except UnicodeDecodeError:
            payload = ""
        self.loop.call_soon_threadsafe(self.queue.put_nowait, (topic, payload))

    # outputs ---------------------------------------------------------------
    def publish(self, topic: str, data: Any, retain: bool = True, absolute: bool = False) -> None:
        if not self.publish_enabled:
            return
        if data is None:
            payload = ""
        elif isinstance(data, (str, int, float)):
            payload = str(data)
        else:
            payload = json.dumps(data)
        self.client.publish(topic if absolute else f"{self.base}/{topic}", payload, retain=retain)

    # Home Assistant discovery ------------------------------------------------
    # Every entity sits on one "WLED Director" device. unique_ids are
    # wled_director_<key> and must never change (HA keys its registry on them;
    # Russ's old hand-written YAML sensors used the same ids for show_type and
    # show_name, so discovery took those entries over).
    def _device(self) -> dict:
        return {"identifiers": ["wled_director"], "name": "WLED Director",
                "manufacturer": "wled-director", "sw_version": __version__}

    def discover(self, component: str, key: str, cfg: dict, available: bool = True) -> None:
        """Publish (retained) one HA discovery config. cfg=None removes the entity."""
        topic = f"homeassistant/{component}/wled_director/{key}/config"
        if cfg is None:
            self.publish(topic, "", absolute=True)
            return
        full = {
            "unique_id": f"wled_director_{key}",
            "default_entity_id": f"{component}.wled_director_{key}",
            "device": self._device(),
            "origin": ORIGIN,
        }
        if available:
            full["availability_topic"] = f"{self.base}/status/online"
        full.update(cfg)
        self.publish(topic, full, absolute=True)

    def announce(self, show_types: list[str]) -> None:
        """Discovery for the status topics and the HA controls (inputs)."""
        b = self.base
        stamp = {"device_class": "timestamp", "value_template": "{{ value if value else 'None' }}"}
        self.discover("sensor", "show_type", {"name": "Show type", "icon": "mdi:string-lights",
                                              "state_topic": f"{b}/status/show_type"})
        self.discover("sensor", "show_name", {"name": "Scene", "icon": "mdi:palette",
                                              "state_topic": f"{b}/status/show_name",
                                              "json_attributes_topic": f"{b}/status/show"})
        self.discover("sensor", "scene_ends_at", {"name": "Scene ends", "state_topic": f"{b}/status/scene_ends_at", **stamp})
        self.discover("sensor", "next_animate_at", {"name": "Next animate",
                                                    "state_topic": f"{b}/status/next_animate_at", **stamp})
        # Wildness used to be a read-only sensor; it is a number (slider) now.
        self.discover("sensor", "wildness", None)
        self.discover("sensor", "last_error", {
            "name": "Last error", "icon": "mdi:alert-circle-outline",
            "state_topic": f"{b}/status/last_error", "json_attributes_topic": f"{b}/status/last_error_info",
            "value_template": "{{ value if value else 'None' }}", "entity_category": "diagnostic",
        })
        self.discover("binary_sensor", "online", {
            "name": "Director online", "device_class": "connectivity", "entity_category": "diagnostic",
            "state_topic": f"{b}/status/online", "payload_on": "online", "payload_off": "offline",
        }, available=False)
        # Controls. Selects and numbers publish retained (like a retained input
        # from an HA automation) so the director gets them back at startup;
        # buttons are never retained, so a restart doesn't press them.
        self.discover("select", "show_type", {
            "name": "Show type", "icon": "mdi:string-lights", "options": list(show_types),
            "command_topic": f"{b}/show_type", "state_topic": f"{b}/status/show_type",
            "retain": True, "qos": 1,
        })
        self.discover("number", "wildness", {
            "name": "Wildness", "icon": "mdi:weather-windy", "min": 0, "max": 100, "step": 1,
            "mode": "slider", "command_topic": f"{b}/wildness", "state_topic": f"{b}/status/wildness",
            "value_template": "{{ value if value else 'None' }}", "retain": True, "qos": 1,
        })
        self.discover("number", "drift", {
            "name": "Drift", "icon": "mdi:shuffle-variant", "min": 0, "max": 100, "step": 1,
            "mode": "slider", "command_topic": f"{b}/drift", "state_topic": f"{b}/status/drift",
            "value_template": "{{ value if value else 'None' }}", "retain": True, "qos": 1,
        })
        self.discover("number", "bri_scale", {
            "name": "Brightness Scale", "icon": "mdi:brightness-percent", "min": 0, "max": 100, "step": 1,
            "unit_of_measurement": "%", "mode": "slider",
            "command_topic": f"{b}/bri_scale", "state_topic": f"{b}/status/bri_scale",
            "retain": True, "qos": 1,
        })
        self.discover("number", "duration_scale", {
            "name": "Duration scale", "icon": "mdi:timer-cog-outline", "min": 5, "max": 400, "step": 5,
            "unit_of_measurement": "%", "mode": "box",
            "command_topic": f"{b}/duration_scale", "state_topic": f"{b}/status/duration_scale",
            "retain": True, "qos": 1,
        })
        for key, name, icon in (("pick_show", "Next scene", "mdi:skip-next"),
                                ("animate", "Animate now", "mdi:animation-play"),
                                ("pull_config", "Reload config", "mdi:reload")):
            self.discover("button", key, {"name": name, "icon": icon, "command_topic": f"{b}/{key}",
                                          "retain": False, "qos": 1})

    def announce_hold(self, options: list[str]) -> None:
        """Hold Scene select: --Auto--, then every scene of the current show type. Not
        retained, so a restart always comes back as Auto (no test mode left on)."""
        b = self.base
        self.discover("select", "hold_scene", {
            "name": "Hold Scene", "icon": "mdi:pin", "options": list(options),
            "command_topic": f"{b}/hold_scene", "state_topic": f"{b}/status/hold_scene",
            "retain": False, "qos": 1,
        })

    def announce_review(self) -> None:
        """Mark for Review button + a sensor with the time of the last mark."""
        b = self.base
        self.discover("button", "mark_review", {"name": "Mark for Review", "icon": "mdi:flag-plus",
                                                "command_topic": f"{b}/mark_review", "retain": False, "qos": 1})
        self.discover("sensor", "review_marked", {"name": "Last Review Mark", "icon": "mdi:flag-checkered",
                                                  "state_topic": f"{b}/status/review_marked",
                                                  "entity_category": "diagnostic"})

    def announce_calibration(self, groups: list[str], floods: list[str], nodes: list[str], colors: list[str]) -> None:
        """Home Assistant discovery for flood calibration mode (calibrate.py).
        Config-category entities on the WLED Director device."""
        b = self.base

        def ent(component: str, key: str, cfg: dict) -> None:
            self.discover(component, key, {"entity_category": "config", **cfg})

        ent("switch", "calibrate", {"name": "Calibrate floods", "icon": "mdi:tune-variant",
                                    "command_topic": f"{b}/calibrate/set", "state_topic": f"{b}/status/calibrate"})
        ent("select", "calibrate_lut", {"name": "Calibration LUT group", "icon": "mdi:table-cog",
                                        "options": groups or ["none"], "command_topic": f"{b}/calibrate/lut",
                                        "state_topic": f"{b}/status/calibrate_lut"})
        # options = the selected group's floods; re-announced when the group changes
        ent("select", "calibrate_flood", {"name": "Calibration reference flood", "icon": "mdi:spotlight-beam",
                                          "options": floods or ["none"], "command_topic": f"{b}/calibrate/flood",
                                          "state_topic": f"{b}/status/calibrate_flood"})
        ent("select", "calibrate_node", {"name": "Calibration reference WLED", "icon": "mdi:led-strip-variant",
                                         "options": nodes or ["none"], "command_topic": f"{b}/calibrate/node",
                                         "state_topic": f"{b}/status/calibrate_node"})
        ent("select", "calibrate_color", {"name": "Calibration test colour", "icon": "mdi:palette",
                                          "options": colors, "command_topic": f"{b}/calibrate/color",
                                          "state_topic": f"{b}/status/calibrate_color"})
        for key, name in (("pixel_light", "Calibration pixel"), ("flood_light", "Calibration flood light")):
            # the flood light also has a colour temperature slider (Kelvin): it tints the
            # colour so a white balance difference is one slider, not a wheel
            modes = ["rgb", "color_temp"] if key == "flood_light" else ["rgb"]
            temp = {"color_temp_kelvin": True, "min_kelvin": 2000, "max_kelvin": 9000} if key == "flood_light" else {}
            ent("light", f"calibrate_{key}", {"name": name, "schema": "json", "brightness": True,
                                              "supported_color_modes": modes, **temp,
                                              "command_topic": f"{b}/calibrate/{key}",
                                              "state_topic": f"{b}/status/calibrate_{key}"})
        for key, name, icon in (("next", "Next test colour", "mdi:skip-next"),
                                ("next_pair", "Next LUT pair", "mdi:skip-next-circle"),
                                ("capture", "Capture LUT pair", "mdi:camera-iris"),
                                ("delete", "Delete nearest LUT pair", "mdi:delete")):
            ent("button", f"calibrate_{key}", {"name": name, "icon": icon, "command_topic": f"{b}/calibrate/{key}"})
        ent("sensor", "flood_lut", {"name": "Flood LUT pairs", "icon": "mdi:table",
                                    "state_topic": f"{b}/status/flood_lut",
                                    "json_attributes_topic": f"{b}/status/flood_lut_info",
                                    "entity_category": "diagnostic"})

    def announce_studio(self, nodes: list[str], zones: list[str], looks: list[str]) -> None:
        """Home Assistant discovery for Studio mode (studio.py). Ordinary
        controls (no entity_category), in the order the Studio card uses them."""
        b = self.base

        def cmd(sub: str) -> str:
            return f"{b}/studio/{sub}"

        def state(sub: str) -> str:
            return f"{b}/status/studio_{sub}" if sub else f"{b}/status/studio"

        self.discover("switch", "studio", {"name": "Studio", "icon": "mdi:palette-swatch-variant",
                                           "command_topic": cmd("set"), "state_topic": state("")})
        self.discover("select", "studio_reference", {"name": "Studio reference WLED", "icon": "mdi:led-strip-variant",
                                                     "options": ["Disabled"] + nodes, "command_topic": cmd("reference"),
                                                     "state_topic": state("reference")})
        self.discover("sensor", "studio_reference_url", {"name": "Studio reference URL", "icon": "mdi:web",
                                                         "state_topic": state("reference_url")})
        self.discover("switch", "studio_ref_scale", {"name": "Studio scale reference brightness",
                                                     "icon": "mdi:brightness-percent",
                                                     "command_topic": cmd("ref_scale"), "state_topic": state("ref_scale")})
        self.discover("text", "studio_name", {"name": "Studio name", "icon": "mdi:rename", "max": 60,
                                              "command_topic": cmd("name"), "state_topic": state("name")})
        self.discover("select", "studio_ref_look", {"name": "Studio reference look", "icon": "mdi:palette-outline",
                                                    "options": [x for x in looks if x.startswith("studio.")]
                                                    or ["none"], "command_topic": cmd("ref_look"),
                                                    "state_topic": state("ref_look")})
        self.discover("select", "studio_zone", {"name": "Studio zone", "icon": "mdi:texture-box",
                                                "options": zones or ["none"], "command_topic": cmd("zone"),
                                                "state_topic": state("zone")})
        self.discover("sensor", "studio_zone_kind", {"name": "Studio zone kind", "icon": "mdi:shape",
                                                     "state_topic": state("zone_kind")})
        self.discover("switch", "studio_mirror", None)  # retired: Mirror Reference is a Look option now
        self.discover("select", "studio_look", {"name": "Studio look", "icon": "mdi:palette",
                                                "options": looks, "command_topic": cmd("look"),
                                                "state_topic": state("look")})
        self.discover("select", "studio_colors", None)  # retired (Russ: too clunky)
        self.discover("sensor", "studio_look_info", {"name": "Studio look info", "icon": "mdi:text-box-outline",
                                                     "state_topic": state("look_info"),
                                                     "json_attributes_topic": state("look_attrs")})
        self.discover("light", "studio_flood", {"name": "Studio flood color", "schema": "json", "brightness": True,
                                                "supported_color_modes": ["rgb"], "command_topic": cmd("flood_light"),
                                                "state_topic": state("flood_light")})
        self.discover("select", "studio_flood_slot", {"name": "Studio flood color slot", "icon": "mdi:numeric",
                                                      "options": ["Primary", "Secondary", "Tertiary"],
                                                      "command_topic": cmd("flood_slot"),
                                                      "state_topic": state("flood_slot")})
        self.discover("sensor", "studio_mirroring", {"name": "Studio mirroring", "icon": "mdi:mirror-variant",
                                                     "state_topic": state("mirroring"),
                                                     "json_attributes_topic": state("info")})
        self.discover("sensor", "studio_status", {"name": "Studio status", "icon": "mdi:information-outline",
                                                  "state_topic": state("status")})
        for key, name, icon in (("next_look", "Next look", "mdi:skip-next"),
                                ("next_ref_look", "Next reference look", "mdi:skip-next-outline"),
                                ("capture_look", "Capture look", "mdi:camera"),
                                ("capture_colors", "Capture colors", "mdi:eyedropper"),
                                ("clear", "Clear all", "mdi:restore"),
                                ("save_scene", "Save as scene", "mdi:content-save"),
                                ("delete", "Delete named capture", "mdi:delete")):
            self.discover("button", f"studio_{key}", {"name": name, "icon": icon, "command_topic": cmd(key),
                                                      "retain": False, "qos": 1})
