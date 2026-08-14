from __future__ import annotations

import json
import random
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from open_source_engine.http import cached, fetch


source_id = "getty"
database_name = "getty_open_content.sqlite3"

CRM = "http://www.cidoc-crm.org/cidoc-crm/"
RDF_TYPE = "http://www.w3.org/1999/02/22-rdf-syntax-ns#type"
HUMAN_MADE_OBJECT = CRM + "E22_Human-Made_Object"
SHOWS_VISUAL_ITEM = CRM + "P65_shows_visual_item"
HAS_TYPE = CRM + "P2_has_type"


def _normalized_id(value: object) -> str:
    return str(value or "").replace("https://", "http://").rstrip("/")


def _sparql(config: dict, query: str) -> dict:
    endpoint = str(config["sparql_endpoint"])
    payload = urllib.parse.urlencode({"query": query}).encode("utf-8")
    attempts = int(config.get("retry_attempts", 5))
    last_error = None
    for attempt in range(attempts):
        request = urllib.request.Request(
            endpoint,
            data=payload,
            headers={
                "Accept": "application/sparql-results+json",
                "Content-Type": "application/x-www-form-urlencoded; charset=utf-8",
                "User-Agent": str(config.get("user_agent") or "OpenAccessPosterStudio/1.0"),
            },
        )
        try:
            with urllib.request.urlopen(
                request, timeout=int(config.get("request_timeout_seconds", 180))
            ) as response:
                return json.loads(response.read().decode("utf-8-sig"))
        except (
            urllib.error.HTTPError,
            urllib.error.URLError,
            TimeoutError,
            OSError,
            json.JSONDecodeError,
        ) as exc:
            last_error = exc
            if attempt + 1 < attempts:
                time.sleep((2**attempt) + random.random())
    raise RuntimeError(f"Getty SPARQL request failed after retries: {last_error}")


def _object_page(config: dict, *, cursor: str = "", type_id: str = "", limit: int) -> list[str]:
    filters = []
    if cursor:
        filters.append(f'FILTER(STR(?object) > "{cursor}")')
    type_line = f"<{HAS_TYPE}> <{type_id}> ;" if type_id else ""
    query = f"""
SELECT DISTINCT ?object WHERE {{
  ?object <{RDF_TYPE}> <{HUMAN_MADE_OBJECT}> ;
          {type_line}
          <{SHOWS_VISUAL_ITEM}> ?media .
  FILTER(STRSTARTS(STR(?object), "{config['object_api_prefix']}"))
  FILTER(STRSTARTS(STR(?media), "{config['media_api_prefix']}"))
  {' '.join(filters)}
}}
ORDER BY ?object
LIMIT {int(limit)}
"""
    result = _sparql(config, query)
    return [
        str(row["object"]["value"])
        for row in result.get("results", {}).get("bindings", [])
        if row.get("object", {}).get("value")
    ]


def _iter_trial_object_ids(config: dict):
    seen: set[str] = set()
    per_type = int(config.get("trial_per_type", 25))
    for type_id in config.get("trial_priority_type_ids", []):
        for object_url in _object_page(config, type_id=str(type_id), limit=per_type):
            if object_url not in seen:
                seen.add(object_url)
                yield object_url
    if not seen:
        yield from _object_page(config, limit=per_type)


def _iter_all_object_id_pages(config: dict):
    page_size = int(config.get("sparql_page_size", 250))
    cursor = ""
    while True:
        page = _object_page(config, cursor=cursor, limit=page_size)
        if not page:
            break
        yield page
        next_cursor = page[-1]
        if next_cursor <= cursor:
            raise RuntimeError("Getty keyset pagination did not advance")
        cursor = next_cursor
        if len(page) < page_size:
            break


def _cache_path(root: Path, kind: str, url: str) -> Path:
    object_id = url.rstrip("/").rsplit("/", 1)[-1]
    prefix = object_id[:2] if len(object_id) >= 2 else "__"
    return root / "data" / "upstream" / kind / prefix / f"{object_id}.json"


def _fetch_json(root: Path, config: dict, kind: str, url: str) -> dict:
    body = cached(url, _cache_path(root, kind, url), config)
    value = json.loads(body.decode("utf-8-sig"))
    if not isinstance(value, dict):
        raise ValueError(f"Getty {kind} response is not an object: {url}")
    return value


