from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


def save_capture_artifacts(
    image_bytes: bytes,
    *,
    capture_dir: Path,
    history_dir: Path,
    save: bool,
    metadata: dict[str, Any],
) -> dict[str, Any]:
    history_dir.mkdir(parents=True, exist_ok=True)
    capture_id = metadata.get("id") or uuid.uuid4().hex[:12]
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S_%f")
    stem = f"{stamp}_{capture_id}"
    image_name = f"{stem}.png"
    meta_name = f"{stem}.json"
    rel_image = f"history/{image_name}"
    rel_meta = f"history/{meta_name}"

    result = {
        **metadata,
        "id": capture_id,
        "image_file": rel_image,
        "metadata_file": rel_meta,
        "latest_file": "latest_capture.png",
    }

    if not save:
        return result

    (capture_dir / "latest_capture.png").write_bytes(image_bytes)
    (history_dir / image_name).write_bytes(image_bytes)
    (history_dir / meta_name).write_text(json.dumps(result, indent=2), encoding="utf-8")
    with (capture_dir / "history.jsonl").open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(result, separators=(",", ":")) + "\n")
    return result
