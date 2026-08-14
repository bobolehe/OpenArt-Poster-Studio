from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path

from .client import Client
from .config import Settings
from .database import Database
from .exports import export_all
from .parsing import choose_dbpedia, clean, parse_home_authors, parse_legacy_artist_page, split_artist
from .resolver import resolve_and_download


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _json(value) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def _failure(db: Database, run_id: str, stage: str, record_id: str, exc: Exception):
    db.conn.execute(
        "INSERT INTO failures(run_id,stage,record_id,error,created_at) VALUES(?,?,?,?,?)",
        (run_id, stage, record_id, repr(exc)[:2000], now()),
    )


def _begin(db: Database, mode: str) -> str:
    run_id = str(uuid.uuid4())
    db.conn.execute(
        "INSERT INTO runs(run_id,mode,started_at,status) VALUES(?,?,?,'running')",
        (run_id, mode, now()),
    )
    db.conn.commit()
    return run_id


def _finish(db: Database, run_id: str, status: str, stats: dict):
    db.conn.execute(
        "UPDATE runs SET finished_at=?,status=?,stats_json=? WHERE run_id=?",
        (now(), status, _json(stats), run_id),
    )
    db.conn.commit()


def discover_authors(root: Path, settings: Settings, *, force: bool = False, max_authors: int | None = None) -> dict:
    db = Database(root / "data" / "ssnet_reference.sqlite3")
    client = Client(root, settings)
    run_id = _begin(db, "authors")
    stats = {"discovered": 0, "profiled": 0, "failed": 0}
    try:
        authors = parse_home_authors(client.site_text("/", force=force), settings.site_base)
        if max_authors is not None:
            authors = authors[: max(0, max_authors)]
        timestamp = now()
        db.conn.execute("UPDATE authors SET active=0")
        for author in authors:
            db.conn.execute(
                """INSERT INTO authors(artist_id,name_zh,movement,artist_url,discovered_at,last_seen_at,active)
                   VALUES(?,?,?,?,?,?,1) ON CONFLICT(artist_id) DO UPDATE SET
                   name_zh=excluded.name_zh,movement=excluded.movement,artist_url=excluded.artist_url,
                   last_seen_at=excluded.last_seen_at,active=1""",
                (author["artist_id"], author["name_zh"], author["movement"], author["artist_url"], timestamp, timestamp),
            )
        db.conn.commit()
        stats["discovered"] = len(authors)

        def profile(author: dict):
            text = client.site_text(f"/list.asp?num={author['artist_id']}", force=force)
            parsed = parse_legacy_artist_page(text, settings.site_base)
            first = parsed["records"][0] if parsed["records"] else {}
            is_group = author["artist_id"] == "100" or clean(author["name_zh"]).lower() in {"other", "其他"}
            display = "其他 Other" if is_group else clean(first.get("artist") or author["name_zh"])
            zh, en = ("其他", "Other") if is_group else split_artist(display)
            return author["artist_id"], parsed, first, display, zh, en, hashlib.sha256(text.encode("utf-8")).hexdigest()

        with ThreadPoolExecutor(max_workers=max(1, settings.workers)) as pool:
            futures = {pool.submit(profile, author): author for author in authors}
            for future in as_completed(futures):
                author = futures[future]
                try:
                    artist_id, parsed, first, display, zh, en, page_hash = future.result()
                    evidence = {
                        "site_profile_sha256": page_hash,
                        "first_work": first,
                        "profiled_at": now(),
                    }
                    db.conn.execute(
                        """UPDATE authors SET name_zh=?,name_en=?,display_name=?,work_count=?,page_count=?,
                           first_work_id=?,first_work_url=?,evidence_json=?,last_seen_at=? WHERE artist_id=?""",
                        (
                            zh or author["name_zh"], en or None, display, parsed["work_count"], parsed["page_count"],
                            first.get("object_id"), first.get("detail_url"), _json(evidence), now(), artist_id,
                        ),
                    )
                    stats["profiled"] += 1
                except Exception as exc:
                    _failure(db, run_id, "author_profile", author["artist_id"], exc)
                    stats["failed"] += 1
                db.conn.commit()
                if (stats["profiled"] + stats["failed"]) % 20 == 0:
                    print("[ssnet authors] " + json.dumps(stats, ensure_ascii=False), flush=True)
        _finish(db, run_id, "completed" if not stats["failed"] else "completed_with_failures", stats)
        return stats
    except BaseException:
        _finish(db, run_id, "failed", stats)
        raise
    finally:
        db.close()


