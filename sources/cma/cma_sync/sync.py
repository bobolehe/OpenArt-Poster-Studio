from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path

from open_source_engine.storage import image_destination

from .client import CMAClient
from .config import Settings
from .images import inspect_image, save_atomic
from .rules import evaluate


RAW_FIELDS = [
    "id", "accession_number", "share_license_status", "tombstone", "title",
    "alternate_titles", "series", "creation_date", "creation_date_earliest",
    "creation_date_latest", "creators", "culture", "technique", "department",
    "collection", "type", "measurements", "copyright", "creditline", "url",
    "images", "alternate_images", "description", "did_you_know", "updated_at",
    "legal_status", "record_type",
]


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def compact_record(record: dict) -> dict:
    return {key: record.get(key) for key in RAW_FIELDS}


def metadata_hash(record: dict) -> tuple[str, str]:
    compact = compact_record(record)
    raw = json.dumps(compact, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest(), raw


def _artist_display(record: dict) -> str | None:
    creators = record.get("creators") or []
    preferred = [
        str(x.get("description") or "").strip()
        for x in creators
        if str(x.get("role") or "").lower() in {"artist", "maker", "photographer", "designer"}
    ]
    all_names = [str(x.get("description") or "").strip() for x in creators]
    names = [x for x in (preferred or all_names) if x]
    return "; ".join(names[:4]) or None


def normalized(record: dict, settings: Settings, client: CMAClient | None = None) -> tuple[dict, str]:
    decision = evaluate(record, settings)
    digest, raw = metadata_hash(record)
    rights = record.get("copyright")
    if decision.eligible and not str(rights or "").strip():
        rights = (
            "Cleveland Museum of Art Open Access; record share_license_status=CC0 and carries no additional "
            "copyright notice; image is released under CC0 for commercial and non-commercial reuse."
        )
    image_url = (client or CMAClient(settings)).image_url(record)
    object_id = int(record["id"])
    return {
        "object_id": object_id,
        "title": record.get("title"),
        "artist": _artist_display(record),
        "object_date": record.get("creation_date"),
        "department": record.get("department"),
        "classification": record.get("collection"),
        "object_name": record.get("type"),
        "medium": record.get("technique"),
        "public_domain": int(str(record.get("share_license_status") or "").upper() == "CC0"),
        "rights_and_reproduction": rights,
        "object_url": record.get("url") or f"https://www.clevelandart.org/art/{record.get('accession_number')}",
        "primary_image_url": image_url,
        "metadata_date": record.get("updated_at"),
        "metadata_hash": digest,
        "eligibility_code": decision.code,
        "eligibility_explanation": decision.explanation,
        "is_eligible": int(decision.eligible),
    }, raw


def download_one(client: CMAClient, object_id: int, url: str, min_short_side: int, root: Path):
    data = client.download_image(url, object_id)
    sha, width, height, ext = inspect_image(data)
    quality = "downloaded_resolution_passed" if min(width, height) >= min_short_side else "downloaded_low_resolution"
    folder = "pending_edge_review" if quality.endswith("passed") else "review_low_resolution"
    target, stored_path = image_destination(root, "cma", folder, f"cma_{object_id}_{sha[:12]}{ext}")
    save_atomic(target, data)
    return object_id, stored_path, sha, width, height, quality
