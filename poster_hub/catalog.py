from __future__ import annotations

import json
import math
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable

from PIL import Image

from .config import Settings, SourceConfig
from .database import Database


CATALOG_LOCK = threading.Lock()


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def uid(source_id: str, object_id: object) -> str:
    return f"{source_id}:{object_id}"


def _unique(values: Iterable[object], limit: int = 60) -> list[str]:
    result: list[str] = []
    seen = set()
    for value in values:
        text = " ".join(str(value or "").split()).strip()
        key = text.lower()
        if text and key not in seen:
            seen.add(key)
            result.append(text)
        if len(result) >= limit:
            break
    return result


def _dict_values(items) -> list[str]:
    return [str(x.get("content") or x.get("term") or "") for x in (items or []) if isinstance(x, dict)]


def extract_tags(source_id: str, raw_json: str, row: sqlite3.Row) -> list[str]:
    try:
        raw = json.loads(raw_json or "{}")
    except json.JSONDecodeError:
        raw = {}
    basic = [row["classification"], row["object_name"], row["medium"], row["department"]]
    values: list[object] = list(basic)
    if source_id == "met":
        values += [x.get("term") for x in raw.get("tags") or [] if isinstance(x, dict)]
        values += [raw.get("culture"), raw.get("period"), raw.get("dynasty"), raw.get("reign")]
    elif source_id == "artic":
        for key in ["subject_titles", "style_titles", "category_titles", "material_titles", "technique_titles", "theme_titles"]:
            values += raw.get(key) or []
        values += [raw.get("place_of_origin"), raw.get("artwork_type_title")]
    elif source_id == "cma":
        values += raw.get("culture") or []
        values += [raw.get("collection"), raw.get("type"), raw.get("technique"), raw.get("description")]
    elif source_id == "smithsonian":
        content = raw.get("content") or {}
        indexed = content.get("indexedStructured") or {}
        for key in ["topic", "culture", "place", "object_type"]:
            item = indexed.get(key) or []
            values += item if isinstance(item, list) else [item]
        freetext = content.get("freetext") or {}
        for key in ["topic", "objectType"]:
            values += _dict_values(freetext.get(key))
    elif source_id == "ssnet":
        values += [raw.get("movement"), raw.get("collection"), raw.get("title_zh"), raw.get("title_en")]
    elif source_id == "nga":
        image = raw.get("published_image") or {}
        values += [raw.get("classification"), raw.get("subclassification"),
                   raw.get("visualbrowserclassification"), raw.get("attribution"),
                   image.get("assistivetext")]
    elif source_id == "loc":
        for key in ["Set", "Genre", "Subjects", "Subject_headings", "Location_text", "Original_format"]:
            item = raw.get(key) or []
            values += item if isinstance(item, list) else [item]
        values += raw.get("Description") or []
    elif source_id == "landsat":
        values += [raw.get("keywords"), raw.get("description"), raw.get("source_sensor"),
                   raw.get("coordinates"), "satellite", "abstract landscape"]
    elif source_id == "getty":
        artwork = raw.get("getty_object") or {}
        values += artwork.get("classifications") or []
        values += artwork.get("materials") or []
        values += [artwork.get("matched_flat_term"), artwork.get("artist"), artwork.get("title")]
    elif source_id == "walters":
        artwork = raw.get("walters_artwork") or {}
        values += [
            artwork.get("Style"), artwork.get("Culture"), artwork.get("Period"),
            artwork.get("Keywords"), artwork.get("Dynasty"), artwork.get("Reign"),
            artwork.get("Title"), artwork.get("ObjectName"), raw.get("matched_flat_term"),
        ]
        values += [item.get("name") for item in raw.get("creator_records") or [] if isinstance(item, dict)]
    elif source_id == "rijksmuseum":
        artwork = raw.get("oai_record") or {}
        for key in ["type_labels", "medium", "techniques", "subjects", "departments", "descriptions"]:
            values += artwork.get(key) or []
        values += [raw.get("matched_flat_term"), artwork.get("title")]
        values += [item.get("name") for item in artwork.get("creator_records") or [] if isinstance(item, dict)]
    elif source_id == "wikimedia":
        artwork = raw.get("commons_file") or {}
        values += [raw.get("theme"), raw.get("search_query"), artwork.get("title")]
        values += raw.get("categories") or []
        ext = ((artwork.get("imageinfo") or [{}])[0].get("extmetadata") or {}) if isinstance(artwork.get("imageinfo"), list) else {}
        for key in ["ImageDescription", "ObjectName", "Categories"]:
            item = ext.get(key) or {}
            values += [item.get("value") if isinstance(item, dict) else item]
    return _unique(values)


