from __future__ import annotations

import csv
import json
import subprocess
from pathlib import Path

from open_source_engine.http import fetch


source_id = "nga"
database_name = "nga_open_access.sqlite3"


def _ensure_dataset(root: Path, config: dict, *, update: bool) -> Path:
    repository = root / "data/upstream"
    required = [repository / "data/objects.csv", repository / "data/published_images.csv"]
    error = None
    if (repository / ".git").exists() and update:
        try:
            subprocess.run(["git", "-C", str(repository), "pull", "--ff-only"], check=True, timeout=int(config.get("git_timeout_seconds", 900)))
            subprocess.run(["git", "-C", str(repository), "sparse-checkout", "set", "data"], check=True, timeout=int(config.get("git_timeout_seconds", 900)))
        except (subprocess.SubprocessError, OSError) as exc:
            error = repr(exc)
    elif not all(path.exists() for path in required):
        repository.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(
            ["git", "clone", "--depth", "1", "--filter=blob:none", "--sparse", config["repository_url"], str(repository)],
            check=True, timeout=int(config.get("git_timeout_seconds", 900)),
        )
        subprocess.run(["git", "-C", str(repository), "sparse-checkout", "set", "data"], check=True, timeout=int(config.get("git_timeout_seconds", 900)))
    if not all(path.exists() for path in required):
        raise RuntimeError("NGA open-data snapshot is incomplete")
    status = {"used_existing_snapshot": bool(error), "update_error": error}
    (root / "data/upstream_status.json").write_text(json.dumps(status, ensure_ascii=False, indent=2), encoding="utf-8")
    return repository / "data"


def _image_map(path: Path) -> dict[str, dict]:
    selected = {}
    with path.open(encoding="utf-8-sig", newline="") as handle:
        for row in csv.DictReader(handle):
            if row.get("openaccess") != "1" or row.get("viewtype") != "primary":
                continue
            object_id = str(row.get("depictstmsobjectid") or "")
            if not object_id:
                continue
            area = int(row.get("width") or 0) * int(row.get("height") or 0)
            old = selected.get(object_id)
            old_area = int(old.get("width") or 0) * int(old.get("height") or 0) if old else -1
            if area > old_area:
                selected[object_id] = row
    return selected


def iter_records(root: Path, config: dict, *, trial: bool):
    data = _ensure_dataset(root, config, update=not trial)
    images = _image_map(data / "published_images.csv")
    with (data / "objects.csv").open(encoding="utf-8-sig", newline="") as handle:
        for artwork in csv.DictReader(handle):
            image = images.get(str(artwork.get("objectid") or ""))
            if image:
                yield {"artwork": artwork, "image": image}


def _flat_decision(artwork: dict, config: dict) -> tuple[bool, str]:
    text = " | ".join(str(artwork.get(k) or "").lower() for k in ["classification", "subclassification", "visualbrowserclassification", "medium"])
    rejected = next((term for term in config.get("rejected_terms", []) if term.lower() in text), None)
    if rejected:
        return False, f"matched rejected physical-object term: {rejected}"
    allowed = next((term for term in config.get("allowed_flat_terms", []) if term.lower() in text), None)
    return (bool(allowed), f"matched flat-art term: {allowed}" if allowed else "open-access image is not classified as flat poster-suitable art")


def normalize(record: dict, config: dict):
    artwork = record["artwork"]
    image = record["image"]
    object_id = str(artwork["objectid"])
    eligible, reason = _flat_decision(artwork, config)
    edge = int(config.get("iiif_max_edge", 4000))
    iiif = str(image.get("iiifurl") or "").rstrip("/")
    image_url = f"{iiif}/full/!{edge},{edge}/0/default.jpg" if iiif else ""
    eligible = bool(eligible and image_url and image.get("openaccess") == "1")
    raw = {**artwork, "published_image": image, "open_access_policy": config["open_access_policy"]}
    row = {
        "object_id": object_id,
        "title": artwork.get("title"),
        "artist": artwork.get("attribution"),
        "object_date": artwork.get("displaydate") or artwork.get("beginyear"),
        "department": artwork.get("departmentabbr"),
        "classification": artwork.get("classification"),
        "object_name": artwork.get("visualbrowserclassification") or artwork.get("subclassification"),
        "medium": artwork.get("medium"),
        "public_domain": 1,
        "rights_and_reproduction": "National Gallery of Art Open Access image; CC0; commercial and non-commercial use.",
        "object_url": f"https://www.nga.gov/artworks/{object_id}",
        "primary_image_url": image_url,
        "metadata_date": max(str(artwork.get("lastdetectedmodification") or ""), str(image.get("modified") or "")),
        "eligibility_code": "nga_cc0_flat_art_candidate" if eligible else "nga_open_access_non_flat",
        "eligibility_explanation": f"published_images.openaccess=1; {reason}",
        "is_eligible": int(eligible),
    }
    return row, raw


def download_image(url: str, object_id: str, root: Path, config: dict) -> bytes:
    del object_id, root
    return fetch(url, config, accept="image/*")[0]

