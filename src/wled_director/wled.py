"""Async WLED clients: one shared httpx.AsyncClient, every node sent at
once, latest state wins, quiet backoff for nodes that don't answer.

  - Node `disabled: true` in nodes.yaml: never contacted at all.
  - Enabled but not answering: ONE warning, then a few quick retries
    (settings.wled_retry), then quiet retries with backoff 30 s, 1 m, 2 m ...
    up to 10 m, and one "back online" line when it answers again.
  - Each node's effect/palette catalog is fetched once (and again after it
    comes back online), so effect names resolve per node.
  - Every POST asks for the new state back (v: true) and checks that the
    segments took the effects that were sent.
"""
from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, field
from typing import Any, Callable

import httpx

from .catalog import Catalog
from .config import Config, Node

BACKOFF = (30, 60, 120, 240, 600)


@dataclass
class NodeStatus:
    name: str
    online: bool | None = None  # None = never tried
    catalog: Catalog | None = None
    failures: int = 0
    quick_retries_left: int = 0
    next_try: float = 0.0
    pending: bool = False  # the latest state hasn't been delivered yet
    last_sent: dict | None = None
    last_error: str = ""
    warned_verify: set = field(default_factory=set)


class WledNodes:
    def __init__(self, config: Config, log: logging.Logger | None = None,
                 client: httpx.AsyncClient | None = None):
        self.log = log or logging.getLogger("wled")
        self.config = config
        self.timeout = float(config.setting("http_timeout", 3))
        self.client = client or httpx.AsyncClient(timeout=self.timeout)
        self._own_client = client is None
        self.status: dict[str, NodeStatus] = {}
        self._build: Callable[[str], dict] | None = None
        # payloads that win over the scene (calibration holds its reference node)
        self.held: dict[str, dict] = {}
        # nodes left alone entirely (Studio's reference node, edited in its own UI)
        self.skip: set[str] = set()
        self.set_config(config)

    def set_config(self, config: Config) -> None:
        self.config = config
        retry = config.setting("wled_retry") or {}
        self.quick_count = int(retry.get("count", 5))
        self.quick_seconds = float(retry.get("seconds", 10))
        for n in config.enabled_nodes():
            self.status.setdefault(n.name, NodeStatus(n.name))
        for name in list(self.status):
            if name not in config.nodes or config.nodes[name].disabled:
                del self.status[name]

    async def close(self) -> None:
        if self._own_client:
            await self.client.aclose()

    def catalogs(self) -> dict[str, Catalog]:
        return {k: s.catalog for k, s in self.status.items() if s.catalog is not None}

    # ---- catalog -----------------------------------------------------------
    async def _get(self, node: Node, path: str) -> Any:
        r = await self.client.get(f"{node.host}{path}")
        r.raise_for_status()
        return r.json()

    async def fetch_catalog(self, node: Node) -> Catalog | None:
        try:
            effects, palettes, info, state = await asyncio.gather(
                self._get(node, "/json/effects"),
                self._get(node, "/json/palettes"),
                self._get(node, "/json/info"),
                self._get(node, "/json/state"),
            )
        except (httpx.HTTPError, ValueError) as e:
            self._failed(node.name, node.host, f"catalog: {e!r}")
            return None
        fxdata = None
        try:
            fxdata = await self._get(node, "/json/fxdata")
        except (httpx.HTTPError, ValueError):
            pass  # older WLED: no fxdata, so no 2D flags
        cat = Catalog.from_json(effects, palettes, info, fxdata, state)
        st = self.status[node.name]
        st.catalog = cat
        self._succeeded(node.name)
        if node.matrix and cat.matrix and (int(node.matrix.get("width", 0)), int(node.matrix.get("height", 0))) != cat.matrix:
            self.log.warning(
                f"{node.name}: nodes.yaml says the matrix is {node.matrix.get('width')}x{node.matrix.get('height')}, "
                f"the node reports {cat.matrix[0]}x{cat.matrix[1]}"
            )
        self.log.info(f"{node.name}: WLED {cat.version}, {len(cat.effects)} effects, {len(cat.palettes)} palettes")
        return cat

    async def ensure_catalogs(self) -> None:
        """Fetch catalogs for reachable nodes that don't have one yet."""
        now = time.monotonic()
        todo = [
            self.config.nodes[n] for n, st in self.status.items()
            if st.catalog is None and st.next_try <= now
        ]
        if todo:
            await asyncio.gather(*(self.fetch_catalog(n) for n in todo))

    # ---- held nodes (calibration) -------------------------------------------
    def _payload(self, name: str, build: Callable[[str], dict]) -> dict:
        return self.held[name] if name in self.held else build(name)

    async def hold(self, name: str, payload: dict) -> bool:
        """Send `payload` to one node and keep it there: scene sends and
        retries use it instead of the scene until release()."""
        if name not in self.status:
            return False
        self.held[name] = payload
        st = self.status[name]
        st.last_sent = payload
        st.pending = True
        if st.online is False and st.next_try > time.monotonic():
            return False
        ok = await self.post(name, payload)
        if ok:
            st.pending = False
        return ok

    def release(self, name: str) -> None:
        self.held.pop(name, None)

    async def resend(self, name: str) -> None:
        """Send one node the latest scene payload again (after a release)."""
        if self._build is not None and name in self.status:
            await self.send(self._build, only=[name])

    async def read_state(self, name: str) -> dict | None:
        node = self.config.nodes.get(name)
        if node is None:
            return None
        try:
            got = await self._get(node, "/json/state")
        except (httpx.HTTPError, ValueError) as e:
            self.log.warning(f"{name} ({node.host}): couldn't read state: {e!r}")
            return None
        return got if isinstance(got, dict) else None

    # ---- state -------------------------------------------------------------
    def _failed(self, name: str, host: str, err: str) -> None:
        st = self.status[name]
        st.last_error = err
        st.failures += 1
        if st.online is not False:
            self.log.warning(f"{name} ({host}): not answering ({err}); retrying quietly")
            st.quick_retries_left = self.quick_count
        st.online = False
        if st.quick_retries_left > 0:
            st.quick_retries_left -= 1
            st.next_try = time.monotonic() + self.quick_seconds
        else:
            step = min(max(st.failures - self.quick_count - 1, 0), len(BACKOFF) - 1)
            st.next_try = time.monotonic() + BACKOFF[step]
        self.log.debug(f"{name} ({host}): failure {st.failures}: {err}")

    def _succeeded(self, name: str) -> None:
        st = self.status[name]
        if st.online is False:
            self.log.info(f"{name}: back online")
        st.online = True
        st.failures = 0
        st.next_try = 0.0

    def _verify(self, name: str, sent: dict, got: Any) -> None:
        if not isinstance(got, dict):
            return
        segs = {s.get("id"): s for s in got.get("seg") or [] if isinstance(s, dict)}
        sent_segs = sent.get("seg") or []
        for s in ([sent_segs] if isinstance(sent_segs, dict) else sent_segs):
            if not isinstance(s, dict) or "fx" not in s or "id" not in s:
                continue
            g = segs.get(s.get("id"))
            if g is not None and "fx" in g and g["fx"] != s["fx"]:
                key = (s.get("id"), s["fx"])
                st = self.status[name]
                if key not in st.warned_verify:
                    st.warned_verify.add(key)
                    self.log.warning(f"{name}: segment {s.get('id')} reports effect {g['fx']}, sent {s['fx']}")

    async def post(self, name: str, payload: dict) -> bool:
        node = self.config.nodes[name]
        body = dict(payload)
        body["v"] = True
        try:
            r = await self.client.post(f"{node.host}/json/state", json=body)
            r.raise_for_status()
            got = r.json() if r.content else None
        except (httpx.HTTPError, ValueError) as e:
            self._failed(name, node.host, repr(e))
            return False
        self._succeeded(name)
        self._verify(name, payload, got)
        return True

    async def send(self, build: Callable[[str], dict], only: list[str] | None = None,
                   skip_unchanged: bool = False,
                   wire: Callable[[dict], dict] | None = None) -> dict[str, bool]:
        """Build and send every node's payload at once. `build(name)` is kept
        so retries later rebuild from the latest scene (latest state wins).
        `wire` trims what goes over the wire now (e.g. just {"bri": N}); the full
        payload is still what's remembered and what any retry sends."""
        self._build = build
        names = only if only is not None else list(self.status)
        now = time.monotonic()
        jobs = {}
        for name in names:
            st = self.status.get(name)
            if st is None or name in self.skip:
                continue
            payload = self._payload(name, build)
            if skip_unchanged and st.last_sent == payload and not st.pending:
                continue
            st.last_sent = payload
            st.pending = True
            if st.online is False and st.next_try > now:
                continue  # backing off: the retry loop will deliver it
            jobs[name] = self.post(name, wire(payload) if (wire and name not in self.held) else payload)
        results = dict(zip(jobs, await asyncio.gather(*jobs.values()))) if jobs else {}
        for name, ok in results.items():
            if ok:
                self.status[name].pending = False
        return results

    async def retry_due(self) -> None:
        if self._build is None:
            return
        now = time.monotonic()
        due = [n for n, st in self.status.items() if st.pending and st.next_try <= now and n not in self.skip]
        if not due:
            return
        # a node that comes back without a catalog gets one first, so the
        # payload is built with its own effect ids
        need = [self.config.nodes[n] for n in due if self.status[n].catalog is None]
        if need:
            await asyncio.gather(*(self.fetch_catalog(n) for n in need))
            due = [n for n in due if self.status[n].catalog is not None]
        jobs = {}
        for name in due:
            payload = self._payload(name, self._build)
            self.status[name].last_sent = payload
            jobs[name] = self.post(name, payload)
        results = dict(zip(jobs, await asyncio.gather(*jobs.values())))
        for name, ok in results.items():
            if ok:
                self.status[name].pending = False
