from __future__ import annotations

import tempfile
from pathlib import Path

import pytest
from openai import OpenAI

from assistant.config import CaptureRegion, Settings
from assistant.db.store import Store
from assistant.processes.base import ProcessManager
from assistant.queue import ActionQueue


@pytest.fixture
def tmp_root():
    with tempfile.TemporaryDirectory(dir=".", ignore_cleanup_errors=True) as raw:
        yield Path(raw)


def make_settings(tmp: Path, **overrides) -> Settings:
    capture = tmp / "captures"
    history = capture / "history"
    batches = capture / "batches"
    logs = tmp / "logs"
    memory = tmp / "memory"
    for p in (capture, history, batches, logs, memory):
        p.mkdir(parents=True, exist_ok=True)
    base = dict(
        openai_api_key="test",
        openai_model="gpt-4.1-mini",
        region=CaptureRegion(0, 0, 10, 10),
        control_mode="hotkeys",
        hotkeys={"capture": "<f8>"},
        save_capture=True,
        log_level="INFO",
        telegram_enabled=False,
        telegram_bot_token="",
        telegram_chat_id="",
        telegram_max_chars=4096,
        memory_enabled=True,
        memory_recent_turns=8,
        memory_db=memory / "t.db",
        memory_retention_days=30,
        memory_summary_llm=False,
        memory_summary_max_chars=900,
        memory_summary_min_interval_seconds=0,
        memory_summary_min_new_turns=1,
        memory_summary_model="",
        batch_max_images=6,
        image_max_edge=1600,
        image_jpeg_quality=85,
        llm_timeout_seconds=5,
        capture_debug=False,
        followup_shot_timeout_seconds=1,
        fallback_reason="",
        app_dir=tmp,
        capture_dir=capture,
        history_dir=history,
        batch_dir=batches,
        log_dir=logs,
        memory_dir=memory,
    )
    base.update(overrides)
    return Settings(**base)


@pytest.fixture
def mgr(tmp_root):
    settings = make_settings(tmp_root)
    store = Store(settings.memory_db)
    q = ActionQueue()
    manager = ProcessManager(settings, store, OpenAI(api_key="test"), q)
    yield manager, store, q, settings
    store.close()
