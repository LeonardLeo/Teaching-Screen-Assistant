HELP_TEXT = """Teaching Screen Assistant commands:
/help /status /capture /last /cancel
/batch /batchclose /batchcancel
/newproject [name] /newquestion /rename <name>
/retry /retry_new /explain
/note <text> /followup_shot <text>
/undo
/wipe project CONFIRM | /wipe all CONFIRM
Plain text = followup. Reply to an answer to thread a correction.
"""


def parse_telegram_text(text: str, reply_to_message_id: int | None = None) -> dict:
    raw = (text or "").strip()
    if not raw:
        return {"type": "ignore"}

    if raw.startswith("/"):
        parts = raw.split(maxsplit=1)
        cmd = parts[0].lower().split("@")[0]
        rest = parts[1].strip() if len(parts) > 1 else ""
        table = {
            "/help": ("help", {}),
            "/status": ("status", {}),
            "/capture": ("capture", {}),
            "/batch": ("batch_start", {}),
            "/batchclose": ("batch_close", {}),
            "/batchcancel": ("batch_cancel", {}),
            "/newquestion": ("new_question", {}),
            "/retry": ("retry", {}),
            "/retry_new": ("retry_new", {}),
            "/explain": ("explain", {}),
            "/last": ("last", {}),
            "/cancel": ("cancel", {}),
            "/undo": ("undo", {}),
        }
        if cmd in table:
            return {"type": table[cmd][0], "payload": table[cmd][1]}
        if cmd == "/newproject":
            return {"type": "new_project", "payload": {"name": rest}}
        if cmd == "/rename":
            return {"type": "rename", "payload": {"name": rest}}
        if cmd == "/note":
            return {"type": "note", "payload": {"text": rest}}
        if cmd == "/followup_shot":
            return {"type": "followup_with_capture", "payload": {"text": rest}}
        if cmd == "/wipe":
            bits = rest.split()
            scope = bits[0].lower() if bits else "project"
            confirm = bits[1].upper() if len(bits) > 1 else ""
            return {"type": "wipe", "payload": {"scope": scope, "confirm": confirm}}
        return {"type": "help", "payload": {}}

    payload = {"text": raw}
    if reply_to_message_id is not None:
        payload["reply_to_message_id"] = reply_to_message_id
    return {"type": "followup", "payload": payload}
