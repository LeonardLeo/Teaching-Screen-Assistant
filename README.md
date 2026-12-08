# Teaching Screen Assistant

This is a Python tool for studying material on a computer screen. You can capture a diagram or a passage, ask a vision model to explain it, and continue the discussion with follow-up questions. I use SQLite to keep related questions and responses together in projects, so the context from one topic stays separate from another.

![Study review workspace showing a question group and its recorded responses](docs/screenshots/study.jpg)

### Captured study material

![Source study material captured through the application on a virtual desktop](docs/screenshots/captured-desktop.jpg)

### Review saved notes

![Study notebook filtered to notes](docs/screenshots/notes.jpg)

### Mobile review

<img src="docs/screenshots/mobile.jpg" alt="Study review notebook on mobile" width="390">

The screenshots show a verified study workflow using real screen capture in a virtual Linux desktop, command dispatch, saved SQLite history and the offline review export. External model responses are simulated during the test. This is a review notebook, not the live capture or chat interface.

## Study review

Review one saved project in a self-contained offline HTML notebook. It provides question-group navigation, searchable notes and answers, kind filters and paginated history without sending data to any service. It does not include captured images or their paths.

```bash
python -m assistant.review --demo --output demo-review.html
python -m assistant.review --list
python -m assistant.review --project PROJECT_ID --output private-review.html
```

Open the generated file locally. The export requires an explicit project and output path, reads SQLite without modifying it, and refuses to overwrite an existing file. The report contains private study text, so keep it local unless you have reviewed the material for sharing. The [capture-to-review integration checks](https://github.com/LeonardLeo/Teaching-Screen-Assistant/actions/runs/48056199076) exercise the real capture and persistence pipeline with simulated model responses.

## Setup

Python 3.10 or later is required, along with an OpenAI API key and permission to capture the screen.

On Windows:

```powershell
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
copy .env.example .env
notepad .env
python app.py
```

You can also use the included setup and run scripts. On macOS and Linux, activate the virtual environment with `source .venv/bin/activate` and copy the environment file with `cp .env.example .env`. Screen recording and global keyboard shortcuts depend on operating system permissions.

Set your API key in `.env` and adjust the capture area before starting:

```env
CAPTURE_LEFT=200
CAPTURE_TOP=150
CAPTURE_WIDTH=1200
CAPTURE_HEIGHT=700
CONTROL_MODE=hotkeys
```

Keep credentials out of source control.

## Using the application

Press F8 to capture the configured area. To work with several images, start a batch, capture each image, then close the batch to send them together. Responses can be copied to the clipboard or sent to a configured Telegram chat.

| Action | Default shortcut |
| --- | --- |
| Capture | F8 |
| Start batch | Ctrl + Shift + B |
| Send batch | Ctrl + Shift + Enter |
| Discard batch | Ctrl + Shift + X |
| New project | Ctrl + Shift + N |
| New question | Ctrl + Shift + U |
| Retry | Ctrl + Shift + R |
| Explain | Ctrl + Shift + E |
| Status | Ctrl + Shift + I |
| Cancel | Ctrl + Alt + C |
| Resend last response | Ctrl + Shift + L |

All shortcuts can be changed in [`.env.example`](.env.example). To check the configured shortcuts, run `python app.py --check-hotkeys`.

## Projects and follow-ups

A project can contain several question groups. Starting a new question keeps it within the current project. Starting a new project archives the previous one, creates its first question group and switches the active project in one database transaction. If any part of the switch fails, the previous project remains active.

The active group's recent turns and short summaries of earlier groups provide context for follow-ups. Optional model-generated project summaries can be enabled with `MEMORY_SUMMARY_LLM=true`.

For typed commands, use the interactive terminal or Telegram, depending on the selected control mode.

| Terminal | Telegram | Action |
| --- | --- | --- |
| `:followup <text>` | Send text | Follow up on a question |
| `:followup_shot <text>` | /followup_shot | Follow up with a new capture |
| :note | /note | Store a note |
| :retry new | /retry_new | Retry with a fresh image |
| :undo | /undo | Supersede the last answer or note |
| :rename | /rename | Rename the project |
| :wipe project CONFIRM | /wipe project CONFIRM | Wipe the active project |
| :wipe all CONFIRM | /wipe all CONFIRM | Wipe all local projects |

Use `:help` or `/help` for the available commands.

## Telegram

Telegram is optional. To use it, configure your own bot token and chat ID in `.env`, set `TELEGRAM_ENABLED=true` and select `CONTROL_MODE=telegram` or `hybrid`. Messages from other chats are ignored.

Only enable remote control when you intend to share captures or responses with the configured services.

## Local files and privacy

| Location | Contents |
| --- | --- |
| memory/assistant.db | Projects, questions, responses and summary state |
| captures/ | Saved screenshots and capture metadata |
| logs/ | Application logs and request metrics |

These runtime directories are excluded from Git. Review the retention settings in `.env.example` before use. Turning off screenshot retention does not prevent images from being sent to the configured model, and wiping local data does not remove Telegram chat history. Only capture material you are authorised to share. Use the tool for study and practice, not during assessments where outside assistance is prohibited.

## Tests

```bash
python -m pytest tests -q
python -m assistant.eval.runner
```

The automated tests use simulated model responses to exercise the request flow, project isolation, queue, summaries and configuration. They do not measure live model accuracy.

`python app.py --self-test` exercises desktop capture and sends a real model request. Use a non-sensitive test image and check the configured capture area first.
