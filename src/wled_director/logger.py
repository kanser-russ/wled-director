"""Logging setup: colored stdout for terminals, plain stdout under systemd
(the journal), and WARNING+ to the remote syslog server from secrets.yaml.
"""
import logging
import logging.handlers
import sys
import threading

from . import settings


class logColorCodes:
    grey = "\x1b[38;21m"
    green = "\x1b[1;32m"
    yellow = "\x1b[33;21m"
    red = "\x1b[31;21m"
    bold_red = "\x1b[31;1m"
    blue = "\x1b[1;34m"
    light_blue = "\x1b[1;36m"
    purple = "\x1b[1;35m"
    reset = "\x1b[0m"


C = logColorCodes
COLOR_FORMAT = (
    f"{C.blue}[%(asctime)s] {C.light_blue}%(levelname)-8s {C.purple}%(filename)s{C.reset} "
    f"{C.green}%(name)s{C.reset}.{C.yellow}%(funcName)s{C.reset} %(message)s"
)
PLAIN_FORMAT = "[%(asctime)s] %(levelname)-8s %(filename)s %(name)s.%(funcName)s %(message)s"
# The journal adds its own timestamp, so leave it out there.
JOURNAL_FORMAT = "%(levelname)-8s %(filename)s %(name)s.%(funcName)s %(message)s"


def _fmt_filter(record: logging.LogRecord) -> bool:
    # Applied once per record (on the logger, not per handler).
    if not getattr(record, "_wld_formatted", False):
        record.levelname = f"<{record.levelname}>"
        record.funcName = f"{record.funcName}()"
        record._wld_formatted = True
    return True


class ErrorCapture(logging.Handler):
    """Keeps WARNING+ records for Home Assistant's Last Error sensor. Any thread
    may log; the director drains the queue from its loop."""

    def __init__(self) -> None:
        super().__init__(logging.WARNING)
        import collections

        self.pending: "collections.deque[dict]" = collections.deque(maxlen=200)

    def emit(self, record: logging.LogRecord) -> None:
        try:
            msg = record.getMessage()
            if record.exc_info and record.exc_info[1] is not None:
                msg += f": {record.exc_info[0].__name__}: {record.exc_info[1]}"
            self.pending.append({
                "level": logging.getLevelName(record.levelno),
                "message": msg,
                "source": f"{record.name}.{str(record.funcName).rstrip('()')}",
                "time": record.created,
            })
        except Exception:  # noqa: BLE001 - logging must never raise
            pass

    def drain(self) -> list[dict]:
        out = []
        while self.pending:
            out.append(self.pending.popleft())
        return out


class WLDLogger:
    capture = ErrorCapture()
    _handlers: list[logging.Handler] | None = None
    _hook_log: logging.Logger | None = None

    @staticmethod
    def _build_handlers() -> list[logging.Handler]:
        import os

        stdout = logging.StreamHandler(sys.stdout)
        stdout.setLevel(logging.DEBUG)
        if "JOURNAL_STREAM" in os.environ:
            stdout.setFormatter(logging.Formatter(JOURNAL_FORMAT))
        elif sys.stdout.isatty():
            stdout.setFormatter(logging.Formatter(COLOR_FORMAT))
        else:
            stdout.setFormatter(logging.Formatter(PLAIN_FORMAT))
        handlers: list[logging.Handler] = [stdout, WLDLogger.capture]

        address = settings.syslog_address()
        if address:
            try:
                syslog = logging.handlers.SysLogHandler(address=address)
            except OSError as e:
                # e.g. DNS not up yet at boot. Keep running; systemd's journal still has everything.
                print(f"WLDLogger: syslog server {address} unavailable: {e}", file=sys.stderr)
            else:
                syslog.setLevel(logging.WARNING)
                syslog.setFormatter(logging.Formatter(PLAIN_FORMAT))
                handlers.append(syslog)
        return handlers

    @staticmethod
    def get(name: str) -> logging.Logger:
        if WLDLogger._handlers is None:
            WLDLogger._handlers = WLDLogger._build_handlers()

        logger = logging.getLogger(name)
        if not logger.handlers:
            logger.setLevel(logging.DEBUG)
            logger.propagate = False
            logger.addFilter(_fmt_filter)
            for handler in WLDLogger._handlers:
                logger.addHandler(handler)
        return logger

    @staticmethod
    def install_exception_hooks() -> None:
        """Report uncaught exceptions (main thread and worker threads, e.g. the
        MQTT loop) through the logger, so they reach syslog too."""
        WLDLogger._hook_log = WLDLogger.get("WLDLogger")

        def excepthook(exc_type, exc_value, exc_traceback):
            if issubclass(exc_type, KeyboardInterrupt):
                sys.__excepthook__(exc_type, exc_value, exc_traceback)
                return
            WLDLogger._hook_log.critical(
                "Uncaught exception", exc_info=(exc_type, exc_value, exc_traceback)
            )

        def thread_excepthook(args: threading.ExceptHookArgs):
            if args.exc_type is SystemExit:
                return
            WLDLogger._hook_log.error(
                f"Uncaught exception in thread {args.thread.name if args.thread else '?'}",
                exc_info=(args.exc_type, args.exc_value, args.exc_traceback),
            )

        sys.excepthook = excepthook
        threading.excepthook = thread_excepthook
