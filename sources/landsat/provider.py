from __future__ import annotations

import hashlib
import http.client
import io
import re
import time
import urllib.error
import urllib.request
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup
from PIL import Image, ImageOps

from open_source_engine.http import cached, fetch


source_id = "landsat"
database_name = "landsat_earth_as_art.sqlite3"
IMAGE_RECIPE = "art_only_crop_v1"


def _text(node) -> str:
    return " ".join(node.get_text(" ", strip=True).split()) if node else ""


def iter_records(root: Path, config: dict, *, trial: bool):
    search_url = config["catalog_url"]
    raw = cached(search_url, root / "data/upstream/search.html", config).decode("utf-8", errors="replace")
    soup = BeautifulSoup(raw, "html.parser")
    records = {}
    for anchor in soup.select('a[href*="/media-gallery/earth-as-art/"]'):
        href = urljoin(search_url, anchor.get("href"))
        if href in records:
            continue
        cells = anchor.find_parent("tr").find_all("td") if anchor.find_parent("tr") else []
        records[href] = {
            "title": _text(anchor),
            "type": _text(cells[1]) if len(cells) > 1 else "Earth As Art",
            "keywords": _text(cells[2]) if len(cells) > 2 else "",
            "summary": _text(cells[3]) if len(cells) > 3 else "",
            "coordinates": _text(cells[4]) if len(cells) > 4 else "",
            "object_url": href,
        }
    def detail_for(href: str) -> dict:
        record = records[href]
        key = hashlib.sha256(href.encode("utf-8")).hexdigest()
        detail = cached(href, root / "data/upstream/pages" / f"{key}.html", config).decode("utf-8", errors="replace")
        page = BeautifulSoup(detail, "html.parser")
        jpg = page.find("a", string=lambda value: bool(value and "JPG Download" in value))
        tif = page.find("a", string=lambda value: bool(value and "TIF Download" in value))
        source_box = next((node for node in page.select(".card-header") if _text(node).lower().startswith("sources:")), None)
        record.update({
            "title": _text(page.select_one("h1")) or record["title"],
            "description": _text(page.select_one(".field--name-field-description")) or record["summary"],
            "source_sensor": re.sub(r"^Sources:\s*", "", _text(source_box), flags=re.I),
            "coordinates": _text(page.select_one(".field--name-field-coordinates")) or record["coordinates"],
            "jpg_download": urljoin(href, jpg.get("href")) if jpg else "",
            "tif_download": urljoin(href, tif.get("href")) if tif else "",
        })
        return record

    ordered = sorted(records)
    with ThreadPoolExecutor(max_workers=max(1, int(config.get("metadata_workers", 4)))) as pool:
        for record in pool.map(detail_for, ordered):
            yield record


def normalize(record: dict, config: dict):
    path = urlparse(record["object_url"]).path.strip("/").split("/")
    object_id = "-".join(path[-2:])
    eligible = bool(record.get("jpg_download"))
    sensor = str(record.get("source_sensor") or "Landsat/remote sensing")
    raw = {
        **record,
        "public_domain_evidence": config["public_domain_evidence"],
        "catalog_url": config["catalog_url"],
        "commercial_candidate_recipe": IMAGE_RECIPE,
        "commercial_candidate_note": "Derived art-only crop excludes the branded title/description frame and agency identifiers.",
    }
    row = {
        "object_id": object_id,
        "title": record.get("title"),
        "artist": "U.S. Geological Survey, Earth Resources Observation and Science Center",
        "object_date": None,
        "department": "USGS EROS",
        "classification": "Earth As Art",
        "object_name": "Satellite image",
        "medium": f"{sensor} satellite composite",
        "public_domain": 1,
        "rights_and_reproduction": "USGS Landsat imagery is public domain; the saved commercial candidate is an art-only crop that excludes the branded header, footer, and agency identifiers. Source acknowledgement requested.",
        "object_url": record["object_url"],
        "primary_image_url": record.get("jpg_download"),
        "image_recipe": IMAGE_RECIPE,
        "metadata_date": None,
        "eligibility_code": "usgs_public_domain_earth_as_art" if eligible else "missing_official_jpg_download",
        "eligibility_explanation": "Official USGS EROS Earth As Art record with a JPG download; USGS identifies Landsat data as public domain. The downloader creates a traceable art-only crop and excludes the branded surrounding layout." if eligible else "Earth As Art record has no official JPG download.",
        "is_eligible": int(eligible),
    }
    return row, raw


def _largest_run(flags: list[bool], max_gap: int) -> tuple[int, int]:
    filled = flags[:]
    index = 0
    while index < len(filled):
        if filled[index]:
            index += 1
            continue
        end = index
        while end < len(filled) and not filled[end]:
            end += 1
        if index > 0 and end < len(filled) and end - index <= max_gap:
            for position in range(index, end):
                filled[position] = True
        index = end
    best = (0, 0)
    start = None
    for index, enabled in enumerate(filled + [False]):
        if enabled and start is None:
            start = index
        elif not enabled and start is not None:
            if index - start > best[1] - best[0]:
                best = (start, index)
            start = None
    return best


