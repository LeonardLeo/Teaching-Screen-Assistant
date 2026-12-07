from __future__ import annotations

from pathlib import Path

from assistant.memory.context import pack_context
from assistant.queue import Action
from tests.conftest import make_settings


def test_batch_start_and_reject_retry_new(mgr):
    manager, store, _q, _settings = mgr
    manager.handle(Action(type="batch_start", source="test"))
    assert manager.state == "batch_open"
    manager.handle(Action(type="retry_new", source="test"))
    assert manager.state == "batch_open"


def test_followup_shot_timeout_reconcile(mgr):
    manager, store, _q, _settings = mgr
    store.create_project("p")
    store.insert_turn(
        question_group_id=store.get_active()[1],
        kind="capture",
        status="success",
        answer="42",
    )
    manager.handle(Action(type="followup_with_capture", payload={"text": "fix"}, source="test"))
    assert manager.state == "await_followup_shot"
    assert manager.pending_followup is not None
    manager.pending_followup.started_at -= 10
    manager._reconcile_timeouts()
    assert manager.state == "idle"


def test_followup_shot_requires_prior_answer(mgr):
    manager, _store, _q, _settings = mgr
    manager.handle(Action(type="followup_with_capture", payload={"text": "fix"}, source="test"))
    assert manager.state == "idle"
    assert manager.pending_followup is None


def test_context_group_first(mgr):
    _manager, store, _q, _settings = mgr
    created = store.create_project("p1")
    project = store.get_project(created["id"])
    group = created["group"]
    store.insert_turn(
        question_group_id=group["id"],
        kind="capture",
        status="success",
        answer="42",
        user_text="",
    )
    text = pack_context(store, project=project, question_group=group, budget=8)
    assert "42" in text
    assert "Active project" in text


def test_context_includes_prior_group_digest(mgr):
    _manager, store, _q, _settings = mgr
    created = store.create_project("p1")
    project = store.get_project(created["id"])
    g1 = created["group"]
    store.insert_turn(
        question_group_id=g1["id"],
        kind="capture",
        status="success",
        answer="A" * 200,
    )
    g2 = store.create_question_group(project["id"], label="later")
    store.set_active(project["id"], g2["id"])
    text = pack_context(store, project=project, question_group=g2, budget=8)
    assert "Earlier question groups" in text
    # digest truncates answer to <=120
    for line in text.splitlines():
        if line.startswith("- ") and "A" in line:
            assert len(line) < 200


def test_undo_answer_vs_note(mgr):
    manager, store, _q, _settings = mgr
    created = store.create_project("p1")
    group = created["group"]
    store.insert_turn(
        question_group_id=group["id"],
        kind="capture",
        status="success",
        answer="first",
        user_text="",
    )
    store.insert_turn(
        question_group_id=group["id"],
        kind="note",
        status="success",
        answer=None,
        user_text="remember this",
    )
    manager.handle(Action(type="undo", source="test"))
    latest = store.latest_turn(group["id"])
    assert latest["kind"] == "capture"
    assert latest["status"] == "success"
    store.insert_turn(
        question_group_id=group["id"],
        kind="capture",
        status="success",
        answer="second",
        user_text="",
    )
    manager.handle(Action(type="undo", source="test"))
    latest = store.latest_answer_turn(group["id"])
    assert latest["answer"] == "first"


def test_uncertain_still_retryable(mgr):
    _manager, store, _q, _settings = mgr
    created = store.create_project("p1")
    group = created["group"]
    store.insert_turn(
        question_group_id=group["id"],
        kind="capture",
        status="uncertain",
        answer="No question found in the capture.",
    )
    latest = store.latest_answer_turn(group["id"])
    assert latest is not None
    assert latest["status"] == "uncertain"


def test_wipe_requires_confirm(mgr):
    manager, store, _q, _settings = mgr
    store.create_project("keep")
    manager.handle(Action(type="wipe", payload={"scope": "project", "confirm": "no"}, source="test"))
    assert store.get_active()[0] is not None
    manager.handle(Action(type="wipe", payload={"scope": "project", "confirm": "CONFIRM"}, source="test"))
    assert store.get_active()[0] is None


def test_empty_batch_close(mgr):
    manager, _store, _q, _settings = mgr
    manager.handle(Action(type="batch_start", source="test"))
    manager.handle(Action(type="batch_close", source="test"))
    assert manager.state == "idle"
    assert manager.batch is None


def test_telegram_offset_on_dispatcher(mgr):
    manager, store, _q, _settings = mgr
    manager.handle(Action(type="telegram_offset", payload={"offset": 42}, source="telegram"))
    assert store.get_telegram_offset() == 42


def test_new_project_auto_name(tmp_root):
    from assistant.db.store import Store

    settings = make_settings(tmp_root)
    store = Store(settings.memory_db)
    created = store.create_project()
    assert created["name"].startswith("project-")
    store.close()


def test_last_allowed_in_batch_open(mgr):
    manager, store, _q, _settings = mgr
    created = store.create_project("p")
    store.insert_turn(
        question_group_id=created["group"]["id"],
        kind="capture",
        status="success",
        answer="ok",
        telegram_message_id=99,
    )
    manager.handle(Action(type="batch_start", source="test"))
    assert manager.state == "batch_open"
    manager.handle(Action(type="last", source="test"))
    turn = store.latest_answer_turn(created["group"]["id"])
    # /last must not clobber original telegram threading id
    assert turn["telegram_message_id"] == 99


def test_project_switch_rolls_back_on_group_insert_failure(tmp_root, monkeypatch):
    import sqlite3
    import pytest
    from types import SimpleNamespace
    from assistant.db.store import Store

    store = Store(make_settings(tmp_root).memory_db)
    try:
        first = store.create_project("first")
        ids = iter(["aabbccddeeff", first["group"]["id"]])
        monkeypatch.setattr("assistant.db.store.uuid.uuid4", lambda: SimpleNamespace(hex=next(ids)))
        with pytest.raises(sqlite3.IntegrityError):
            store.create_project("second", archive_active=True)
        assert store.get_active() == (first["id"], first["group"]["id"])
        assert store.get_project(first["id"])["status"] == "active"
        assert store.get_project("aabbccddeeff") is None
    finally:
        store.close()


def test_project_switch_archives_previous_project(mgr):
    manager, store, _queue, _settings = mgr
    first = store.create_project("first")
    manager.handle(Action(type="new_project", payload={"name": "second"}, source="test"))
    pid, gid = store.get_active()
    assert pid != first["id"]
    assert store.get_project(pid)["name"] == "second"
    assert store.get_project(first["id"])["status"] == "archived"
    assert gid != first["group"]["id"]


def test_stale_summary_commit_is_ignored(mgr):
    manager, _store, _queue, _settings = mgr
    manager._summary_generation = 5
    manager._summary_inflight = True
    manager._summary_commit(Action(type="summary_commit", payload={"generation": 4}, source="system"))
    assert manager._summary_inflight is True
    assert manager._summary_generation == 5
