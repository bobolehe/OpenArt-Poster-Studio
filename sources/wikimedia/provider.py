from __future__ import annotations

import json
import re
import time
import urllib.parse
from pathlib import Path
from urllib.parse import urlparse

from open_source_engine.http import fetch


source_id = "wikimedia"
database_name = "wikimedia_commons_cc0.sqlite3"

# Commons search results are a discovery index, not a complete stable catalogue.
# A result dropping out of a ranked search must not deactivate previously verified files.
mark_unseen_inactive = False


def _clean(value: object) -> str:
    return " ".join(str(value or "").split()).strip()


def _metadata(imageinfo: dict, key: str) -> str:
    value = (imageinfo.get("extmetadata") or {}).get(key) or {}
    if isinstance(value, dict):
        return _clean(value.get("value"))
    return _clean(value)


def _plain(value: object) -> str:
    text = re.sub(r"<[^>]+>", " ", str(value or ""))
    return _clean(text.replace("&nbsp;", " ").replace("&amp;", "&"))


def _official_url(value: object, allowed_hosts: list[str]) -> str:
    url = _clean(value)
    if not url:
        return ""
    parsed = urlparse(url)
    if parsed.scheme != "https" or not parsed.hostname:
        return ""
    if parsed.hostname.casefold() not in {host.casefold() for host in allowed_hosts}:
        return ""
    return urllib.parse.urlunsplit((parsed.scheme, parsed.netloc, parsed.path, parsed.query, ""))


def _trial_records(root: Path, config: dict) -> list[dict]:
    path = root / str(config.get("browser_trial_manifest") or "data/browser_trial_records.json")
    if not path.is_file():
        return []
    payload = json.loads(path.read_text(encoding="utf-8"))
    records = payload.get("records") if isinstance(payload, dict) else payload
    if not isinstance(records, list):
        raise RuntimeError(f"invalid Wikimedia browser trial manifest: {path}")
    return [record for record in records if isinstance(record, dict)]


def _api_records(config: dict):
    endpoint = str(config["api_endpoint"])
    seen: set[str] = set()
    max_pages = max(1, int(config.get("max_search_pages_per_query", 4)))
    result_limit = min(50, max(1, int(config.get("search_result_limit", 50))))
    for topic in config.get("search_topics") or []:
        theme = _clean(topic.get("theme"))
        for seed in topic.get("queries") or []:
            query = _clean(seed)
            if not query:
                continue
            strict_query = f"{query} incategory:CC-Zero"
            continuation: dict[str, object] = {}
            for _ in range(max_pages):
                params: dict[str, object] = {
                    "action": "query",
                    "format": "json",
                    "formatversion": 2,
                    "generator": "search",
                    "gsrsearch": strict_query,
                    "gsrnamespace": 6,
                    "gsrlimit": result_limit,
                    "prop": "imageinfo|categories",
                    "iiprop": "timestamp|url|size|mime|sha1|extmetadata",
                    "iiurlwidth": int(config.get("review_image_width", 1200)),
                    "cllimit": 100,
                    "maxlag": int(config.get("maxlag", 5)),
                }
                params.update(continuation)
                url = endpoint + "?" + urllib.parse.urlencode(params)
                data, _ = fetch(url, config, accept="application/json")
                payload = json.loads(data.decode("utf-8"))
                if payload.get("error"):
                    raise RuntimeError(f"Wikimedia API error: {payload['error']}")
                for page in (payload.get("query") or {}).get("pages") or []:
                    key = str(page.get("pageid") or page.get("title") or "")
                    if not key or key in seen:
                        continue
                    seen.add(key)
                    yield {**page, "theme": theme, "search_query": query, "strict_search_query": strict_query}
                continuation = payload.get("continue") or {}
                if not continuation:
                    break
                time.sleep(float(config.get("request_delay_seconds", 0.25)))


def iter_records(root: Path, config: dict, *, trial: bool):
    manifest = _trial_records(root, config)
    if trial and manifest:
        yield from manifest
        return
    yield from _api_records(config)


def _license_decision(imageinfo: dict, config: dict) -> tuple[bool, str, dict]:
    license_short = _metadata(imageinfo, "LicenseShortName")
    license_url = _metadata(imageinfo, "LicenseUrl")
    usage_terms = _metadata(imageinfo, "UsageTerms")
    attribution_required = _metadata(imageinfo, "AttributionRequired").casefold()
    copyrighted = _metadata(imageinfo, "Copyrighted").casefold()
    restrictions = _plain(_metadata(imageinfo, "Restrictions"))
    allowed = {str(value).casefold() for value in config.get("allowed_license_short_names", ["CC0"])}
    evidence = {
        "license_short_name": license_short,
        "license_url": license_url,
        "usage_terms": usage_terms,
        "attribution_required": attribution_required,
        "copyrighted": copyrighted,
        "restrictions": restrictions,
    }
    if license_short.casefold() not in allowed:
        return False, f"license is not in strict allowlist: {license_short or 'missing'}", evidence
    if attribution_required in {"true", "1", "yes"}:
        return False, "record requires attribution; strict CC0-only queue excludes it", evidence
    if restrictions:
        return False, "record carries non-empty Restrictions metadata", evidence
    if copyrighted in {"true", "1", "yes"} and license_short.casefold() != "cc0":
        return False, "record is marked copyrighted without a CC0 dedication", evidence
    return True, "per-file CC0 metadata passed; attribution not required and Restrictions is empty", evidence


