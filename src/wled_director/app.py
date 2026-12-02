"""Entry point: `wled-director` (or `python -m wled_director`).

Runs the director loop until stopped. Designed to run under systemd
(see deploy/wled-director.service) but works the same from a terminal.

Exit codes:
  0   clean stop (SIGTERM / Ctrl-C), systemd does not restart
  1   crashed on an unhandled exception, systemd restarts it
  78  bad configuration (secrets.yaml missing or invalid), systemd does not restart
"""
import argparse
import os
import signal
import sys
import time

from . import __version__, sdnotify, settings
from .logger import WLDLogger

TICK_SECONDS = 1.0

log = WLDLogger.get("app")


def _parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="wled-director", description=__doc__.splitlines()[0])
    parser.add_argument(
        "-C", "--workdir",
        help="directory that contains config/ (default: current directory)",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    return parser.parse_args(argv)


def _on_sigterm(signum, frame) -> None:
    # Turn SIGTERM (systemctl stop) into a normal interpreter exit, so atexit
    # handlers run and the MQTT client is shut down cleanly.
    log.info("SIGTERM received, exiting")
    sdnotify.stopping()
    raise SystemExit(0)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    if args.workdir:
        os.chdir(args.workdir)

    WLDLogger.install_exception_hooks()
    signal.signal(signal.SIGTERM, _on_sigterm)

    try:
        settings.load()
    except settings.SettingsError as e:
        log.critical(str(e))
        return settings.EX_CONFIG

    if not os.path.isfile("config/_config.yaml"):
        log.critical(f"config/_config.yaml not found in {os.getcwd()} (use --workdir)")
        return settings.EX_CONFIG

    log.info(f"wled-director {__version__} starting in {os.getcwd()}")

    from .director import WDirector  # imported late so config errors above are reported first

    director = WDirector()
    sdnotify.ready()

    while True:
        director.Update()
        sdnotify.watchdog()
        time.sleep(TICK_SECONDS)


def run(argv: list[str] | None = None) -> int:
    """Console-script entry point: main() plus last-resort crash reporting."""
    try:
        return main(argv)
    except KeyboardInterrupt:
        log.info("interrupted, exiting")
        return 0
    except SystemExit:
        raise
    except BaseException:
        # Goes to stdout/journal and to the syslog server, then exit non-zero
        # so systemd restarts us.
        log.critical("unhandled exception, exiting", exc_info=True)
        return 1


if __name__ == "__main__":
    sys.exit(run())
