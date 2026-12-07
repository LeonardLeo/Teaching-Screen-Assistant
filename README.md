# Teaching Screen Assistant v2

Teaching Screen Assistant captures a selected area of the screen and uses a vision model to discuss the captured material. It supports multiple images, follow-up questions and separate project histories. It can be operated from the desktop or, when configured, through Telegram.

## Quick start (Windows)

```powershell
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
copy .env.example .env
notepad .env
python app.py
```

Or use `setup.bat` / `run.bat`.

Copy `.env.example` to `.env` on first setup. Keep your API key and any Telegram credentials in the local file.

## Control modes

Set `CONTROL_MODE` in `.env` or pass `--mode`:

| Mode | Capture | Typed follow-ups | Telegram inbound |
|------|---------|------------------|------------------|
| `hotkeys` | Hotkeys | Stdin `:commands` (TTY only) | No |
| `telegram` | Hotkeys + `/capture` | Telegram text/commands | Yes |
| `hybrid` | Both | Both | Yes (falls back to hotkeys if Telegram is incomplete) |

## Default hotkeys

| Action | Default | `.env` key |
|--------|---------|------------|
| Capture / batch add-shot | `F8` | `HOTKEY` |
| Batch start | `Ctrl+Shift+B` | `HOTKEY_BATCH_START` |
| Batch close (send) | `Ctrl+Shift+Enter` | `HOTKEY_BATCH_CLOSE` (`<ctrl>+<shift>+<enter>`) |
| Batch cancel | `Ctrl+Shift+X` | `HOTKEY_BATCH_CANCEL` |
| New project | `Ctrl+Shift+N` | `HOTKEY_NEW_PROJECT` |
| New question | `Ctrl+Shift+U` | `HOTKEY_NEW_QUESTION` |
| Retry | `Ctrl+Shift+R` | `HOTKEY_RETRY` |
| Explain | `Ctrl+Shift+E` | `HOTKEY_EXPLAIN` |
| Status | `Ctrl+Shift+I` | `HOTKEY_STATUS` |
| Cancel | `Ctrl+Alt+C` | `HOTKEY_CANCEL` |
| Resend last | `Ctrl+Shift+L` | `HOTKEY_LAST` |

Startup validates that configured chords are **internally unique**. Other apps may still bind the same keys (not guaranteed exclusive). Use `python app.py --check-hotkeys` to tap-verify.

## Multi-capture

1. Start batch (`Ctrl+Shift+B` or `/batch`)
2. Press capture for each shot (up to `BATCH_MAX_IMAGES`)
3. Close batch to send **all images** in one model call
4. Or cancel to discard

## Follow-ups & corrections

| Action | Hotkey / command | Behavior |
|--------|------------------|----------|
| Text follow-up | `:followup …` / Telegram plain text | Reuses prior images + context |
| Follow-up + new shot | `:followup_shot …` then capture | Arms wait state (5 min timeout) |
| Retry | `Ctrl+Shift+R` / `/retry` | Reuses last images; missing files → fresh shot |
| Retry with new shot | `/retry_new` or `:retry new` | One fresh capture (blocked while batch open) |
| Explain | `Ctrl+Shift+E` / `/explain` | Short reasoning (only this path) |
| Undo | `/undo` / `:undo` | Supersedes last answer or note |
| Last | `Ctrl+Shift+L` / `/last` | Resend last answer (all states) |
| Cancel | `Ctrl+Alt+C` / `/cancel` | Stop waiting / ignore late LLM result |

## Projects & questions

- **New project** (`Ctrl+Shift+N` / `/newproject`): archives the current project and starts a fresh one (memory for the model does not carry over).
- **New question** (`Ctrl+Shift+U` / `/newquestion`): new question group in the **same** project; older groups become short digests.
- **Rename**: `:rename name` / `/rename name`
- **Wipe**: `/wipe project CONFIRM` or `/wipe all CONFIRM` (CONFIRM required)

## Stdin commands (interactive terminal)

Only when stdin is a TTY:

```text
:help :status :capture :batch :batchclose :batchcancel
:followup <text> :followup_shot <text> :note <text>
:newproject [name] :newquestion :rename <name>
:retry :retry new :explain :last :cancel :undo
:wipe project CONFIRM | :wipe all CONFIRM
```

## Telegram commands

`/help` `/status` `/capture` `/batch` `/batchclose` `/batchcancel`  
`/newproject` `/newquestion` `/rename` `/retry` `/retry_new` `/explain`  
`/note` `/followup_shot` `/undo` `/last` `/cancel`  
`/wipe project CONFIRM` `/wipe all CONFIRM`  

Plain text = follow-up. Reply to a bot answer to thread a correction.

**Privacy:** local wipe / retention does **not** delete Telegram chat history.

## Memory

| Piece | Detail |
|-------|--------|
| Source of truth | SQLite `memory/assistant.db` (WAL) |
| Model | `project → question_group → turn` |
| Context | Active question-group turns first, then prior-group digests (≤120 chars) |
| Retention | `MEMORY_RETENTION_DAYS` prunes old turns at startup |
| Artifacts | `captures/` images/JSONL (gitignored; not SoT) |
| Metrics | `logs/metrics.jsonl` (latency, bytes, optional token usage) |

### Optional LLM project summary

Set `MEMORY_SUMMARY_LLM=true` to refine project memory in the background after answers:

- Structured fields: headline, topics, working theory, confirmed answers, corrections, risks, next hint
- Incremental (new turns since last commit), rate-limited, forced on corrections
- Deterministic seed always written first; LLM failure keeps prior/deterministic text
- Related knobs: `MEMORY_SUMMARY_MAX_CHARS`, `MEMORY_SUMMARY_MIN_INTERVAL_SECONDS`, `MEMORY_SUMMARY_MIN_NEW_TURNS`, `MEMORY_SUMMARY_MODEL`

## Capture region

`CAPTURE_LEFT` / `TOP` / `WIDTH` / `HEIGHT` define the screenshot rectangle. Startup logs virtual screen bounds and warns if the region is outside. `CAPTURE_DEBUG=true` saves a desktop thumb under `captures/debug/`.

## Tests

```powershell
python app.py --self-test
python app.py --check-hotkeys
python -m pytest tests -q
python -m assistant.eval.runner
```

The automated tests use a simulated model. The desktop self-test requires screen permissions and sends a capture to the configured model. Only use it with material you are authorised to share.

## Architecture

```text
app.py -> assistant/
  queue + dispatcher (single writer thread)
  processes.ProcessManager (idle | batch_open | await_followup_shot | llm_busy)
  db (SQLite WAL; modes only enqueue Actions)
  memory (context packer + optional LLM summary)
  modes (hotkeys / telegram / hybrid)
  delivery (clipboard → Telegram flags)
```

## Configuration

Startup rejects invalid capture dimensions, image settings, timeouts and message limits. Review the capture area and local retention settings before use. Keep Telegram disabled unless you intend to send content to that service.

All environment variables are documented in [`.env.example`](.env.example), including control mode, hotkeys, capture, batch/image pipeline, memory/summary, timeouts, logging, and Telegram.
