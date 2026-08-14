from __future__ import annotations

import json
import random
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

from .config import Settings


class ApiError(RuntimeError):
    pass


class RateLimiter:
    def __init__(self, requests_per_second: float):
        self.interval = 1.0 / max(0.1, requests_per_second)
        self.lock = threading.Lock()
        self.next_allowed = 0.0

    def wait(self) -> None:
        with self.lock:
            now = time.monotonic()
            delay = max(0.0, self.next_allowed - now)
            self.next_allowed = max(now, self.next_allowed) + self.interval
        if delay:
            time.sleep(delay)


class MetClient:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.limiter = RateLimiter(settings.requests_per_second)

    def _request(self, url: str) -> bytes:
        last_error: Exception | None = None
        for attempt in range(self.settings.retry_attempts):
            self.limiter.wait()
            req = urllib.request.Request(
                url,
                headers={
                    "User-Agent": self.settings.user_agent,
                    "Accept": "application/json,image/*;q=0.9,*/*;q=0.1",
                },
            )
            try:
                with urllib.request.urlopen(
                    req, timeout=self.settings.request_timeout_seconds
                ) as response:
                    return response.read()
            except (urllib.error.URLError, TimeoutError, OSError) as exc:
                last_error = exc
                if attempt + 1 < self.settings.retry_attempts:
                    time.sleep((2**attempt) + random.random())
        raise ApiError(f"request failed after retries: {url}: {last_error}")

    def get_json(self, endpoint: str, params: dict[str, Any] | None = None) -> dict:
        query = urllib.parse.urlencode(params or {}, doseq=True, safe="|")
        url = f"{self.settings.api_base.rstrip('/')}/{endpoint.lstrip('/')}"
        if query:
            url += "?" + query
        try:
            return json.loads(self._request(url).decode("utf-8"))
        except json.JSONDecodeError as exc:
            raise ApiError(f"invalid JSON from {url}") from exc

    def search_ids(
        self,
        query: str,
        department_id: int | None = None,
        medium: str | None = None,
    ) -> list[int]:
        params: dict[str, Any] = {"q": query, "hasImages": "true"}
        if department_id is not None:
            params["departmentId"] = department_id
        if medium:
            params["medium"] = medium
        data = self.get_json("search", params)
        return [int(x) for x in (data.get("objectIDs") or [])]

    def all_ids(
        self,
        department_ids: list[int] | None = None,
        metadata_date: str | None = None,
    ) -> list[int]:
        params: dict[str, Any] = {}
        if department_ids:
            params["departmentIds"] = "|".join(str(x) for x in department_ids)
        if metadata_date:
            params["metadataDate"] = metadata_date
        data = self.get_json("objects", params)
        return [int(x) for x in (data.get("objectIDs") or [])]

    def object(self, object_id: int) -> dict:
        return self.get_json(f"objects/{object_id}")

    def download(self, url: str) -> bytes:
        return self._request(url)