def _class_ids(item: dict) -> list[str]:
    return [str(value.get("id") or "") for value in item.get("classified_as") or [] if isinstance(value, dict)]


def _sequence(show: dict, default: int) -> int:
    values: list[int] = []
    for assignment in show.get("assigned_by") or []:
        if not isinstance(assignment, dict):
            continue
        for dimension in assignment.get("assigned") or []:
            if not isinstance(dimension, dict):
                continue
            try:
                values.append(int(dimension.get("value")))
            except (TypeError, ValueError):
                pass
    return min(values) if values else default


def _media_refs(artwork: dict, config: dict) -> list[str]:
    media_prefix = str(config["media_api_prefix"])
    ordered: list[tuple[int, int, str]] = []
    for index, item in enumerate(artwork.get("shows") or []):
        if not isinstance(item, dict):
            continue
        url = str(item.get("id") or "")
        if url.startswith(media_prefix):
            ordered.append((_sequence(item, 1_000_000 + index), index, url))
    return [url for _, _, url in sorted(ordered)]


def _dimension_value(digital: dict, label: str, aat_id: str) -> int:
    for item in digital.get("dimension") or []:
        if not isinstance(item, dict):
            continue
        labels = [str(item.get("_label") or "").lower()]
        ids = {_normalized_id(value) for value in _class_ids(item)}
        if label.lower() in labels or _normalized_id(aat_id) in ids:
            try:
                return int(float(item.get("value") or 0))
            except (TypeError, ValueError):
                return 0
    return 0


def _media_evidence(media: dict, config: dict) -> dict:
    rights_ids: list[str] = []
    holders: list[str] = []
    for right in media.get("subject_to") or []:
        if not isinstance(right, dict):
            continue
        rights_ids.extend(_class_ids(right))
        holders.extend(
            str(holder.get("_label") or "")
            for holder in right.get("possessed_by") or []
            if isinstance(holder, dict) and holder.get("_label")
        )
    normalized_rights = {_normalized_id(value) for value in rights_ids}
    cc0_ids = {_normalized_id(value) for value in config.get("cc0_ids", [])}
    download_ids = {_normalized_id(value) for value in config.get("download_clearance_ids", [])}
    is_cc0 = bool(normalized_rights & cc0_ids)
    download_clearance = bool(normalized_rights & download_ids)

    digital_candidates: list[dict] = []
    for digital in media.get("digitally_shown_by") or []:
        if not isinstance(digital, dict):
            continue
        service = ""
        full_resolution = ""
        for point in digital.get("access_point") or []:
            if not isinstance(point, dict):
                continue
            point_id = str(point.get("id") or "")
            point_types = {_normalized_id(value) for value in _class_ids(point)}
            if (
                str(point.get("conforms_to") or "").rstrip("/") == "http://iiif.io/api/image"
                or _normalized_id("https://data.getty.edu/local/thesaurus/iiif-image") in point_types
            ):
                service = point_id.rstrip("/")
            if _normalized_id("https://data.getty.edu/local/thesaurus/full-resolution") in point_types:
                full_resolution = point_id
        if not service and "/full/" in full_resolution:
            service = full_resolution.split("/full/", 1)[0]
        width = _dimension_value(digital, "width", "http://vocab.getty.edu/aat/300055647")
        height = _dimension_value(digital, "height", "http://vocab.getty.edu/aat/300055644")
        if service:
            digital_candidates.append(
                {
                    "digital_object_id": digital.get("id"),
                    "format": digital.get("format"),
                    "width": width,
                    "height": height,
                    "iiif_service": service,
                    "full_resolution_url": full_resolution,
                }
            )
    selected = max(digital_candidates, key=lambda item: int(item["width"]) * int(item["height"]), default={})
    return {
        "media_id": media.get("id"),
        "media_label": media.get("_label"),
        "rights_statement_ids": sorted(set(rights_ids)),
        "rights_holders": sorted(set(holders)),
        "cc0": is_cc0,
        "download_clearance": download_clearance,
        **selected,
    }


