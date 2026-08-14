from __future__ import annotations

import sqlite3
from pathlib import Path


SCHEMA = """
PRAGMA journal_mode=WAL;
CREATE TABLE IF NOT EXISTS authors (
  artist_id TEXT PRIMARY KEY, name_zh TEXT, name_en TEXT, display_name TEXT,
  movement TEXT, artist_url TEXT NOT NULL, work_count INTEGER NOT NULL DEFAULT 0,
  page_count INTEGER NOT NULL DEFAULT 0, first_work_id TEXT, first_work_url TEXT,
  birth_year INTEGER, death_year INTEGER, description TEXT,
  external_id TEXT, external_url TEXT, external_source TEXT,
  match_confidence REAL, enrichment_status TEXT NOT NULL DEFAULT 'pending',
  enrichment_error TEXT, copyright_status_ca TEXT NOT NULL DEFAULT 'review',
  copyright_expiry_year_ca INTEGER, selection_reason TEXT,
  selected INTEGER NOT NULL DEFAULT 0, evidence_json TEXT NOT NULL DEFAULT '{}',
  discovered_at TEXT NOT NULL, enriched_at TEXT, last_seen_at TEXT NOT NULL,
  active INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS objects (
  object_id TEXT PRIMARY KEY, artist_id TEXT NOT NULL, title TEXT, artist TEXT,
  object_date TEXT, department TEXT, classification TEXT, object_name TEXT,
  medium TEXT, public_domain INTEGER NOT NULL DEFAULT 0,
  rights_and_reproduction TEXT, object_url TEXT, primary_image_url TEXT,
  metadata_date TEXT, metadata_hash TEXT, raw_json TEXT,
  eligibility_code TEXT, eligibility_explanation TEXT,
  is_eligible INTEGER NOT NULL DEFAULT 0, first_seen_at TEXT,
  last_seen_at TEXT, last_changed_at TEXT, last_run_id TEXT,
  image_path TEXT, image_sha256 TEXT, image_width INTEGER, image_height INTEGER,
  image_status TEXT NOT NULL DEFAULT 'reference_only', duplicate_of_object_id TEXT,
  manual_edge_review TEXT NOT NULL DEFAULT 'pending', manual_review_note TEXT,
  active INTEGER NOT NULL DEFAULT 1,
  FOREIGN KEY(artist_id) REFERENCES authors(artist_id)
);
CREATE TABLE IF NOT EXISTS state (key TEXT PRIMARY KEY,value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS runs (
  run_id TEXT PRIMARY KEY,mode TEXT NOT NULL,started_at TEXT NOT NULL,
  finished_at TEXT,status TEXT,stats_json TEXT NOT NULL DEFAULT '{}'
);
CREATE TABLE IF NOT EXISTS failures (
  id INTEGER PRIMARY KEY AUTOINCREMENT,run_id TEXT,stage TEXT,record_id TEXT,
  error TEXT NOT NULL,created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS asset_matches (
  object_id TEXT PRIMARY KEY, open_source_id TEXT NOT NULL,
  open_object_id TEXT NOT NULL, open_object_url TEXT NOT NULL,
  open_image_url TEXT NOT NULL, rights_statement TEXT,
  match_score REAL NOT NULL, match_reasons_json TEXT NOT NULL,
  evidence_json TEXT NOT NULL, status TEXT NOT NULL,
  matched_at TEXT NOT NULL, downloaded_at TEXT,
  FOREIGN KEY(object_id) REFERENCES objects(object_id)
);
CREATE INDEX IF NOT EXISTS idx_authors_selection ON authors(active,selected,copyright_status_ca);
CREATE INDEX IF NOT EXISTS idx_objects_artist ON objects(artist_id,active);
CREATE INDEX IF NOT EXISTS idx_asset_matches_source ON asset_matches(open_source_id,status);
"""


class Database:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self.conn = sqlite3.connect(path, timeout=60, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SCHEMA)
        self.conn.commit()

    def close(self):
        self.conn.close()
