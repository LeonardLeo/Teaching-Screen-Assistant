from __future__ import annotations

import pyperclip


def copy_text(text: str) -> bool:
    try:
        pyperclip.copy(text)
        return True
    except Exception:
        return False