def enrich_authors(root: Path, settings: Settings, *, force: bool = False, max_authors: int | None = None) -> dict:
    db = Database(root / "data" / "ssnet_reference.sqlite3")
    client = Client(root, settings)
    run_id = _begin(db, "enrich")
    rows = db.conn.execute(
        "SELECT * FROM authors WHERE active=1 ORDER BY CAST(artist_id AS INTEGER)"
        + (" LIMIT ?" if max_authors is not None else ""),
        ((max_authors,) if max_authors is not None else ()),
    ).fetchall()
    stats = {"attempted": len(rows), "matched": 0, "selected": 0, "protected": 0, "review": 0, "failed": 0}
    overrides_path = root / "artist_overrides.json"
    overrides = json.loads(overrides_path.read_text(encoding="utf-8")) if overrides_path.exists() else {}

    def enrich(row: sqlite3.Row):
        query = clean(row["name_en"] or row["display_name"] or row["name_zh"])
        override = overrides.get(str(row["artist_id"]))
        if override:
            result = {
                "label": override.get("label") or query,
                "birth_year": override.get("birth_year"),
                "death_year": override.get("death_year"),
                "description": override.get("description") or "",
                "external_url": override.get("source_url") or "",
                "external_id": override.get("external_id") or str(row["artist_id"]),
                "external_source": override.get("source_name") or "verified override",
                "match_confidence": 1.0,
            }
            return row["artist_id"], result, "verified_override", None
        if row["artist_id"] == "100" or query.lower() == "other":
            return row["artist_id"], None, "group_not_person", None
        try:
            result = choose_dbpedia(query, client.dbpedia(query, force=force))
            return row["artist_id"], result, "matched" if result else "not_found", None
        except Exception as exc:
            return row["artist_id"], None, "error", repr(exc)

    try:
        with ThreadPoolExecutor(max_workers=max(1, settings.workers)) as pool:
            futures = [pool.submit(enrich, row) for row in rows]
            for future in as_completed(futures):
                artist_id, result, enrichment_status, error = future.result()
                birth = result.get("birth_year") if result else None
                death = result.get("death_year") if result else None
                confidence = result.get("match_confidence") if result else None
                if enrichment_status == "group_not_person":
                    copyright_status = "not_applicable"
                    selected = 0
                    expiry = None
                    reason = "site directory grouping that contains works by multiple artists"
                    stats.setdefault("excluded_groups", 0)
                    stats["excluded_groups"] += 1
                elif result and confidence >= settings.minimum_match_confidence and death:
                    if death <= settings.canada_public_domain_death_cutoff:
                        copyright_status = "public_domain"
                        selected = 1
                        expiry = death + 50
                        reason = f"author died {death}; Canadian copyright expired by {expiry} before the 2023 term extension"
                        stats["selected"] += 1
                    else:
                        copyright_status = "protected"
                        selected = 0
                        expiry = death + 70
                        reason = f"author died {death}; general Canadian term runs through {expiry}"
                        stats["protected"] += 1
                else:
                    copyright_status = "review"
                    selected = 0
                    expiry = None
                    reason = "death year or high-confidence person match needs review"
                    stats["review"] += 1
                if result:
                    stats["matched"] += 1
                if enrichment_status == "error":
                    stats["failed"] += 1
                    _failure(db, run_id, "dbpedia", artist_id, RuntimeError(error or "unknown"))
                row = db.conn.execute("SELECT evidence_json,name_en,display_name,name_zh FROM authors WHERE artist_id=?", (artist_id,)).fetchone()
                try:
                    evidence = json.loads(row["evidence_json"] or "{}")
                except json.JSONDecodeError:
                    evidence = {}
                evidence["enrichment"] = {
                    "query": clean(row["name_en"] or row["display_name"] or row["name_zh"]),
                    "status": enrichment_status,
                    "source": (result or {}).get("external_source") or ("DBpedia Lookup" if result else None),
                    "source_url": (result or {}).get("external_url"),
                    "birth_year": birth,
                    "death_year": death,
                    "match_confidence": confidence,
                    "checked_at": now(),
                }
                db.conn.execute(
                    """UPDATE authors SET birth_year=?,death_year=?,description=?,external_id=?,external_url=?,
                       external_source=?,match_confidence=?,enrichment_status=?,enrichment_error=?,
                       copyright_status_ca=?,copyright_expiry_year_ca=?,selection_reason=?,selected=?,enriched_at=?,evidence_json=?
                       WHERE artist_id=?""",
                    (
                        birth, death, result.get("description") if result else None,
                        result.get("external_id") if result else None, result.get("external_url") if result else None,
                        (result or {}).get("external_source") or ("DBpedia Lookup" if result else None), confidence, enrichment_status, error,
                        copyright_status, expiry, reason, selected, now(), _json(evidence), artist_id,
                    ),
                )
                db.conn.commit()
                done = stats["selected"] + stats["protected"] + stats["review"]
                if done % 20 == 0:
                    print("[ssnet enrich] " + json.dumps(stats, ensure_ascii=False), flush=True)
        _finish(db, run_id, "completed" if not stats["failed"] else "completed_with_failures", stats)
        return stats
    except BaseException:
        _finish(db, run_id, "failed", stats)
        raise
    finally:
        db.close()


