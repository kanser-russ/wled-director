"""MQTT for the 2.0 director: paho's network thread feeds an asyncio queue.

Inputs (base topic, default wled_director/):
  show_type, pick_show, animate, duration_scale (OLD show_duration), wildness, pull_config
Outputs (retained) under status/. See config/_config.yaml for the list.
"""
from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

from paho.mqtt import client as mqtt_client

INPUTS = ("show_type", "pick_show", "animate", "duration_scale", "show_duration", "wildness", "pull_config")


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
        client.subscribe([(f"{self.base}/{t}", 1) for t in INPUTS])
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

    def announce(self) -> None:
        """Home Assistant MQTT discovery for the status topics."""
        device = {"identifiers": ["wled_director"], "name": "WLED Director", "manufacturer": "wled-director"}
        avail = {"availability_topic": f"{self.base}/status/online"}
        sensors = {
            "show_type": {"name": "Show type", "icon": "mdi:string-lights"},
            "show_name": {"name": "Scene", "icon": "mdi:palette"},
            "scene_ends_at": {"name": "Scene ends", "device_class": "timestamp",
                              "value_template": "{{ value if value else 'None' }}"},
            "next_animate_at": {"name": "Next animate", "device_class": "timestamp",
                                "value_template": "{{ value if value else 'None' }}"},
            "wildness": {"name": "Wildness", "icon": "mdi:weather-windy",
                         "value_template": "{{ value if value else 'None' }}"},
        }
        for key, extra in sensors.items():
            cfg = {
                "unique_id": f"wled_director_{key}",
                "object_id": f"wled_director_{key}",
                "state_topic": f"{self.base}/status/{key}",
                "device": device,
                **avail,
                **extra,
            }
            if key == "show_name":
                cfg["json_attributes_topic"] = f"{self.base}/status/show"
            self.publish(f"homeassistant/sensor/wled_director/{key}/config", cfg, absolute=True)
