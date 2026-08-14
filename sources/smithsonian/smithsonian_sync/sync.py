from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timezone
from pathlib import Path

from open_source_engine.storage import image_destination

from .client import SmithsonianClient
from .config import Settings
from .images import inspect_image, save_atomic
from .rules import evaluate


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _group(record: dict, name: str) -> list[dict]:
    return [
        x for x in (((record.get("content") or {}).get("freetext") or {}).get(name) or [])
        if isinstance(x, dict)
    ]


def _values(record: dict, name: str) -> list[str]:
    return [str(x.get("content") or "").strip() for x in _group(record, name) if str(x.get("content") or "").strip()]


def _label_values(record: dict, name: str, labels: set[str]) -> list[str]:
    labels = {x.lower() for x in labels}
    return [
        str(x.get("content") or "").strip()
        for x in _group(record, name)
        if str(x.get("label") or "").strip().lower() in labels and str(x.get("content") or "").strip()
    ]


def metadata_hash(record: dict) -> tuple[str, str]:
    raw = json.dumps(record, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest(), raw


def _artist_display(record: dict) -> str | None:
    preferred = _label_values(
        record,
        "name",
        {"artist", "maker", "photographer", "designer", "draftsman", "print maker", "engraver"},
    )
    names = preferred or _values(record, "name")
    return "; ".join(names[:4]) or None


def _title(record: dict) -> str | None:
    dnr = ((record.get("content") or {}).get("descriptiveNonRepeating") or {})
    value = dnr.get("title") or {}
    return str(value.get("content") or "").strip() or None


def normalized(
    record: dict,
    settings: Settings,
    client: SmithsonianClient | None = None,
    *,
    source_key: str = "",
    source_scan_token: str = "",
) -> tuple[dict, str]:
    client = client or SmithsonianClient(settings)
    decision = evaluate(record, settings, client)
    digest, raw = metadata_hash(record)
    dnr = ((record.get("content") or {}).get("descriptiveNonRepeating") or {})
    object_id = str(record.get("id") or dnr.get("record_ID") or "").strip()
    if not object_id:
        raise ValueError("Smithsonian record has no id")
    title = _title(record)
    rights = " | ".join(_values(record, "objectRights")) or None
    object_types = _values(record, "objectType")
    medium = _label_values(record, "physicalDescription", {"medium", "materials", "material"})
    dates = _values(record, "date")
    set_names = _values(record, "setName")
    topics = _values(record, "topic")
    record_url = str(dnr.get("record_link") or dnr.get("guid") or "").strip() or None
    metadata_access = str((dnr.get("metadata_usage") or {}).get("access") or "").upper()
    return {
        "object_id": object_id,
        "title": title,
        "artist": _artist_display(record),
        "object_date": "; ".join(dates[:3]) or None,
        "department": "; ".join(set_names[:3]) or str(dnr.get("data_source") or "") or record.get("unitCode"),
        "classification": "; ".join(topics[:8]) or None,
        "object_name": "; ".join(object_types[:4]) or None,
        "medium": "; ".join(medium[:4]) or None,
        "public_domain": int(metadata_access == "CC0" or "cc0" in str(rights or "").lower()),
        "rights_and_reproduction": rights,
        "object_url": record_url,
        "primary_image_url": client.image_url(record),
        "metadata_date": None,
        "metadata_hash": digest,
        "eligibility_code": decision.code,
        "eligibility_explanation": decision.explanation,
        "is_eligible": int(decision.eligible),
        "unit_code": str(record.get("unitCode") or dnr.get("unit_code") or "").upper(),
        "source_key": source_key,
        "source_scan_token": source_scan_token,
    }, raw


def _safe_id(object_id: str) -> str:
    value = re.sub(r"[^A-Za-z0-9._-]+", "_", str(object_id)).strip("._")
    return value[:100] or hashlib.sha1(str(object_id).encode()).hexdigest()[:20]


def download_one(
    client: SmithsonianClient, object_id: str, url: str, min_short_side: int, root: Path
):
    data = client.download_image(url, object_id)
    sha, width, height, ext = inspect_image(data)
    quality = "downloaded_resolution_passed" if min(width, height) >= min_short_side else "downloaded_low_resolution"
    folder = "pending_edge_review" if quality.endswith("passed") else "review_low_resolution"
    target, stored_path = image_destination(
        root, "smithsonian", folder, f"si_{_safe_id(object_id)}_{sha[:12]}{ext}"
    )
    save_atomic(target, data)
    return object_id, stored_path, sha, width, height, quality
