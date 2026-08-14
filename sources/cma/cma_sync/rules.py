from __future__ import annotations

from dataclasses import dataclass

from .config import Settings


@dataclass(frozen=True)
class Decision:
    eligible: bool
    code: str
    explanation: str


def evaluate(record: dict, settings: Settings) -> Decision:
    license_status = str(record.get("share_license_status") or "").strip().upper()
    if license_status != "CC0":
        return Decision(False, "not_cc0", f"share_license_status={license_status or 'missing'}")

    images = record.get("images") or {}
    selected = images.get(settings.image_variant) or images.get("print") or images.get("web")
    if not isinstance(selected, dict) or not selected.get("url"):
        return Decision(False, "missing_open_image", "CC0 record has no downloadable image URL")

    copyright_text = str(record.get("copyright") or "").strip()
    if copyright_text and not any(
        phrase in copyright_text.lower()
        for phrase in ["public domain", "cc0", "no known copyright"]
    ):
        return Decision(False, "extra_copyright_notice", copyright_text[:500])

    artwork_type = str(record.get("type") or "").strip().lower()
    technique = str(record.get("technique") or "").strip().lower()
    collection = str(record.get("collection") or "").strip().lower()
    haystack = " | ".join([artwork_type, technique, collection])
    rejected = next((term for term in settings.rejected_terms if term in haystack), None)
    if rejected:
        return Decision(False, "physical_or_unsuitable_type", f"matched rejected term: {rejected}")

    type_match = any(term == artwork_type or term in artwork_type for term in settings.allowed_artwork_types)
    technique_match = any(term in technique for term in settings.allowed_technique_terms)
    if not (type_match or technique_match):
        return Decision(
            False,
            "not_flat_art",
            f"type={artwork_type or 'missing'}; technique={technique or 'missing'}",
        )
    return Decision(
        True,
        "cc0_flat_art_candidate",
        f"share_license_status=CC0; type={artwork_type}; official {settings.image_variant} image",
    )
