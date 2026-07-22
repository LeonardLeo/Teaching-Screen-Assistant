from __future__ import annotations

import io
from pathlib import Path

import mss
from PIL import Image

from assistant.config import CaptureRegion


def screen_bounds() -> dict[str, int]:
    with mss.MSS() as screen:
        mon = screen.monitors[0]
        return {
            "left": int(mon["left"]),
            "top": int(mon["top"]),
            "width": int(mon["width"]),
            "height": int(mon["height"]),
        }


def save_debug_thumb(capture_dir: Path) -> Path | None:
    debug_dir = capture_dir / "debug"
    debug_dir.mkdir(parents=True, exist_ok=True)
    with mss.MSS() as screen:
        shot = screen.grab(screen.monitors[0])
    image = Image.frombytes("RGB", shot.size, shot.rgb)
    image.thumbnail((1280, 720))
    path = debug_dir / "full_desktop.png"
    image.save(path, format="PNG")
    return path


def capture_region(region: CaptureRegion) -> bytes:
    if region.width <= 0 or region.height <= 0:
        raise ValueError("Capture region width/height must be > 0")

    monitor = {
        "left": region.left,
        "top": region.top,
        "width": region.width,
        "height": region.height,
    }
    with mss.MSS() as screen:
        screenshot = screen.grab(monitor)

    image = Image.frombytes("RGB", screenshot.size, screenshot.rgb)
    buffer = io.BytesIO()
    image.save(buffer, format="PNG", optimize=True)
    data = buffer.getvalue()
    if len(data) < 100:
        raise RuntimeError("Capture produced an empty/invalid image")
    return data
