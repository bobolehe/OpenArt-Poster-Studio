from __future__ import annotations

import csv
import hashlib
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

from open_source_engine.http import fetch


source_id = "walters"
database_name = "walters_open_access.sqlite3"

REQUIRED_HEADERS = {
    "art.csv": {"ObjectID", "Title", "DateEndYear", "Classification", "ResourceURL", "Creators"},
    "media.csv": {"ObjectID", "ImageURL", "MediaType", "MediaView", "Rank", "IsPrimary"},
    "creators.csv": {"id", "name", "date"},
}


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _validate_csv(path: Path, required: set[str]) -> int:
    with path.open(encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        headers = set(reader.fieldnames or [])
        missing = required - headers
        if missing:
            raise RuntimeError(f"{path.name} missing headers: {sorted(missing)}")
        count = sum(1 for _ in reader)
    if count < 1:
        raise RuntimeError(f"{path.name} contains no records")
    return count


def _download_snapshot(url: str, path: Path, config: dict) -> None:
    request = urllib.request.Request(
        url,
        headers={
            "Accept": "text/csv,text/plain;q=0.9,*/*;q=0.1",
            "User-Agent": str(config.get("user_agent") or "OpenAccessPosterStudio/1.0"),
        },
    )
    attempts = max(1, int(config.get("snapshot_retry_attempts", 2)))
    timeout = int(config.get("snapshot_timeout_seconds", 60))
    last_error = None
    for attempt in range(attempts):
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                path.write_bytes(response.read())
            return
        except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError, OSError) as exc:
            last_error = exc
            if attempt + 1 < attempts:
                time.sleep(2**attempt)
    raise RuntimeError(f"snapshot download failed: {url}: {last_error}")


