from assistant.queue import Action, ActionQueue, PROTECTED


def test_debounce_hotkey():
    q = ActionQueue(debounce_ms=300)
    assert q.enqueue(Action(type="capture", source="hotkey"))
    assert not q.enqueue(Action(type="capture", source="hotkey"))


def test_cancel_not_dropped_when_full():
    q = ActionQueue(max_depth=2, debounce_ms=0)
    assert q.enqueue(Action(type="capture", source="test"))
    assert q.enqueue(Action(type="followup", source="test", payload={"text": "x"}))
    assert q.enqueue(Action(type="cancel", source="test"))
    types = []
    while True:
        a = q.get(timeout=0.01)
        if a is None:
            break
        types.append(a.type)
    assert "cancel" in types


def test_timeout_not_dropped_when_full():
    q = ActionQueue(max_depth=2, debounce_ms=0)
    assert q.enqueue(Action(type="capture", source="test"))
    assert q.enqueue(Action(type="followup", source="test", payload={"text": "x"}))
    assert q.enqueue(
        Action(type="timeout", source="timer", payload={"kind": "llm", "generation": 1})
    )
    types = [a.type for a in _drain(q)]
    assert "timeout" in types


def test_status_help_last_protected():
    for t in ("status", "help", "last"):
        assert t in PROTECTED
        q = ActionQueue(max_depth=1, debounce_ms=0)
        q.enqueue(Action(type="capture", source="test"))
        assert q.enqueue(Action(type=t, source="test"))
        types = [a.type for a in _drain(q)]
        assert t in types


def test_drop_oldest_mutating_when_full():
    q = ActionQueue(max_depth=2, debounce_ms=0)
    q.enqueue(Action(type="capture", source="test", action_id="a1"))
    q.enqueue(Action(type="note", source="test", payload={"text": "n"}, action_id="a2"))
    q.enqueue(Action(type="explain", source="test", action_id="a3"))
    ids = [a.action_id for a in _drain(q)]
    assert "a1" not in ids  # oldest mutating dropped
    assert "a3" in ids


def _drain(q: ActionQueue) -> list[Action]:
    out = []
    while True:
        a = q.get(timeout=0.01)
        if a is None:
            break
        out.append(a)
    return out
