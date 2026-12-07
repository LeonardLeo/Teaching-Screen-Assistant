"""Comprehensive end-to-end matrix: states, actions, memory, parsers, architecture."""

from __future__ import annotations

import io
import json
import time
from pathlib import Path

from PIL import Image, ImageDraw
from pynput.keyboard import HotKey

from assistant.config import DEFAULT_HOTKEYS, validate_hotkey_uniqueness
from assistant.db.store import Store
from assistant.dispatcher import Dispatcher
from assistant.media.images import compress_for_upload
from assistant.memory.context import pack_context
from assistant.modes.hotkeys import parsed_tokens
from assistant.processes.base import ProcessManager
from assistant.queue import PROTECTED, Action, ActionQueue
from assistant.stdin_cmd import parse_stdin_line
from assistant.telegram.commands import HELP_TEXT, parse_telegram_text
from tests.conftest import make_settings


def _png(label: str = "Q") -> bytes:
    img = Image.new("RGB", (320, 160), color=(250, 250, 250))
    ImageDraw.Draw(img).text((12, 60), f"{label} answer=42", fill=(0, 0, 0))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


class SmartFakeClient:
    """Answer path returns short answers; summary path returns structured JSON."""

    def __init__(self, answers: list[str] | None = None):
        self.answers = list(answers or ["42"])
        self.n = 0
        self.summary_calls = 0

    @property
    def responses(self):
        outer = self

        class R:
            def create(self, **kwargs):
                content = kwargs.get("input") or []
                blob = json.dumps(content)
                is_summary = "structured project summary" in blob.lower() or "PROMPT_SUMMARY" in blob or (
                    isinstance(content, list)
                    and any(
                        "compact project memory" in str(c).lower()
                        or "Return ONLY valid JSON" in str(c)
                        for c in content
                    )
                )
                # Detect summary via user payload markers we send.
                text_blob = str(content)
                if "Previous structured summary JSON" in text_blob or "New turns since last summary" in text_blob:
                    is_summary = True

                class Out:
                    usage = {"input_tokens": 5, "output_tokens": 5, "total_tokens": 10}

                if is_summary:
                    outer.summary_calls += 1
                    Out.output_text = json.dumps(
                        {
                            "headline": f"Project memory rev{outer.summary_calls}",
                            "topics": ["e2e", "matrix"],
                            "working_theory": "Matrix test is exercising full memory loop.",
                            "confirmed_answers": [{"label": "latest", "answer": "42"}],
                            "open_threads": [],
                            "corrections": [],
                            "risks": [],
                            "next_hint": "Stay on active project only",
                        }
                    )
                    return Out()

                idx = min(outer.n, len(outer.answers) - 1)
                outer.n += 1
                Out.output_text = outer.answers[idx]
                return Out()

        return R()


def _wait(pred, timeout=8.0, label="cond"):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if pred():
            return True
        time.sleep(0.04)
    raise AssertionError(f"timeout waiting for {label}")


def _wait_summary_settled(store: Store, mgr: ProcessManager, timeout=6.0):
    """Wait until no summary worker is inflight (dispatcher owns the queue)."""
    _wait(lambda: not mgr._summary_inflight, timeout=timeout, label="summary_idle")


def test_architecture_hotkeys_parse_and_unique():
    validate_hotkey_uniqueness(DEFAULT_HOTKEYS)
    for name, chord in DEFAULT_HOTKEYS.items():
        tokens = HotKey.parse(chord)
        assert tokens, name
        assert parsed_tokens(chord)


def test_architecture_protected_queue_actions():
    for t in ("cancel", "status", "help", "last", "timeout", "telegram_offset", "summarize_project", "summary_commit"):
        assert t in PROTECTED


def test_parsers_matrix_telegram_and_stdin():
    cases = [
        ("/help", "help"),
        ("/status", "status"),
        ("/capture", "capture"),
        ("/batch", "batch_start"),
        ("/batchclose", "batch_close"),
        ("/batchcancel", "batch_cancel"),
        ("/newquestion", "new_question"),
        ("/retry", "retry"),
        ("/retry_new", "retry_new"),
        ("/explain", "explain"),
        ("/last", "last"),
        ("/cancel", "cancel"),
        ("/undo", "undo"),
    ]
    for text, expected in cases:
        assert parse_telegram_text(text)["type"] == expected
    assert parse_telegram_text("/newproject Exam1")["payload"]["name"] == "Exam1"
    assert parse_telegram_text("/rename Renamed")["payload"]["name"] == "Renamed"
    assert parse_telegram_text("/note keep this")["payload"]["text"] == "keep this"
    assert parse_telegram_text("/followup_shot look")["type"] == "followup_with_capture"
    wipe = parse_telegram_text("/wipe all CONFIRM")
    assert wipe["type"] == "wipe" and wipe["payload"]["confirm"] == "CONFIRM"
    follow = parse_telegram_text("fix that", reply_to_message_id=99)
    assert follow["type"] == "followup" and follow["payload"]["reply_to_message_id"] == 99
    assert "wipe" in HELP_TEXT.lower()

    assert parse_stdin_line(":retry new").type == "retry_new"
    assert parse_stdin_line(":followup hi").payload["text"] == "hi"
    assert parse_stdin_line(":wipe project CONFIRM").payload["scope"] == "project"


