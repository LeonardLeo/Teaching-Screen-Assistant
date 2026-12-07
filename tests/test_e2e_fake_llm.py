"""End-to-end process coverage with a FakeLLM (no live API)."""

from __future__ import annotations

import io
import threading
import time
from pathlib import Path
from unittest.mock import patch

from PIL import Image, ImageDraw

from assistant.dispatcher import Dispatcher
from assistant.media.images import compress_for_upload
from assistant.processes.base import ProcessManager
from assistant.queue import Action, ActionQueue
from assistant.stdin_cmd import parse_stdin_line
from assistant.telegram.commands import parse_telegram_text
from tests.conftest import make_settings
from assistant.db.store import Store


def _png(label: str = "Q") -> bytes:
    img = Image.new("RGB", (400, 200), color=(255, 255, 255))
    draw = ImageDraw.Draw(img)
    draw.text((20, 80), f"{label}: 2+2=?", fill=(0, 0, 0))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


class FakeResponses:
    def __init__(self, answers: list[str] | None = None):
        self.answers = list(answers or ["B) 4"])
        self.calls = 0

    def create(self, **kwargs):
        idx = min(self.calls, len(self.answers) - 1)
        self.calls += 1
        text = self.answers[idx]

        class R:
            output_text = text
            usage = {"input_tokens": 10, "output_tokens": 2, "total_tokens": 12}

        return R()


class FakeClient:
    def __init__(self, answers: list[str] | None = None):
        self.responses = FakeResponses(answers)


def _wait(pred, timeout=5.0, label="cond"):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if pred():
            return True
        time.sleep(0.05)
    raise AssertionError(f"timeout waiting for {label}")


def test_e2e_capture_batch_followup_retry_explain_note_undo_rename_wipe(tmp_root):
    settings = make_settings(tmp_root, telegram_enabled=False)
    store = Store(settings.memory_db)
    q = ActionQueue()
    client = FakeClient(["42", "14", "corrected", "because 2+2", "after followup"])
    mgr = ProcessManager(settings, store, client, q)  # type: ignore[arg-type]
    dispatcher = Dispatcher(q, mgr)
    dispatcher.start()

    pngs = [_png("A"), _png("B"), _png("C")]
    idx = {"n": 0}

    def fake_grab():
        i = min(idx["n"], len(pngs) - 1)
        idx["n"] += 1
        return pngs[i]

    mgr._grab = fake_grab  # type: ignore[method-assign]

    def answer_count() -> int:
        _, gid = store.get_active()
        if not gid:
            return 0
        return sum(1 for t in store.turns_for_group(gid, limit=50) if t.get("answer") and t["status"] in {"success", "uncertain"})

    def wait_answers(n: int, label: str) -> None:
        _wait(lambda: answer_count() >= n and mgr.state == "idle", timeout=15, label=label)

    # new project + capture
    q.enqueue(Action(type="new_project", payload={"name": "e2e"}, source="test"))
    _wait(lambda: store.get_active()[0] is not None and mgr.state == "idle", label="project")
    q.enqueue(Action(type="capture", source="test"))
    wait_answers(1, "after capture")

    # batch x2
    q.enqueue(Action(type="batch_start", source="test"))
    _wait(lambda: mgr.state == "batch_open", label="batch")
    q.enqueue(Action(type="capture", source="test"))
    _wait(lambda: bool(mgr.batch and len(mgr.batch.png_bytes) == 1), label="shot1")
    q.enqueue(Action(type="capture", source="test"))
    _wait(lambda: bool(mgr.batch and len(mgr.batch.png_bytes) == 2), label="shot2")
    q.enqueue(Action(type="batch_close", source="test"))
    wait_answers(2, "after multi_capture")

    # followup text
    q.enqueue(Action(type="followup", payload={"text": "are you sure?"}, source="test"))
    wait_answers(3, "after followup")

    # followup_with_capture
    q.enqueue(Action(type="followup_with_capture", payload={"text": "look again"}, source="test"))
    _wait(lambda: mgr.state == "await_followup_shot", label="await")
    q.enqueue(Action(type="capture", source="test"))
    wait_answers(4, "after followup_with_capture")

    # retry (reuse images)
    q.enqueue(Action(type="retry", source="test"))
    wait_answers(5, "after retry")

    # explain
    q.enqueue(Action(type="explain", source="test"))
    wait_answers(6, "after explain")

    # note / rename / new_question / status / help / last
    q.enqueue(Action(type="note", payload={"text": "remember edge case"}, source="test"))
    q.enqueue(Action(type="rename", payload={"name": "renamed-e2e"}, source="test"))
    q.enqueue(Action(type="new_question", source="test"))
    q.enqueue(Action(type="status", source="test"))
    q.enqueue(Action(type="help", source="test"))
    _wait(
        lambda: (
            mgr.state == "idle"
            and (p := store.get_project(store.get_active()[0] or "")) is not None
            and p["name"] == "renamed-e2e"
        ),
        timeout=10,
        label="renamed",
    )

    project_id, group_id = store.get_active()
    project = store.get_project(project_id)
    assert project and project["name"] == "renamed-e2e"

    # switch back by capturing in new group then undo note path already covered in unit tests
    turns = store.turns_for_group(
        store._conn.execute(
            "SELECT id FROM question_groups WHERE project_id = ? ORDER BY created_at ASC LIMIT 1",
            (project_id,),
        ).fetchone()["id"],
        limit=20,
    )
    kinds = {t["kind"] for t in turns}
    assert "capture" in kinds
    assert "multi_capture" in kinds
    assert "followup" in kinds
    assert "followup_with_capture" in kinds
    assert any(t.get("prompt_version") for t in turns if t["kind"] == "capture")
    assert any(t.get("delivered_clipboard") for t in turns if t.get("answer"))

    # metrics written
    metrics = settings.log_dir / "metrics.jsonl"
    assert metrics.exists()
    assert "usage" in metrics.read_text(encoding="utf-8")

    # wipe all CONFIRM
    q.enqueue(Action(type="wipe", payload={"scope": "all", "confirm": "CONFIRM"}, source="test"))
    _wait(lambda: store.get_active()[0] is None, label="wiped")

    dispatcher.stop()
    store.close()