def _source_columns(conn: sqlite3.Connection) -> set[str]:
    return {str(row[1]) for row in conn.execute("PRAGMA table_info(objects)")}


def _copy_optional_tables(hub: Database, source: SourceConfig, conn: sqlite3.Connection) -> dict:
    tables = {str(row[0]) for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    object_ids = {str(r[0]) for r in conn.execute("SELECT object_id FROM objects")}
    author_stats = {"authors": 0, "selected": 0, "review": 0, "protected": 0}
    hub.conn.execute("DELETE FROM source_authors WHERE source_id=?", (source.source_id,))
    if "authors" in tables:
        timestamp = utc_now()
        for row in conn.execute("SELECT * FROM authors WHERE active=1 AND enrichment_status<>'group_not_person'"):
            hub.conn.execute(
                """INSERT INTO source_authors(
                     source_id,artist_id,name_zh,name_en,display_name,movement,artist_url,
                     work_count,page_count,birth_year,death_year,description,external_url,
                     external_source,match_confidence,enrichment_status,copyright_status_ca,
                     copyright_expiry_year_ca,selection_reason,selected,evidence_json,active,imported_at)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    source.source_id, str(row["artist_id"]), row["name_zh"], row["name_en"],
                    row["display_name"], row["movement"], row["artist_url"], row["work_count"],
                    row["page_count"], row["birth_year"], row["death_year"], row["description"],
                    row["external_url"], row["external_source"], row["match_confidence"],
                    row["enrichment_status"], row["copyright_status_ca"],
                    row["copyright_expiry_year_ca"], row["selection_reason"], int(row["selected"] or 0),
                    row["evidence_json"], int(row["active"] or 0), timestamp,
                ),
            )
            author_stats["authors"] += 1
            author_stats["selected"] += int(row["selected"] or 0)
            author_stats["review"] += int(row["copyright_status_ca"] == "review")
            author_stats["protected"] += int(row["copyright_status_ca"] == "protected")
    if "visual_analysis" in tables:
        for row in conn.execute("SELECT * FROM visual_analysis"):
            object_id = str(row["object_id"])
            if object_id not in object_ids:
                continue
            hub.conn.execute(
                """INSERT OR IGNORE INTO visual_analysis(
                     uid,orientation,aspect_ratio,dominant_colors_json,color_names_json,
                     brightness,contrast,subject_tags_json,style_tags_json,mood_tags_json,
                     room_tags_json,user_tags_json,source_fields_json,analyzed_at)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (uid(source.source_id, object_id), *tuple(row)[1:]),
            )
    if "title_drafts" in tables:
        for row in conn.execute("SELECT * FROM title_drafts"):
            hub.conn.execute(
                "INSERT OR IGNORE INTO title_drafts(uid,title,keywords_json,status,generated_at,updated_at) VALUES(?,?,?,?,?,?)",
                (uid(source.source_id, row["object_id"]), row["title"], row["keywords_json"], row["status"], row["generated_at"], row["updated_at"]),
            )
    if "title_research" in tables:
        for row in conn.execute("SELECT * FROM title_research"):
            hub.conn.execute(
                """INSERT OR IGNORE INTO title_research(uid,query,source_url,sample_count,
                     sample_titles_json,phrases_json,source_status,collected_at) VALUES(?,?,?,?,?,?,?,?)""",
                (uid(source.source_id, row["object_id"]), row["query"], row["source_url"], row["sample_count"], row["sample_titles_json"], row["phrases_json"], row["source_status"], row["collected_at"]),
            )
    if "amazon_search_cache" in tables:
        for row in conn.execute("SELECT * FROM amazon_search_cache"):
            hub.conn.execute(
                """INSERT INTO amazon_search_cache(query,source_url,titles_json,phrases_json,
                     result_count,status,error,collected_at) VALUES(?,?,?,?,?,?,?,?)
                   ON CONFLICT(query) DO UPDATE SET
                     source_url=CASE WHEN excluded.collected_at>amazon_search_cache.collected_at THEN excluded.source_url ELSE amazon_search_cache.source_url END,
                     titles_json=CASE WHEN excluded.collected_at>amazon_search_cache.collected_at THEN excluded.titles_json ELSE amazon_search_cache.titles_json END,
                     phrases_json=CASE WHEN excluded.collected_at>amazon_search_cache.collected_at THEN excluded.phrases_json ELSE amazon_search_cache.phrases_json END,
                     result_count=CASE WHEN excluded.collected_at>amazon_search_cache.collected_at THEN excluded.result_count ELSE amazon_search_cache.result_count END,
                     status=CASE WHEN excluded.collected_at>amazon_search_cache.collected_at THEN excluded.status ELSE amazon_search_cache.status END,
                     error=CASE WHEN excluded.collected_at>amazon_search_cache.collected_at THEN excluded.error ELSE amazon_search_cache.error END,
                     collected_at=MAX(excluded.collected_at,amazon_search_cache.collected_at)""",
                tuple(row),
            )
    return author_stats


def import_source(root: Path, settings: Settings, hub: Database, source: SourceConfig) -> dict:
    db_path = source.db_path(root)
    source_root = source.root(root)
    now = utc_now()
    hub.conn.execute(
        """INSERT INTO sources(source_id,label,color,engine_path,db_path,enabled)
           VALUES(?,?,?,?,?,?) ON CONFLICT(source_id) DO UPDATE SET label=excluded.label,
           color=excluded.color,engine_path=excluded.engine_path,db_path=excluded.db_path,
           enabled=excluded.enabled,last_error=NULL""",
        (source.source_id, source.label, source.color, source.engine_path, source.database, int(source.enabled)),
    )
    if not db_path.exists():
        error = f"source database missing: {db_path}"
        hub.conn.execute("UPDATE sources SET last_error=? WHERE source_id=?", (error, source.source_id))
        hub.conn.commit()
        return {"source_id": source.source_id, "status": "missing", "error": error}

    conn = sqlite3.connect(db_path, timeout=60)
    conn.row_factory = sqlite3.Row
    columns = _source_columns(conn)
    hub.conn.execute("UPDATE catalog SET active=0 WHERE source_id=?", (source.source_id,))
    count = eligible = images = pending = approved = 0
    try:
        for row in conn.execute("SELECT * FROM objects"):
            object_id = str(row["object_id"])
            item_uid = uid(source.source_id, object_id)
            source_image = str(row["image_path"] or "") if "image_path" in columns else ""
            relative_image = (Path(source.engine_path) / source_image).as_posix() if source_image else None
            is_eligible = int(row["is_eligible"] or 0)
            is_active = int(row["active"] if "active" in columns else 1)
            count += is_active
            eligible += is_eligible * is_active
            images += int(bool(is_active and source_image and (source_root / source_image).exists()))
            review = str(row["manual_edge_review"] or "pending")
            status = str(row["image_status"] or "not_downloaded")
            pending += int(is_active and status == "downloaded_resolution_passed" and review == "pending")
            approved += int(is_active and review == "approved")
            tags = extract_tags(source.source_id, row["raw_json"], row)
            values = {
                "uid": item_uid, "source_id": source.source_id, "object_id": object_id,
                "title": row["title"], "artist": row["artist"], "object_date": row["object_date"],
                "department": row["department"], "classification": row["classification"],
                "object_name": row["object_name"], "medium": row["medium"],
                "public_domain": int(row["public_domain"] or 0),
                "rights_and_reproduction": row["rights_and_reproduction"],
                "object_url": row["object_url"], "primary_image_url": row["primary_image_url"],
                "metadata_date": row["metadata_date"], "metadata_hash": row["metadata_hash"],
                "eligibility_code": row["eligibility_code"],
                "eligibility_explanation": row["eligibility_explanation"], "is_eligible": is_eligible,
                "source_image_path": source_image or None, "image_path": relative_image,
                "image_sha256": row["image_sha256"], "image_width": row["image_width"],
                "image_height": row["image_height"], "image_status": status,
                "manual_edge_review": review, "manual_review_note": row["manual_review_note"],
                "active": is_active,
                "source_last_changed_at": row["last_changed_at"], "tags_json": json.dumps(tags, ensure_ascii=False),
                "imported_at": now,
            }
            names = list(values)
            hub.conn.execute(
                f"""INSERT INTO catalog({','.join(names)}) VALUES({','.join('?' for _ in names)})
                    ON CONFLICT(uid) DO UPDATE SET {','.join(f'{name}=excluded.{name}' for name in names if name not in {'uid','exact_duplicate_of_uid','near_duplicate_of_uid'})}""",
                [values[name] for name in names],
            )
        author_stats = _copy_optional_tables(hub, source, conn)
        hub.conn.execute(
            """UPDATE sources SET last_catalog_sync=?,object_count=?,eligible_count=?,image_count=?,
               pending_review_count=?,approved_count=?,author_count=?,selected_author_count=?,
               review_author_count=?,protected_author_count=?,last_error=NULL WHERE source_id=?""",
            (
                now, count, eligible, images, pending, approved, author_stats["authors"],
                author_stats["selected"], author_stats["review"], author_stats["protected"], source.source_id,
            ),
        )
        hub.conn.commit()
        return {"source_id": source.source_id, "status": "ok", "objects": count, "eligible": eligible, "images": images}
    finally:
        conn.close()


def _dhash(path: Path) -> tuple[str, float]:
    with Image.open(path) as image:
        width, height = image.size
        gray = image.convert("L").resize((9, 8), Image.Resampling.LANCZOS)
        pixels = list(gray.getdata())
    value = 0
    for y in range(8):
        for x in range(8):
            value = (value << 1) | int(pixels[y * 9 + x] > pixels[y * 9 + x + 1])
    return f"{value:016x}", width / max(1, height)


def refresh_signatures(root: Path, hub: Database) -> int:
    changed = 0
    now = utc_now()
    for row in hub.conn.execute("SELECT uid,image_path FROM catalog WHERE active=1 AND image_path IS NOT NULL"):
        path = (root / row["image_path"]).resolve()
        if not path.exists():
            continue
        stat = path.stat()
        old = hub.conn.execute("SELECT * FROM image_signatures WHERE uid=?", (row["uid"],)).fetchone()
        if old and old["file_size"] == stat.st_size and old["file_mtime_ns"] == stat.st_mtime_ns:
            continue
        dhash, ratio = _dhash(path)
        hub.conn.execute(
            """INSERT INTO image_signatures(uid,dhash,aspect_ratio,file_size,file_mtime_ns,calculated_at)
               VALUES(?,?,?,?,?,?) ON CONFLICT(uid) DO UPDATE SET dhash=excluded.dhash,
               aspect_ratio=excluded.aspect_ratio,file_size=excluded.file_size,
               file_mtime_ns=excluded.file_mtime_ns,calculated_at=excluded.calculated_at""",
            (row["uid"], dhash, ratio, stat.st_size, stat.st_mtime_ns, now),
        )
        changed += 1
    hub.conn.commit()
    return changed


def refresh_duplicates(root: Path, settings: Settings, hub: Database) -> dict:
    hub.conn.execute("UPDATE catalog SET exact_duplicate_of_uid=NULL,near_duplicate_of_uid=NULL")
    exact = 0
    for group in hub.conn.execute(
        """SELECT image_sha256,GROUP_CONCAT(uid,'\n') AS members FROM catalog
           WHERE active=1 AND image_sha256 IS NOT NULL AND image_sha256<>''
           GROUP BY image_sha256 HAVING COUNT(*)>1"""
    ):
        members = sorted(str(group["members"]).split("\n"))
        canonical = members[0]
        for duplicate in members[1:]:
            hub.conn.execute("UPDATE catalog SET exact_duplicate_of_uid=? WHERE uid=?", (canonical, duplicate))
            exact += 1
    signatures_changed = refresh_signatures(root, hub)
    rows = hub.conn.execute(
        """SELECT s.uid,s.dhash,s.aspect_ratio,c.exact_duplicate_of_uid
           FROM image_signatures s JOIN catalog c ON c.uid=s.uid
           WHERE c.active=1 ORDER BY s.uid"""
    ).fetchall()
    bands: dict[tuple[int, int], list[sqlite3.Row]] = {}
    near = 0
    for row in rows:
        value = int(row["dhash"], 16)
        candidates = set()
        for band in range(8):
            key = (band, (value >> (band * 8)) & 0xFF)
            candidates.update(x["uid"] for x in bands.get(key, []))
        if not row["exact_duplicate_of_uid"]:
            best: tuple[int, str] | None = None
            for candidate_uid in candidates:
                candidate = next(x for x in rows if x["uid"] == candidate_uid)
                if candidate["exact_duplicate_of_uid"]:
                    continue
                ratio_delta = abs(math.log(max(row["aspect_ratio"], 0.001) / max(candidate["aspect_ratio"], 0.001)))
                if ratio_delta > 0.04:
                    continue
                distance = (value ^ int(candidate["dhash"], 16)).bit_count()
                if distance <= settings.near_duplicate_hamming and (best is None or distance < best[0]):
                    best = (distance, candidate_uid)
            if best:
                hub.conn.execute("UPDATE catalog SET near_duplicate_of_uid=? WHERE uid=?", (best[1], row["uid"]))
                near += 1
        for band in range(8):
            key = (band, (value >> (band * 8)) & 0xFF)
            bands.setdefault(key, []).append(row)
    hub.conn.commit()
    return {"exact_duplicates": exact, "near_duplicates": near, "signatures_changed": signatures_changed}


def sync_catalog(root: Path, settings: Settings, source_id: str | None = None) -> dict:
    with CATALOG_LOCK:
        hub = Database(root / "data" / "poster_hub.sqlite3")
        try:
            selected = [s for s in settings.sources if s.enabled and (source_id is None or s.source_id == source_id)]
            results = [import_source(root, settings, hub, source) for source in selected]
            duplicates = refresh_duplicates(root, settings, hub)
            return {"sources": results, "duplicates": duplicates, "summary": hub.summary(), "synced_at": utc_now()}
        finally:
            hub.close()


def write_review_to_source(root: Path, settings: Settings, row: sqlite3.Row, decision: str, note: str | None) -> None:
    source = settings.source(str(row["source_id"]))
    db_path = source.db_path(root)
    conn = sqlite3.connect(db_path, timeout=30)
    try:
        timestamp = utc_now()
        conn.execute(
            "UPDATE objects SET manual_edge_review=?,manual_review_note=? WHERE CAST(object_id AS TEXT)=?",
            (decision, note, str(row["object_id"])),
        )
        tables = {str(item[0]) for item in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if decision == "rejected" and "sync_queue" in tables:
            # A completed queue row is durable across normal resume runs, while
            # last_error keeps the reason auditable in the source database.
            conn.execute(
                """UPDATE sync_queue SET status='completed',last_error='manual_rejected_skip',
                   updated_at=?,completed_at=? WHERE CAST(object_id AS TEXT)=?""",
                (timestamp, timestamp, str(row["object_id"])),
            )
        if decision == "rejected" and "asset_matches" in tables:
            conn.execute(
                "UPDATE asset_matches SET status='manual_rejected' WHERE CAST(object_id AS TEXT)=?",
                (str(row["object_id"]),),
            )
        conn.commit()
    finally:
        conn.close()
