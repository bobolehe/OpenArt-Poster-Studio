from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import time
import urllib.parse
import uuid
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

from open_source_engine.http import cached, fetch


source_id = "rijksmuseum"
database_name = "rijksmuseum_open_access.sqlite3"

NS = {
    "oai": "http://www.openarchives.org/OAI/2.0/",
    "rdf": "http://www.w3.org/1999/02/22-rdf-syntax-ns#",
    "ore": "http://www.openarchives.org/ore/terms/",
    "edm": "http://www.europeana.eu/schemas/edm/",
    "dc": "http://purl.org/dc/elements/1.1/",
    "dcterms": "http://purl.org/dc/terms/",
    "skos": "http://www.w3.org/2004/02/skos/core#",
    "svcs": "http://rdfs.org/sioc/services#",
    "rda": "http://rdvocab.info/ElementsGr2/",
    "edmfp": "http://www.europeanafashion.eu/edmfp/",
}
RDF_RESOURCE = f"{{{NS['rdf']}}}resource"
RDF_ABOUT = f"{{{NS['rdf']}}}about"
XML_LANG = "{http://www.w3.org/XML/1998/namespace}lang"

SNAPSHOT_SCHEMA = """
PRAGMA journal_mode=WAL;
CREATE TABLE IF NOT EXISTS records (
  object_id TEXT PRIMARY KEY,
  datestamp TEXT NOT NULL,
  payload_json TEXT NOT NULL,
  rights_url TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS state (
  key TEXT PRIMARY KEY,
  value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS harvest_runs (
  run_id TEXT PRIMARY KEY,
  mode TEXT NOT NULL,
  started_at TEXT NOT NULL,
  finished_at TEXT,
  status TEXT NOT NULL,
  from_datestamp TEXT,
  until_datestamp TEXT NOT NULL,
  pages INTEGER NOT NULL DEFAULT 0,
  records_seen INTEGER NOT NULL DEFAULT 0,
  candidates_saved INTEGER NOT NULL DEFAULT 0,
  records_removed INTEGER NOT NULL DEFAULT 0,
  error TEXT
);
CREATE INDEX IF NOT EXISTS idx_records_datestamp ON records(datestamp);
"""


class OAIError(RuntimeError):
    def __init__(self, code: str, message: str):
        super().__init__(f"Rijksmuseum OAI-PMH error {code}: {message}")
        self.code = code


def _utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _clean(value: object) -> str:
    return " ".join(str(value or "").split()).strip()


def _normalized_url(value: object) -> str:
    return str(value or "").strip().lower().replace("https://", "http://").rstrip("/")


def _resource(element: ET.Element | None) -> str:
    return str(element.get(RDF_RESOURCE) or "") if element is not None else ""


def _resources(parent: ET.Element | None, path: str) -> list[str]:
    if parent is None:
        return []
    return [value for item in parent.findall(path, NS) if (value := _resource(item))]


def _literals(parent: ET.Element | None, path: str) -> list[dict[str, str]]:
    if parent is None:
        return []
    result = []
    for item in parent.findall(path, NS):
        value = _clean(item.text)
        if value:
            result.append({"value": value, "lang": str(item.get(XML_LANG) or "")})
    return result


def _unique(values) -> list[str]:
    result: list[str] = []
    seen: set[str] = set()
    for value in values:
        text = _clean(value)
        key = text.casefold()
        if text and key not in seen:
            seen.add(key)
            result.append(text)
    return result


def _preferred(values: list[dict[str, str]]) -> str:
    for language in ("en", "nl", ""):
        for item in values:
            if item.get("lang") == language and item.get("value"):
                return str(item["value"])
    return str(values[0]["value"]) if values else ""


def _node_map(rdf: ET.Element, path: str) -> dict[str, ET.Element]:
    return {
        str(item.get(RDF_ABOUT)): item
        for item in rdf.findall(path, NS)
        if item.get(RDF_ABOUT)
    }


def _labels(node: ET.Element | None) -> list[dict[str, str]]:
    return _literals(node, "skos:prefLabel") + _literals(node, "skos:altLabel")


def _resolve_values(
    parent: ET.Element | None,
    path: str,
    concepts: dict[str, ET.Element],
) -> list[str]:
    values = [item["value"] for item in _literals(parent, path)]
    for reference in _resources(parent, path):
        node = concepts.get(reference)
        label = _preferred(_labels(node))
        values.append(label or reference.rstrip("/").rsplit("/", 1)[-1])
    return _unique(values)