def test_image_pipeline_and_context_isolation(tmp_root):
    out = compress_for_upload(_png("big"), max_edge=1600, jpeg_quality=85)
    assert len(out) > 100
    settings = make_settings(tmp_root)
    store = Store(settings.memory_db)
    p1 = store.create_project("alpha")
    store.insert_turn(
        question_group_id=p1["group"]["id"],
        kind="capture",
        status="success",
        answer="ALPHA-SECRET",
    )
    store.archive_project(p1["id"])
    p2 = store.create_project("beta")
    store.insert_turn(
        question_group_id=p2["group"]["id"],
        kind="capture",
        status="success",
        answer="BETA-OK",
    )
    project = store.get_project(p2["id"])
    group = store._conn.execute(
        "SELECT * FROM question_groups WHERE id = ?", (p2["group"]["id"],)
    ).fetchone()
    text = pack_context(store, project=project, question_group=dict(group), budget=8)
    assert "BETA-OK" in text
    assert "ALPHA-SECRET" not in text
    store.close()


def test_e2e_full_matrix_with_summary(tmp_root):
    settings = make_settings(
        tmp_root,
        memory_summary_llm=True,
        memory_summary_min_interval_seconds=0,
        batch_max_images=3,
        # High timeout so manual reconcile tests aren't raced by real timers.
        followup_shot_timeout_seconds=3600,
        llm_timeout_seconds=60,
    )
    store = Store(settings.memory_db)
    q = ActionQueue()
    client = SmartFakeClient(["A", "B", "C", "D", "E", "F", "G", "H"])
    mgr = ProcessManager(settings, store, client, q)  # type: ignore[arg-type]
    dispatcher = Dispatcher(q, mgr)
    dispatcher.start()

    shots = [_png(str(i)) for i in range(10)]
    idx = {"n": 0}

    def grab():
        i = min(idx["n"], len(shots) - 1)
        idx["n"] += 1
        return shots[i]

    mgr._grab = grab  # type: ignore[method-assign]

    def answers() -> int:
        _, gid = store.get_active()
        if not gid:
            return 0
        return sum(
            1
            for t in store.turns_for_group(gid, limit=50)
            if t.get("answer") and t["status"] in {"success", "uncertain"}
        )

    def has_kind(kind: str) -> bool:
        _, gid = store.get_active()
        if not gid:
            return False
        return any(
            t.get("kind") == kind and t.get("status") in {"success", "uncertain"}
            for t in store.turns_for_group(gid, limit=50)
        )

    def wait_idle_answers(n: int, label: str):
        _wait(lambda: answers() >= n and mgr.state == "idle", timeout=15, label=label)

    def wait_kind(kind: str, label: str):
        _wait(lambda: has_kind(kind) and mgr.state == "idle", timeout=15, label=label)

    # --- new project + capture ---
    q.enqueue(Action(type="new_project", payload={"name": "matrix"}, source="test"))
    _wait(lambda: store.get_active()[0] and mgr.state == "idle", label="project")
    q.enqueue(Action(type="capture", source="test"))
    wait_idle_answers(1, "capture1")
    _wait_summary_settled(store, mgr)

    # --- empty batch close ---
    q.enqueue(Action(type="batch_start", source="test"))
    _wait(lambda: mgr.state == "batch_open", label="batch_open_empty")
    q.enqueue(Action(type="batch_close", source="test"))
    _wait(lambda: mgr.state == "idle" and mgr.batch is None, label="empty_close")

    # --- batch max + cancel ---
    q.enqueue(Action(type="batch_start", source="test"))
    _wait(lambda: mgr.state == "batch_open", label="batch2")
    for n in range(1, 4):
        q.enqueue(Action(type="capture", source="test"))
        _wait(
            lambda n=n: bool(mgr.batch and len(mgr.batch.png_bytes) >= n),
            label=f"batch_shot_{n}",
        )
    # 4th should be rejected while still open
    before = len(mgr.batch.png_bytes) if mgr.batch else 0
    q.enqueue(Action(type="capture", source="test"))
    time.sleep(0.25)
    assert mgr.batch and len(mgr.batch.png_bytes) == before == 3
    q.enqueue(Action(type="retry_new", source="test"))
    time.sleep(0.15)
    assert mgr.state == "batch_open"
    q.enqueue(Action(type="batch_cancel", source="test"))
    _wait(lambda: mgr.state == "idle", label="batch_cancel")

    # --- successful multi_capture ---
    q.enqueue(Action(type="batch_start", source="test"))
    _wait(lambda: mgr.state == "batch_open", label="batch3")
    q.enqueue(Action(type="capture", source="test"))
    _wait(lambda: bool(mgr.batch and len(mgr.batch.png_bytes) >= 1), label="m1")
    q.enqueue(Action(type="capture", source="test"))
    _wait(lambda: bool(mgr.batch and len(mgr.batch.png_bytes) == 2), label="2shots")
    q.enqueue(Action(type="batch_close", source="test"))
    wait_idle_answers(2, "multi")
    _wait_summary_settled(store, mgr)

    # --- read-only in all states: status/help/last during batch ---
    q.enqueue(Action(type="batch_start", source="test"))
    _wait(lambda: mgr.state == "batch_open", label="batch_ro")
    q.enqueue(Action(type="status", source="test"))
    q.enqueue(Action(type="help", source="test"))
    q.enqueue(Action(type="last", source="test"))
    time.sleep(0.25)
    assert mgr.state == "batch_open"
    q.enqueue(Action(type="batch_cancel", source="test"))
    _wait(lambda: mgr.state == "idle", label="after_ro")

    # --- followup + threaded reply_to ---
    latest = store.latest_answer_turn(store.get_active()[1])
    assert latest
    store.update_turn(latest["id"], telegram_message_id=777)
    q.enqueue(
        Action(
            type="followup",
            payload={"text": "sure?", "reply_to_message_id": 777},
            source="telegram",
        )
    )
    wait_idle_answers(3, "followup")
    _wait_summary_settled(store, mgr)

    # --- followup_with_capture + cancel while waiting ---
    q.enqueue(Action(type="followup_with_capture", payload={"text": "new shot"}, source="test"))
    _wait(lambda: mgr.state == "await_followup_shot", label="await1")
    q.enqueue(Action(type="cancel", source="test"))
    _wait(lambda: mgr.state == "idle" and mgr.pending_followup is None, label="cancel_await")

    # --- followup_with_capture timeout reconcile ---
    q.enqueue(Action(type="followup_with_capture", payload={"text": "timeout me"}, source="test"))
    _wait(lambda: mgr.state == "await_followup_shot", label="await2")
    assert mgr.pending_followup is not None
    mgr.pending_followup.started_at -= float(settings.followup_shot_timeout_seconds) + 5
    mgr._reconcile_timeouts()
    assert mgr.state == "idle"

    # --- followup_with_capture success ---
    q.enqueue(Action(type="followup_with_capture", payload={"text": "attach"}, source="test"))
    _wait(lambda: mgr.state == "await_followup_shot", label="await3")
    q.enqueue(Action(type="capture", source="test"))
    wait_idle_answers(4, "fwc")
    _wait_summary_settled(store, mgr)

    # --- retry + explain + note + undo note ---
    q.enqueue(Action(type="retry", source="test"))
    wait_kind("retry", "retry")
    _wait_summary_settled(store, mgr)
    q.enqueue(Action(type="explain", source="test"))
    wait_kind("explain", "explain")
    _wait_summary_settled(store, mgr)
    q.enqueue(Action(type="note", payload={"text": "scratch"}, source="test"))
    _wait(lambda: store.latest_turn(store.get_active()[1])["kind"] == "note", label="note")
    q.enqueue(Action(type="undo", source="test"))
    _wait(lambda: store.latest_turn(store.get_active()[1])["kind"] != "note", label="undo_note")

    # --- new_question isolates groups but keeps project ---
    old_project, old_group = store.get_active()
    q.enqueue(Action(type="new_question", source="test"))
    _wait(lambda: store.get_active()[1] != old_group, label="new_q")
    assert store.get_active()[0] == old_project
    _wait_summary_settled(store, mgr)

    # --- rename ---
    q.enqueue(Action(type="rename", payload={"name": "matrix-renamed"}, source="test"))
    _wait(
        lambda: (store.get_project(store.get_active()[0]) or {}).get("name") == "matrix-renamed",
        label="rename",
    )

    # --- new_project archives previous and isolates context ---
    old_pid = store.get_active()[0]
    store.insert_turn(
        question_group_id=store.get_active()[1],
        kind="capture",
        status="success",
        answer="SHOULD-NOT-LEAK",
    )
    q.enqueue(Action(type="new_project", payload={"name": "matrix-2"}, source="test"))
    _wait(lambda: store.get_active()[0] != old_pid, label="new_project")
    archived = store.get_project(old_pid)
    assert archived and archived["status"] == "archived"
    q.enqueue(Action(type="capture", source="test"))
    wait_idle_answers(1, "new_project_capture")
    project = store.get_project(store.get_active()[0])
    group_id = store.get_active()[1]
    group = dict(
        store._conn.execute("SELECT * FROM question_groups WHERE id = ?", (group_id,)).fetchone()
    )
    ctx = pack_context(store, project=project, question_group=group, budget=8)
    assert "SHOULD-NOT-LEAK" not in ctx

    # --- telegram_offset write on dispatcher ---
    q.enqueue(Action(type="telegram_offset", payload={"offset": 12345}, source="telegram"))
    _wait(lambda: store.get_telegram_offset() == 12345, label="offset")

    # --- wipe CONFIRM gating + wipe project ---
    q.enqueue(Action(type="wipe", payload={"scope": "project", "confirm": "nope"}, source="test"))
    time.sleep(0.15)
    assert store.get_active()[0] is not None
    q.enqueue(Action(type="wipe", payload={"scope": "all", "confirm": "CONFIRM"}, source="test"))
    _wait(lambda: store.get_active()[0] is None, label="wipe_all")

    # --- metrics exist ---
    metrics = settings.log_dir / "metrics.jsonl"
    assert metrics.exists()
    body = metrics.read_text(encoding="utf-8")
    assert "capture" in body or "multi_capture" in body

    # summary LLM was exercised at least once when enabled
    assert client.summary_calls >= 1 or "project_summary" in body

    dispatcher.stop()
    store.close()


