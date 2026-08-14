from __future__ import annotations

import hashlib
import io
from pathlib import Path

from PIL import Image


def inspect_image(data: bytes) -> tuple[str, int, int, str]:
    digest = hashlib.sha256(data).hexdigest()
    with Image.open(io.BytesIO(data)) as image:
        width, height = image.size
        image.verify()
        fmt = (image.format or "JPEG").lower()
    return digest, width, height, ".jpg" if fmt in {"jpg", "jpeg"} else f".{fmt}"


def save_atomic(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    partial = path.with_suffix(path.suffix + ".part")
    partial.write_bytes(data)
    partial.replace(path)