def _ensure_dataset(root: Path, config: dict, *, update: bool) -> Path:
    upstream = root / "data" / "upstream"
    upstream.mkdir(parents=True, exist_ok=True)
    paths = {name: upstream / name for name in REQUIRED_HEADERS}
    missing = [name for name, path in paths.items() if not path.is_file()]
    freshness_hours = float(config.get("snapshot_refresh_hours", 24))
    fresh = not missing and all(
        (time.time() - path.stat().st_mtime) <= freshness_hours * 3600 for path in paths.values()
    )
    attempted = bool(update and not fresh)
    update_error = None
    updated = False

    if attempted:
        temporary: dict[str, Path] = {}
        try:
            for name, url in config["static_data_urls"].items():
                temp = upstream / f".{name}.{os.getpid()}.download"
                _download_snapshot(str(url), temp, config)
                _validate_csv(temp, REQUIRED_HEADERS[name])
                temporary[name] = temp
            for name, temp in temporary.items():
                temp.replace(paths[name])
            updated = True
        except Exception as exc:
            update_error = repr(exc)
        finally:
            for temp in temporary.values():
                temp.unlink(missing_ok=True)

    missing = [name for name, path in paths.items() if not path.is_file()]
    if missing:
        raise RuntimeError(f"Walters official static-data snapshot is incomplete: {missing}; update_error={update_error}")

    row_counts = {name: _validate_csv(path, REQUIRED_HEADERS[name]) for name, path in paths.items()}
    status = {
        "checked_at": _utc_now(),
        "official_repository": config["repository_url"],
        "official_open_data_page": config["open_data_page"],
        "rights_policy": config["rights_policy"],
        "snapshot_refresh_hours": freshness_hours,
        "update_attempted": attempted,
        "updated": updated,
        "used_existing_snapshot": not updated,
        "update_error": update_error,
        "files": {
            name: {
                "url": config["static_data_urls"][name],
                "rows": row_counts[name],
                "bytes": path.stat().st_size,
                "sha256": _sha256(path),
                "modified_utc": datetime.fromtimestamp(path.stat().st_mtime, timezone.utc).isoformat(),
            }
            for name, path in paths.items()
        },
    }
    (root / "data" / "upstream_status.json").write_text(
        json.dumps(status, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return upstream


def _rows(path: Path) -> list[dict]:
    with path.open(encoding="utf-8-sig", newline="") as handle:
        return list(csv.DictReader(handle))


def _safe_int(value: object) -> int | None:
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return None


def _death_year(date_text: object) -> int | None:
    text = " ".join(str(date_text or "").split())
    lower = text.lower()
    died = re.search(r"(?:died|\bd\.)[^0-9]{0,30}(\d{3,4})", lower)
    if died:
        return int(died.group(1))
    if any(term in lower for term in ["active", "fl.", "flourished", "founded", "established"]):
        return None
    span = re.search(r"(?<!\d)(\d{3,4})\s*[-\u2013\u2014]\s*(\d{3,4})(?!\d)", text)
    return int(span.group(2)) if span else None


def _creator_map(path: Path) -> dict[str, dict]:
    result = {}
    for row in _rows(path):
        creator_id = str(row.get("id") or "").strip()
        if not creator_id:
            continue
        result[creator_id] = {
            "id": creator_id,
            "name": " ".join(str(row.get("name") or "").split()),
            "date": " ".join(str(row.get("date") or "").split()),
            "death_year": _death_year(row.get("date")),
            "url": row.get("CreatorURL"),
        }
    return result


def _official_image_url(value: object, config: dict) -> str:
    url = str(value or "").strip()
    if not url:
        return ""
    parsed = urllib.parse.urlsplit(url)
    allowed_hosts = {str(host).lower() for host in config.get("allowed_image_hosts", [])}
    if parsed.scheme != "https" or parsed.hostname is None or parsed.hostname.lower() not in allowed_hosts:
        return ""
    if not parsed.path.lower().startswith("/images/raw/"):
        return ""
    return urllib.parse.urlunsplit(
        (parsed.scheme, parsed.netloc, urllib.parse.quote(urllib.parse.unquote(parsed.path), safe="/%:@"), parsed.query, "")
    )


def _media_map(path: Path, config: dict) -> dict[str, dict]:
    selected: dict[str, tuple[tuple[int, int], dict]] = {}
    rejected_views = [str(value).lower() for value in config.get("rejected_media_views", [])]
    for row in _rows(path):
        if str(row.get("MediaType") or "").lower() != "image":
            continue
        image_url = _official_image_url(row.get("ImageURL"), config)
        if not image_url:
            continue
        view = str(row.get("MediaView") or "").lower()
        if any(term in view for term in rejected_views):
            continue
        object_id = str(row.get("ObjectID") or "").strip()
        if not object_id:
            continue
        primary = 0 if str(row.get("IsPrimary") or "") == "1" else 1
        rank = _safe_int(row.get("Rank")) or 1_000_000
        score = (primary, rank)
        old = selected.get(object_id)
        normalized = {**row, "ImageURL": image_url, "official_host_and_raw_path": True}
        if old is None or score < old[0]:
            selected[object_id] = (score, normalized)
    return {object_id: value[1] for object_id, value in selected.items()}


def _flat_decision(artwork: dict, config: dict) -> tuple[bool, str, str]:
    fields = ["Classification", "ObjectName", "Medium", "Title"]
    text = " | ".join(" ".join(str(artwork.get(key) or "").lower().split()) for key in fields)
    rejected = next(
        (str(term) for term in config.get("rejected_physical_terms", []) if str(term).lower() in text), None
    )
    if rejected:
        return False, f"matched rejected physical-object term: {rejected}", ""
    allowed = next((str(term) for term in config.get("allowed_flat_terms", []) if str(term).lower() in text), None)
    if not allowed:
        return False, "not classified as a flat, poster-suitable visual work", ""
    return True, f"matched flat-art term: {allowed}", allowed


def _creator_evidence(artwork: dict, creators: dict[str, dict]) -> list[dict]:
    ids = [value for value in str(artwork.get("Creators") or "").split("|") if value]
    return [creators.get(value, {"id": value, "name": "", "date": "", "death_year": None, "url": ""}) for value in ids]


def _rights_decision(artwork: dict, creator_rows: list[dict], config: dict) -> tuple[bool, str, dict]:
    restriction_fields = ["CreditLine", "Description", "Inscriptions"]
    restriction_text = " | ".join(str(artwork.get(key) or "") for key in restriction_fields).lower()
    restriction = next(
        (str(term) for term in config.get("restricted_rights_terms", []) if str(term).lower() in restriction_text),
        None,
    )
    end_year = _safe_int(artwork.get("DateEndYear"))
    evaluation_year = int(config.get("evaluation_year") or datetime.now().year)
    death_cutoff = evaluation_year - int(config.get("copyright_term_years", 70)) - 1
    anonymous_cutoff = evaluation_year - int(config.get("conservative_anonymous_age_years", 171))
    evidence = {
        "source_wide_cc0_policy": config["rights_policy"],
        "record_exception_fields_checked": restriction_fields,
        "matched_restriction_term": restriction,
        "object_end_year": end_year,
        "creator_death_cutoff": death_cutoff,
        "anonymous_object_end_cutoff": anonymous_cutoff,
        "creator_evidence": creator_rows,
    }
    if restriction:
        return False, f"record carries possible rights/loan exception term: {restriction}", evidence
    if end_year is None:
        return False, "object end year is missing; conservative rights review required", evidence
    if end_year <= anonymous_cutoff:
        return True, f"object ended by {end_year}, before conservative anonymous cutoff {anonymous_cutoff}", evidence
    if not creator_rows:
        return False, "later work has no creator life-date evidence", evidence
    unknown = [row for row in creator_rows if row.get("death_year") is None]
    protected = [row for row in creator_rows if int(row.get("death_year") or 9999) > death_cutoff]
    if unknown:
        return False, "later work has creator records without a verified death year", evidence
    if protected:
        return False, f"creator death year is later than conservative life+70 cutoff {death_cutoff}", evidence
    return True, f"all listed creators died by conservative life+70 cutoff {death_cutoff}", evidence


def _trial_priority(artworks: list[dict], media: dict[str, dict], creators: dict[str, dict], config: dict) -> list[dict]:
    accepted = []
    remainder = []
    for artwork in artworks:
        object_id = str(artwork.get("ObjectID") or "")
        flat, _, _ = _flat_decision(artwork, config)
        rights, _, _ = _rights_decision(artwork, _creator_evidence(artwork, creators), config)
        (accepted if flat and rights and object_id in media else remainder).append(artwork)
    return accepted + remainder


def iter_records(root: Path, config: dict, *, trial: bool):
    upstream = _ensure_dataset(root, config, update=not trial)
    creators = _creator_map(upstream / "creators.csv")
    media = _media_map(upstream / "media.csv", config)
    artworks = _rows(upstream / "art.csv")
    if trial:
        artworks = _trial_priority(artworks, media, creators, config)
    for artwork in artworks:
        object_id = str(artwork.get("ObjectID") or "").strip()
        if not object_id:
            continue
        yield {
            "artwork": artwork,
            "selected_media": media.get(object_id),
            "creators": _creator_evidence(artwork, creators),
        }


def normalize(record: dict, config: dict):
    artwork = record["artwork"]
    media = record.get("selected_media") or {}
    creators = record.get("creators") or []
    object_id = str(artwork.get("ObjectID") or "")
    flat, flat_reason, matched_flat_term = _flat_decision(artwork, config)
    rights_ok, rights_reason, rights_evidence = _rights_decision(artwork, creators, config)
    image_url = _official_image_url(media.get("ImageURL"), config)
    media_ok = bool(image_url and media.get("official_host_and_raw_path"))
    eligible = bool(flat and rights_ok and media_ok)

    if not flat:
        code = "walters_non_flat_object"
    elif not rights_ok:
        code = "walters_rights_exception_or_date_review"
    elif not media_ok:
        code = "walters_official_primary_image_missing"
    else:
        code = "walters_cc0_conservative_flat_candidate"

    artist = "; ".join(dict.fromkeys(row.get("name") for row in creators if row.get("name")))
    raw = {
        "walters_artwork": artwork,
        "selected_media": media or None,
        "creator_records": creators,
        "matched_flat_term": matched_flat_term,
        "rights_gate": rights_evidence,
        "rights_rule": (
            "Official Walters CC0 policy plus per-record loan/restriction-text screen and conservative "
            "object-date/creator-death screen; source-wide CC0 never overrides an exception signal."
        ),
        "open_data_page": config["open_data_page"],
        "rights_policy": config["rights_policy"],
        "repository_url": config["repository_url"],
    }
    rights_text = (
        "The Walters Art Museum official static open-data image; Walters applies CC0 to qualifying public-domain "
        "art images and metadata; conservative record exception/date screen passed; commercial reuse candidate."
        if rights_ok
        else "Walters source-wide CC0 policy exists, but this record did not pass the conservative exception/date screen."
    )
    explanation = (
        f"source policy=CC0; media official={int(media_ok)}; {flat_reason}; rights gate: {rights_reason}"
    )
    row = {
        "object_id": object_id,
        "title": artwork.get("Title") or artwork.get("ObjectName") or object_id,
        "artist": artist,
        "object_date": artwork.get("DateText") or artwork.get("DateEndYear"),
        "department": artwork.get("CollectionID"),
        "classification": artwork.get("Classification"),
        "object_name": artwork.get("ObjectName"),
        "medium": artwork.get("Medium"),
        "public_domain": int(rights_ok),
        "rights_and_reproduction": rights_text,
        "object_url": artwork.get("ResourceURL") or f"https://art.thewalters.org/detail/{object_id}",
        "primary_image_url": image_url,
        "image_recipe": "official_original_v1",
        "metadata_date": "",
        "eligibility_code": code,
        "eligibility_explanation": explanation,
        "is_eligible": int(eligible),
    }
    return row, raw


def download_image(url: str, object_id: str, root: Path, config: dict) -> bytes:
    del object_id, root
    return fetch(url, config, accept="image/*")[0]
