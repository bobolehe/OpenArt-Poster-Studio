from __future__ import annotations

import json
import sqlite3
from pathlib import Path


SCHEMA = """
PRAGMA journal_mode=WAL;
PRAGMA foreign_keys=ON;
CREATE TABLE IF NOT EXISTS sources (
  source_id TEXT PRIMARY KEY, label TEXT NOT NULL, color TEXT NOT NULL,
  engine_path TEXT NOT NULL, db_path TEXT NOT NULL, enabled INTEGER NOT NULL,
  last_catalog_sync TEXT, object_count INTEGER NOT NULL DEFAULT 0,
  eligible_count INTEGER NOT NULL DEFAULT 0, image_count INTEGER NOT NULL DEFAULT 0,
  pending_review_count INTEGER NOT NULL DEFAULT 0, approved_count INTEGER NOT NULL DEFAULT 0,
  author_count INTEGER NOT NULL DEFAULT 0, selected_author_count INTEGER NOT NULL DEFAULT 0,
  review_author_count INTEGER NOT NULL DEFAULT 0, protected_author_count INTEGER NOT NULL DEFAULT 0,
  last_error TEXT
);
CREATE TABLE IF NOT EXISTS source_authors (
  source_id TEXT NOT NULL, artist_id TEXT NOT NULL, name_zh TEXT, name_en TEXT,
  display_name TEXT, movement TEXT, artist_url TEXT, work_count INTEGER NOT NULL DEFAULT 0,
  page_count INTEGER NOT NULL DEFAULT 0, birth_year INTEGER, death_year INTEGER,
  description TEXT, external_url TEXT, external_source TEXT, match_confidence REAL,
  enrichment_status TEXT, copyright_status_ca TEXT, copyright_expiry_year_ca INTEGER,
  selection_reason TEXT, selected INTEGER NOT NULL DEFAULT 0,
  evidence_json TEXT NOT NULL DEFAULT '{}', active INTEGER NOT NULL DEFAULT 1,
  imported_at TEXT NOT NULL, PRIMARY KEY(source_id,artist_id)
);
CREATE TABLE IF NOT EXISTS catalog (
  uid TEXT PRIMARY KEY, source_id TEXT NOT NULL, object_id TEXT NOT NULL,
  title TEXT, artist TEXT, object_date TEXT, department TEXT, classification TEXT,
  object_name TEXT, medium TEXT, public_domain INTEGER NOT NULL DEFAULT 0,
  rights_and_reproduction TEXT, object_url TEXT, primary_image_url TEXT,
  metadata_date TEXT, metadata_hash TEXT, eligibility_code TEXT,
  eligibility_explanation TEXT, is_eligible INTEGER NOT NULL DEFAULT 0,
  source_image_path TEXT, image_path TEXT, image_sha256 TEXT,
  image_width INTEGER, image_height INTEGER, image_status TEXT,
  manual_edge_review TEXT NOT NULL DEFAULT 'pending', manual_review_note TEXT,
  active INTEGER NOT NULL DEFAULT 1, source_last_changed_at TEXT,
  tags_json TEXT NOT NULL DEFAULT '[]', exact_duplicate_of_uid TEXT,
  near_duplicate_of_uid TEXT, imported_at TEXT NOT NULL,
  UNIQUE(source_id,object_id)
);
CREATE TABLE IF NOT EXISTS image_signatures (
  uid TEXT PRIMARY KEY, dhash TEXT NOT NULL, aspect_ratio REAL NOT NULL,
  file_size INTEGER NOT NULL, file_mtime_ns INTEGER NOT NULL, calculated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS visual_analysis (
  uid TEXT PRIMARY KEY, orientation TEXT NOT NULL, aspect_ratio REAL NOT NULL,
  dominant_colors_json TEXT NOT NULL, color_names_json TEXT NOT NULL,
  brightness REAL NOT NULL, contrast REAL NOT NULL, subject_tags_json TEXT NOT NULL,
  style_tags_json TEXT NOT NULL, mood_tags_json TEXT NOT NULL, room_tags_json TEXT NOT NULL,
  user_tags_json TEXT NOT NULL DEFAULT '[]', source_fields_json TEXT NOT NULL,
  analyzed_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS title_drafts (
  uid TEXT PRIMARY KEY, title TEXT NOT NULL, keywords_json TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'draft', generated_at TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS amazon_search_cache (
  query TEXT PRIMARY KEY, source_url TEXT NOT NULL, titles_json TEXT NOT NULL,
  phrases_json TEXT NOT NULL, result_count INTEGER NOT NULL, status TEXT NOT NULL,
  error TEXT, collected_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS title_research (
  uid TEXT PRIMARY KEY, query TEXT NOT NULL, source_url TEXT NOT NULL,
  sample_count INTEGER NOT NULL, sample_titles_json TEXT NOT NULL,
  phrases_json TEXT NOT NULL, source_status TEXT NOT NULL, collected_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS events (
  id INTEGER PRIMARY KEY AUTOINCREMENT, uid TEXT, source_id TEXT,
  event_type TEXT NOT NULL, old_value TEXT, new_value TEXT, created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_catalog_filters ON catalog(active,source_id,is_eligible,image_status,manual_edge_review);
CREATE INDEX IF NOT EXISTS idx_catalog_sha ON catalog(image_sha256);
CREATE INDEX IF NOT EXISTS idx_catalog_duplicate ON catalog(exact_duplicate_of_uid,near_duplicate_of_uid);
CREATE INDEX IF NOT EXISTS idx_catalog_title ON catalog(title);
CREATE INDEX IF NOT EXISTS idx_source_authors_filter ON source_authors(source_id,active,selected,copyright_status_ca);
"""


