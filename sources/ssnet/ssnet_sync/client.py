from __future__ import annotations

import hashlib
import json
import random
import threading
import time
import urllib.parse
import urllib.request
from pathlib import Path

from .config import Settings


class RateGate:
    def __init__(self, requests_per_second: float):
        self.interval = 1.0 / max(0.1, requests_per_second)
        self.next_time = 0.0
        self.lock = threading.Lock()

    def wait(self):
        with self.lock:
            delay = self.next_time - time.monotonic()
            if delay > 0:
                time.sleep(delay)
            self.next_time = time.monotonic() + self.interval


class Client:
    def __init__(self, root: Path, settings: Settings):
        self.root = root
        self.settings = settings
        self.site_gate = RateGate(settings.site_requests_per_second)
        self.enrichment_gate = RateGate(settings.enrichment_requests_per_second)
        self.cache_dir = root / "data" / "cache"
        self.cache_dir.mkdir(parents=True, exist_ok=True)

    def _cache_path(self, url: str) -> Path:
        return self.cache_dir / (hashlib.sha256(url.encode()).hexdigest() + ".cache")

    def get_bytes(self, url: str, *, enrichment: bool = False, force: bool = False) -> bytes:
        cache = self._cache_path(url)
        if cache.exists() and not force:
            age_hours = (time.time() - cache.stat().st_mtime) / 3600
            if age_hours <= self.settings.cache_hours:
                return cache.read_bytes()
        gate = self.enrichment_gate if enrichment else self.site_gate
        last_error = None
        for attempt in range(self.settings.retry_attempts):
            try:
                gate.wait()
                request = urllib.request.Request(
                    url,
                    headers={"User-Agent": self.settings.user_agent, "Accept": "text/html,application/json;q=0.9,*/*;q=0.8"},
                )
                with urllib.request.urlopen(request, timeout=self.settings.request_timeout_seconds) as response:
                    body = response.read()
                cache.write_bytes(body)
                return body
            except Exception as exc:
                last_error = exc
                if attempt + 1 < self.settings.retry_attempts:
                    time.sleep(min(12, 1.5 * (2**attempt)) + random.random())
        raise RuntimeError(f"request failed after retries: {url}: {last_error}")

    def site_text(self, path_or_url: str, *, force: bool = False) -> str:
        url = path_or_url if path_or_url.startswith("http") else urllib.parse.urljoin(self.settings.site_base + "/", path_or_url)
        body = self.get_bytes(url, force=force)
        head = body[:4000].lower()
        encoding = "big5" if b"charset=big5" in head else "utf-8"
        return body.decode(encoding, errors="replace")

    def dbpedia(self, query: str, *, force: bool = False) -> dict:
        url = self.settings.dbpedia_lookup + "?" + urllib.parse.urlencode(
            {"query": query, "format": "json", "maxResults": 5}
        )
        return json.loads(self.get_bytes(url, enrichment=True, force=force).decode("utf-8"))
