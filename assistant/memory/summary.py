"""Bounded project summaries and optional model refinement."""
from __future__ import annotations
import json
import time
from dataclasses import asdict, dataclass, field
from assistant.llm.client import _extract_usage
from assistant.llm.prompts import PROMPT_SUMMARY_V1, PROMPT_VERSIONS

@dataclass
class SummaryPolicy:
    enabled_llm: bool = False
    max_chars: int = 900
    min_interval_seconds: float = 20
    min_new_turns: int = 1
    force_on_correction: bool = True
    model: str = ""
    timeout_seconds: float = 60

@dataclass
class SummaryState:
    text: str = ""
    structured: dict = field(default_factory=dict)
    source: str = "none"
    prompt_version: str = ""
    revision: int = 0
    last_turn_id: str = ""
    last_turn_created_at: str = ""
    updated_at: float = 0
    error: str = ""

def state_to_meta(state):
    return asdict(state)

def meta_to_state(meta, text=""):
    values = {k: v for k, v in (meta or {}).items() if k in SummaryState.__dataclass_fields__}
    values.setdefault("text", text)
    return SummaryState(**values)

def extract_json_object(raw):
    decoder = json.JSONDecoder()
    for i, char in enumerate(raw):
        if char == "{":
            try:
                result, _ = decoder.raw_decode(raw[i:])
            except ValueError:
                continue
            if isinstance(result, dict):
                return result
    raise ValueError("No JSON object in summary response")

def validate_structured(data):
    if not isinstance(data, dict) or not isinstance(data.get("headline"), str) or not data["headline"].strip():
        raise ValueError("Summary must contain a headline")
    result = {}
    for key in ("headline", "working_theory", "next_hint"):
        value = data.get(key, "")
        if not isinstance(value, str):
            raise ValueError(f"Invalid summary field {key}")
        result[key] = value.strip()[:600]
    for key in ("topics", "open_threads", "corrections", "risks"):
        value = data.get(key, [])
        if not isinstance(value, list) or any(not isinstance(item, str) for item in value):
            raise ValueError(f"Invalid summary field {key}")
        result[key] = [item.strip()[:300] for item in value[:6]]
    answers = data.get("confirmed_answers", [])
    if not isinstance(answers, list):
        raise ValueError("Invalid confirmed_answers")
    result["confirmed_answers"] = []
    for item in answers[:6]:
        if not isinstance(item, dict) or any(not isinstance(item.get(k), str) for k in ("label", "answer")):
            raise ValueError("Invalid confirmed answer")
        result["confirmed_answers"].append({k: item[k].strip()[:300] for k in ("label", "answer")})
    return result

def deterministic_structured(name, recent, *, digests=()):
    answers, corrections = [], []
    for turn in recent:
        if turn.get("status") not in {"success", "uncertain"}:
            continue
        if turn.get("answer") and turn.get("status") == "success":
            answers.append({"label": str(turn.get("user_text") or turn.get("kind") or "Prior response"),
                            "answer": str(turn["answer"])})
        if turn.get("kind") in {"retry", "followup", "followup_with_capture"} and turn.get("user_text"):
            corrections.append(str(turn["user_text"]))
    return validate_structured({"headline": name or "Project",
                                "working_theory": "Earlier questions: " + "; ".join(digests) if digests else "",
                                "confirmed_answers": answers, "corrections": corrections})

def format_summary_for_context(state, *, max_chars=900):
    data = state.structured
    if not data:
        return state.text[:max_chars]
    parts = [data.get("headline", ""), data.get("working_theory", "")]
    for item in data.get("confirmed_answers", []):
        parts.append(f"{item['label']}: {item['answer']}")
    for key in ("topics", "corrections", "open_threads", "risks"):
        if data.get(key):
            parts.append(f"{key.replace('_', ' ').capitalize()}: " + "; ".join(data[key]))
    parts.append(data.get("next_hint", ""))
    return "\n".join(p for p in parts if p)[:max_chars]

def deterministic_summary(name, recent):
    return format_summary_for_context(SummaryState(structured=deterministic_structured(name, recent)))

def build_updated_state(*, previous, structured, source, prompt_version, newest_turn=None, max_chars=900, error=""):
    newest_turn = newest_turn or {}
    state = SummaryState(structured=validate_structured(structured), source=source,
                         prompt_version=prompt_version, revision=previous.revision + 1,
                         last_turn_id=newest_turn.get("id") or previous.last_turn_id,
                         last_turn_created_at=newest_turn.get("created_at") or previous.last_turn_created_at,
                         updated_at=time.time(), error=error)
    state.text = format_summary_for_context(state, max_chars=max_chars)
    return state

def should_run_llm_summary(*, policy, state, new_turns, force=False):
    if not policy.enabled_llm:
        return False, "disabled"
    if not new_turns:
        return False, "no_new_turns"
    if force:
        return True, "forced"
    if policy.force_on_correction and any(t.get("kind") in {"retry", "followup", "followup_with_capture"} for t in new_turns):
        return True, "correction_overrides_interval"
    if len(new_turns) < policy.min_new_turns:
        return False, "too_few_turns"
    if state.source == "llm" and time.time() - state.updated_at < policy.min_interval_seconds:
        return False, "rate_limited"
    return True, "ready"

def build_summary_user_payload(*, project, previous, new_turns, digests=()):
    turns = [{k: str(turn.get(k) or "")[:2000] for k in ("kind", "status", "user_text", "answer")}
             for turn in new_turns]
    return ("Project: " + str(project.get("name") or "")[:200] +
            "\nPrevious structured summary JSON:\n" + json.dumps(previous.structured, ensure_ascii=False) +
            "\nNew turns since last summary:\n" + json.dumps(turns, ensure_ascii=False) +
            "\nEarlier group digests:\n" + json.dumps(list(digests), ensure_ascii=False))

def run_llm_structured_summary(client, *, model, user_payload):
    response = client.responses.create(model=model, input=[
        {"role": "developer", "content": PROMPT_SUMMARY_V1},
        {"role": "user", "content": user_payload},
    ])
    return (validate_structured(extract_json_object(response.output_text)),
            PROMPT_VERSIONS["summary"], _extract_usage(response))
