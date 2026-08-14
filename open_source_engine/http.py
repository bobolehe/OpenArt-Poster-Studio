from __future__ import annotations

import random
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path


def fetch(url: str, config: dict, *, accept: str = "*/*") -> tuple[bytes, dict]:
    attempts = int(config.get("retry_attempts", 4))
    last_error = None
    for attempt in range(attempts):
        request = urllib.request.Request(url, headers={
            "User-Agent": str(config.get("user_agent") or "OpenAccessPosterStudio/1.0"),
            "Accept": accept,
        })
        try:
            with urllib.request.urlopen(request, timeout=int(config.get("request_timeout_seconds", 180))) as response:
                return response.read(), dict(response.headers.items())
        except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError, OSError) as exc:
            last_error = exc
            if attempt + 1 < attempts:
                time.sleep((2 ** attempt) + random.random())
    raise RuntimeError(f"request failed after retries: {url}: {last_error}")


def cached(url: str, path: Path, config: dict, *, max_age_hours: float | None = None) -> bytes:
    hours = float(max_age_hours if max_age_hours is not None else config.get("metadata_cache_hours", 24))
    if path.exists() and (time.time() - path.stat().st_mtime) < hours * 3600:
        return path.read_bytes()
    data, headers = fetch(url, config)
    path.parent.mkdir(parents=True, exist_ok=True)
    partial = path.with_suffix(path.suffix + ".part")
    partial.write_bytes(data)
    partial.replace(path)
    modified = headers.get("Last-Modified")
    if modified:
        try:
            timestamp = parsedate_to_datetime(modified).astimezone(timezone.utc).timestamp()
            path.touch()
            import os
            os.utime(path, (timestamp, timestamp))
        except (ValueError, TypeError, OverflowError):
            pass
    return data
