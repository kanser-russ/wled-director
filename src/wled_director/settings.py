"""Site-specific settings and credentials, read from config/secrets.yaml.

secrets.yaml is git-ignored. Copy config/secrets.example.yaml to
config/secrets.yaml and fill it in. The path is relative to the working
directory (like the rest of config/). Set WLD_SECRETS to use another path.
"""
import os
from pathlib import Path

import yaml

# Exit code for "bad configuration" (sysexits.h EX_CONFIG). The systemd unit
# lists it in RestartPreventExitStatus so a missing/broken secrets file does
# not cause an endless restart loop.
EX_CONFIG = 78

DEFAULT_PATH = Path("config") / "secrets.yaml"


class SettingsError(Exception):
    pass


_cache: dict | None = None


def path() -> Path:
    return Path(os.environ.get("WLD_SECRETS", DEFAULT_PATH))


def load() -> dict:
    global _cache
    if _cache is None:
        p = path()
        if not p.is_file():
            raise SettingsError(
                f"{p} not found. Copy config/secrets.example.yaml to "
                "config/secrets.yaml and fill it in."
            )
        try:
            with open(p) as f:
                data = yaml.safe_load(f) or {}
        except yaml.YAMLError as e:
            raise SettingsError(f"{p} is not valid YAML: {e}") from e
        if not isinstance(data, dict):
            raise SettingsError(f"{p} must be a mapping at the top level")
        _cache = data
    return _cache


def mqtt() -> dict:
    """Broker connection settings: host, port, username, password."""
    cfg = load().get("mqtt") or {}
    if not cfg.get("host"):
        raise SettingsError(f"mqtt.host is missing from {path()}")
    return {
        "host": str(cfg["host"]),
        "port": int(cfg.get("port", 1883)),
        "username": cfg.get("username"),
        "password": cfg.get("password"),
    }


def syslog_address() -> tuple[str, int] | None:
    """(host, port) for the remote syslog server, or None if not configured.

    Never raises: logging has to keep working even when secrets.yaml is broken,
    so the error that explains why can still be reported.
    """
    try:
        value = (load().get("logging") or {}).get("syslog_host")
    except SettingsError:
        return None
    if not value:
        return None
    host, _, port = str(value).rpartition(":")
    if not host:  # no port given
        return str(value), 514
    return host, int(port)