def _art_only_crop(data: bytes) -> tuple[bytes, dict]:
    source_sha256 = hashlib.sha256(data).hexdigest()
    with Image.open(io.BytesIO(data)) as opened:
        image = ImageOps.exif_transpose(opened).convert("RGB")
        source_width, source_height = image.size
        sample = image.copy()
        sample.thumbnail((1000, 1000), Image.Resampling.BILINEAR)
        width, height = sample.size
        pixels = sample.load()
        threshold = 24
        minimum_coverage = 0.30
        row_flags = [
            sum(max(pixels[x, y]) > threshold for x in range(width)) / width >= minimum_coverage
            for y in range(height)
        ]
        top, bottom = _largest_run(row_flags, max(2, round(height * 0.006)))
        if bottom <= top:
            raise RuntimeError("art-only panel row detection failed")
        column_flags = [
            sum(max(pixels[x, y]) > threshold for y in range(top, bottom)) / (bottom - top) >= minimum_coverage
            for x in range(width)
        ]
        left, right = _largest_run(column_flags, max(2, round(width * 0.006)))
        if right <= left:
            raise RuntimeError("art-only panel column detection failed")

        # Expand by one sampled pixel so the visual boundary is retained, then
        # map the panel back to source resolution.
        left, top = max(0, left - 1), max(0, top - 1)
        right, bottom = min(width, right + 1), min(height, bottom + 1)
        crop_box = (
            round(left * source_width / width),
            round(top * source_height / height),
            round(right * source_width / width),
            round(bottom * source_height / height),
        )
        crop_width = crop_box[2] - crop_box[0]
        crop_height = crop_box[3] - crop_box[1]
        if crop_width < source_width * 0.60 or crop_height < source_height * 0.60:
            raise RuntimeError(f"detected art panel is implausibly small: {crop_box}")
        removed = 1 - (crop_width * crop_height) / (source_width * source_height)
        if removed < 0.02:
            raise RuntimeError("branded surrounding layout was not detected")

        output = io.BytesIO()
        image.crop(crop_box).save(output, format="JPEG", quality=95, subsampling=0, optimize=True)
        details = {
            "recipe": IMAGE_RECIPE,
            "algorithm": "largest_nonblack_rect_v1",
            "source_sha256": source_sha256,
            "source_width": source_width,
            "source_height": source_height,
            "crop_box": list(crop_box),
            "output_width": crop_width,
            "output_height": crop_height,
            "removed_area_fraction": round(removed, 6),
            "excluded_branded_layout": True,
        }
        return output.getvalue(), details


def download_image(url: str, object_id: str, root: Path, config: dict) -> tuple[bytes, dict]:
    if url.lower().endswith(".zip"):
        safe_id = re.sub(r"[^A-Za-z0-9_-]+", "_", object_id)
        archive = root / "data/upstream/image_archives" / f"{safe_id}_{hashlib.sha256(url.encode()).hexdigest()[:12]}.zip"
        data = _resumable_download(url, archive, config)
    else:
        data = fetch(url, config, accept="application/zip,image/*")[0]
    if url.lower().endswith(".zip") or data[:4] == b"PK\x03\x04":
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            images = [info for info in archive.infolist() if info.filename.lower().endswith((".jpg", ".jpeg", ".png"))]
            if not images:
                raise RuntimeError("USGS JPG archive contains no raster image")
            selected = max(images, key=lambda info: info.file_size)
            data = archive.read(selected)
    return _art_only_crop(data)


def _resumable_download(url: str, path: Path, config: dict) -> bytes:
    """Download a large USGS archive with verified HTTP Range resumption."""
    if path.is_file():
        return path.read_bytes()
    path.parent.mkdir(parents=True, exist_ok=True)
    partial = path.with_suffix(path.suffix + ".part")
    attempts = max(6, int(config.get("retry_attempts", 4)) * 3)
    expected_total = None
    last_error: Exception | None = None
    for attempt in range(attempts):
        offset = partial.stat().st_size if partial.is_file() else 0
        headers = {
            "User-Agent": str(config.get("user_agent") or "OpenAccessPosterStudio/1.0"),
            "Accept": "application/zip,image/*",
        }
        if offset:
            headers["Range"] = f"bytes={offset}-"
        request = urllib.request.Request(url, headers=headers)
        try:
            with urllib.request.urlopen(request, timeout=int(config.get("request_timeout_seconds", 180))) as response:
                status = int(getattr(response, "status", response.getcode()))
                content_range = str(response.headers.get("Content-Range") or "")
                if offset and status != 206:
                    offset = 0
                    partial.unlink(missing_ok=True)
                match = re.search(r"/(\d+)$", content_range)
                if match:
                    expected_total = int(match.group(1))
                elif response.headers.get("Content-Length"):
                    expected_total = offset + int(response.headers["Content-Length"])
                mode = "ab" if offset and status == 206 else "wb"
                with partial.open(mode) as handle:
                    while True:
                        chunk = response.read(1024 * 1024)
                        if not chunk:
                            break
                        handle.write(chunk)
            size = partial.stat().st_size
            if expected_total is None or size == expected_total:
                partial.replace(path)
                return path.read_bytes()
            last_error = RuntimeError(f"incomplete archive: {size}/{expected_total} bytes")
        except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError, OSError, http.client.HTTPException) as exc:
            last_error = exc
        if attempt + 1 < attempts:
            time.sleep(min(8.0, 1.0 + attempt))
    raise RuntimeError(f"resumable request failed after {attempts} attempts: {url}: {last_error}")
