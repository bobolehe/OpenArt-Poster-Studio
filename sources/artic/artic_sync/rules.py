from __future__ import annotations

from dataclasses import dataclass

from .config import Settings


@dataclass(frozen=True)
class Eligibility:
    eligible: bool
    code: str
    explanation: str


def evaluate(record: dict, settings: Settings) -> Eligibility:
    if record.get("is_public_domain") is not True:
        return Eligibility(False, "not_public_domain", "is_public_domain is not true")
    if not str(record.get("image_id") or "").strip():
        return Eligibility(False, "no_primary_image", "image_id is empty")
    notice = str(record.get("copyright_notice") or "").strip()
    if notice and "cc0" not in notice.lower() and "public domain" not in notice.lower():
        return Eligibility(False, "rights_notice_present", "copyright notice needs conservative review")

    artwork_type = str(record.get("artwork_type_title") or "").lower()
    classifications = " ".join(str(x) for x in (record.get("classification_titles") or [])).lower()
    combined = f"{artwork_type} {classifications}"
    if any(term.lower() in combined for term in settings.rejected_terms):
        return Eligibility(False, "non_flat_object", "rejected physical or time-based object type")
    allowed = any(term.lower() in artwork_type for term in settings.allowed_artwork_types)
    allowed = allowed or any(term.lower() in classifications for term in settings.allowed_classification_terms)
    if not allowed:
        return Eligibility(False, "classification_not_allowed", "not an allowed flat-art type")
    return Eligibility(True, "cc0_flat_art_candidate", "CC0/public-domain flat-art candidate")
