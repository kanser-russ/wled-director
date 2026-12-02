"""Entry point: `wled-director` (or `python -m wled_director`).

  wled-director                     run the 2.0 director (what the service runs)
  wled-director --dry-run           run it, but only log what it would send (no lights,
                                    reads MQTT inputs but publishes nothing)
  wled-director --legacy            run the old engine with config/legacy/
  wled-director dry-run [options]   build one scene and print what each node would get
  wled-director check               build every scene once and list config problems

Designed to run under systemd (see deploy/wled-director.service) but works
the same from a terminal.

Exit codes:
  0   clean stop (SIGTERM / Ctrl-C), systemd does not restart
  1   crashed on an unhandled exception, systemd restarts it
  78  bad configuration (secrets.yaml or config missing/invalid), systemd does not restart
"""
import argparse
import asyncio
import os
import signal
import sys
import time

from . import __version__, sdnotify, settings
from .logger import WLDLogger

TICK_SECONDS = 1.0

log = WLDLogger.get("app")


def _parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="wled-director",
        description="Coordinated, randomized light shows across WLED nodes",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__.split("\n\n")[1],
    )
    parser.add_argument("-C", "--workdir", help="directory that contains config/ (default: current directory)")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument("--legacy", action="store_true", help="run the old (pre-2.0) engine with config/legacy/")
    parser.add_argument("--dry-run", action="store_true",
                        help="run the director but only log what it would send")
    sub = parser.add_subparsers(dest="command")

    d = sub.add_parser("dry-run", help="print what one scene would send to each node")
    d.add_argument("-t", "--show-type", help="show type (default: settings.default_show_type)")
    d.add_argument("-s", "--scene", help="scene key (default: a weighted random pick)")
    d.add_argument("--seed", type=int, help="random seed, to repeat a run exactly")
    d.add_argument("-w", "--wildness", type=float, help="pretend Home Assistant sent this wildness (0..100)")
    d.add_argument("--ticks", type=int, default=1, help="animate ticks to show after the scene start (default 1)")
    d.add_argument("--json", action="store_true", help="print the raw JSON payloads")
    d.add_argument("--fetch", action="store_true",
                   help="ask each node for its effect/palette lists (read-only GETs)")
    d.add_argument("--only", help="comma-separated node/flood names to show")

    c = sub.add_parser("check", help="build every scene and report config problems")
    c.add_argument("--seeds", type=int, default=5, help="builds per scene (default 5)")
    return parser.parse_args(argv)


def _on_sigterm(signum, frame) -> None:
    # Turn SIGTERM (systemctl stop) into a normal interpreter exit, so cleanup runs.
    log.info("SIGTERM received, exiting")
    sdnotify.stopping()
    raise SystemExit(0)


def _run_legacy() -> int:
    if not os.path.isfile("config/legacy/_config.yaml"):
        log.critical(f"config/legacy/_config.yaml not found in {os.getcwd()}")
        return settings.EX_CONFIG
    from .legacy.director import WDirector  # imported late so config errors above are reported first

    log.info(f"wled-director {__version__} starting the LEGACY engine in {os.getcwd()}")
    director = WDirector()
    sdnotify.ready()
    while True:
        director.Update()
        sdnotify.watchdog()
        time.sleep(TICK_SECONDS)


def _run(dry_run: bool) -> int:
    from .director import Director
    from .tags import ConfigError

    mqtt_settings = None
    try:
        mqtt_settings = settings.mqtt()
    except settings.SettingsError as e:
        if not dry_run:
            log.critical(str(e))
            return settings.EX_CONFIG
        log.warning(f"{e} (dry run continues without MQTT)")

    try:
        director = Director("config", dry_run=dry_run, watchdog=sdnotify.watchdog)
    except ConfigError as e:
        log.critical(f"config error: {e}")
        return settings.EX_CONFIG

    log.info(f"wled-director {__version__} starting in {os.getcwd()}" + (" (DRY RUN: no lights)" if dry_run else ""))
    sdnotify.ready()
    asyncio.run(director.run(mqtt_settings, TICK_SECONDS))
    return 0


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    if args.workdir:
        os.chdir(args.workdir)

    if args.command == "dry-run":
        from .dryrun import dry_run

        only = [x.strip() for x in args.only.split(",")] if args.only else None
        return dry_run("config", args.show_type, args.scene, args.seed, args.wildness,
                       args.ticks, args.json, args.fetch, only)
    if args.command == "check":
        from .dryrun import check

        return check("config", args.seeds)

    WLDLogger.install_exception_hooks()
    signal.signal(signal.SIGTERM, _on_sigterm)

    if args.legacy:
        try:
            settings.load()
        except settings.SettingsError as e:
            log.critical(str(e))
            return settings.EX_CONFIG
        return _run_legacy()

    if not os.path.isfile("config/_config.yaml"):
        log.critical(f"config/_config.yaml not found in {os.getcwd()} (use --workdir)")
        return settings.EX_CONFIG
    return _run(args.dry_run)


def run(argv: list[str] | None = None) -> int:
    """Console-script entry point: main() plus last-resort crash reporting."""
    try:
        return main(argv)
    except KeyboardInterrupt:
        log.info("interrupted, exiting")
        return 0
    except BrokenPipeError:
        # output piped into head/less that closed early: not an error
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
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