def _year(value: object) -> int | None:
    match = re.search(r"(?<!\d)(1\d{3}|20\d{2})(?!\d)", str(value or ""))
    return int(match.group(1)) if match else None


def _end_year(values: list[str]) -> int | None:
    years = [int(match) for value in values for match in re.findall(r"(?<!\d)(1\d{3}|20\d{2})(?!\d)", value)]
    return max(years) if years else None


def _parse_record(record: ET.Element) -> dict:
    header = record.find("oai:header", NS)
    identifier = _clean(header.findtext("oai:identifier", namespaces=NS) if header is not None else "")
    datestamp = _clean(header.findtext("oai:datestamp", namespaces=NS) if header is not None else "")
    object_id = identifier.rstrip("/").rsplit("/", 1)[-1]
    if header is not None and str(header.get("status") or "").lower() == "deleted":
        return {"object_id": object_id, "record_identifier": identifier, "datestamp": datestamp, "deleted": True}

    rdf = record.find("oai:metadata/rdf:RDF", NS)
    if rdf is None:
        return {"object_id": object_id, "record_identifier": identifier, "datestamp": datestamp, "deleted": True}

    aggregation = rdf.find("ore:Aggregation", NS)
    if aggregation is None:
        raise ValueError(f"Rijksmuseum OAI record lacks ore:Aggregation: {identifier}")
    cho_url = _resource(aggregation.find("edm:aggregatedCHO", NS)) or identifier
    object_id = cho_url.rstrip("/").rsplit("/", 1)[-1]
    choices = _node_map(rdf, "edm:ProvidedCHO")
    cho = choices.get(cho_url) or (next(iter(choices.values())) if choices else None)
    if cho is None:
        raise ValueError(f"Rijksmuseum OAI record lacks edm:ProvidedCHO: {identifier}")

    concepts = _node_map(rdf, "skos:Concept")
    agents = _node_map(rdf, "edm:Agent")
    places = _node_map(rdf, "edm:Place")
    web_resources = _node_map(rdf, "edm:WebResource")

    creator_rows: list[dict] = []
    creator_names = [item["value"] for item in _literals(cho, "dc:creator")]
    creator_refs = _resources(cho, "dc:creator")
    for reference in creator_refs:
        node = agents.get(reference)
        names = _labels(node) if node is not None else []
        name = _preferred(names) or reference.rstrip("/").rsplit("/", 1)[-1]
        deaths = [item["value"] for item in _literals(node, "rda:dateOfDeath")]
        births = [item["value"] for item in _literals(node, "rda:dateOfBirth")]
        professions = _resolve_values(node, "rda:professionOrOccupation", concepts)
        creator_rows.append(
            {
                "id": reference,
                "name": name,
                "birth": births[0] if births else "",
                "birth_year": _year(births[0]) if births else None,
                "death": deaths[0] if deaths else "",
                "death_year": _year(deaths[0]) if deaths else None,
                "professions": professions,
            }
        )
        creator_names.append(name)

    title_values = _literals(cho, "dc:title") + _literals(cho, "dcterms:alternative")
    type_refs = _resources(cho, "dc:type")
    type_labels = _unique(
        [item["value"] for item in _literals(cho, "dc:type")]
        + [_preferred(_labels(concepts.get(reference))) for reference in type_refs]
    )
    created_values = _unique(item["value"] for item in _literals(cho, "dcterms:created"))
    medium = _resolve_values(cho, "dcterms:medium", concepts)
    techniques = _resolve_values(cho, "edmfp:technique", concepts)
    subjects = _resolve_values(cho, "dc:subject", {**concepts, **agents, **places})
    departments = _resolve_values(cho, "dcterms:isPartOf", concepts)
    descriptions = _unique(item["value"] for item in _literals(cho, "dc:description"))

    shown_by = _resource(aggregation.find("edm:isShownBy", NS))
    preview = _resource(aggregation.find("edm:object", NS))
    iiif_service = ""
    for candidate in (shown_by, preview):
        node = web_resources.get(candidate)
        service = _resource(node.find("svcs:has_service", NS)) if node is not None else ""
        if service:
            iiif_service = service.rstrip("/")
            break
    if not iiif_service and "/full/" in shown_by:
        iiif_service = shown_by.split("/full/", 1)[0].rstrip("/")

    return {
        "object_id": object_id,
        "record_identifier": identifier,
        "datestamp": datestamp,
        "deleted": False,
        "object_linked_data_url": cho_url,
        "object_url": _resource(aggregation.find("edm:isShownAt", NS)) or cho_url,
        "title": _preferred(title_values) or object_id,
        "title_values": title_values,
        "creator_names": _unique(creator_names),
        "creator_records": creator_rows,
        "creator_refs": creator_refs,
        "created_values": created_values,
        "object_end_year": _end_year(created_values),
        "type_ids": type_refs,
        "type_labels": type_labels,
        "medium": medium,
        "techniques": techniques,
        "subjects": subjects,
        "departments": departments,
        "descriptions": descriptions[:8],
        "rights_url": _resource(aggregation.find("edm:rights", NS)),
        "shown_by": shown_by,
        "preview_url": preview,
        "iiif_service": iiif_service,
        "data_provider": _clean(aggregation.findtext("edm:dataProvider", namespaces=NS)),
        "provider": _clean(aggregation.findtext("edm:provider", namespaces=NS)),
    }


