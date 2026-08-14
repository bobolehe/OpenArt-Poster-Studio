from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path

from open_source_engine.storage import image_destination

from .client import AICClient
from .config import Settings
from .images import inspect_image, save_atomic
from .rules import evaluate


RAW_FIELDS = [
    "id", "title", "alt_titles", "thumbnail", "main_reference_number",
    "date_start", "date_end", "date_display", "artist_display", "place_of_origin",
    "dimensions", "medium_display", "credit_line", "copyright_notice",
    "is_public_domain", "department_title", "artwork_type_title",
    "classification_titles", "style_titles", "subject_titles", "term_titles",
    "image_id", "alt_image_ids", "api_link", "updated_at", "source_updated_at",
]


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def compact_record(record: dict) -> dict:
    return {key: record.get(key) for key in RAW_FIELDS}


def metadata_hash(record: dict) -> tuple[str, str]:
    compact = compact_record(record)
    raw = json.dumps(compact, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest(), raw


def normalized(record: dict, settings: Settings, client: AICClient | None = None) -> tuple[dict, str]:
    decision = evaluate(record, settings)
    digest, raw = metadata_hash(record)
    rights = record.get("copyright_notice")
    if decision.eligible and not str(rights or "").strip():
        rights = (
            "Art Institute of Chicago Open Access; record is_public_domain=true and carries no additional "
            "copyright notice; image is released under CC0 for commercial and non-commercial reuse."
        )
    image_id = str(record.get("image_id") or "")
    iiif = (client or AICClient(settings)).iiif_url(image_id) if image_id else None
    classifications = record.get("classification_titles") or []
    return {
        "object_id": int(record["id"]),
        "title": record.get("title"),
        "artist": record.get("artist_display"),
        "object_date": record.get("date_display"),
        "department": record.get("department_title"),
        "classification": "; ".join(str(x) for x in classifications),
        "object_name": record.get("artwork_type_title"),
        "medium": record.get("medium_display"),
        "public_domain": int(record.get("is_public_domain") is True),
        "rights_and_reproduction": rights,
        "object_url": f"https://www.artic.edu/artworks/{int(record['id'])}",
        "primary_image_url": iiif,
        "metadata_date": record.get("updated_at") or record.get("source_updated_at"),
        "metadata_hash": digest,
        "eligibility_code": decision.code,
        "eligibility_explanation": decision.explanation,
        "is_eligible": int(decision.eligible),
    }, raw


def download_one(client: AICClient, object_id: int, url: str, min_short_side: int, root: Path):
    data = client.download_image(url, object_id)
    sha, width, height, ext = inspect_image(data)
    quality = "downloaded_resolution_passed" if min(width, height) >= min_short_side else "downloaded_low_resolution"
    folder = "pending_edge_review" if quality.endswith("passed") else "review_low_resolution"
    target, stored_path = image_destination(root, "artic", folder, f"aic_{object_id}_{sha[:12]}{ext}")
    save_atomic(target, data)
    return object_id, stored_path, sha, width, height, quality