def _load_record(root: Path, config: dict, object_url: str) -> dict:
    object_id = object_url.rstrip("/").rsplit("/", 1)[-1]
    try:
        artwork = _fetch_json(root, config, "objects", object_url)
    except Exception as exc:
        return {"object_id": object_id, "object_url": object_url, "fetch_error": repr(exc)}

    inspected: list[dict] = []
    selected_media = None
    for media_url in _media_refs(artwork, config):
        try:
            media = _fetch_json(root, config, "media", media_url)
            evidence = _media_evidence(media, config)
        except Exception as exc:
            inspected.append({"media_id": media_url, "fetch_error": repr(exc)})
            continue
        inspected.append(evidence)
        if evidence.get("cc0") and evidence.get("download_clearance") and evidence.get("iiif_service"):
            selected_media = evidence
            break
    return {
        "object_id": object_id,
        "object_url": object_url,
        "artwork": artwork,
        "selected_media": selected_media,
        "inspected_media": inspected,
    }


def _load_page(root: Path, config: dict, object_urls: list[str]):
    workers = max(1, int(config.get("metadata_workers", 6)))
    with ThreadPoolExecutor(max_workers=workers) as executor:
        yield from executor.map(lambda url: _load_record(root, config, url), object_urls)


def iter_records(root: Path, config: dict, *, trial: bool):
    if trial:
        ids = list(_iter_trial_object_ids(config))
        # Keep trial batches small so --max-records does not trigger a large
        # speculative metadata fetch beyond the requested validation sample.
        page_size = max(1, int(config.get("trial_per_type", 25)))
        for start in range(0, len(ids), page_size):
            yield from _load_page(root, config, ids[start : start + page_size])
        return
    for page in _iter_all_object_id_pages(config):
        yield from _load_page(root, config, page)


def _preferred_title(artwork: dict) -> str:
    names = [item for item in artwork.get("identified_by") or [] if isinstance(item, dict) and item.get("type") == "Name"]
    for item in names:
        ids = {_normalized_id(value) for value in _class_ids(item)}
        if _normalized_id("https://data.getty.edu/local/thesaurus/object-title-primary") in ids:
            return " ".join(str(item.get("content") or "").split())
    for item in names:
        if str(item.get("_label") or "").lower() == "preferred title":
            return " ".join(str(item.get("content") or "").split())
    for item in names:
        content = " ".join(str(item.get("content") or "").split())
        if content:
            return content
    return " ".join(str(artwork.get("_label") or "Untitled").split())


def _producer(artwork: dict) -> str:
    production = artwork.get("produced_by") or {}
    for statement in production.get("referred_to_by") or []:
        if not isinstance(statement, dict):
            continue
        ids = {_normalized_id(value) for value in _class_ids(statement)}
        if _normalized_id("https://data.getty.edu/local/thesaurus/producer-name") in ids:
            value = " ".join(str(statement.get("content") or "").split())
            if value:
                return value
    names = [
        " ".join(str(item.get("_label") or "").split())
        for item in production.get("carried_out_by") or []
        if isinstance(item, dict) and item.get("_label")
    ]
    return "; ".join(dict.fromkeys(names))


def _object_date(artwork: dict) -> str:
    timespan = (artwork.get("produced_by") or {}).get("timespan") or {}
    for item in timespan.get("identified_by") or []:
        if isinstance(item, dict) and item.get("content"):
            return " ".join(str(item["content"]).split())
    begin = str(timespan.get("begin_of_the_begin") or "")[:10]
    end = str(timespan.get("end_of_the_end") or "")[:10]
    return begin if begin == end else " – ".join(value for value in [begin, end] if value)


def _labels(values) -> list[str]:
    result: list[str] = []
    seen = set()
    for item in values or []:
        if not isinstance(item, dict):
            continue
        label = " ".join(str(item.get("_label") or "").split())
        key = label.lower()
        if label and key not in seen:
            seen.add(key)
            result.append(label)
    return result


def _object_page_url(artwork: dict, fallback: str) -> str:
    for item in artwork.get("subject_of") or []:
        if not isinstance(item, dict):
            continue
        url = str(item.get("id") or "")
        if url.startswith("https://www.getty.edu/art/collection/object/"):
            return url
    return fallback


