from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from PIL import Image


SOURCES = {
    "nga": ("sources/nga", "data/nga_open_access.sqlite3"),
    "loc": ("sources/loc", "data/loc_free_to_use.sqlite3"),
    "landsat": ("sources/landsat", "data/landsat_earth_as_art.sqlite3"),
}


def _sha(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while block := handle.read(1024 * 1024):
            digest.update(block)
    return digest.hexdigest()


def validate_new_sources(root: Path) -> dict:
    report = {
        "verified_at": datetime.now(timezone.utc).isoformat(),
        "sources": {},
        "evidence": {
            "nga": "https://www.nga.gov/artworks/free-images-and-open-access",
            "loc": "https://data.labs.loc.gov/free-to-use/",
            "landsat": "https://www.usgs.gov/faqs/are-there-any-restrictions-use-or-redistribution-landsat-data",
        },
    }
    for source_id, (engine, database) in SOURCES.items():
        source_root = root / engine
        conn = sqlite3.connect(source_root / database)
        conn.row_factory = sqlite3.Row
        missing = bad_hash = bad_dimensions = 0
        for row in conn.execute("SELECT image_path,image_sha256,image_width,image_height FROM objects WHERE active=1 AND image_path IS NOT NULL"):
            path = source_root / row["image_path"]
            if not path.is_file():
                missing += 1
                continue
            if _sha(path) != row["image_sha256"]:
                bad_hash += 1
            with Image.open(path) as image:
                if image.size != (row["image_width"], row["image_height"]):
                    bad_dimensions += 1
        one = lambda sql: conn.execute(sql).fetchone()[0]
        report["sources"][source_id] = {
            "objects": one("SELECT COUNT(*) FROM objects WHERE active=1"),
            "eligible": one("SELECT COUNT(*) FROM objects WHERE active=1 AND is_eligible=1"),
            "downloaded_images": one("SELECT COUNT(*) FROM objects WHERE active=1 AND image_path IS NOT NULL"),
            "resolution_passed": one("SELECT COUNT(*) FROM objects WHERE active=1 AND image_status='downloaded_resolution_passed'"),
            "low_resolution": one("SELECT COUNT(*) FROM objects WHERE active=1 AND image_status='downloaded_low_resolution'"),
            "pending_queue": one("SELECT COUNT(*) FROM sync_queue WHERE status='pending'"),
            "current_failures": one("SELECT COUNT(*) FROM failures"),
            "missing_files": missing,
            "hash_mismatches": bad_hash,
            "dimension_mismatches": bad_dimensions,
            "database_integrity": conn.execute("PRAGMA integrity_check").fetchone()[0],
        }
        conn.close()
    hub = sqlite3.connect(root / "data/poster_hub.sqlite3")
    report["central"] = {
        "objects": hub.execute("SELECT COUNT(*) FROM catalog WHERE active=1").fetchone()[0],
        "eligible": hub.execute("SELECT COUNT(*) FROM catalog WHERE active=1 AND is_eligible=1").fetchone()[0],
        "images": hub.execute("SELECT COUNT(*) FROM catalog WHERE active=1 AND image_path IS NOT NULL").fetchone()[0],
        "new_source_analyses": hub.execute("""SELECT COUNT(*) FROM visual_analysis v JOIN catalog c USING(uid)
                                                 WHERE c.source_id IN ('nga','loc','landsat')""").fetchone()[0],
        "new_source_title_drafts": hub.execute("""SELECT COUNT(*) FROM title_drafts t JOIN catalog c USING(uid)
                                                    WHERE c.source_id IN ('nga','loc','landsat')""").fetchone()[0],
        "database_integrity": hub.execute("PRAGMA integrity_check").fetchone()[0],
    }
    hub.close()
    destination = root / "data/new-sources-validation-report.json"
    destination.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return report
