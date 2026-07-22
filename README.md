# Teaching Screen Assistant

A small desktop utility that:

1. Waits for a keyboard shortcut.
2. Captures a configured area of the screen.
3. Sends the image to an OpenAI vision-capable model.
4. Returns **only the final answer** (copied to the clipboard).
5. Optionally sends that answer to Telegram.
6. Logs activity and can keep dated capture history with metadata.

The default shortcut is **Ctrl + Shift + Q**.

## Project structure

```text
teaching-screen-assistant/
├── app.py
├── .env.example
├── .gitignore
├── LICENSE
├── README.md
├── requirements.txt
├── run.bat
├── run.sh
├── setup.bat
├── captures/          # created at runtime (gitignored)
│   ├── latest_capture.png
│   ├── history.jsonl
│   └── history/
└── logs/              # created at runtime (gitignored)
    └── app.log
```

## Requirements

- Python 3.10 or newer
- An OpenAI API key
- Windows, macOS, or Linux
- Permission for the terminal/Python process to capture the screen and monitor
  global keyboard shortcuts
- Optional: a Telegram bot token and chat ID for answer delivery

## Windows setup

### Option A: automated setup

1. Extract the project.
2. Double-click `setup.bat`.
3. Copy `.env.example` to `.env` if it was not created automatically.
4. Open `.env` and set `OPENAI_API_KEY`.
5. Double-click `run.bat`.
6. Press the configured hotkey when the question is visible.

### Option B: terminal setup

```powershell
python -m venv .venv
.venv\Scripts\activate
python -m pip install --upgrade pip
pip install -r requirements.txt
copy .env.example .env
notepad .env
python app.py
```

## macOS or Linux setup

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
pip install -r requirements.txt
cp .env.example .env
nano .env
chmod +x run.sh
./run.sh
```

On macOS, you may need to grant **Screen Recording** and **Accessibility**
permissions to Terminal or your Python application.

## Configure the screenshot area

Edit these values in `.env`:

```env
CAPTURE_LEFT=200
CAPTURE_TOP=150
CAPTURE_WIDTH=1200
CAPTURE_HEIGHT=700
```

- `CAPTURE_LEFT`: distance from the left edge of the combined desktop
- `CAPTURE_TOP`: distance from the top edge
- `CAPTURE_WIDTH`: width of the captured rectangle
- `CAPTURE_HEIGHT`: height of the captured rectangle

Start with a large rectangle, run the program, press the hotkey, and inspect
`captures/latest_capture.png`. Adjust until only the question area is included.

For a second monitor positioned to the left of the primary display,
`CAPTURE_LEFT` may need to be negative.

## Change the shortcut

Edit `HOTKEY` in `.env`:

```env
HOTKEY=<ctrl>+<shift>+q
```

Examples:

```env
HOTKEY=<ctrl>+<alt>+a
HOTKEY=<f8>
```

Choose a shortcut that does not conflict with other apps.

## What the model returns

The model is instructed to think carefully, then return **only the final answer**:

- multiple choice / single choice → the correct option
- coding challenges → code only
- short answers → the value only
- no question visible → a short note that none was found (explanation allowed)

Answers are printed in the terminal and copied to the clipboard. Nothing is
pasted or submitted automatically. Review before use — vision models can misread
text, diagrams, or notation.

## Captures and metadata

When `SAVE_CAPTURE=true` (default), each run saves:

| Path | Purpose |
|------|---------|
| `captures/latest_capture.png` | Most recent screenshot |
| `captures/history/<timestamp>_<id>.png` | Dated archive image |
| `captures/history/<timestamp>_<id>.json` | Sidecar metadata for that capture |
| `captures/history.jsonl` | Append-only index of all captures |

Metadata includes timestamps, duration, region, model, hotkey, status, and the
answer or error.

Disable local retention with:

```env
SAVE_CAPTURE=false
```

Even with saving disabled, the screenshot is still sent to the model provider.
`captures/` is gitignored so history does not grow inside the repository.

## Logging

Logs go to the console and to a rotating file:

```text
logs/app.log
```

Set the level in `.env`:

```env
LOG_LEVEL=INFO
```

`logs/` is gitignored.

## Optional Telegram delivery

Answers can also be sent to a Telegram chat.

1. Open [@BotFather](https://t.me/BotFather) in Telegram → `/newbot` → copy the token.
2. Open your new bot, tap **Start**, and send any message.
3. Get your chat ID (for example via [@userinfobot](https://t.me/userinfobot), or
   `https://api.telegram.org/bot<TOKEN>/getUpdates`).
4. Set in `.env`:

```env
TELEGRAM_ENABLED=true
TELEGRAM_BOT_TOKEN=your_bot_token
TELEGRAM_CHAT_ID=your_chat_id
```

Clipboard copy still happens when Telegram is enabled. Long answers are truncated
to Telegram’s message limit (~4096 characters).

## Self-test

To inject the configured hotkey and run one full capture cycle without pressing
a key:

```powershell
python app.py --self-test
```

## Environment reference

| Variable | Description |
|----------|-------------|
| `OPENAI_API_KEY` | Required OpenAI API key |
| `OPENAI_MODEL` | Vision-capable model (default `gpt-4.1-mini`) |
| `CAPTURE_*` | Screenshot rectangle in screen pixels |
| `HOTKEY` | pynput hotkey string |
| `SAVE_CAPTURE` | Save latest + history images/metadata |
| `LOG_LEVEL` | `DEBUG`, `INFO`, `WARNING`, or `ERROR` |
| `TELEGRAM_ENABLED` | Send answers to Telegram when `true` |
| `TELEGRAM_BOT_TOKEN` | Bot token from BotFather |
| `TELEGRAM_CHAT_ID` | Destination chat ID |

Never commit `.env`. It is excluded through `.gitignore`.

## Troubleshooting

### `OPENAI_API_KEY is missing`

Create `.env` beside `app.py` and add your key:

```env
OPENAI_API_KEY=your_key_here
```

### Hotkey does not respond

- Confirm the app terminal is still running.
- Check whether another application uses the same shortcut.
- On laptops, try **Fn + F-key** if you use a function-key hotkey.
- On macOS, grant Accessibility permission.
- On Linux Wayland, global hotkeys or screenshots may be restricted.
- Run `python app.py --self-test` to verify the capture pipeline.

### Telegram not sending

- Confirm `TELEGRAM_ENABLED=true` and both token and chat ID are set.
- Message your bot at least once after creating it.
- Check `logs/app.log` for Telegram API errors.
- Do not paste bot tokens into chat logs or commits.

### Clipboard does not work on Linux

Install a clipboard backend:

```bash
sudo apt install xclip
```

or:

```bash
sudo apt install xsel
```

### Screenshot is black

Check screen-capture permissions. Some protected or DRM-controlled windows
cannot be captured.

### Model rejects the request

Confirm that `OPENAI_MODEL` names a vision-capable model available in your
OpenAI project.

## Privacy

Keep the capture region narrow. Avoid capturing names, emails, grades, private
chats, or other personal information you do not intend to send to the model
provider. Review institutional and local rules before use.