def test_e2e_retry_missing_images_falls_back(tmp_root):
    settings = make_settings(tmp_root)
    store = Store(settings.memory_db)
    q = ActionQueue()
    client = FakeClient(["fallback-ok"])
    mgr = ProcessManager(settings, store, client, q)  # type: ignore[arg-type]
    created = store.create_project("p")
    store.insert_turn(
        question_group_id=created["group"]["id"],
        kind="capture",
        status="success",
        answer="old",
        image_paths=["history/missing.png"],
    )
    mgr._grab = lambda: _png("fresh")  # type: ignore[method-assign]
    mgr.handle(Action(type="retry", source="test"))
    _wait(lambda: mgr.state == "idle", timeout=10, label="idle")
    latest = store.latest_answer_turn(created["group"]["id"])
    assert latest["answer"] == "fallback-ok"
    store.close()


def test_e2e_cancel_during_llm(tmp_root):
    settings = make_settings(tmp_root, llm_timeout_seconds=30)
    store = Store(settings.memory_db)
    q = ActionQueue()

    class SlowClient:
        class responses:
            @staticmethod
            def create(**kwargs):
                time.sleep(2)

                class R:
                    output_text = "should-not-win"
                    usage = None

                return R()

    mgr = ProcessManager(settings, store, SlowClient(), q)  # type: ignore[arg-type]
    dispatcher = Dispatcher(q, mgr)
    dispatcher.start()
    mgr._grab = lambda: _png()  # type: ignore[method-assign]
    q.enqueue(Action(type="capture", source="test"))
    _wait(lambda: mgr.state == "llm_busy", label="busy")
    q.enqueue(Action(type="cancel", source="test"))
    _wait(lambda: mgr.state == "idle", timeout=10, label="idle")
    _, group_id = store.get_active()
    turns = store.turns_for_group(group_id, limit=5)
    assert any(t["status"] == "cancelled" for t in turns)
    dispatcher.stop()
    store.close()


def test_image_pipeline_limits():
    big = Image.new("RGB", (3000, 2000), color=(10, 20, 30))
    buf = io.BytesIO()
    big.save(buf, format="PNG")
    out = compress_for_upload(buf.getvalue(), max_edge=1600, jpeg_quality=85)
    img = Image.open(io.BytesIO(out))
    assert max(img.size) <= 1600
    assert len(out) < 1_500_000


def test_command_parsers_cover_plan_surface():
    assert parse_telegram_text("/retry_new")["type"] == "retry_new"
    assert parse_telegram_text("/wipe project CONFIRM")["payload"]["confirm"] == "CONFIRM"
    assert parse_telegram_text("/wipe all CONFIRM")["payload"]["scope"] == "all"
    assert parse_telegram_text("plain correction")["type"] == "followup"
    assert parse_stdin_line(":retry new").type == "retry_new"
    assert parse_stdin_line(":followup_shot look").type == "followup_with_capture"
    assert parse_stdin_line(":wipe project CONFIRM").payload["confirm"] == "CONFIRM"


def test_llm_busy_rejects_mutators(tmp_root):
    settings = make_settings(tmp_root)
    store = Store(settings.memory_db)
    q = ActionQueue()
    mgr = ProcessManager(settings, store, FakeClient(), q)  # type: ignore[arg-type]
    mgr.state = "llm_busy"
    notes = []
    mgr.notify = notes.append
    mgr.handle(Action(type="capture", source="test"))
    assert any("BUSY" in n for n in notes)
    store.close()
