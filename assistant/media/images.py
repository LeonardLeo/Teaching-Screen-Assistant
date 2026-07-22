from __future__ import annotations

import io

from PIL import Image


def compress_for_upload(
    png_bytes: bytes,
    *,
    max_edge: int = 1600,
    jpeg_quality: int = 85,
    max_bytes: int = 1_500_000,
) -> bytes:
    image = Image.open(io.BytesIO(png_bytes)).convert("RGB")
    w, h = image.size
    scale = min(1.0, max_edge / max(w, h))
    if scale < 1.0:
        image = image.resize((max(1, int(w * scale)), max(1, int(h * scale))), Image.Resampling.LANCZOS)

    quality = jpeg_quality
    while quality >= 40:
        buffer = io.BytesIO()
        image.save(buffer, format="JPEG", quality=quality, optimize=True)
        data = buffer.getvalue()
        if len(data) <= max_bytes:
            return data
        quality -= 10
    return data
