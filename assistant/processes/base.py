from __future__ import annotations

import threading
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from openai import OpenAI

from assistant.config import Settings
from assistant.db.store import Store
from assistant.delivery.clipboard import copy_text
from assistant.delivery.telegram_out import send_telegram
from assistant.llm.client import CancelFlag, CancelledError, run_inference
from assistant.logging_setup import (
    log_answer_block,
    log_detail,
    log_error,
    log_exception,
    log_info,
    log_section,
    log_warn,
)
from assistant.media.artifacts import save_capture_artifacts
from assistant.media.capture import capture_region
from assistant.media.images import compress_for_upload
from assistant.memory.context import pack_context
from assistant.memory.summary import (
    SummaryPolicy,
    build_summary_user_payload,
    build_updated_state,
    deterministic_structured,
    deterministic_summary,
    format_summary_for_context,
    meta_to_state,
    run_llm_structured_summary,
    should_run_llm_summary,
    state_to_meta,
)
from assistant.queue import Action, ActionQueue


@dataclass
class BatchState:
    batch_id: str
    group_id: str
    paths: list[Path] = field(default_factory=list)
    png_bytes: list[bytes] = field(default_factory=list)


@dataclass
class PendingFollowup:
    text: str
    started_at: float
    parent_turn_id: str | None = None
    generation: int = 0