def _parse_oai(data: bytes) -> tuple[list[dict], str, str]:
    root = ET.fromstring(data)
    error = root.find("oai:error", NS)
    if error is not None:
        raise OAIError(str(error.get("code") or "unknown"), _clean(error.text))
    records = [_parse_record(record) for record in root.findall(".//oai:record", NS)]
    token_element = root.find(".//oai:resumptionToken", NS)
    token = _clean(token_element.text) if token_element is not None else ""
    response_date = _clean(root.findtext("oai:responseDate", namespaces=NS))
    return records, token, response_date


def _allowed_rights(config: dict) -> set[str]:
    return {_normalized_url(value) for value in config.get("allowed_rights", [])}


def _rights_clear(record: dict, config: dict) -> bool:
    return _normalized_url(record.get("rights_url")) in _allowed_rights(config)


def _contains_term(text: str, term: str) -> bool:
    return bool(re.search(rf"(?<![a-z0-9]){re.escape(term.casefold())}(?![a-z0-9])", text.casefold()))


def _flat_decision(record: dict, config: dict) -> tuple[bool, str, str | None]:
    values = (
        list(record.get("type_labels") or [])
        + list(record.get("medium") or [])
        + list(record.get("techniques") or [])
        + list(record.get("departments") or [])
    )
    text = " | ".join(_clean(value) for value in values if _clean(value))
    for term in config.get("rejected_physical_terms", []):
        if _contains_term(text, str(term)):
            return False, f"physical-object exclusion matched: {term}", str(term)
    for term in config.get("allowed_flat_terms", []):
        if _contains_term(text, str(term)):
            return True, f"poster-suitable flat-art term matched: {term}", str(term)
    return False, "no poster-suitable flat-art classification term matched", None


def _official_iiif_service(record: dict, config: dict) -> str:
    service = str(record.get("iiif_service") or "").strip().rstrip("/")
    parsed = urlparse(service)
    allowed_hosts = {str(value).lower() for value in config.get("allowed_image_hosts", [])}
    if parsed.scheme == "https" and parsed.hostname and parsed.hostname.lower() in allowed_hosts:
        return service
    return ""


def _rights_decision(record: dict, config: dict) -> tuple[bool, str, dict]:
    evaluation_year = int(config.get("evaluation_year") or datetime.now().year)
    death_cutoff = evaluation_year - int(config.get("copyright_term_years", 70)) - 1
    anonymous_cutoff = evaluation_year - int(config.get("conservative_anonymous_age_years", 171))
    end_year = record.get("object_end_year")
    creators = list(record.get("creator_records") or [])
    evidence = {
        "image_rights_url": record.get("rights_url"),
        "image_rights_allowed": _rights_clear(record, config),
        "creator_death_cutoff": death_cutoff,
        "anonymous_object_end_cutoff": anonymous_cutoff,
        "object_end_year": end_year,
        "creator_evidence": creators,
    }
    if not evidence["image_rights_allowed"]:
        return False, "image-level rights is not Public Domain Mark or CC0", evidence
    if end_year is not None and int(end_year) <= anonymous_cutoff:
        return True, f"work ended by {end_year}, before conservative anonymous cutoff {anonymous_cutoff}", evidence
    if not creators:
        return False, "later or undated work has no embedded creator life-date evidence", evidence
    unknown = [item for item in creators if item.get("death_year") is None]
    protected = [item for item in creators if int(item.get("death_year") or 9999) > death_cutoff]
    if unknown:
        return False, "later or undated work has creator records without a verified death year", evidence
    if protected:
        return False, f"creator death year is later than conservative life+70 cutoff {death_cutoff}", evidence
    return True, f"all listed creators died by conservative life+70 cutoff {death_cutoff}", evidence


