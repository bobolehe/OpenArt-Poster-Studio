from __future__ import annotations

import json
import base64
import random
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from .config import Settings


class ApiError(RuntimeError):
    pass


class AICClient:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.last_image_request = 0.0
        self.last_api_scrape_request = 0.0
        self._browser_proxy_target: str | None = None
        self._playwright = None
        self._browser = None
        self._browser_page = None

    def _request(self, url: str, image: bool = False, method: str = "GET") -> tuple[bytes, dict]:
        last_error: Exception | None = None
        for attempt in range(self.settings.retry_attempts):
            if image:
                delay = self.settings.image_delay_seconds - (time.monotonic() - self.last_image_request)
                if delay > 0:
                    time.sleep(delay)
            request = urllib.request.Request(
                url,
                method=method,
                headers={
                    "User-Agent": self.settings.user_agent,
                    "AIC-User-Agent": self.settings.user_agent,
                    "Accept": "application/json,image/*;q=0.9,*/*;q=0.1",
                },
            )
            try:
                with urllib.request.urlopen(request, timeout=self.settings.request_timeout_seconds) as response:
                    if image:
                        self.last_image_request = time.monotonic()
                    return response.read(), dict(response.headers.items())
            except urllib.error.HTTPError as exc:
                last_error = exc
                if image and exc.code == 403:
                    break
                if attempt + 1 < self.settings.retry_attempts:
                    time.sleep((2**attempt) + random.random())
            except (urllib.error.URLError, TimeoutError, OSError) as exc:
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

    def post_json(self, endpoint: str, payload: dict[str, Any], throttle: bool = False) -> dict:
        if throttle:
            delay = self.settings.api_scrape_delay_seconds - (
                time.monotonic() - self.last_api_scrape_request
            )
            if delay > 0:
                time.sleep(delay)
        url = f"{self.settings.api_base.rstrip('/')}/{endpoint.lstrip('/')}"
        request = urllib.request.Request(
            url,
            data=json.dumps(payload, separators=(",", ":")).encode("utf-8"),
            method="POST",
            headers={
                "User-Agent": self.settings.user_agent,
                "AIC-User-Agent": self.settings.user_agent,
                "Accept": "application/json",
                "Content-Type": "application/json",
            },
        )
        last_error: Exception | None = None
        for attempt in range(self.settings.retry_attempts):
            try:
                with urllib.request.urlopen(request, timeout=self.settings.request_timeout_seconds) as response:
                    self.last_api_scrape_request = time.monotonic()
                    return json.loads(response.read().decode("utf-8"))
            except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError) as exc:
                last_error = exc
                if attempt + 1 < self.settings.retry_attempts:
                    time.sleep((2**attempt) + random.random())
        raise ApiError(f"POST request failed after retries: {url}: {last_error}")

    def changed_artworks_page(self, start: str, end: str, page: int, limit: int = 100) -> dict:
        fields = ",".join(
            [
                "id", "title", "alt_titles", "thumbnail", "main_reference_number",
                "date_start", "date_end", "date_display", "artist_display", "place_of_origin",
                "dimensions", "medium_display", "credit_line", "copyright_notice",
                "is_public_domain", "department_title", "artwork_type_title",
                "classification_titles", "style_titles", "subject_titles", "term_titles",
                "image_id", "alt_image_ids", "api_link", "updated_at", "source_updated_at",
            ]
        )
        return self.post_json(
            "artworks/search",
            {
                "query": {"range": {"source_updated_at": {"gte": start, "lt": end}}},
                "page": page,
                "limit": min(100, max(1, limit)),
                "fields": fields,
                "sort": [{"source_updated_at": "asc"}, {"id": "asc"}],
            },
            throttle=True,
        )

    def artwork(self, object_id: int) -> dict:
        return self.get_json(f"artworks/{object_id}").get("data") or {}

    def public_domain_sample(self, limit: int = 100) -> list[dict]:
        fields = ",".join(
            [
                "id", "title", "artist_display", "date_display", "department_title",
                "artwork_type_title", "classification_titles", "medium_display",
                "is_public_domain", "copyright_notice", "image_id", "thumbnail",
                "subject_titles", "term_titles", "style_titles", "place_of_origin",
                "updated_at", "main_reference_number",
            ]
        )
        data = self.get_json(
            "artworks/search",
            {
                "query[term][is_public_domain]": "true",
                "limit": min(100, max(1, limit)),
                "fields": fields,
            },
        )
        return list(data.get("data") or [])

    def iiif_url(self, image_id: str) -> str:
        return f"https://www.artic.edu/iiif/2/{image_id}/full/{self.settings.iiif_width_px},/0/default.jpg"

    @staticmethod
    def _data_url_script(url: str) -> str:
        return """(async()=>{
          const response=await fetch(%s,{credentials:'include'});
          const blob=await response.blob();
          if(!response.ok || !blob.type.startsWith('image/'))
            throw new Error('image HTTP '+response.status+' '+blob.type);
          return await new Promise((resolve,reject)=>{
            const reader=new FileReader();reader.onload=()=>resolve(reader.result);
            reader.onerror=reject;reader.readAsDataURL(blob);
          });
        })()""" % json.dumps(url)

    def _download_via_browser_proxy(self, url: str, object_id: int | None) -> bytes:
        base = "http://127.0.0.1:3456"
        if not self._browser_proxy_target:
            landing = f"https://www.artic.edu/artworks/{object_id}" if object_id else "https://www.artic.edu/"
            request = urllib.request.Request(base + "/new", data=landing.encode("utf-8"), method="POST")
            with urllib.request.urlopen(request, timeout=45) as response:
                self._browser_proxy_target = str(json.loads(response.read().decode("utf-8"))["targetId"])
            time.sleep(5)
        target = urllib.parse.quote(self._browser_proxy_target)
        request = urllib.request.Request(
            f"{base}/eval?target={target}",
            data=self._data_url_script(url).encode("utf-8"),
            method="POST",
            headers={"Content-Type": "text/plain; charset=utf-8"},
        )
        with urllib.request.urlopen(request, timeout=120) as response:
            result = json.loads(response.read().decode("utf-8"))
        data_url = str(result.get("value") or "")
        if not data_url.startswith("data:image/"):
            raise ApiError(str(result.get("error") or "browser proxy returned no image"))
        return base64.b64decode(data_url.split(",", 1)[1])

    def _download_via_playwright(self, url: str, object_id: int | None) -> bytes:
        if self._browser_page is None:
            try:
                from playwright.sync_api import sync_playwright
            except ImportError as exc:
                raise ApiError("Playwright is required for the AIC Cloudflare image fallback") from exc
            self._playwright = sync_playwright().start()
            self._browser = self._playwright.chromium.launch(
                channel="chrome",
                headless=False,
                args=[
                    "--disable-blink-features=AutomationControlled",
                    "--window-position=-32000,-32000",
                    "--window-size=900,700",
                ],
            )
            self._browser_page = self._browser.new_page()
            landing = f"https://www.artic.edu/artworks/{object_id}" if object_id else "https://www.artic.edu/"
            self._browser_page.goto(landing, wait_until="domcontentloaded", timeout=60_000)
            self._browser_page.wait_for_timeout(8_000)
        data_url = self._browser_page.evaluate(self._data_url_script(url))
        if not isinstance(data_url, str) or not data_url.startswith("data:image/"):
            raise ApiError("Playwright returned no image")
        return base64.b64decode(data_url.split(",", 1)[1])

    def download_image(self, url: str, object_id: int | None = None) -> bytes:
        try:
            return self._request(url, image=True)[0]
        except ApiError as direct_error:
            proxy_error = None
            try:
                return self._download_via_browser_proxy(url, object_id)
            except Exception as exc:
                proxy_error = exc
            try:
                return self._download_via_playwright(url, object_id)
            except Exception as playwright_error:
                raise ApiError(
                    f"direct image request failed: {direct_error}; browser proxy failed: {proxy_error}; "
                    f"Playwright failed: {playwright_error}"
                ) from playwright_error

    def close(self) -> None:
        if self._browser_proxy_target:
            try:
                urllib.request.urlopen(
                    f"http://127.0.0.1:3456/close?target={urllib.parse.quote(self._browser_proxy_target)}",
                    timeout=10,
                ).read()
            except Exception:
                pass
            self._browser_proxy_target = None
        if self._browser is not None:
            try:
                self._browser.close()
            except Exception:
                pass
            self._browser = None
            self._browser_page = None
        if self._playwright is not None:
            try:
                self._playwright.stop()
            except Exception:
                pass
            self._playwright = None

    def remote_dump_info(self) -> dict:
        request = urllib.request.Request(
            self.settings.data_dump_url,
            method="HEAD",
            headers={"User-Agent": self.settings.user_agent, "AIC-User-Agent": self.settings.user_agent},
        )
        with urllib.request.urlopen(request, timeout=self.settings.request_timeout_seconds) as response:
            return {
                "etag": str(response.headers.get("ETag") or "").strip('"'),
                "last_modified": response.headers.get("Last-Modified"),
                "content_length": int(response.headers.get("Content-Length") or 0),
            }

    def download_dump(self, destination: Path) -> dict:
        destination.parent.mkdir(parents=True, exist_ok=True)
        part = destination.with_suffix(destination.suffix + ".part")
        start = part.stat().st_size if part.exists() else 0
        headers = {"User-Agent": self.settings.user_agent, "AIC-User-Agent": self.settings.user_agent}
        if start:
            headers["Range"] = f"bytes={start}-"
        request = urllib.request.Request(self.settings.data_dump_url, headers=headers)
        with urllib.request.urlopen(request, timeout=self.settings.request_timeout_seconds) as response:
            append = start > 0 and getattr(response, "status", 200) == 206
            if not append:
                start = 0
            with part.open("ab" if append else "wb") as output:
                while True:
                    block = response.read(1024 * 1024)
                    if not block:
                        break
                    output.write(block)
        part.replace(destination)
        return {"path": str(destination), "bytes": destination.stat().st_size}