class ProcessManager:
    def __init__(
        self,
        settings: Settings,
        store: Store,
        client: OpenAI,
        queue: ActionQueue,
        notify: Callable[[str], None] | None = None,
    ) -> None:
        self.settings = settings
        self.store = store
        self.client = client
        self.queue = queue
        self.notify = notify or (lambda _msg: None)
        self.state = "idle"
        self.batch: BatchState | None = None
        self.pending_followup: PendingFollowup | None = None
        self.cancel_flag = CancelFlag()
        self._llm_started_at: float | None = None
        self._llm_generation = 0
        self._followup_generation = 0
        self._timer_threads: list[threading.Thread] = []
        self._summary_inflight = False
        self._summary_dirty: dict[str, Any] | None = None
        self._summary_generation = 0

    # ---- public API ----
    def handle(self, action: Action) -> None:
        self._reconcile_timeouts()
        atype = action.type
        log_info("PROCESS", "Action %s from %s id=%s state=%s", atype, action.source, action.action_id, self.state)

        if atype == "telegram_offset":
            offset = int(action.payload.get("offset") or 0)
            self.store.set_telegram_offset(offset)
            return
        if atype == "summary_commit":
            self._summary_commit(action)
            return
        if atype == "summarize_project":
            self._summarize_project(action)
            return
        if atype in {"status", "help", "last"}:
            getattr(self, f"_do_{atype}")(action)
            return
        if atype in {"cancel", "timeout"}:
            self._do_cancel(action)
            return

        if self.state == "llm_busy":
            log_warn("BUSY", "Ignored %s while llm_busy", atype)
            self.notify("BUSY: model is still working. Try /status or /cancel.")
            return

        if self.state == "batch_open":
            if atype in {"capture", "batch_add"}:
                self._batch_add(action)
                return
            if atype == "batch_close":
                self._batch_close(action)
                return
            if atype == "batch_cancel":
                self._batch_cancel(action)
                return
            if atype == "retry_new":
                log_warn("BATCH", "retry_new rejected while batch open — close/cancel first")
                self.notify("Close or cancel the batch before retry_new.")
                return
            log_warn("BATCH", "Rejected %s while batch_open", atype)
            self.notify(f"Batch open — cannot run {atype}. Close or cancel first.")
            return

        if self.state == "await_followup_shot":
            if atype == "capture":
                self._followup_with_shot_capture(action)
                return
            log_warn("FOLLOWUP", "Waiting for capture shot; rejected %s", atype)
            self.notify("Waiting for a follow-up screenshot. Press capture or /cancel.")
            return

        # idle
        handlers = {
            "capture": self._single_capture,
            "batch_start": self._batch_start,
            "followup": self._followup,
            "followup_with_capture": self._followup_with_capture_start,
            "retry": self._retry,
            "retry_new": self._retry_new,
            "explain": self._explain,
            "new_project": self._new_project,
            "new_question": self._new_question,
            "note": self._note,
            "undo": self._undo,
            "wipe": self._wipe,
            "rename": self._rename,
            "batch_close": lambda a: log_warn("BATCH", "No batch open"),
            "batch_cancel": lambda a: log_warn("BATCH", "No batch open"),
        }
        handler = handlers.get(atype)
        if handler is None:
            log_warn("PROCESS", "Unknown action %s", atype)
            return
        handler(action)

    def _reconcile_timeouts(self) -> None:
        now = time.time()
        if self.state == "await_followup_shot" and self.pending_followup:
            if now - self.pending_followup.started_at >= self.settings.followup_shot_timeout_seconds:
                log_warn("FOLLOWUP", "Follow-up shot timed out")
                self.pending_followup = None
                self.state = "idle"
                self.notify("Follow-up shot timed out; cancelled.")
        if self.state == "llm_busy" and self._llm_started_at:
            if now - self._llm_started_at >= self.settings.llm_timeout_seconds:
                log_warn("MODEL", "LLM wall-clock timeout — signalling cancel")
                self.cancel_flag.set()

    def _schedule_timeout(
        self,
        delay: float,
        *,
        kind: str,
        generation: int,
    ) -> None:
        """Timers only enqueue; never mutate process state from the timer thread."""

        def _run() -> None:
            time.sleep(delay)
            self.queue.enqueue(
                Action(
                    type="timeout",
                    source="timer",
                    payload={"kind": kind, "generation": generation},
                )
            )

        t = threading.Thread(target=_run, daemon=True)
        t.start()
        self._timer_threads.append(t)

    # ---- shared helpers ----
    def _ensure(self) -> tuple[dict[str, Any], dict[str, Any]]:
        return self.store.ensure_project_and_group()

    def _context(self, project: dict[str, Any], group: dict[str, Any]) -> str:
        if not self.settings.memory_enabled:
            return f"Active project: {project.get('name')} | Active group: {group.get('id')}"
        return pack_context(
            self.store,
            project=project,
            question_group=group,
            budget=self.settings.memory_recent_turns,
            summary_max_chars=self.settings.memory_summary_max_chars,
        )

    def _summary_policy(self) -> SummaryPolicy:
        return SummaryPolicy(
            enabled_llm=self.settings.memory_summary_llm,
            max_chars=self.settings.memory_summary_max_chars,
            min_interval_seconds=float(self.settings.memory_summary_min_interval_seconds),
            min_new_turns=self.settings.memory_summary_min_new_turns,
            force_on_correction=True,
            model=self.settings.memory_summary_model or self.settings.openai_model,
            timeout_seconds=min(60.0, float(self.settings.llm_timeout_seconds)),
        )

    def _grab(self) -> bytes:
        try:
            png = capture_region(self.settings.region)
            if self.settings.capture_debug:
                try:
                    from assistant.media.capture import save_debug_thumb

                    path = save_debug_thumb(self.settings.capture_dir)
                    log_info("CAPTURE", "CAPTURE_DEBUG desktop thumb saved to %s", path)
                except Exception:
                    pass
            return png
        except Exception:
            if self.settings.capture_debug:
                try:
                    from assistant.media.capture import save_debug_thumb

                    path = save_debug_thumb(self.settings.capture_dir)
                    log_warn("CAPTURE", "Debug desktop thumb saved to %s", path)
                except Exception:
                    pass
            raise

    def _compress_many(self, pngs: list[bytes]) -> tuple[list[bytes], int]:
        uploads = [
            compress_for_upload(
                png,
                max_edge=self.settings.image_max_edge,
                jpeg_quality=self.settings.image_jpeg_quality,
            )
            for png in pngs
        ]
        return uploads, sum(len(u) for u in uploads)

    def _deliver(
        self,
        turn_id: str,
        answer: str,
        *,
        bind_telegram_message_id: bool = True,
    ) -> None:
        """Delivery contract: answer already persisted → clipboard → Telegram → flags."""
        log_answer_block(answer)
        ok_clip = copy_text(answer)
        self.store.update_turn(turn_id, delivered_clipboard=ok_clip)
        log_info("DELIVER", "Clipboard %s", "ok" if ok_clip else "failed")

        if self.settings.telegram_enabled:
            try:
                msg_id = send_telegram(
                    bot_token=self.settings.telegram_bot_token,
                    chat_id=self.settings.telegram_chat_id,
                    body=answer,
                    max_chars=self.settings.telegram_max_chars,
                )
                fields: dict[str, Any] = {"delivered_telegram": True}
                if bind_telegram_message_id and msg_id is not None:
                    fields["telegram_message_id"] = msg_id
                else:
                    # Resend (/last): keep original threading id; store resent id in meta.
                    turn = self.store.get_turn(turn_id)
                    meta = dict((turn or {}).get("meta") or {})
                    meta["last_resent_telegram_message_id"] = msg_id
                    fields["meta"] = meta
                self.store.update_turn(turn_id, **fields)
                log_info("TELEGRAM", "Sent message_id=%s", msg_id)
            except Exception:
                log_exception("TELEGRAM", "Telegram delivery failed")
                self.store.update_turn(turn_id, delivered_telegram=False)
        else:
            log_info("DELIVER", "Telegram skipped (disabled)")

    def _refresh_summary(
        self,
        project_id: str,
        group_id: str,
        *,
        trigger_turn_id: str | None = None,
        force: bool = False,
    ) -> None:
        """Write an immediate summary seed, then optionally schedule LLM refinement.

        Important: do not advance the LLM turn cursor here. Only summary_commit does,
        so async refinement still sees the new turns as a delta.
        """
        if not self.settings.memory_enabled:
            return
        project = self.store.get_project(project_id)
        if not project:
            return
        recent = self.store.turns_for_group(group_id, limit=8)
        digests = self.store.prior_group_digests(project_id, group_id, limit=6)
        previous = meta_to_state(project.get("summary_meta"), project.get("summary") or "")
        structured = deterministic_structured(project["name"], recent, digests=digests)
        det_text = format_summary_for_context(
            build_updated_state(
                previous=previous,
                structured=structured,
                source="deterministic",
                prompt_version="deterministic",
                newest_turn=recent[0] if recent else None,
                max_chars=self.settings.memory_summary_max_chars,
            ),
            max_chars=self.settings.memory_summary_max_chars,
        )

        if previous.source == "llm" and previous.text:
            # Keep high-quality LLM text visible until refine commits.
            text = previous.text
            source = "llm"
            structured_keep = previous.structured or structured
            prompt_version = previous.prompt_version
            revision = previous.revision
        else:
            text = det_text or deterministic_summary(project["name"], recent)
            source = "deterministic"
            structured_keep = structured
            prompt_version = "deterministic"
            revision = previous.revision + (0 if previous.source == "deterministic" else 1)

        seed_meta = state_to_meta(previous)
        seed_meta.update(
            {
                "text": text,
                "structured": structured_keep,
                "source": source,
                "prompt_version": prompt_version,
                "revision": revision,
                # Preserve cursor for incremental LLM deltas.
                "last_turn_id": previous.last_turn_id,
                "last_turn_created_at": previous.last_turn_created_at,
                "updated_at": previous.updated_at or time.time(),
                "pending_llm": bool(self.settings.memory_summary_llm),
            }
        )
        self.store.update_summary(project_id, text, summary_meta=seed_meta)

        if not self.settings.memory_summary_llm:
            return
        self.queue.enqueue(
            Action(
                type="summarize_project",
                source="system",
                payload={
                    "project_id": project_id,
                    "group_id": group_id,
                    "trigger_turn_id": trigger_turn_id,
                    "force": force,
                },
            )
        )

    def _summarize_project(self, action: Action) -> None:
        if not self.settings.memory_enabled or not self.settings.memory_summary_llm:
            return
        project_id = action.payload.get("project_id")
        group_id = action.payload.get("group_id")
        force = bool(action.payload.get("force"))
        if not project_id:
            return
        if self._summary_inflight:
            self._summary_dirty = dict(action.payload)
            log_detail("MEMORY", "Summary coalesced (inflight)")
            return

        project = self.store.get_project(project_id)
        if not project:
            return
        previous = meta_to_state(project.get("summary_meta"), project.get("summary") or "")
        new_turns = self.store.project_turns_since(
            project_id, after_turn_id=previous.last_turn_id, limit=30
        )
        policy = self._summary_policy()
        ok, reason = should_run_llm_summary(
            policy=policy, state=previous, new_turns=new_turns, force=force
        )
        if not ok:
            log_detail("MEMORY", "Skip LLM summary (%s)", reason)
            return

        digests = self.store.prior_group_digests(
            project_id, group_id or "", limit=8
        ) if group_id else []
        # If no prior LLM summary, seed structured from deterministic first.
        if not previous.structured or previous.source in {"none", "deterministic", "deterministic_pending_llm"}:
            recent = self.store.turns_for_group(group_id, limit=8) if group_id else new_turns[:8]
            previous.structured = deterministic_structured(
                project["name"], recent, digests=digests
            )

        payload = build_summary_user_payload(
            project=project,
            previous=previous,
            new_turns=new_turns,
            digests=digests,
        )
        self._summary_inflight = True
        self._summary_generation += 1
        generation = self._summary_generation
        model = policy.model
        newest = new_turns[0] if new_turns else None

        def worker() -> None:
            try:
                structured, prompt_version, usage = run_llm_structured_summary(
                    self.client,
                    model=model,
                    user_payload=payload,
                )
                self.queue.enqueue(
                    Action(
                        type="summary_commit",
                        source="system",
                        payload={
                            "project_id": project_id,
                            "generation": generation,
                            "ok": True,
                            "structured": structured,
                            "prompt_version": prompt_version,
                            "usage": usage,
                            "newest_turn": newest,
                            "previous_meta": state_to_meta(previous),
                        },
                    )
                )
            except Exception as exc:  # noqa: BLE001
                self.queue.enqueue(
                    Action(
                        type="summary_commit",
                        source="system",
                        payload={
                            "project_id": project_id,
                            "generation": generation,
                            "ok": False,
                            "error": str(exc),
                            "newest_turn": newest,
                            "previous_meta": state_to_meta(previous),
                            "group_id": group_id,
                        },
                    )
                )

        threading.Thread(target=worker, name="summary-llm", daemon=True).start()
        log_info("MEMORY", "LLM summary started model=%s turns=%s reason=%s", model, len(new_turns), reason)

    def _summary_commit(self, action: Action) -> None:
        generation = int(action.payload.get("generation") or 0)
        if generation != self._summary_generation:
            log_detail("MEMORY", "Ignoring stale summary_commit gen=%s", generation)
            return
        self._summary_inflight = False
        project_id = action.payload.get("project_id")
        if not project_id:
            return
        project = self.store.get_project(project_id)
        if not project:
            return
        previous = meta_to_state(
            action.payload.get("previous_meta") or project.get("summary_meta"),
            project.get("summary") or "",
        )
        newest = action.payload.get("newest_turn")
        if action.payload.get("ok"):
            state = build_updated_state(
                previous=previous,
                structured=action.payload.get("structured") or {},
                source="llm",
                prompt_version=str(action.payload.get("prompt_version") or ""),
                newest_turn=newest,
                max_chars=self.settings.memory_summary_max_chars,
            )
            meta = state_to_meta(state)
            meta["pending_llm"] = False
            self.store.update_summary(project_id, state.text, summary_meta=meta)
            usage = action.payload.get("usage") or {}
            log_info(
                "MEMORY",
                "LLM summary committed rev=%s chars=%s tokens=%s",
                state.revision,
                len(state.text),
                usage.get("total_tokens"),
            )
            self._write_metrics(
                {
                    "kind": "project_summary",
                    "project_id": project_id,
                    "source": "llm",
                    "revision": state.revision,
                    "prompt_version": state.prompt_version,
                    "usage": usage,
                    "chars": len(state.text),
                }
            )
        else:
            error = str(action.payload.get("error") or "unknown")
            log_warn("MEMORY", "LLM summary failed — keeping deterministic/prior: %s", error)
            group_id = action.payload.get("group_id")
            recent = self.store.turns_for_group(group_id, limit=8) if group_id else []
            digests = (
                self.store.prior_group_digests(project_id, group_id, limit=6) if group_id else []
            )
            structured = previous.structured or deterministic_structured(
                project["name"], recent, digests=digests
            )
            state = build_updated_state(
                previous=previous,
                structured=structured,
                source="llm_fallback",
                prompt_version=previous.prompt_version or "deterministic",
                newest_turn=newest,
                max_chars=self.settings.memory_summary_max_chars,
                error=error[:300],
            )
            # On failure keep previous text if it was an LLM summary.
            if previous.source == "llm" and previous.text:
                state.text = previous.text
                state.structured = previous.structured
            else:
                state.text = deterministic_summary(project["name"], recent) or state.text
            meta = state_to_meta(state)
            meta["pending_llm"] = False
            self.store.update_summary(project_id, state.text, summary_meta=meta)

        dirty = self._summary_dirty
        self._summary_dirty = None
        if dirty:
            self.queue.enqueue(
                Action(type="summarize_project", source="system", payload=dirty)
            )

    def _pump_while_llm(self, done: threading.Event) -> None:
        """Keep processing cancel/status/help/last while inference runs off-thread."""
        while not done.is_set():
            nested = self.queue.get(timeout=0.2)
            if nested is None:
                self._reconcile_timeouts()
                continue
            ntype = nested.type
            if ntype == "telegram_offset":
                self.store.set_telegram_offset(int(nested.payload.get("offset") or 0))
            elif ntype == "summary_commit":
                self._summary_commit(nested)
            elif ntype == "summarize_project":
                self._summarize_project(nested)
            elif ntype in {"cancel", "timeout"}:
                self._do_cancel(nested)
            elif ntype in {"status", "help", "last"}:
                getattr(self, f"_do_{ntype}")(nested)
            else:
                log_warn("BUSY", "Ignored %s while llm_busy", ntype)
                self.notify("BUSY: model is still working. Try /status or /cancel.")

    def _run_llm(
        self,
        *,
        action: Action,
        kind: str,
        pngs: list[bytes],
        user_text: str | None,
        mode: str = "answer",
        parent_turn_id: str | None = None,
        image_paths: list[str] | None = None,
    ) -> None:
        project, group = self._ensure()
        self.state = "llm_busy"
        self.cancel_flag.clear()
        self._llm_started_at = time.time()
        self._llm_generation += 1
        llm_gen = self._llm_generation
        self._schedule_timeout(
            self.settings.llm_timeout_seconds,
            kind="llm",
            generation=llm_gen,
        )

        uploads, bytes_uploaded = self._compress_many(pngs) if pngs else ([], 0)
        context = self._context(project, group)
        turn = self.store.insert_turn(
            question_group_id=group["id"],
            parent_turn_id=parent_turn_id,
            action_id=action.action_id,
            kind=kind,
            status="pending",
            user_text=user_text,
            answer=None,
            image_paths=image_paths or [],
            model=self.settings.openai_model,
            image_count=len(pngs),
            bytes_uploaded=bytes_uploaded,
        )

        outcome: dict[str, Any] = {
            "answer": None,
            "prompt_version": None,
            "usage": None,
            "error": None,
            "cancelled": False,
        }
        done = threading.Event()

        def worker() -> None:
            try:
                answer, prompt_version, usage = run_inference(
                    self.client,
                    model=self.settings.openai_model,
                    images=uploads,
                    user_text=user_text,
                    session_context=context,
                    mode=mode,
                    is_cancelled=self.cancel_flag.is_set,
                )
                outcome["answer"] = answer
                outcome["prompt_version"] = prompt_version
                outcome["usage"] = usage
            except CancelledError:
                outcome["cancelled"] = True
            except Exception as exc:  # noqa: BLE001 — surfaced to dispatcher thread
                outcome["error"] = exc
            finally:
                done.set()

        try:
            log_info("MODEL", "Calling %s images=%s mode=%s", self.settings.openai_model, len(uploads), mode)
            threading.Thread(target=worker, name="llm-worker", daemon=True).start()
            self._pump_while_llm(done)

            if outcome["cancelled"] or self.cancel_flag.is_set():
                self.store.update_turn(turn["id"], status="cancelled", answer="[cancelled]")
                log_warn("DONE", "Cancelled action_id=%s", action.action_id)
                self.notify("Cancelled.")
            elif outcome["error"] is not None:
                exc = outcome["error"]
                log_error("ERROR", "LLM/process failed: %s", exc)
                message = f"Teaching Screen Assistant error: {exc}"
                self.store.update_turn(turn["id"], status="error", answer=message)
                copy_text(message)
                self.notify(message)
            else:
                answer = outcome["answer"] or ""
                prompt_version = outcome["prompt_version"]
                usage = outcome.get("usage")
                latency_ms = int((time.time() - self._llm_started_at) * 1000)
                uncertain = answer.lower().startswith("no question") or "unreadable" in answer.lower()
                status = "uncertain" if uncertain else "success"
                # Persist final answer/status before delivery channels.
                self.store.update_turn(
                    turn["id"],
                    answer=answer,
                    status=status,
                    latency_ms=latency_ms,
                    prompt_version=prompt_version,
                    bytes_uploaded=bytes_uploaded,
                )
                self._deliver(turn["id"], answer, bind_telegram_message_id=True)
                self._refresh_summary(
                    project["id"],
                    group["id"],
                    trigger_turn_id=turn["id"],
                    force=kind in {"followup", "followup_with_capture", "retry", "explain"},
                )
                log_info(
                    "DONE",
                    "action_id=%s kind=%s images=%s bytes=%s latency_ms=%s",
                    action.action_id,
                    kind,
                    len(pngs),
                    bytes_uploaded,
                    latency_ms,
                )
                metrics: dict[str, Any] = {
                    "action_id": action.action_id,
                    "kind": kind,
                    "image_count": len(pngs),
                    "bytes_uploaded": bytes_uploaded,
                    "latency_ms": latency_ms,
                    "mode": self.settings.control_mode,
                    "status": status,
                    "prompt_version": prompt_version,
                }
                if usage:
                    metrics["usage"] = usage
                self._write_metrics(metrics)
        finally:
            self.state = "idle"
            self._llm_started_at = None
            self.cancel_flag.clear()

    def _write_metrics(self, row: dict[str, Any]) -> None:
        try:
            import json

            path = self.settings.log_dir / "metrics.jsonl"
            with path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(row, separators=(",", ":")) + "\n")
        except Exception:
            pass

    def _persist_pngs(self, pngs: list[bytes], kind: str) -> list[str]:
        paths: list[str] = []
        for png in pngs:
            meta = save_capture_artifacts(
                png,
                capture_dir=self.settings.capture_dir,
                history_dir=self.settings.history_dir,
                save=self.settings.save_capture,
                metadata={"kind": kind},
            )
            paths.append(meta["image_file"])
        return paths

    # ---- actions ----
    def _single_capture(self, action: Action) -> None:
        log_section("CAPTURE")
        try:
            png = self._grab()
        except Exception as exc:
            log_exception("CAPTURE", "Capture failed: %s", exc)
            self.notify(f"Capture failed: {exc}")
            return
        paths = self._persist_pngs([png], "capture")
        self._run_llm(
            action=action,
            kind="capture",
            pngs=[png],
            user_text=None,
            image_paths=paths,
        )

    def _batch_start(self, action: Action) -> None:
        project, group = self._ensure()
        batch_id = uuid.uuid4().hex[:10]
        (self.settings.batch_dir / batch_id).mkdir(parents=True, exist_ok=True)
        self.batch = BatchState(batch_id=batch_id, group_id=group["id"])
        self.state = "batch_open"
        msg = f"BATCH open 0/{self.settings.batch_max_images} id={batch_id}"
        log_info("BATCH", msg)
        self.notify(msg)

    def _batch_add(self, action: Action) -> None:
        if not self.batch:
            return
        if len(self.batch.png_bytes) >= self.settings.batch_max_images:
            log_warn("BATCH", "Max images reached")
            self.notify(f"Batch full ({self.settings.batch_max_images}). Close or cancel.")
            return
        try:
            png = self._grab()
        except Exception as exc:
            log_exception("CAPTURE", "Batch shot failed: %s", exc)
            self.notify(f"Capture failed: {exc}")
            return
        idx = len(self.batch.png_bytes) + 1
        path = self.settings.batch_dir / self.batch.batch_id / f"{idx:02d}.png"
        path.write_bytes(png)
        self.batch.png_bytes.append(png)
        self.batch.paths.append(path)
        msg = f"BATCH shots={len(self.batch.png_bytes)}/{self.settings.batch_max_images}"
        log_info("SHOT", msg)
        self.notify(msg)

    def _batch_close(self, action: Action) -> None:
        if not self.batch or not self.batch.png_bytes:
            log_warn("BATCH", "Empty batch close")
            self.notify("Batch empty — nothing to send.")
            self.batch = None
            self.state = "idle"
            return
        pngs = list(self.batch.png_bytes)
        paths = [str(p.relative_to(self.settings.capture_dir)).replace("\\", "/") for p in self.batch.paths]
        # Also mirror into history latest
        self._persist_pngs([pngs[-1]], "multi_capture")
        self.batch = None
        self._run_llm(
            action=action,
            kind="multi_capture",
            pngs=pngs,
            user_text="Multiple screenshots for one question.",
            image_paths=paths,
        )

    def _batch_cancel(self, action: Action) -> None:
        if self.batch:
            log_info("BATCH", "Cancelled batch %s", self.batch.batch_id)
            self.notify(f"Batch {self.batch.batch_id} cancelled.")
        self.batch = None
        self.state = "idle"

    def _followup(self, action: Action) -> None:
        text = (action.payload.get("text") or "").strip()
        if not text:
            log_warn("FOLLOWUP", "Empty followup text")
            return
        project, group = self._ensure()
        latest = self.store.latest_answer_turn(group["id"])
        if not latest:
            self.notify("No prior answer to follow up. Capture first.")
            return
        parent_id = action.payload.get("parent_turn_id")
        reply_msg_id = action.payload.get("reply_to_message_id")
        if not parent_id and reply_msg_id is not None:
            threaded = self.store.find_turn_by_telegram_message_id(int(reply_msg_id))
            if threaded:
                parent_id = threaded["id"]
        parent_id = parent_id or latest["id"]
        # Prefer images from the threaded parent when present.
        image_source = self.store.get_turn(parent_id) or latest
        pngs: list[bytes] = []
        paths = image_source.get("image_paths") or []
        for rel in paths:
            path = self.settings.capture_dir / rel
            if path.exists():
                pngs.append(path.read_bytes())
        user_text = f"Follow-up/correction regarding previous answer:\n{text}"
        self._run_llm(
            action=action,
            kind="followup",
            pngs=pngs,
            user_text=user_text,
            parent_turn_id=parent_id,
            image_paths=paths,
        )

    def _followup_with_capture_start(self, action: Action) -> None:
        text = (action.payload.get("text") or "").strip()
        if not text:
            self.notify("Provide follow-up text first.")
            return
        _, group = self._ensure()
        latest = self.store.latest_answer_turn(group["id"])
        if not latest:
            self.notify("No prior answer to follow up. Capture first.")
            return
        self._followup_generation += 1
        gen = self._followup_generation
        self.pending_followup = PendingFollowup(
            text=text,
            started_at=time.time(),
            parent_turn_id=latest["id"],
            generation=gen,
        )
        self.state = "await_followup_shot"
        self._schedule_timeout(
            self.settings.followup_shot_timeout_seconds,
            kind="followup_shot",
            generation=gen,
        )
        self.notify("Follow-up armed — capture a screenshot next.")
        log_info("FOLLOWUP", "Awaiting follow-up shot")

    def _followup_with_shot_capture(self, action: Action) -> None:
        pending = self.pending_followup
        self.pending_followup = None
        if not pending:
            self.state = "idle"
            return
        try:
            png = self._grab()
        except Exception as exc:
            self.state = "idle"
            log_exception("CAPTURE", "Follow-up capture failed: %s", exc)
            self.notify(f"Capture failed: {exc}")
            return
        paths = self._persist_pngs([png], "followup_with_capture")
        self._run_llm(
            action=action,
            kind="followup_with_capture",
            pngs=[png],
            user_text=f"Follow-up with new screenshot:\n{pending.text}",
            parent_turn_id=pending.parent_turn_id,
            image_paths=paths,
        )

    def _retry(self, action: Action) -> None:
        _, group = self._ensure()
        latest = self.store.latest_answer_turn(group["id"])
        if not latest:
            self.notify("Nothing to retry.")
            return
        paths = latest.get("image_paths") or []
        pngs: list[bytes] = []
        for rel in paths:
            path = self.settings.capture_dir / rel
            if path.exists():
                pngs.append(path.read_bytes())
        if not pngs:
            log_warn("RETRY", "Images missing — falling back to retry_new")
            self._retry_new(action)
            return
        self._run_llm(
            action=action,
            kind="retry",
            pngs=pngs,
            user_text="Previous answer was wrong. Re-solve carefully and return only the corrected final answer.",
            parent_turn_id=latest["id"],
            image_paths=paths,
        )

    def _retry_new(self, action: Action) -> None:
        try:
            png = self._grab()
        except Exception as exc:
            log_exception("CAPTURE", "retry_new capture failed: %s", exc)
            self.notify(f"Capture failed: {exc}")
            return
        paths = self._persist_pngs([png], "retry_new")
        _, group = self._ensure()
        latest = self.store.latest_answer_turn(group["id"])
        self._run_llm(
            action=action,
            kind="retry",
            pngs=[png],
            user_text="Previous answer was wrong. Fresh screenshot attached. Return only the corrected final answer.",
            parent_turn_id=latest["id"] if latest else None,
            image_paths=paths,
        )

    def _explain(self, action: Action) -> None:
        _, group = self._ensure()
        latest = self.store.latest_answer_turn(group["id"])
        if not latest:
            self.notify("Nothing to explain.")
            return
        paths = latest.get("image_paths") or []
        pngs: list[bytes] = []
        for rel in paths:
            path = self.settings.capture_dir / rel
            if path.exists():
                pngs.append(path.read_bytes())
        if not pngs:
            log_warn("EXPLAIN", "Images missing — explaining from text context only")
        self._run_llm(
            action=action,
            kind="explain",
            pngs=pngs,
            user_text="Explain the correct answer briefly.",
            mode="explain",
            parent_turn_id=latest["id"],
            image_paths=paths,
        )

    def _new_project(self, action: Action) -> None:
        active_p, _ = self.store.get_active()
        if active_p:
            self.store.archive_project(active_p)
        name = (action.payload.get("name") or "").strip() or None
        created = self.store.create_project(name)
        msg = f"New project: {created['name']} ({created['id']})"
        log_info("SESSION", msg)
        self.notify(msg)

    def _new_question(self, action: Action) -> None:
        project, _ = self._ensure()
        group = self.store.create_question_group(project["id"])
        self.store.set_active(project["id"], group["id"])
        msg = f"New question group: {group['id']}"
        log_info("SESSION", msg)
        self.notify(msg)
        if self.settings.memory_summary_llm:
            self.queue.enqueue(
                Action(
                    type="summarize_project",
                    source="system",
                    payload={
                        "project_id": project["id"],
                        "group_id": group["id"],
                        "force": True,
                    },
                )
            )

    def _note(self, action: Action) -> None:
        text = (action.payload.get("text") or "").strip()
        if not text:
            return
        _, group = self._ensure()
        self.store.insert_turn(
            question_group_id=group["id"],
            action_id=action.action_id,
            kind="note",
            status="success",
            user_text=text,
            answer=None,
        )
        log_info("MEMORY", "Note saved")
        self.notify("Note saved.")

    def _undo(self, action: Action) -> None:
        _, group = self._ensure()
        latest = self.store.latest_turn(group["id"])
        if not latest:
            self.notify("Nothing to undo.")
            return
        answer_kinds = {
            "capture",
            "multi_capture",
            "followup",
            "followup_with_capture",
            "retry",
            "explain",
        }
        if latest["kind"] == "note":
            self.store.supersede_turn(latest["id"])
            self.notify("Note undone.")
            return
        if latest["kind"] not in answer_kinds:
            self.notify("Cannot undo this turn type.")
            return
        self.store.supersede_turn(latest["id"])
        prev = self.store.latest_answer_turn(group["id"])
        if prev and prev.get("answer"):
            copy_text(prev["answer"])
            self.notify("Undone. Previous answer restored to clipboard.")
        else:
            self.notify("Undone.")

    def _wipe(self, action: Action) -> None:
        scope = (action.payload.get("scope") or "project").lower()
        confirm = (action.payload.get("confirm") or "").upper()
        if confirm != "CONFIRM":
            self.notify("Wipe requires CONFIRM. Example: /wipe project CONFIRM")
            return
        if scope == "all":
            self.store.wipe_all()
            self.notify("All memory wiped.")
            log_warn("MEMORY", "Wiped all projects")
            return
        project_id, _ = self.store.get_active()
        if not project_id:
            self.notify("No active project.")
            return
        self.store.wipe_project(project_id)
        self.notify("Active project wiped.")
        log_warn("MEMORY", "Wiped project %s", project_id)

    def _rename(self, action: Action) -> None:
        name = (action.payload.get("name") or "").strip()
        if not name:
            self.notify("Usage: :rename <name>")
            return
        project_id, _ = self.store.get_active()
        if not project_id:
            self.notify("No active project.")
            return
        self.store.rename_project(project_id, name)
        self.notify(f"Renamed project to {name}")

    def _do_status(self, action: Action) -> None:
        project_id, group_id = self.store.get_active()
        project = self.store.get_project(project_id) if project_id else None
        batch = (
            f"{len(self.batch.png_bytes)}/{self.settings.batch_max_images} id={self.batch.batch_id}"
            if self.batch
            else "closed"
        )
        summary_bit = "(none)"
        if project:
            meta = project.get("summary_meta") or {}
            src = meta.get("source") or ("text" if project.get("summary") else "none")
            pending = " pending" if meta.get("pending_llm") or self._summary_inflight else ""
            summary_bit = f"{src}{pending} rev={meta.get('revision', 0)}"
        lines = [
            f"Mode: {self.settings.control_mode}",
            f"State: {self.state}",
            f"Batch: {batch}",
            f"Project: {project['name'] if project else '(none)'}",
            f"Group: {group_id or '(none)'}",
            f"Summary: {summary_bit}",
            f"SummaryLLM: {'on' if self.settings.memory_summary_llm else 'off'}",
        ]
        msg = "\n".join(lines)
        log_info("STATUS", msg.replace("\n", " | "))
        self.notify(msg)

    def _do_help(self, action: Action) -> None:
        msg = (
            "Commands: capture, batch start/close/cancel, followup, followup_shot, "
            "retry, retry_new, explain, newproject, newquestion, note, undo, "
            "status, last, cancel, rename, wipe project|all CONFIRM\n"
            "Stdin: :followup text | :note text | :newproject name | :rename name"
        )
        log_info("HELP", msg)
        self.notify(msg)

    def _do_last(self, action: Action) -> None:
        _, group_id = self.store.get_active()
        if not group_id:
            self.notify("No active group.")
            return
        latest = self.store.latest_answer_turn(group_id)
        if not latest or not latest.get("answer"):
            self.notify("No answer to resend.")
            return
        self._deliver(latest["id"], latest["answer"], bind_telegram_message_id=False)
        self.notify("Resent last answer.")

    def _do_cancel(self, action: Action) -> None:
        payload = action.payload or {}
        kind = payload.get("kind")
        generation = payload.get("generation")

        # Ignore stale timer actions from a previous wait/LLM call.
        if action.type == "timeout" and generation is not None:
            if kind == "followup_shot":
                if (
                    self.state != "await_followup_shot"
                    or not self.pending_followup
                    or self.pending_followup.generation != generation
                ):
                    return
            elif kind == "llm":
                if self.state != "llm_busy" or generation != self._llm_generation:
                    return

        if self.state == "await_followup_shot":
            self.pending_followup = None
            self.state = "idle"
            msg = (
                "Follow-up shot timed out; cancelled."
                if action.type == "timeout"
                else "Follow-up cancelled."
            )
            self.notify(msg)
            return
        if self.state == "llm_busy":
            self.cancel_flag.set()
            log_warn("CANCEL", "Cancel requested for in-flight LLM")
            if action.type != "timeout":
                self.notify("Cancel requested.")
            else:
                self.notify("Model timed out; cancelling.")
            return
        if self.state == "batch_open" and action.type == "cancel":
            self._batch_cancel(action)
            return
        if action.type != "timeout":
            self.notify("Nothing to cancel.")
