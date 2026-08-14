from __future__ import annotations

import json
import random
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from typing import Iterator

from .config import Settings


class SourceError(RuntimeError):
    pass


@dataclass(frozen=True)
class SourceFile:
    key: str
    url: str
    etag: str
    last_modified: str
    size: int
    unit_code: str


class SmithsonianClient:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.last_metadata_request = 0.0
        self.last_image_request = 0.0

    def _throttle(self, image: bool = False) -> None:
        delay_seconds = self.settings.image_delay_seconds if image else self.settings.metadata_delay_seconds
        previous = self.last_image_request if image else self.last_metadata_request
        delay = delay_seconds - (time.monotonic() - previous)
        if delay > 0:
            time.sleep(delay)

    def _open(self, url: str, *, image: bool = False):
        last_error: Exception | None = None
        for attempt in range(self.settings.retry_attempts):
            self._throttle(image)
            request = urllib.request.Request(
                url,
                headers={
                    "User-Agent": self.settings.user_agent,
                    "Accept": "image/*,*/*;q=0.8" if image else "application/json,text/plain,application/xml,*/*;q=0.8",
                },
            )
            try:
                response = urllib.request.urlopen(request, timeout=self.settings.request_timeout_seconds)
                if image:
                    self.last_image_request = time.monotonic()
                else:
                    self.last_metadata_request = time.monotonic()
                return response
            except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError, OSError) as exc:
                last_error = exc
                if attempt + 1 < self.settings.retry_attempts:
                    time.sleep((2**attempt) + random.random())
        raise SourceError(f"request failed after retries: {url}: {last_error}")

    def _read(self, url: str, *, image: bool = False) -> bytes:
        with self._open(url, image=image) as response:
            return response.read()

    def list_metadata_files(self) -> list[SourceFile]:
        """List every current EDAN data shard with one public S3 REST traversal."""
        result: list[SourceFile] = []
        token: str | None = None
        pattern = re.compile(r"^metadata/edan/([^/]+)/[0-9a-fA-F]{2}\.txt$")
        while True:
            params = {"list-type": "2", "prefix": self.settings.metadata_prefix, "max-keys": "1000"}
            if token:
                params["continuation-token"] = token
            url = f"{self.settings.bucket_base.rstrip('/')}/?{urllib.parse.urlencode(params)}"
            root = ET.fromstring(self._read(url))
            ns = {"s3": "http://s3.amazonaws.com/doc/2006-03-01/"}
            for item in root.findall("s3:Contents", ns):
                key = item.findtext("s3:Key", default="", namespaces=ns)
                match = pattern.match(key)
                if not match:
                    continue
                etag = item.findtext("s3:ETag", default="", namespaces=ns).strip('"')
                modified = item.findtext("s3:LastModified", default="", namespaces=ns)
                size = int(item.findtext("s3:Size", default="0", namespaces=ns) or 0)
                result.append(
                    SourceFile(
                        key=key,
                        url=f"{self.settings.bucket_base.rstrip('/')}/{urllib.parse.quote(key, safe='/')}",
                        etag=etag,
                        last_modified=modified,
                        size=size,
                        unit_code=match.group(1).upper(),
                    )
                )
            truncated = (root.findtext("s3:IsTruncated", default="false", namespaces=ns) or "false").lower() == "true"
            token = root.findtext("s3:NextContinuationToken", default="", namespaces=ns) or None
            if not truncated:
                break
            if not token:
                raise SourceError("S3 listing says truncated but returned no continuation token")
        result.sort(key=lambda x: x.key)
        return result

    def iter_json_lines(self, source: SourceFile) -> Iterator[tuple[int, dict | None, str, str | None]]:
        """Yield line number, parsed record, raw line and any JSON error from a shard."""
        with self._open(source.url) as response:
            expected = int(response.headers.get("Content-Length") or 0)
            received = 0
            for line_number, binary in enumerate(response, 1):
                received += len(binary)
                raw = binary.decode("utf-8", errors="replace").strip()
                if not raw:
                    continue
                try:
                    payload = json.loads(raw)
                    if not isinstance(payload, dict):
                        raise ValueError("JSON value is not an object")
                    yield line_number, payload, raw, None
                except (json.JSONDecodeError, ValueError) as exc:
                    yield line_number, None, raw, str(exc)
            if expected and received != expected:
                raise SourceError(
                    f"truncated metadata shard {source.key}: received={received}, expected={expected}"
                )

    @staticmethod
    def open_media(record: dict) -> list[dict]:
        content = record.get("content") or {}
        dnr = content.get("descriptiveNonRepeating") or {}
        online = dnr.get("online_media") or {}
        return [x for x in (online.get("media") or []) if isinstance(x, dict)]

    def image_url(self, record: dict) -> str | None:
        candidates: list[tuple[int, int, str]] = []
        for medium in self.open_media(record):
            access = str((medium.get("usage") or {}).get("access") or "").upper()
            if access != "CC0" or str(medium.get("type") or "").lower() != "images":
                continue
            for resource in medium.get("resources") or []:
                if not isinstance(resource, dict):
                    continue
                url = str(resource.get("url") or "")
                label = str(resource.get("label") or "").lower()
                is_jpeg = ".jpg" in url.lower() or "jpeg" in label
                if not is_jpeg:
                    continue
                width = int(resource.get("width") or 0)
                height = int(resource.get("height") or 0)
                candidates.append((width * height, min(width, height), url))
            fallback = str(medium.get("content") or "")
            if fallback:
                candidates.append((0, 0, fallback))
        if not candidates:
            return None
        candidates.sort(reverse=True)
        return candidates[0][2]

    def download_image(self, url: str, object_id: str | None = None) -> bytes:
        del object_id
        return self._read(url, image=True)

    def close(self) -> None:
        return None