def _flat_decision(artwork: dict, config: dict) -> tuple[bool, str, str]:
    classifications = _labels(artwork.get("classified_as"))
    materials = _labels(artwork.get("made_of"))
    text = " | ".join([*classifications, *materials]).lower()
    rejected = next((term for term in config.get("rejected_terms", []) if str(term).lower() in text), None)
    if rejected:
        return False, f"matched rejected physical-object term: {rejected}", ""
    allowed = next((term for term in config.get("allowed_flat_terms", []) if str(term).lower() in text), None)
    if allowed:
        return True, f"matched flat-art term: {allowed}", str(allowed)
    return False, "Getty object is not classified as flat poster-suitable art", ""


def _iiif_image_url(media: dict, edge: int) -> str:
    service = str(media.get("iiif_service") or "").rstrip("/")
    if not service:
        return ""
    width = int(media.get("width") or 0)
    height = int(media.get("height") or 0)
    # Getty's IIIF server rejects a bounding-box request when either requested
    # dimension exceeds the source dimension, even if the other side would be
    # reduced.  Constrain only the actual longest side to avoid upscaling.
    if width > 0 and height > 0:
        if max(width, height) <= edge:
            size = "max"
        elif width >= height:
            size = f"{edge},"
        else:
            size = f",{edge}"
    else:
        size = f"!{edge},{edge}"
    return f"{service}/full/{size}/0/default.jpg"


def normalize(record: dict, config: dict):
    object_id = str(record["object_id"])
    object_api_url = str(record.get("object_url") or f"{config['object_api_prefix']}{object_id}")
    artwork = record.get("artwork") or {}
    selected_media = record.get("selected_media") or {}
    fetch_error = str(record.get("fetch_error") or "")

    classifications = _labels(artwork.get("classified_as"))
    materials = _labels(artwork.get("made_of"))
    flat, flat_reason, matched_term = _flat_decision(artwork, config) if artwork else (False, "Getty object metadata fetch failed", "")
    rights_verified = bool(
        selected_media.get("cc0")
        and selected_media.get("download_clearance")
        and selected_media.get("iiif_service")
    )
    eligible = bool(flat and rights_verified and not fetch_error)
    edge = int(config.get("iiif_max_edge", 4000))
    image_url = _iiif_image_url(selected_media, edge)

    if fetch_error:
        code = "getty_metadata_fetch_error"
    elif not flat:
        code = "getty_open_content_non_flat"
    elif not rights_verified:
        code = "getty_media_rights_not_verified"
    else:
        code = "getty_cc0_flat_art_candidate"

    raw = {
        "getty_object": {
            "id": artwork.get("id") or object_api_url,
            "label": artwork.get("_label"),
            "title": _preferred_title(artwork) if artwork else "",
            "artist": _producer(artwork) if artwork else "",
            "date": _object_date(artwork) if artwork else "",
            "classifications": classifications,
            "materials": materials,
            "matched_flat_term": matched_term,
            "object_page": _object_page_url(artwork, object_api_url),
            "media_refs": _media_refs(artwork, config) if artwork else [],
        },
        "selected_media": selected_media or None,
        "inspected_media": record.get("inspected_media") or [],
        "rights_rule": "The selected image media record itself must carry CC0 and Getty download clearance.",
        "api_documentation": config["api_documentation"],
        "open_content_program": config["open_content_program"],
        "fetch_error": fetch_error or None,
    }
    holder = "; ".join(selected_media.get("rights_holders") or [])
    rights = "Getty Open Content image media record; CC0; Getty download clearance; commercial and non-commercial reuse."
    if holder:
        rights += f" Rights holder shown by Getty: {holder}."
    explanation = (
        f"media-level CC0={int(bool(selected_media.get('cc0')))}; "
        f"download clearance={int(bool(selected_media.get('download_clearance')))}; {flat_reason}"
    )
    if fetch_error:
        explanation += f"; fetch error={fetch_error[:500]}"
    row = {
        "object_id": object_id,
        "title": _preferred_title(artwork) if artwork else object_id,
        "artist": _producer(artwork) if artwork else "",
        "object_date": _object_date(artwork) if artwork else "",
        "department": "; ".join(_labels([artwork.get("current_keeper"), artwork.get("current_location")])),
        "classification": "; ".join(classifications),
        "object_name": matched_term or (classifications[0] if classifications else ""),
        "medium": "; ".join(materials),
        "public_domain": int(rights_verified),
        "rights_and_reproduction": rights if rights_verified else "Getty image media rights were not verified as CC0 plus download clearance.",
        "object_url": _object_page_url(artwork, object_api_url),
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
