from __future__ import annotations

import json
import re
from io import BytesIO
from pathlib import Path

from PIL import Image, ImageOps

from open_source_engine.http import cached, fetch


source_id = "loc"
database_name = "loc_free_to_use.sqlite3"


def _browser_master_records(root: Path) -> dict[str, dict]:
    path = root / "data/browser_original_records.json"
    if not path.is_file():
        return {}
    records = json.loads(path.read_text(encoding="utf-8"))
    result = {}
    for record in records if isinstance(records, list) else []:
        object_id = str(record.get("id") or "").strip()
        best = record.get("best") if isinstance(record.get("best"), dict) else {}
        url = str(best.get("url") or "")
        if object_id and url.startswith("https://tile.loc.gov/storage-services/master/"):
            result[object_id] = best
    return result


def _item_id(value: object) -> str:
    match = re.search(r"/item/([^/]+)", str(value or ""))
    return match.group(1) if match else str(value or "").strip()


def iter_records(root: Path, config: dict, *, trial: bool):
    upstream = root / "data/upstream"
    base = str(config["dataset_base"]).rstrip("/")
    sample = "sample-data/" if trial else ""
    metadata = json.loads(cached(base + "/" + sample + "metadata.json", upstream / f"{sample.replace('/', '-') or 'full-'}metadata.json", config).decode("utf-8"))
    manifest = json.loads(cached(base + "/" + sample + "manifest.json", upstream / f"{sample.replace('/', '-') or 'full-'}manifest.json", config).decode("utf-8"))
    columns = manifest["cols"]
    browser_master = _browser_master_records(root)
    largest = {}
    for values in manifest["rows"]:
        row = dict(zip(columns, values))
        item = _item_id(row.get("item_id"))
        if not item:
            continue
        if item not in largest or int(row.get("size") or 0) > int(largest[item].get("size") or 0):
            largest[item] = row
    for item in metadata:
        object_id = _item_id(item.get("Id") or item.get("Url"))
        if object_id:
            asset = largest.get(object_id)
            if asset is None:
                item_path = str(item.get("Id") or item.get("Url") or "").replace("http://", "").replace("https://", "")
                asset = next((row for row in largest.values() if str(row.get("object_key") or "").split("/data/", 1)[-1].rsplit("_", 1)[0] in item_path), None)
            yield {
                "metadata": item,
                "manifest": asset,
                "object_id": object_id,
                "browser_master": browser_master.get(object_id),
            }


def _names(item: dict) -> str:
    values = []
    for key in ["Creators", "Contributors"]:
        for entry in item.get(key) or []:
            if isinstance(entry, dict):
                value = entry.get("Name") or entry.get("name")
            else:
                value = entry
            if value and str(value).strip() not in values:
                values.append(str(value).strip())
    return "; ".join(values[:5])


def _join(value: object) -> str:
    if isinstance(value, list):
        return "; ".join(str(x) for x in value if x)
    return str(value or "")


def normalize(record: dict, config: dict):
    item = record["metadata"]
    asset = record.get("manifest") or {}
    browser_master = record.get("browser_master") or {}
    object_id = str(record["object_id"])
    object_key = str(asset.get("object_key") or "")
    image_url = object_key if object_key.startswith("http") else ("https://" + object_key if object_key else "")
    master_url = str(browser_master.get("url") or "")
    if master_url.startswith("https://tile.loc.gov/storage-services/master/"):
        image_url = master_url
    eligible = bool(image_url and item.get("Digitized"))
    rights = _join(item.get("Rights")) or "Library of Congress Free to Use and Reuse curated selection"
    raw = {
        **item,
        "free_to_use_manifest": asset,
        "browser_verified_master": browser_master or None,
        "dataset_page": config["dataset_page"],
    }
    row = {
        "object_id": object_id,
        "title": item.get("Title"),
        "artist": _names(item),
        "object_date": _join(item.get("Date_text") or item.get("Date")),
        "department": "Library of Congress",
        "classification": _join(item.get("Set")),
        "object_name": _join(item.get("Original_format")) or "Still image",
        "medium": _join(item.get("Medium")) or _join(item.get("Genre")),
        "public_domain": 1,
        "rights_and_reproduction": rights,
        "object_url": item.get("Url") or f"https://www.loc.gov/item/{object_id}/",
        "primary_image_url": image_url,
        "image_recipe": "loc_master_tiff_to_jpeg_v1" if browser_master else None,
        "metadata_date": item.get("Last_updated_in_api"),
        "eligibility_code": "loc_free_to_use_curated_image" if eligible else "loc_missing_curated_image",
        "eligibility_explanation": "Included in the official Library of Congress Free to Use and Reuse data package with a downloadable curated image." if eligible else "Curated record lacks a matching downloadable image file.",
        "is_eligible": int(eligible),
    }
    return row, raw


def _tiff_to_jpeg(data: bytes, source_url: str) -> tuple[bytes, dict]:
    Image.MAX_IMAGE_PIXELS = None
    with Image.open(BytesIO(data)) as source:
        source.load()
        source = ImageOps.exif_transpose(source)
        width, height = source.size
        output = source.convert("RGB")
        target = BytesIO()
        output.save(target, format="JPEG", quality=95, subsampling=0, optimize=True, progressive=True)
    import hashlib

    return target.getvalue(), {
        "recipe": "loc_master_tiff_to_jpeg_v1",
        "source_url": source_url,
        "source_sha256": hashlib.sha256(data).hexdigest(),
        "source_width": width,
        "source_height": height,
        "crop_box": [0, 0, width, height],
        "conversion": "TIFF first frame to RGB JPEG, quality=95, subsampling=0, optimize=true, progressive=true",
    }


def download_image(url: str, object_id: str, root: Path, config: dict) -> bytes | tuple[bytes, dict]:
    if url.startswith("https://tile.loc.gov/storage-services/master/") and url.lower().endswith((".tif", ".tiff")):
        cached_master = root / "data/upstream/browser_master" / f"{object_id}.tif"
        data = cached_master.read_bytes() if cached_master.is_file() else fetch(url, config, accept="image/tiff,image/*")[0]
        return _tiff_to_jpeg(data, url)
    return fetch(url, config, accept="image/*")[0]