def _split_title(value: str) -> tuple[str, str]:
    value = clean(value)
    match = re.search(r"[A-Za-zÀ-ÖØ-öø-ÿ]", value)
    if not match:
        return value, ""
    return value[: match.start()].strip(" -．·"), value[match.start() :].strip()


def collect_selected_works(root: Path, settings: Settings, *, force: bool = False, max_authors: int | None = None) -> dict:
    db = Database(root / "data" / "ssnet_reference.sqlite3")
    client = Client(root, settings)
    run_id = _begin(db, "works")
    selected = db.conn.execute(
        "SELECT * FROM authors WHERE active=1 AND selected=1 ORDER BY CAST(artist_id AS INTEGER)"
        + (" LIMIT ?" if max_authors is not None else ""),
        ((max_authors,) if max_authors is not None else ()),
    ).fetchall()
    stats = {"selected_authors": len(selected), "authors_completed": 0, "works": 0, "failed": 0}
    timestamp = now()
    db.conn.execute("UPDATE objects SET active=0")
    db.conn.commit()

    def pages(row: sqlite3.Row):
        all_records = []
        first_text = client.site_text(f"/list.asp?num={row['artist_id']}", force=force)
        first = parse_legacy_artist_page(first_text, settings.site_base)
        all_records.extend(first["records"])
        for page in range(2, first["page_count"] + 1):
            text = client.site_text(f"/list.asp?PageTo={page}&num={row['artist_id']}", force=force)
            all_records.extend(parse_legacy_artist_page(text, settings.site_base)["records"])
        unique = {record["object_id"]: record for record in all_records if record.get("object_id")}
        return row, list(unique.values())

    try:
        with ThreadPoolExecutor(max_workers=max(1, settings.workers)) as pool:
            futures = {pool.submit(pages, row): row for row in selected}
            for future in as_completed(futures):
                source_row = futures[future]
                try:
                    author, records = future.result()
                    for record in records:
                        object_id = record["object_id"]
                        title_zh, title_en = _split_title(record.get("title") or "")
                        raw = {
                            "title_zh": title_zh, "title_en": title_en,
                            "dimensions": record.get("dimensions"), "collection": record.get("collection"),
                            "movement": author["movement"], "site_preview_image_url": record.get("preview_image_url"),
                            "source_role": "reference_catalog_only",
                            "open_image_status": "unresolved",
                            "author": {"artist_id": author["artist_id"], "birth_year": author["birth_year"], "death_year": author["death_year"], "dbpedia_url": author["external_url"]},
                        }
                        metadata_hash = hashlib.sha256(
                            _json({"record": record, "author": raw["author"], "movement": author["movement"]}).encode("utf-8")
                        ).hexdigest()
                        existing = db.conn.execute(
                            "SELECT metadata_hash,first_seen_at,last_changed_at FROM objects WHERE object_id=?",
                            (object_id,),
                        ).fetchone()
                        first_seen = existing["first_seen_at"] if existing else timestamp
                        changed = not existing or existing["metadata_hash"] != metadata_hash
                        last_changed = timestamp if changed else existing["last_changed_at"]
                        db.conn.execute(
                            """INSERT INTO objects(
                                 object_id,artist_id,title,artist,object_date,department,classification,object_name,
                                 medium,public_domain,rights_and_reproduction,object_url,primary_image_url,
                                 metadata_date,metadata_hash,raw_json,eligibility_code,eligibility_explanation,
                                 is_eligible,first_seen_at,last_seen_at,last_changed_at,last_run_id,image_status,active)
                               VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,1)
                               ON CONFLICT(object_id) DO UPDATE SET artist_id=excluded.artist_id,title=excluded.title,
                                 artist=excluded.artist,object_date=excluded.object_date,department=excluded.department,
                                 classification=excluded.classification,object_name=excluded.object_name,medium=excluded.medium,
                                 public_domain=excluded.public_domain,rights_and_reproduction=excluded.rights_and_reproduction,
                                 object_url=excluded.object_url,primary_image_url=excluded.primary_image_url,
                                 metadata_date=excluded.metadata_date,metadata_hash=excluded.metadata_hash,raw_json=excluded.raw_json,
                                 eligibility_code=excluded.eligibility_code,eligibility_explanation=excluded.eligibility_explanation,
                                 is_eligible=excluded.is_eligible,last_seen_at=excluded.last_seen_at,
                                 last_changed_at=excluded.last_changed_at,last_run_id=excluded.last_run_id,image_status=excluded.image_status,active=1""",
                            (
                                object_id, author["artist_id"], clean(record.get("title")), clean(record.get("artist")),
                                clean(record.get("date")), author["movement"], "Reference artwork", "Artwork",
                                clean(record.get("medium")), 1,
                                "Original artwork is public domain in Canada; ss.net.tw image is reference-only. Commercially open image asset still needs resolution.",
                                record.get("detail_url"), record.get("preview_image_url"), timestamp, metadata_hash,
                                _json(raw), "original_pd_ca_open_asset_unresolved",
                                "Author passed the Canada public-domain screen; this site's digital image has no recorded commercial-open license.",
                                 0, first_seen, timestamp, last_changed, run_id, "reference_only",
                            ),
                        )
                    stats["authors_completed"] += 1
                    stats["works"] += len(records)
                except Exception as exc:
                    stats["failed"] += 1
                    _failure(db, run_id, "works", str(source_row["artist_id"]), exc)
                db.conn.commit()
                if (stats["authors_completed"] + stats["failed"]) % 10 == 0:
                    print("[ssnet works] " + json.dumps(stats, ensure_ascii=False), flush=True)
        _finish(db, run_id, "completed" if not stats["failed"] else "completed_with_failures", stats)
        return stats
    except BaseException:
        _finish(db, run_id, "failed", stats)
        raise
    finally:
        db.close()


def run_auto(root: Path, settings: Settings, *, force: bool = False, max_authors: int | None = None, max_downloads: int | None = None) -> dict:
    authors = discover_authors(root, settings, force=force, max_authors=max_authors)
    enrichment = enrich_authors(root, settings, force=force, max_authors=max_authors)
    works = collect_selected_works(root, settings, force=force, max_authors=max_authors)
    assets = resolve_and_download(root, settings, max_items=max_downloads)
    exports = export_all(root / "data" / "ssnet_reference.sqlite3", root / "data" / "exports")
    return {"authors": authors, "enrichment": enrichment, "works": works, "open_assets": assets, "exports": exports}