class Database:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self.conn = sqlite3.connect(path, timeout=60, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SCHEMA)
        source_columns = {str(row[1]) for row in self.conn.execute("PRAGMA table_info(sources)")}
        for name in ["author_count", "selected_author_count", "review_author_count", "protected_author_count"]:
            if name not in source_columns:
                self.conn.execute(f"ALTER TABLE sources ADD COLUMN {name} INTEGER NOT NULL DEFAULT 0")
        self.conn.commit()

    def close(self) -> None:
        self.conn.close()

    def event(
        self, event_type: str, created_at: str, *, uid: str | None = None,
        source_id: str | None = None, old: str | None = None, new: str | None = None,
    ) -> None:
        self.conn.execute(
            "INSERT INTO events(uid,source_id,event_type,old_value,new_value,created_at) VALUES(?,?,?,?,?,?)",
            (uid, source_id, event_type, old, new, created_at),
        )

    def catalog_item(self, uid: str):
        return self.conn.execute("SELECT * FROM catalog WHERE uid=?", (uid,)).fetchone()

    def review(self, uid: str, decision: str, note: str | None, now: str) -> sqlite3.Row:
        if decision not in {"pending", "approved", "rejected"}:
            raise ValueError(f"invalid review decision: {decision}")
        row = self.catalog_item(uid)
        if row is None:
            raise ValueError(f"unknown catalog UID: {uid}")
        self.conn.execute(
            "UPDATE catalog SET manual_edge_review=?,manual_review_note=? WHERE uid=?",
            (decision, note, uid),
        )
        self.event("manual_edge_review", now, uid=uid, source_id=row["source_id"], old=row["manual_edge_review"], new=decision)
        self.conn.commit()
        return row

    def source_rows(self) -> list[sqlite3.Row]:
        return self.conn.execute("SELECT * FROM sources ORDER BY source_id").fetchall()

    def summary(self) -> dict:
        q = self.conn.execute
        return {
            "objects": q("SELECT COUNT(*) FROM catalog WHERE active=1").fetchone()[0],
            "eligible": q("SELECT COUNT(*) FROM catalog WHERE active=1 AND is_eligible=1").fetchone()[0],
            "images": q("SELECT COUNT(*) FROM catalog WHERE active=1 AND image_path IS NOT NULL").fetchone()[0],
            "pending_review": q("SELECT COUNT(*) FROM catalog WHERE active=1 AND image_status='downloaded_resolution_passed' AND manual_edge_review='pending' AND exact_duplicate_of_uid IS NULL").fetchone()[0],
            "approved": q("SELECT COUNT(*) FROM catalog WHERE active=1 AND manual_edge_review='approved'").fetchone()[0],
            "rejected": q("SELECT COUNT(*) FROM catalog WHERE active=1 AND manual_edge_review='rejected'").fetchone()[0],
            "title_drafts": q("SELECT COUNT(*) FROM title_drafts").fetchone()[0],
            "exact_duplicates": q("SELECT COUNT(*) FROM catalog WHERE active=1 AND exact_duplicate_of_uid IS NOT NULL").fetchone()[0],
            "near_duplicates": q("SELECT COUNT(*) FROM catalog WHERE active=1 AND near_duplicate_of_uid IS NOT NULL").fetchone()[0],
            "amazon_queries": q("SELECT COUNT(*) FROM amazon_search_cache WHERE status='ok'").fetchone()[0],
            "amazon_samples": q("SELECT COALESCE(SUM(result_count),0) FROM amazon_search_cache WHERE status='ok'").fetchone()[0],
            "authors": q("SELECT COUNT(*) FROM source_authors WHERE active=1").fetchone()[0],
            "selected_authors": q("SELECT COUNT(*) FROM source_authors WHERE active=1 AND selected=1").fetchone()[0],
            "protected_authors": q("SELECT COUNT(*) FROM source_authors WHERE active=1 AND copyright_status_ca='protected'").fetchone()[0],
            "review_authors": q("SELECT COUNT(*) FROM source_authors WHERE active=1 AND copyright_status_ca='review'").fetchone()[0],
        }


def json_list(value: str | None) -> list:
    try:
        parsed = json.loads(value or "[]")
        return parsed if isinstance(parsed, list) else []
    except json.JSONDecodeError:
        return []
