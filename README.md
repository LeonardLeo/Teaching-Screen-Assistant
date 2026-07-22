# Teaching Screen Assistant

A small desktop teaching utility that:

1. Waits for a deliberate keyboard shortcut.
2. Captures a configured area of the screen.
3. Sends the image to an OpenAI vision-capable model.
4. Copies the resulting teaching explanation to the clipboard.
5. Prints the response in the terminal for review.

The default shortcut is **Ctrl + Shift + Q**.

> This project is intended for disclosed classroom support. Do not use it for
> covert monitoring, unauthorized assessments, or capturing private student
> information.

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
└── setup.bat
```

## Requirements

- Python 3.10 or newer
- An OpenAI API key
- Windows, macOS, or Linux
- Permission for the terminal/Python process to capture the screen and monitor
  global keyboard shortcuts

## Windows setup

### Option A: automated setup

1. Extract the project.
2. Double-click `setup.bat`.
3. Copy `.env.example` and rename the copy to `.env`.
4. Open `.env` and replace `replace_with_your_api_key`.
5. Double-click `run.bat`.
6. Press **Ctrl + Shift + Q** when the question is visible.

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
`captures/latest_capture.png`. Adjust the numbers until only the question area
is included.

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

Choose a shortcut that does not conflict with your teaching platform.

## Privacy controls

Set the following to prevent local screenshot retention:

```env
SAVE_CAPTURE=false
```

Even with local saving disabled, the selected screenshot is still transmitted
to the configured model provider for processing. Keep the capture region narrow,
notify participants, and avoid student names, email addresses, grades, chat
messages, notifications, and other personal information.

## How the response is handled

The model response is:

- printed in the terminal;
- copied to the operating-system clipboard;
- not automatically pasted or submitted.

Review the output before using it. Vision models may misread text, diagrams, or
mathematical notation.

## Troubleshooting

### `OPENAI_API_KEY is missing`

Create `.env` beside `app.py` and add your key:

```env
OPENAI_API_KEY=your_key_here
```

### Hotkey does not respond

- Run the terminal normally first, then try as administrator only if required.
- Check whether another application uses the same shortcut.
- On macOS, grant Accessibility permission.
- On Linux Wayland, global hotkeys or screenshots may be restricted by the
  desktop environment.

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

## GitHub

From inside the project directory:

```bash
git init
git add .
git commit -m "Initial teaching screen assistant"
git branch -M main
git remote add origin YOUR_GITHUB_REPOSITORY_URL
git push -u origin main
```

Never commit `.env`. It is excluded through `.gitignore`.

## Responsible classroom use

Use the tool as an instructor aid, not as an invisible answer generator.
Students and staff should know when AI processing is active. Disable it during
closed-book or restricted assessments, and follow your institution's privacy,
data-protection, and academic-integrity policies.