def test_e2e_cancel_and_busy_policy(tmp_root):
    settings = make_settings(tmp_root, llm_timeout_seconds=30)
    store = Store(settings.memory_db)
    q = ActionQueue()

    class Slow:
        class responses:
            @staticmethod
            def create(**kwargs):
                time.sleep(1.2)

                class R:
                    output_text = "late"
                    usage = None

                return R()

    mgr = ProcessManager(settings, store, Slow(), q)  # type: ignore[arg-type]
    dispatcher = Dispatcher(q, mgr)
    dispatcher.start()
    mgr._grab = lambda: _png()  # type: ignore[method-assign]

    q.enqueue(Action(type="capture", source="test"))
    _wait(lambda: mgr.state == "llm_busy", label="busy")
    # mutator ignored
    notes = []
    mgr.notify = notes.append
    q.enqueue(Action(type="capture", source="test"))
    q.enqueue(Action(type="status", source="test"))
    q.enqueue(Action(type="cancel", source="test"))
    _wait(lambda: mgr.state == "idle", timeout=10, label="cancelled_idle")
    _, gid = store.get_active()
    turns = store.turns_for_group(gid, limit=5)
    assert any(t["status"] == "cancelled" for t in turns)

    dispatcher.stop()
    store.close()


def test_e2e_retry_missing_images_and_uncertain_chain(tmp_root):
    settings = make_settings(tmp_root)
    store = Store(settings.memory_db)
    q = ActionQueue()
    client = SmartFakeClient(["fallback-answer"])
    mgr = ProcessManager(settings, store, client, q)  # type: ignore[arg-type]
    created = store.create_project("u")
    store.insert_turn(
        question_group_id=created["group"]["id"],
        kind="capture",
        status="uncertain",
        answer="No question found",
        image_paths=["history/does-not-exist.png"],
    )
    assert store.latest_answer_turn(created["group"]["id"]) is not None
    mgr._grab = lambda: _png("fresh")  # type: ignore[method-assign]
    mgr.handle(Action(type="retry", source="test"))
    _wait(lambda: mgr.state == "idle", timeout=8, label="retry_done")
    latest = store.latest_answer_turn(created["group"]["id"])
    assert latest and latest["answer"] == "fallback-answer"
    store.close()


def test_schema_migration_summary_meta(tmp_root):
    settings = make_settings(tmp_root)
    store = Store(settings.memory_db)
    created = store.create_project("mig")
    store.update_summary(
        created["id"],
        "hello",
        summary_meta={"source": "deterministic", "revision": 1, "structured": {"headline": "h"}},
    )
    project = store.get_project(created["id"])
    assert project["summary"] == "hello"
    assert project["summary_meta"]["source"] == "deterministic"
    ver = store._conn.execute("SELECT MAX(version) AS v FROM schema_migrations").fetchone()["v"]
    assert int(ver) >= 2
    store.close()
