from __future__ import annotations

import hashlib
import io
from pathlib import Path

from PIL import Image


def inspect_image(data: bytes) -> tuple[str, int, int, str]:
    sha = hashlib.sha256(data).hexdigest()
    with Image.open(io.BytesIO(data)) as im:
        width, height = im.size
        fmt = (im.format or "JPEG").lower()
        ext = ".jpg" if fmt in {"jpg", "jpeg"} else f".{fmt}"
    return sha, width, height, ext


def save_atomic(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(path.suffix + ".part")
    temp.write_bytes(data)
    temp.replace(path)

