from __future__ import annotations

import json
import time

from assistant.memory.summary import (
    SummaryPolicy,
    SummaryState,
    build_updated_state,
    deterministic_structured,
    extract_json_object,
    format_summary_for_context,
    should_run_llm_summary,
    validate_structured,
)
from assistant.processes.base import ProcessManager
from assistant.queue import Action, ActionQueue
from assistant.db.store import Store
from tests.conftest import make_settings


def test_extract_json_from_fenced_block():
    raw = """```json
{"headline": "Binary search MCQ", "working_theory": "User correcting option B", "topics": ["mcq"],
 "confirmed_answers": [{"label": "q1", "answer": "A"}], "open_threads": [], "corrections": ["B->A"],
 "risks": [], "next_hint": "Keep option A"}
```"""
    data = extract_json_object(raw)
    structured = validate_structured(data)
    assert structured["headline"].startswith("Binary")
    assert structured["confirmed_answers"][0]["answer"] == "A"


def test_validate_rejects_empty():
    try:
        validate_structured({"topics": ["x"]})
        assert False, "expected ValueError"
    except ValueError:
        pass


def test_should_run_rate_limit_and_correction_override():
    policy = SummaryPolicy(enabled_llm=True, min_interval_seconds=60, min_new_turns=1)
    state = SummaryState(source="llm", updated_at=time.time())
    ok, reason = should_run_llm_summary(
        policy=policy,
        state=state,
        new_turns=[{"kind": "capture"}],
    )
    assert not ok and reason == "rate_limited"
    ok, reason = should_run_llm_summary(
        policy=policy,
        state=state,
        new_turns=[{"kind": "retry"}],
    )
    assert ok and reason == "correction_overrides_interval"


def test_format_summary_bounded():
    state = build_updated_state(
        previous=SummaryState(),
        structured=deterministic_structured(
            "p",
            [{"kind": "capture", "status": "success", "answer": "X" * 500, "user_text": "q"}],
        ),
        source="deterministic",
        prompt_version="deterministic",
        newest_turn={"id": "t1", "created_at": "2026-01-01"},
        max_chars=120,
    )
    text = format_summary_for_context(state, max_chars=120)
    assert len(text) <= 120


def test_llm_summary_commit_path(tmp_root):
    settings = make_settings(tmp_root, memory_summary_llm=True)
    store = Store(settings.memory_db)
    q = ActionQueue()

    class Client:
        class responses:
            @staticmethod
            def create(**kwargs):
                class R:
                    output_text = json.dumps(
                        {
                            "headline": "Sorting homework",
                            "topics": ["algorithms"],
                            "working_theory": "User is iterating on a merge-sort question.",
                            "confirmed_answers": [{"label": "complexity", "answer": "O(n log n)"}],
                            "open_threads": ["edge case empty array"],
                            "corrections": ["said O(n) then corrected"],
                            "risks": ["screenshot cropped"],
                            "next_hint": "Watch for empty-input follow-ups",
                        }
                    )
                    usage = {"input_tokens": 11, "output_tokens": 22, "total_tokens": 33}

                return R()

    mgr = ProcessManager(settings, store, Client(), q)  # type: ignore[arg-type]
    created = store.create_project("sum-test")
    store.insert_turn(
        question_group_id=created["group"]["id"],
        kind="capture",
        status="success",
        answer="O(n)",
        user_text="complexity?",
    )
    mgr._refresh_summary(created["id"], created["group"]["id"], force=True)
    # Deterministic seed first
    project = store.get_project(created["id"])
    assert project and project["summary"]

    # Process summarize_project then wait for async summary_commit
    action = q.get(timeout=1)
    assert action and action.type == "summarize_project"
    mgr.handle(action)
    commit = None
    for _ in range(50):
        commit = q.get(timeout=0.2)
        if commit:
            break
    assert commit and commit.type == "summary_commit"
    mgr.handle(commit)
    project = store.get_project(created["id"])
    assert project is not None
    assert "Sorting homework" in project["summary"]
    assert project["summary_meta"]["source"] == "llm"
    assert project["summary_meta"]["structured"]["topics"] == ["algorithms"]
    store.close()


def test_summary_failure_falls_back(tmp_root):
    settings = make_settings(tmp_root, memory_summary_llm=True)
    store = Store(settings.memory_db)
    q = ActionQueue()

    class Boom:
        class responses:
            @staticmethod
            def create(**kwargs):
                raise RuntimeError("api down")

    mgr = ProcessManager(settings, store, Boom(), q)  # type: ignore[arg-type]
    created = store.create_project("sum-fail")
    store.insert_turn(
        question_group_id=created["group"]["id"],
        kind="capture",
        status="success",
        answer="42",
    )
    mgr._refresh_summary(created["id"], created["group"]["id"], force=True)
    action = q.get(timeout=1)
    mgr.handle(action)
    commit = None
    for _ in range(50):
        commit = q.get(timeout=0.2)
        if commit:
            break
    assert commit is not None
    mgr.handle(commit)
    project = store.get_project(created["id"])
    assert project is not None
    assert project["summary_meta"]["source"] == "llm_fallback"
    assert "42" in project["summary"] or project["summary"]
    store.close()