def _iiif_image_url(service: str, config: dict) -> str:
    edge = int(config.get("iiif_max_edge", 4000))
    return f"{service.rstrip('/')}/full/!{edge},{edge}/0/default.jpg" if service else ""


def _search_url(config: dict, type_name: str) -> str:
    query = urllib.parse.urlencode({"type": type_name, "imageAvailable": "true"})
    return f"{str(config['search_endpoint']).rstrip('/')}?{query}"


def _oai_url(config: dict, **params: str) -> str:
    query = urllib.parse.urlencode(params)
    return f"{str(config['oai_endpoint']).rstrip('/')}?{query}"


def _trial_records(root: Path, config: dict):
    seen: set[str] = set()
    deferred: list[dict] = []
    per_type = max(1, int(config.get("trial_per_type", 3)))
    for type_name in config.get("trial_types", []):
        search_url = _search_url(config, str(type_name))
        search_path = root / "data" / "upstream" / "trial" / f"search_{type_name}.json"
        body = cached(search_url, search_path, config)
        payload = json.loads(body.decode("utf-8-sig"))
        identifiers = [
            str(item.get("id") or "")
            for item in payload.get("orderedItems") or []
            if isinstance(item, dict) and item.get("id")
        ][:per_type]
        for identifier in identifiers:
            if identifier in seen:
                continue
            seen.add(identifier)
            object_id = identifier.rstrip("/").rsplit("/", 1)[-1]
            url = _oai_url(
                config,
                verb="GetRecord",
                metadataPrefix=str(config.get("metadata_prefix") or "edm"),
                identifier=identifier,
            )
            cache_path = root / "data" / "upstream" / "trial" / "records" / f"{object_id}.xml"
            records, _, _ = _parse_oai(cached(url, cache_path, config))
            for record in records:
                flat, _, _ = _flat_decision(record, config)
                rights, _, _ = _rights_decision(record, config)
                official = bool(_official_iiif_service(record, config))
                if flat and rights and official:
                    yield record
                else:
                    deferred.append(record)
    yield from deferred


def _state(conn: sqlite3.Connection, key: str, default: str = "") -> str:
    row = conn.execute("SELECT value FROM state WHERE key=?", (key,)).fetchone()
    return str(row[0]) if row else default


def _set_state(conn: sqlite3.Connection, key: str, value: object) -> None:
    conn.execute(
        "INSERT INTO state(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (key, str(value)),
    )


def _filter_signature(config: dict) -> str:
    payload = {
        "allowed_rights": sorted(_allowed_rights(config)),
        "allowed_flat_terms": config.get("allowed_flat_terms", []),
        "rejected_physical_terms": config.get("rejected_physical_terms", []),
        "allowed_image_hosts": config.get("allowed_image_hosts", []),
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode("utf-8")).hexdigest()


def _prepare_snapshot(conn: sqlite3.Connection, config: dict) -> None:
    signature = _filter_signature(config)
    previous = _state(conn, "filter_signature")
    if previous and previous != signature:
        conn.execute("DELETE FROM records")
        for key in [
            "initial_complete", "last_complete_datestamp", "harvest_mode",
            "harvest_from", "harvest_until", "resumption_token",
        ]:
            conn.execute("DELETE FROM state WHERE key=?", (key,))
    _set_state(conn, "filter_signature", signature)
    conn.commit()


