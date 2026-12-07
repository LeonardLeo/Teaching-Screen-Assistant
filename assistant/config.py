from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

APP_DIR = Path(__file__).resolve().parent.parent
load_dotenv(APP_DIR / ".env")


def env_bool(name: str, default: bool = False) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.lower() in {"1", "true", "yes", "on"}


def env_int(name: str, default: int) -> int:
    value = os.getenv(name, str(default))
    try:
        return int(value)
    except ValueError as exc:
        raise ValueError(f"{name} must be an integer, received: {value!r}") from exc


@dataclass(frozen=True)
class CaptureRegion:
    left: int
    top: int
    width: int
    height: int


@dataclass
class Settings:
    openai_api_key: str
    openai_model: str
    region: CaptureRegion
    control_mode: str
    hotkeys: dict[str, str]
    save_capture: bool
    log_level: str
    telegram_enabled: bool
    telegram_bot_token: str
    telegram_chat_id: str
    telegram_max_chars: int
    memory_enabled: bool
    memory_recent_turns: int
    memory_db: Path
    memory_retention_days: int
    memory_summary_llm: bool
    memory_summary_max_chars: int
    memory_summary_min_interval_seconds: int
    memory_summary_min_new_turns: int
    memory_summary_model: str
    batch_max_images: int
    image_max_edge: int
    image_jpeg_quality: int
    llm_timeout_seconds: int
    capture_debug: bool
    followup_shot_timeout_seconds: int
    fallback_reason: str
    app_dir: Path
    capture_dir: Path
    history_dir: Path
    batch_dir: Path
    log_dir: Path
    memory_dir: Path


DEFAULT_HOTKEYS = {
    "capture": "<f8>",
    "batch_start": "<ctrl>+<shift>+b",
    "batch_close": "<ctrl>+<shift>+<enter>",
    "batch_cancel": "<ctrl>+<shift>+x",
    "new_project": "<ctrl>+<shift>+n",
    "new_question": "<ctrl>+<shift>+u",
    "retry": "<ctrl>+<shift>+r",
    "explain": "<ctrl>+<shift>+e",
    "status": "<ctrl>+<shift>+i",
    "cancel": "<ctrl>+<alt>+c",
    "last": "<ctrl>+<shift>+l",
}


def _load_hotkeys() -> dict[str, str]:
    mapping = {
        "capture": os.getenv("HOTKEY", DEFAULT_HOTKEYS["capture"]),
        "batch_start": os.getenv("HOTKEY_BATCH_START", DEFAULT_HOTKEYS["batch_start"]),
        "batch_close": os.getenv("HOTKEY_BATCH_CLOSE", DEFAULT_HOTKEYS["batch_close"]),
        "batch_cancel": os.getenv("HOTKEY_BATCH_CANCEL", DEFAULT_HOTKEYS["batch_cancel"]),
        "new_project": os.getenv("HOTKEY_NEW_PROJECT", DEFAULT_HOTKEYS["new_project"]),
        "new_question": os.getenv("HOTKEY_NEW_QUESTION", DEFAULT_HOTKEYS["new_question"]),
        "retry": os.getenv("HOTKEY_RETRY", DEFAULT_HOTKEYS["retry"]),
        "explain": os.getenv("HOTKEY_EXPLAIN", DEFAULT_HOTKEYS["explain"]),
        "status": os.getenv("HOTKEY_STATUS", DEFAULT_HOTKEYS["status"]),
        "cancel": os.getenv("HOTKEY_CANCEL", DEFAULT_HOTKEYS["cancel"]),
        "last": os.getenv("HOTKEY_LAST", DEFAULT_HOTKEYS["last"]),
    }
    return {k: v.strip() for k, v in mapping.items()}


def validate_hotkey_uniqueness(hotkeys: dict[str, str]) -> None:
    seen: dict[str, str] = {}
    for action, chord in hotkeys.items():
        key = chord.lower()
        if key in seen:
            raise ValueError(
                f"Hotkey conflict: {chord!r} bound to both {seen[key]!r} and {action!r}"
            )
        seen[key] = action


