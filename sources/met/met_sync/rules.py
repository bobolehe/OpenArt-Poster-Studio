from __future__ import annotations

from dataclasses import dataclass

from .config import Settings


@dataclass(frozen=True)
class Eligibility:
    eligible: bool
    code: str
    explanation: str


def evaluate(record: dict, settings: Settings) -> Eligibility:
    if record.get("isPublicDomain") is not True:
        return Eligibility(False, "not_public_domain", "isPublicDomain is not true")
    if not str(record.get("primaryImage") or "").strip():
        return Eligibility(False, "no_primary_image", "primaryImage is empty")
    if str(record.get("rightsAndReproduction") or "").strip():
        return Eligibility(
            False,
            "rights_notice_present",
            "rightsAndReproduction is not empty; conservative exclusion",
        )

    classification = str(record.get("classification") or "").lower()
    object_name = str(record.get("objectName") or "").lower()
    combined = f"{classification} {object_name}"
    if any(term.lower() in combined for term in settings.rejected_terms):
        return Eligibility(False, "non_flat_object", "rejected physical object type")
    allowed = any(x.lower() in classification for x in settings.allowed_classifications)
    allowed = allowed or any(x.lower() in object_name for x in settings.allowed_object_names)
    if not allowed:
        return Eligibility(False, "classification_not_allowed", "not an allowed flat-art type")
    return Eligibility(True, "oa_flat_art_candidate", "public-domain flat-art candidate")