def _apply_snapshot_page(
    conn: sqlite3.Connection,
    records: list[dict],
    config: dict,
    harvested_at: str,
) -> tuple[int, int]:
    saved = removed = 0
    for record in records:
        object_id = str(record.get("object_id") or "")
        if not object_id:
            continue
        flat, _, _ = _flat_decision(record, config) if not record.get("deleted") else (False, "deleted", None)
        keep = bool(
            not record.get("deleted")
            and flat
            and _rights_clear(record, config)
            and _official_iiif_service(record, config)
        )
        if keep:
            conn.execute(
                """INSERT INTO records(object_id,datestamp,payload_json,rights_url,updated_at)
                   VALUES(?,?,?,?,?) ON CONFLICT(object_id) DO UPDATE SET
                   datestamp=excluded.datestamp,payload_json=excluded.payload_json,
                   rights_url=excluded.rights_url,updated_at=excluded.updated_at""",
                (
                    object_id,
                    str(record.get("datestamp") or ""),
                    json.dumps(record, ensure_ascii=False, sort_keys=True, separators=(",", ":")),
                    str(record.get("rights_url") or ""),
                    harvested_at,
                ),
            )
            saved += 1
        else:
            removed += int(conn.execute("DELETE FROM records WHERE object_id=?", (object_id,)).rowcount > 0)
    return saved, removed


def _sync_snapshot(root: Path, config: dict) -> Path:
    path = root / "data" / "upstream" / "rijks_oai_snapshot.sqlite3"
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=120)
    conn.executescript(SNAPSHOT_SCHEMA)
    _prepare_snapshot(conn, config)

    initial = _state(conn, "initial_complete", "0") != "1"
    stored_mode = _state(conn, "harvest_mode")
    mode = stored_mode or ("initial" if initial else "incremental")
    from_datestamp = _state(conn, "harvest_from")
    if not stored_mode and mode == "incremental":
        from_datestamp = _state(conn, "last_complete_datestamp")
    until_datestamp = _state(conn, "harvest_until") or _utc_now()
    token = _state(conn, "resumption_token")
    run_id = str(uuid.uuid4())
    started = _utc_now()
    conn.execute(
        """INSERT INTO harvest_runs(run_id,mode,started_at,status,from_datestamp,until_datestamp)
           VALUES(?,?,?,'running',?,?)""",
        (run_id, mode, started, from_datestamp or None, until_datestamp),
    )
    for key, value in {
        "harvest_mode": mode,
        "harvest_from": from_datestamp,
        "harvest_until": until_datestamp,
        "resumption_token": token,
    }.items():
        _set_state(conn, key, value)
    conn.commit()

    pages = seen = saved = removed = 0
    token_reset = False
    try:
        while True:
            if token:
                url = _oai_url(config, verb="ListRecords", resumptionToken=token)
            else:
                params = {
                    "verb": "ListRecords",
                    "metadataPrefix": str(config.get("metadata_prefix") or "edm"),
                    "until": until_datestamp,
                }
                if mode == "incremental" and from_datestamp:
                    params["from"] = from_datestamp
                url = _oai_url(config, **params)
            try:
                body = fetch(url, config, accept="application/xml, text/xml;q=0.9, */*;q=0.1")[0]
                records, next_token, response_date = _parse_oai(body)
            except OAIError as exc:
                if exc.code == "noRecordsMatch":
                    records, next_token, response_date = [], "", _utc_now()
                elif exc.code == "badResumptionToken" and token and not token_reset:
                    token = ""
                    token_reset = True
                    _set_state(conn, "resumption_token", "")
                    conn.commit()
                    continue
                else:
                    raise
            page_saved, page_removed = _apply_snapshot_page(conn, records, config, response_date or _utc_now())
            pages += 1
            seen += len(records)
            saved += page_saved
            removed += page_removed
            token = next_token
            _set_state(conn, "resumption_token", token)
            conn.execute(
                """UPDATE harvest_runs SET pages=?,records_seen=?,candidates_saved=?,records_removed=?
                   WHERE run_id=?""",
                (pages, seen, saved, removed, run_id),
            )
            conn.commit()
            if not token:
                break
            delay = float(config.get("request_delay_seconds", 0))
            if delay > 0:
                time.sleep(delay)

        if mode == "initial":
            _set_state(conn, "initial_complete", "1")
        _set_state(conn, "last_complete_datestamp", until_datestamp)
        for key in ["harvest_mode", "harvest_from", "harvest_until", "resumption_token"]:
            conn.execute("DELETE FROM state WHERE key=?", (key,))
        conn.execute(
            """UPDATE harvest_runs SET finished_at=?,status='completed',pages=?,records_seen=?,
               candidates_saved=?,records_removed=? WHERE run_id=?""",
            (_utc_now(), pages, seen, saved, removed, run_id),
        )
        conn.commit()
        return path
    except BaseException as exc:
        conn.execute(
            """UPDATE harvest_runs SET finished_at=?,status='interrupted',pages=?,records_seen=?,
               candidates_saved=?,records_removed=?,error=? WHERE run_id=?""",
            (_utc_now(), pages, seen, saved, removed, repr(exc)[:2000], run_id),
        )
        conn.commit()
        raise
    finally:
        conn.close()