def load_settings(*, mode_override: str | None = None) -> Settings:
    app_dir = APP_DIR
    capture_dir = app_dir / "captures"
    memory_dir = app_dir / "memory"
    log_dir = app_dir / "logs"
    for path in (capture_dir, capture_dir / "history", capture_dir / "batches", memory_dir, log_dir):
        path.mkdir(parents=True, exist_ok=True)

    hotkeys = _load_hotkeys()
    validate_hotkey_uniqueness(hotkeys)

    control_mode = (mode_override or os.getenv("CONTROL_MODE", "hybrid")).strip().lower()
    if control_mode not in {"hotkeys", "telegram", "hybrid"}:
        raise ValueError(f"Invalid CONTROL_MODE: {control_mode!r}")

    telegram_enabled = env_bool("TELEGRAM_ENABLED", False)
    telegram_bot_token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    telegram_chat_id = os.getenv("TELEGRAM_CHAT_ID", "").strip()
    telegram_ready = bool(
        telegram_enabled
        and telegram_bot_token
        and telegram_chat_id
        and not telegram_bot_token.startswith("replace_with_")
        and not telegram_chat_id.startswith("replace_with_")
    )

    effective_mode = control_mode
    fallback_reason = ""
    if control_mode in {"telegram", "hybrid"} and not telegram_ready:
        if control_mode == "telegram":
            raise RuntimeError(
                "CONTROL_MODE=telegram requires TELEGRAM_ENABLED and valid bot token/chat id"
            )
        effective_mode = "hotkeys"
        fallback_reason = "Telegram incomplete — fell back to hotkeys"

    api_key = os.getenv("OPENAI_API_KEY", "").strip()
    if not api_key or api_key.startswith("replace_with_"):
        raise RuntimeError("OPENAI_API_KEY is missing. Set it in .env")

    memory_db_raw = os.getenv("MEMORY_DB", "memory/assistant.db")
    memory_db = Path(memory_db_raw)
    if not memory_db.is_absolute():
        memory_db = app_dir / memory_db
    memory_db.parent.mkdir(parents=True, exist_ok=True)

    settings = Settings(
        openai_api_key=api_key,
        openai_model=os.getenv("OPENAI_MODEL", "gpt-4.1-mini"),
        region=CaptureRegion(
            left=env_int("CAPTURE_LEFT", 200),
            top=env_int("CAPTURE_TOP", 150),
            width=env_int("CAPTURE_WIDTH", 1200),
            height=env_int("CAPTURE_HEIGHT", 700),
        ),
        control_mode=effective_mode,
        hotkeys=hotkeys,
        save_capture=env_bool("SAVE_CAPTURE", True),
        log_level=os.getenv("LOG_LEVEL", "INFO").upper(),
        telegram_enabled=telegram_ready,
        telegram_bot_token=telegram_bot_token,
        telegram_chat_id=telegram_chat_id,
        telegram_max_chars=env_int("TELEGRAM_MAX_CHARS", 4096),
        memory_enabled=env_bool("MEMORY_ENABLED", True),
        memory_recent_turns=env_int("MEMORY_RECENT_TURNS", 8),
        memory_db=memory_db,
        memory_retention_days=env_int("MEMORY_RETENTION_DAYS", 30),
        memory_summary_llm=env_bool("MEMORY_SUMMARY_LLM", False),
        memory_summary_max_chars=env_int("MEMORY_SUMMARY_MAX_CHARS", 900),
        memory_summary_min_interval_seconds=env_int("MEMORY_SUMMARY_MIN_INTERVAL_SECONDS", 20),
        memory_summary_min_new_turns=env_int("MEMORY_SUMMARY_MIN_NEW_TURNS", 1),
        memory_summary_model=os.getenv("MEMORY_SUMMARY_MODEL", "").strip(),
        batch_max_images=env_int("BATCH_MAX_IMAGES", 6),
        image_max_edge=env_int("IMAGE_MAX_EDGE", 1600),
        image_jpeg_quality=env_int("IMAGE_JPEG_QUALITY", 85),
        llm_timeout_seconds=env_int("LLM_TIMEOUT_SECONDS", 120),
        capture_debug=env_bool("CAPTURE_DEBUG", False),
        followup_shot_timeout_seconds=env_int("FOLLOWUP_SHOT_TIMEOUT_SECONDS", 300),
        fallback_reason=fallback_reason,
        app_dir=app_dir,
        capture_dir=capture_dir,
        history_dir=capture_dir / "history",
        batch_dir=capture_dir / "batches",
        log_dir=log_dir,
        memory_dir=memory_dir,
    )
    validate_settings(settings)
    return settings


def validate_settings(settings: Settings) -> None:
    """Reject invalid limits before the capture or delivery workers start."""
    checks = (
        ("CAPTURE_WIDTH", settings.region.width, 1, 16384),
        ("CAPTURE_HEIGHT", settings.region.height, 1, 16384),
        ("BATCH_MAX_IMAGES", settings.batch_max_images, 1, 20),
        ("IMAGE_MAX_EDGE", settings.image_max_edge, 1, 8192),
        ("IMAGE_JPEG_QUALITY", settings.image_jpeg_quality, 1, 100),
        ("LLM_TIMEOUT_SECONDS", settings.llm_timeout_seconds, 1, 600),
        ("FOLLOWUP_SHOT_TIMEOUT_SECONDS", settings.followup_shot_timeout_seconds, 1, 3600),
        ("TELEGRAM_MAX_CHARS", settings.telegram_max_chars, 4, 4096),
        ("MEMORY_RECENT_TURNS", settings.memory_recent_turns, 0, 1000),
        ("MEMORY_RETENTION_DAYS", settings.memory_retention_days, 0, 36500),
        ("MEMORY_SUMMARY_MAX_CHARS", settings.memory_summary_max_chars, 1, 100000),
        ("MEMORY_SUMMARY_MIN_INTERVAL_SECONDS", settings.memory_summary_min_interval_seconds, 0, 86400),
        ("MEMORY_SUMMARY_MIN_NEW_TURNS", settings.memory_summary_min_new_turns, 1, 1000),
    )
    for name, value, lower, upper in checks:
        if not lower <= value <= upper:
            raise ValueError(f"{name} must be between {lower} and {upper}")
    if settings.log_level not in {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}:
        raise ValueError("Invalid LOG_LEVEL")
