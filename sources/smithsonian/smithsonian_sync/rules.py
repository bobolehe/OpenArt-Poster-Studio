from __future__ import annotations

from dataclasses import dataclass

from .client import SmithsonianClient
from .config import Settings


@dataclass(frozen=True)
class Decision:
    eligible: bool
    code: str
    explanation: str


def _contents(record: dict, group: str) -> list[str]:
    freetext = ((record.get("content") or {}).get("freetext") or {})
    return [
        str(item.get("content") or "").strip()
        for item in (freetext.get(group) or [])
        if isinstance(item, dict) and str(item.get("content") or "").strip()
    ]


def evaluate(record: dict, settings: Settings, client: SmithsonianClient | None = None) -> Decision:
    content = record.get("content") or {}
    dnr = content.get("descriptiveNonRepeating") or {}
    metadata_access = str((dnr.get("metadata_usage") or {}).get("access") or "").upper()
    if metadata_access and metadata_access != "CC0":
        return Decision(False, "metadata_not_cc0", f"metadata_usage.access={metadata_access}")

    media = SmithsonianClient.open_media(record)
    cc0_images = [
        item for item in media
        if str(item.get("type") or "").lower() == "images"
        and str((item.get("usage") or {}).get("access") or "").upper() == "CC0"
    ]
    if not cc0_images:
        return Decision(False, "missing_cc0_image", "no image asset with usage.access=CC0")

    image_url = (client or SmithsonianClient(settings)).image_url(record)
    if not image_url:
        return Decision(False, "missing_downloadable_jpeg", "CC0 image has no downloadable JPEG or delivery URL")

    rights = " | ".join(_contents(record, "objectRights"))
    lower_rights = rights.lower()
    if rights and not any(x in lower_rights for x in ["cc0", "public domain", "no known copyright"]):
        return Decision(False, "extra_rights_notice", rights[:500])

    object_types = _contents(record, "objectType")
    media_description = _contents(record, "physicalDescription")
    haystack = " | ".join([*object_types, *media_description]).lower()
    rejected = next((term for term in settings.rejected_terms if term in haystack), None)
    if rejected:
        return Decision(False, "physical_or_unsuitable_type", f"matched rejected term: {rejected}")

    flat = next((term for term in settings.allowed_flat_terms if term in haystack), None)
    technique = next((term for term in settings.allowed_medium_terms if term in haystack), None)
    if not (flat or technique):
        return Decision(False, "not_flat_art", f"type/medium={haystack[:500] or 'missing'}")

    return Decision(
        True,
        "cc0_flat_art_candidate",
        f"media usage.access=CC0; type/medium matched {flat or technique}; official high-resolution JPEG",
    )