def _content_decision(record: dict, imageinfo: dict, config: dict) -> tuple[bool, str, dict]:
    title = _clean(record.get("title"))
    theme = _clean(record.get("theme")).casefold()
    categories = [_clean(item.get("title")) for item in record.get("categories") or [] if isinstance(item, dict)]
    fields = {
        "title": title,
        "description": _plain(_metadata(imageinfo, "ImageDescription")),
        "credit": _plain(_metadata(imageinfo, "Credit")),
        "artist": _plain(_metadata(imageinfo, "Artist")),
        "source": _plain(_metadata(imageinfo, "Source")),
        "categories": " | ".join(categories),
    }
    text = " | ".join(fields.values()).casefold()
    reject = next((term for term in config.get("rejected_content_terms", []) if str(term).casefold() in text), None)
    if reject:
        return False, f"content exclusion matched: {reject}", {"matched_reject_term": reject, **fields}
    if re.search(r"(?:\+?\d[\d\s().-]{7,}\d)", text) or "contact us" in text:
        return False, "possible advertisement or contact information detected", {"matched_reject_term": "contact_pattern", **fields}
    if theme not in {"children", "game", "motivational"}:
        return False, f"unsupported discovery theme: {theme or 'missing'}", fields
    required = [str(value).casefold() for value in (config.get("theme_required_terms") or {}).get(theme, [])]
    matched = next((term for term in required if term in text), None)
    if not matched:
        return False, f"no {theme} semantic term matched after rights filtering", {"matched_theme_term": None, **fields}
    return True, f"theme={theme}; semantic term matched: {matched}", {"matched_theme_term": matched, **fields}


def normalize(record: dict, config: dict):
    imageinfo = ((record.get("imageinfo") or [{}])[0]) if isinstance(record.get("imageinfo"), list) else (record.get("imageinfo") or {})
    title = _clean(record.get("title"))
    object_id = _clean(record.get("pageid")) or _clean(record.get("mediainfo_id"))
    if not object_id:
        raise ValueError(f"Wikimedia record lacks a stable page/media id: {title}")
    object_url = _official_url(record.get("canonical_url") or imageinfo.get("descriptionurl"), config.get("allowed_page_hosts", []))
    image_url = _official_url(imageinfo.get("url"), config.get("allowed_image_hosts", []))
    mime = _clean(imageinfo.get("mime")).casefold()
    media_ok = bool(image_url and mime in {str(value).casefold() for value in config.get("allowed_mime_types", [])})
    rights_ok, rights_reason, rights_evidence = _license_decision(imageinfo, config)
    content_ok, content_reason, content_evidence = _content_decision(record, imageinfo, config)
    eligible = bool(object_url and media_ok and rights_ok and content_ok)
    if not object_url:
        code = "commons_official_file_page_missing"
    elif not media_ok:
        code = "commons_original_image_missing_or_unsupported"
    elif not rights_ok:
        code = "commons_license_review_required"
    elif not content_ok:
        code = "commons_content_or_theme_rejected"
    else:
        code = "commons_cc0_theme_candidate"
    artist = _plain(_metadata(imageinfo, "Artist"))
    description = _plain(_metadata(imageinfo, "ImageDescription"))
    categories = [_clean(item.get("title")) for item in record.get("categories") or [] if isinstance(item, dict)]
    raw = {
        "commons_file": record,
        "theme": _clean(record.get("theme")),
        "search_query": _clean(record.get("search_query")),
        "strict_search_query": _clean(record.get("strict_search_query")),
        "categories": categories,
        "rights_gate": rights_evidence,
        "content_gate": content_evidence,
        "api_documentation": config.get("api_documentation"),
        "reuse_policy": config.get("reuse_policy"),
        "screening_rule": "Per-file CC0-only metadata gate plus official-host, MIME, advertisement, brand, AI and theme-semantic screens.",
    }
    row = {
        "object_id": object_id,
        "title": title.removeprefix("File:"),
        "artist": artist,
        "object_date": _plain(_metadata(imageinfo, "DateTimeOriginal") or _metadata(imageinfo, "DateTime")),
        "department": "Wikimedia Commons",
        "classification": f"{_clean(record.get('theme')).title()} CC0 image",
        "object_name": "Digital image",
        "medium": mime,
        "public_domain": int(rights_ok),
        "rights_and_reproduction": (
            "Wikimedia Commons per-file CC0 metadata; attribution not required; Restrictions field empty; "
            "commercial-reuse candidate after content screening."
            if rights_ok
            else f"Wikimedia Commons record did not pass strict CC0 gate: {rights_reason}"
        ),
        "object_url": object_url,
        "primary_image_url": image_url,
        "image_recipe": "official_original_v1",
        "metadata_date": _clean(imageinfo.get("timestamp")),
        "eligibility_code": code,
        "eligibility_explanation": f"official page={int(bool(object_url))}; official image={int(media_ok)}; {rights_reason}; {content_reason}",
        "is_eligible": int(eligible),
    }
    if description and description.casefold() not in row["title"].casefold():
        raw["description"] = description
    return row, raw


def _manifest_cache(root: Path, object_id: str, config: dict) -> Path | None:
    for record in _trial_records(root, config):
        stable_id = _clean(record.get("pageid")) or _clean(record.get("mediainfo_id"))
        if stable_id != object_id:
            continue
        relative = _clean(record.get("browser_cache_path"))
        path = root / relative if relative else None
        if path and path.is_file():
            return path
    return None


def download_image(url: str, object_id: str, root: Path, config: dict) -> bytes:
    cached = _manifest_cache(root, object_id, config)
    if cached:
        return cached.read_bytes()
    data, _ = fetch(url, config, accept="image/avif,image/webp,image/png,image/jpeg,image/tiff;q=0.9,*/*;q=0.1")
    return data