def _snapshot_records(path: Path):
    conn = sqlite3.connect(path)
    try:
        for (payload,) in conn.execute("SELECT payload_json FROM records ORDER BY object_id"):
            yield json.loads(str(payload))
    finally:
        conn.close()


def iter_records(root: Path, config: dict, *, trial: bool):
    if trial:
        yield from _trial_records(root, config)
        return
    yield from _snapshot_records(_sync_snapshot(root, config))


def normalize(record: dict, config: dict):
    object_id = str(record.get("object_id") or "")
    flat, flat_reason, matched_flat_term = _flat_decision(record, config)
    rights_ok, rights_reason, rights_evidence = _rights_decision(record, config)
    iiif_service = _official_iiif_service(record, config)
    image_url = _iiif_image_url(iiif_service, config)
    media_ok = bool(iiif_service and image_url)
    eligible = bool(flat and rights_ok and media_ok)

    if not flat:
        code = "rijksmuseum_non_flat_object"
    elif not _rights_clear(record, config):
        code = "rijksmuseum_image_rights_not_open"
    elif not rights_ok:
        code = "rijksmuseum_canada_rights_review"
    elif not media_ok:
        code = "rijksmuseum_official_iiif_missing"
    else:
        code = "rijksmuseum_public_domain_flat_candidate"

    rights_label = "Public Domain Mark / CC0" if _rights_clear(record, config) else "rights not accepted"
    rights_text = (
        f"Rijksmuseum image-level rights: {record.get('rights_url')}; {rights_label}; "
        f"conservative Canada life+70/anonymous-date screen {'passed' if rights_ok else 'requires review'}."
    )
    raw = {
        "oai_record": record,
        "matched_flat_term": matched_flat_term,
        "rights_gate": rights_evidence,
        "official_iiif_service": iiif_service,
        "rights_rule": (
            "Require record-level Public Domain Mark or CC0, official Rijksmuseum IIIF, poster-suitable flat art, "
            "and a conservative Canada life+70 or old-anonymous-work date gate."
        ),
        "about_page": config["about_page"],
        "rights_policy": config["rights_policy"],
        "oai_documentation": config["oai_documentation"],
        "iiif_documentation": config["iiif_documentation"],
    }
    explanation = (
        f"image rights={record.get('rights_url') or 'missing'}; official IIIF={int(media_ok)}; "
        f"{flat_reason}; Canada rights gate: {rights_reason}"
    )
    row = {
        "object_id": object_id,
        "title": record.get("title") or object_id,
        "artist": "; ".join(record.get("creator_names") or []),
        "object_date": "; ".join(record.get("created_values") or []),
        "department": "; ".join(record.get("departments") or []),
        "classification": "; ".join(record.get("type_labels") or []),
        "object_name": (record.get("type_labels") or [""])[0],
        "medium": "; ".join(_unique(list(record.get("medium") or []) + list(record.get("techniques") or []))),
        "public_domain": int(rights_ok),
        "rights_and_reproduction": rights_text,
        "object_url": record.get("object_url") or record.get("object_linked_data_url"),
        "primary_image_url": image_url,
        "image_recipe": "official_iiif_confined_4000_v1",
        "metadata_date": record.get("datestamp") or "",
        "eligibility_code": code,
        "eligibility_explanation": explanation,
        "is_eligible": int(eligible),
    }
    return row, raw


def download_image(url: str, object_id: str, root: Path, config: dict) -> bytes:
    del object_id, root
    return fetch(url, config, accept="image/avif,image/webp,image/jpeg,image/*;q=0.8,*/*;q=0.1")[0]
