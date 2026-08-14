from __future__ import annotations

import json
import random
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

from .config import Settings


class ApiError(RuntimeError):
    pass


ARTWORK_FIELDS = [
    "id", "accession_number", "share_license_status", "tombstone", "title",
    "alternate_titles", "series", "creation_date", "creation_date_earliest",
    "creation_date_latest", "creators", "culture", "technique", "department",
    "collection", "type", "measurements", "copyright", "creditline", "url",
    "images", "alternate_images", "description", "did_you_know", "updated_at",
    "legal_status", "record_type",
]


class CMAClient:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.last_api_request = 0.0
        self.last_image_request = 0.0

    def _throttle(self, image: bool) -> None:
        delay_seconds = self.settings.image_delay_seconds if image else self.settings.api_delay_seconds
        previous = self.last_image_request if image else self.last_api_request
        delay = delay_seconds - (time.monotonic() - previous)
        if delay > 0:
            time.sleep(delay)

    def _request(self, url: str, image: bool = False) -> tuple[bytes, dict]:
        last_error: Exception | None = None
        for attempt in range(self.settings.retry_attempts):
            self._throttle(image)
            request = urllib.request.Request(
                url,
                headers={
                    "User-Agent": self.settings.user_agent,
                    "Accept": "image/*,*/*;q=0.8" if image else "application/json",
                },
            )
            try:
                with urllib.request.urlopen(request, timeout=self.settings.request_timeout_seconds) as response:
                    if image:
                        self.last_image_request = time.monotonic()
                    else:
                        self.last_api_request = time.monotonic()
                    return response.read(), dict(response.headers.items())
            except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError, OSError) as exc:
                last_error = exc
                if attempt + 1 < self.settings.retry_attempts:
                    time.sleep((2**attempt) + random.random())
        raise ApiError(f"request failed after retries: {url}: {last_error}")

    def get_json(self, endpoint: str, params: dict[str, Any] | None = None) -> dict:
        query = urllib.parse.urlencode(params or {}, doseq=True, safe=",")
        url = f"{self.settings.api_base.rstrip('/')}/{endpoint.lstrip('/')}"
        if query:
            url += "?" + query
        raw, _ = self._request(url)
        try:
            return json.loads(raw.decode("utf-8"))
        except json.JSONDecodeError as exc:
            raise ApiError(f"invalid JSON from {url}") from exc

    def artwork(self, object_id: int | str) -> dict:
        return self.get_json(f"artworks/{object_id}").get("data") or {}

    def artworks_page(
        self,
        skip: int,
        limit: int | None = None,
        *,
        updated_since: str | None = None,
        cc0: bool = False,
        has_image: bool = False,
    ) -> dict:
        params: dict[str, Any] = {
            "skip": max(0, int(skip)),
            "limit": min(1000, max(1, int(limit or self.settings.metadata_page_size))),
            "fields": ",".join(ARTWORK_FIELDS),
        }
        if updated_since:
            params["updated_since"] = updated_since
        if cc0:
            params["cc0"] = 1
        if has_image:
            params["has_image"] = 1
        return self.get_json("artworks/", params)

    def public_domain_sample(self, limit: int = 100) -> list[dict]:
        payload = self.artworks_page(0, min(1000, max(1, limit)), cc0=True, has_image=True)
        return list(payload.get("data") or [])

    def api_info(self) -> dict:
        payload = self.get_json("artworks/", {"limit": 1, "fields": "id,updated_at"})
        return {
            "total": int((payload.get("info") or {}).get("total") or 0),
            "checked_at_epoch": time.time(),
        }

    def image_url(self, record: dict) -> str | None:
        images = record.get("images") or {}
        preferred = images.get(self.settings.image_variant) or images.get("print") or images.get("web")
        return str((preferred or {}).get("url") or "") or None

    def download_image(self, url: str, object_id: int | None = None) -> bytes:
        del object_id
        return self._request(url, image=True)[0]

    def close(self) -> None:
        return None
