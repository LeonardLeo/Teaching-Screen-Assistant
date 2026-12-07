from __future__ import annotations

import logging
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path

LOG_RULE = "-" * 64
logger = logging.getLogger("teaching_screen_assistant")

_LEVEL_LABELS = {
    logging.DEBUG: "DBG",
    logging.INFO: "INF",
    logging.WARNING: "WRN",
    logging.ERROR: "ERR",
    logging.CRITICAL: "CRT",
}
_LEVEL_COLORS = {
    logging.DEBUG: "\033[90m",
    logging.INFO: "\033[36m",
    logging.WARNING: "\033[33m",
    logging.ERROR: "\033[31m",
    logging.CRITICAL: "\033[35m",
}
_RESET = "\033[0m"
_DIM = "\033[2m"
_BOLD = "\033[1m"


def _configure_console_io() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    if sys.platform != "win32":
        return
    try:
        import ctypes

        handle = ctypes.windll.kernel32.GetStdHandle(-11)
        mode = ctypes.c_uint32()
        if ctypes.windll.kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
            ctypes.windll.kernel32.SetConsoleMode(handle, mode.value | 0x0004)
    except Exception:
        pass


class ConsoleFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        label = _LEVEL_LABELS.get(record.levelno, record.levelname[:3])
        color = _LEVEL_COLORS.get(record.levelno, "")
        event = getattr(record, "event", "")
        event_part = f"{event:<8} " if event else ""
        timestamp = self.formatTime(record, "%H:%M:%S")
        message = record.getMessage()
        if event == "BANNER" or not message:
            line = f"{_DIM}{message}{_RESET}"
        else:
            line = (
                f"{_DIM}{timestamp}{_RESET} "
                f"{color}{_BOLD}{label}{_RESET} "
                f"{_DIM}{event_part}{_RESET}{message}"
            )
        if record.exc_info:
            line = f"{line}\n{self.formatException(record.exc_info)}"
        return line


class FileFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        label = _LEVEL_LABELS.get(record.levelno, record.levelname[:3])
        event = getattr(record, "event", "-")
        timestamp = self.formatTime(record, "%Y-%m-%d %H:%M:%S")
        line = f"{timestamp} | {label} | {event:<8} | {record.getMessage()}"
        if record.exc_info:
            line = f"{line}\n{self.formatException(record.exc_info)}"
        return line


def configure_logging(log_dir: Path, level_name: str = "INFO") -> None:
    _configure_console_io()
    level = getattr(logging, level_name, logging.INFO)
    logger.setLevel(level)
    logger.handlers.clear()
    logger.propagate = False

    console = logging.StreamHandler(sys.stdout)
    console.setLevel(level)
    console.setFormatter(ConsoleFormatter())
    logger.addHandler(console)

    file_handler = RotatingFileHandler(
        log_dir / "app.log",
        maxBytes=1_000_000,
        backupCount=5,
        encoding="utf-8",
    )
    file_handler.setLevel(level)
    file_handler.setFormatter(FileFormatter())
    logger.addHandler(file_handler)


def log(level: int, event: str, message: str, *args) -> None:
    logger.log(level, message, *args, extra={"event": event})


def log_info(event: str, message: str, *args) -> None:
    log(logging.INFO, event, message, *args)


def log_warn(event: str, message: str, *args) -> None:
    log(logging.WARNING, event, message, *args)


def log_error(event: str, message: str, *args) -> None:
    log(logging.ERROR, event, message, *args)


def log_exception(event: str, message: str, *args) -> None:
    logger.exception(message, *args, extra={"event": event})


def log_rule() -> None:
    logger.info(LOG_RULE, extra={"event": "BANNER"})


def log_blank() -> None:
    logger.info("", extra={"event": "BANNER"})


def log_section(title: str) -> None:
    log_blank()
    log_rule()
    log_info("SECTION", title)
    log_rule()


def log_detail(label: str, value: object) -> None:
    log_info("DETAIL", f"        {label:<12} {value}")


def log_answer_block(answer: str) -> None:
    log_blank()
    log_rule()
    log_info("ANSWER", "Model response")
    log_rule()
    for line in answer.splitlines() or [answer]:
        logger.info(line, extra={"event": "ANSWER"})
    log_rule()
