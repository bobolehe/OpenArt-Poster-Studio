from __future__ import annotations

import json
import sqlite3
from pathlib import Path


SCHEMA = """
PRAGMA journal_mode=WAL;
PRAGMA foreign_keys=ON;
CREATE TABLE IF NOT EXISTS runs (
  run_id TEXT PRIMARY KEY,
  mode TEXT NOT NULL,
  started_at TEXT NOT NULL,
  finished_at TEXT,
  status TEXT NOT NULL,
  effective_since TEXT,
  discovered_ids INTEGER NOT NULL DEFAULT 0,
  fetched INTEGER NOT NULL DEFAULT 0,
  changed INTEGER NOT NULL DEFAULT 0,
  eligible INTEGER NOT NULL DEFAULT 0,
  downloaded INTEGER NOT NULL DEFAULT 0,
  failures INTEGER NOT NULL DEFAULT 0,
  options_json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS state (
  key TEXT PRIMARY KEY,
  value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS objects (
  object_id INTEGER PRIMARY KEY,
  title TEXT,
  artist TEXT,
  object_date TEXT,
  department TEXT,
  classification TEXT,
  object_name TEXT,
  medium TEXT,
  public_domain INTEGER NOT NULL,
  rights_and_reproduction TEXT,
  object_url TEXT,
  primary_image_url TEXT,
  metadata_date TEXT,
  metadata_hash TEXT NOT NULL,
  raw_json TEXT NOT NULL,
  eligibility_code TEXT NOT NULL,
  eligibility_explanation TEXT NOT NULL,
  is_eligible INTEGER NOT NULL,
  first_seen_at TEXT NOT NULL,
  last_seen_at TEXT NOT NULL,
  last_changed_at TEXT NOT NULL,
  last_run_id TEXT NOT NULL,
  image_path TEXT,
  image_sha256 TEXT,
  image_width INTEGER,
  image_height INTEGER,
  image_status TEXT NOT NULL DEFAULT 'not_downloaded',
  duplicate_of_object_id INTEGER,
  manual_edge_review TEXT NOT NULL DEFAULT 'pending',
  manual_review_note TEXT,
  active INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS object_versions (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  object_id INTEGER NOT NULL,
  run_id TEXT NOT NULL,
  metadata_hash TEXT NOT NULL,
  captured_at TEXT NOT NULL,
  raw_json TEXT NOT NULL,
  UNIQUE(object_id,metadata_hash)
);
CREATE TABLE IF NOT EXISTS events (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  object_id INTEGER,
  run_id TEXT NOT NULL,
  event_type TEXT NOT NULL,
  old_value TEXT,
  new_value TEXT,
  created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS failures (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  object_id INTEGER,
  run_id TEXT NOT NULL,
  stage TEXT NOT NULL,
  error TEXT NOT NULL,
  created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS sync_queue (
  object_id INTEGER PRIMARY KEY,
  reason TEXT NOT NULL,
  priority INTEGER NOT NULL DEFAULT 100,
  status TEXT NOT NULL DEFAULT 'pending',
  attempts INTEGER NOT NULL DEFAULT 0,
  last_error TEXT,
  queued_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  completed_at TEXT
);
CREATE TABLE IF NOT EXISTS visual_analysis (
  object_id INTEGER PRIMARY KEY,
  orientation TEXT NOT NULL,
  aspect_ratio REAL NOT NULL,
  dominant_colors_json TEXT NOT NULL,
  color_names_json TEXT NOT NULL,
  brightness REAL NOT NULL,
  contrast REAL NOT NULL,
  subject_tags_json TEXT NOT NULL,
  style_tags_json TEXT NOT NULL,
  mood_tags_json TEXT NOT NULL,
  room_tags_json TEXT NOT NULL,
  user_tags_json TEXT NOT NULL DEFAULT '[]',
  source_fields_json TEXT NOT NULL,
  analyzed_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS title_drafts (
  object_id INTEGER PRIMARY KEY,
  title TEXT NOT NULL,
  keywords_json TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'draft',
  generated_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS amazon_search_cache (
  query TEXT PRIMARY KEY,
  source_url TEXT NOT NULL,
  titles_json TEXT NOT NULL,
  phrases_json TEXT NOT NULL,
  result_count INTEGER NOT NULL,
  status TEXT NOT NULL,
  error TEXT,
  collected_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS title_research (
  object_id INTEGER PRIMARY KEY,
  query TEXT NOT NULL,
  source_url TEXT NOT NULL,
  sample_count INTEGER NOT NULL,
  sample_titles_json TEXT NOT NULL,
  phrases_json TEXT NOT NULL,
  source_status TEXT NOT NULL,
  collected_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_objects_eligible ON objects(is_eligible,image_status);
CREATE INDEX IF NOT EXISTS idx_events_run ON events(run_id,event_type);
CREATE INDEX IF NOT EXISTS idx_queue_status ON sync_queue(status,priority,object_id);
"""


class Database:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(path, timeout=30)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SCHEMA)
        object_columns = {str(r[1]) for r in self.conn.execute("PRAGMA table_info(objects)")}
        if "duplicate_of_object_id" not in object_columns:
            self.conn.execute("ALTER TABLE objects ADD COLUMN duplicate_of_object_id INTEGER")
        queue_columns = {str(r[1]) for r in self.conn.execute("PRAGMA table_info(sync_queue)")}
        if "priority" not in queue_columns:
            self.conn.execute("ALTER TABLE sync_queue ADD COLUMN priority INTEGER NOT NULL DEFAULT 100")
        self.conn.execute("DROP INDEX IF EXISTS idx_queue_status")
        self.conn.execute("CREATE INDEX idx_queue_status ON sync_queue(status,priority,object_id)")
        self.conn.execute(
            "INSERT INTO state(key,value) VALUES('schema_version','3') "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value"
        )
        self.conn.commit()

    def close(self) -> None:
        self.conn.close()

    def begin_run(self, run_id: str, mode: str, started: str, since: str | None, options: dict) -> None:
        self.conn.execute(
            "INSERT INTO runs(run_id,mode,started_at,status,effective_since,options_json) VALUES(?,?,?,?,?,?)",
            (run_id, mode, started, "running", since, json.dumps(options, ensure_ascii=False)),
        )
        self.conn.commit()

    def finish_run(self, run_id: str, status: str, finished: str, stats: dict) -> None:
        fields = ["discovered_ids", "fetched", "changed", "eligible", "downloaded", "failures"]
        self.conn.execute(
            "UPDATE runs SET finished_at=?,status=?,discovered_ids=?,fetched=?,changed=?,eligible=?,downloaded=?,failures=? WHERE run_id=?",
            (finished, status, *(int(stats.get(x, 0)) for x in fields), run_id),
        )
        self.conn.commit()

    def state(self, key: str) -> str | None:
        row = self.conn.execute("SELECT value FROM state WHERE key=?", (key,)).fetchone()
        return row[0] if row else None

    def set_state(self, key: str, value: str) -> None:
        self.conn.execute(
            "INSERT INTO state(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, value),
        )
        self.conn.commit()

    def object(self, object_id: int):
        return self.conn.execute("SELECT * FROM objects WHERE object_id=?", (object_id,)).fetchone()

    def save_record(self, row: dict, raw_json: str, run_id: str, now: str, commit: bool = True) -> tuple[bool, str | None]:
        previous = self.object(row["object_id"])
        changed = previous is None or previous["metadata_hash"] != row["metadata_hash"]
        old_eligibility = previous["eligibility_code"] if previous else None
        if changed:
            self.conn.execute(
                "INSERT OR IGNORE INTO object_versions(object_id,run_id,metadata_hash,captured_at,raw_json) VALUES(?,?,?,?,?)",
                (row["object_id"], run_id, row["metadata_hash"], now, raw_json),
            )
        values = {
            **row,
            "raw_json": raw_json,
            "first_seen_at": previous["first_seen_at"] if previous else now,
            "last_seen_at": now,
            "last_changed_at": now if changed else previous["last_changed_at"],
            "last_run_id": run_id,
            "image_path": previous["image_path"] if previous else None,
            "image_sha256": previous["image_sha256"] if previous else None,
            "image_width": previous["image_width"] if previous else None,
            "image_height": previous["image_height"] if previous else None,
            "image_status": previous["image_status"] if previous else "not_downloaded",
            "duplicate_of_object_id": previous["duplicate_of_object_id"] if previous else None,
            "manual_edge_review": previous["manual_edge_review"] if previous else "pending",
            "manual_review_note": previous["manual_review_note"] if previous else None,
            "active": 1,
        }
        if previous and previous["primary_image_url"] != row["primary_image_url"]:
            values["image_status"] = "remote_image_changed"
            values["duplicate_of_object_id"] = None
            if previous["manual_edge_review"] != "rejected":
                values["manual_edge_review"] = "pending"
        if previous and previous["is_eligible"] and not row["is_eligible"]:
            values["image_status"] = "quarantined_rights_or_type_change"
        columns = list(values)
        placeholders = ",".join("?" for _ in columns)
        updates = ",".join(f"{x}=excluded.{x}" for x in columns if x != "object_id")
        self.conn.execute(
            f"INSERT INTO objects({','.join(columns)}) VALUES({placeholders}) ON CONFLICT(object_id) DO UPDATE SET {updates}",
            [values[x] for x in columns],
        )
        if previous is None:
            self.event(row["object_id"], run_id, "object_discovered", None, row["eligibility_code"], now)
        elif changed:
            self.event(row["object_id"], run_id, "metadata_changed", previous["metadata_hash"], row["metadata_hash"], now)
        if previous and old_eligibility != row["eligibility_code"]:
            self.event(row["object_id"], run_id, "eligibility_changed", old_eligibility, row["eligibility_code"], now)
        if commit:
            self.conn.commit()
        return changed, old_eligibility

    def save_image(
        self,
        object_id: int,
        path: str,
        sha: str,
        width: int,
        height: int,
        status: str,
        run_id: str = "image-download",
        now: str = "",
    ) -> tuple[str, int | None]:
        previous = self.object(object_id)
        duplicate = self.conn.execute(
            """SELECT object_id,image_path FROM objects
               WHERE object_id<>? AND image_sha256=? AND image_path IS NOT NULL
               ORDER BY object_id LIMIT 1""",
            (object_id, sha),
        ).fetchone()
        final_path = str(duplicate["image_path"]) if duplicate else path
        duplicate_of = int(duplicate["object_id"]) if duplicate else None
        self.conn.execute(
            "UPDATE objects SET image_path=?,image_sha256=?,image_width=?,image_height=?,image_status=?,duplicate_of_object_id=?,manual_edge_review='pending' WHERE object_id=?",
            (final_path, sha, width, height, status, duplicate_of, object_id),
        )
        if previous and previous["image_sha256"] and previous["image_sha256"] != sha:
            self.event(object_id, run_id, "image_content_changed", previous["image_sha256"], sha, now)
        if duplicate:
            self.event(object_id, run_id, "exact_image_duplicate", None, str(duplicate_of), now)
        self.conn.commit()
        return final_path, duplicate_of

    def event(self, object_id: int | None, run_id: str, kind: str, old: str | None, new: str | None, now: str) -> None:
        self.conn.execute(
            "INSERT INTO events(object_id,run_id,event_type,old_value,new_value,created_at) VALUES(?,?,?,?,?,?)",
            (object_id, run_id, kind, old, new, now),
        )

    def failure(self, object_id: int | None, run_id: str, stage: str, error: str, now: str, commit: bool = True) -> None:
        self.conn.execute(
            "INSERT INTO failures(object_id,run_id,stage,error,created_at) VALUES(?,?,?,?,?)",
            (object_id, run_id, stage, error[:2000], now),
        )
        if commit:
            self.conn.commit()

    def review(self, object_id: int, decision: str, note: str | None, now: str) -> None:
        if decision not in {"pending", "approved", "rejected"}:
            raise ValueError(f"invalid review decision: {decision}")
        row = self.object(object_id)
        if row is None:
            raise ValueError(f"unknown object ID: {object_id}")
        self.conn.execute(
            "UPDATE objects SET manual_edge_review=?,manual_review_note=? WHERE object_id=?",
            (decision, note, object_id),
        )
        self.event(object_id, "manual-review", "edge_review", row["manual_edge_review"], decision, now)
        self.conn.commit()

    def mark_unseen_inactive(self, run_id: str, now: str) -> int:
        rows = self.conn.execute(
            "SELECT object_id FROM objects WHERE active=1 AND last_run_id<>?", (run_id,)
        ).fetchall()
        for row in rows:
            self.event(row["object_id"], run_id, "object_missing_from_full_scan", "active", "inactive", now)
        self.conn.execute(
            "UPDATE objects SET active=0 WHERE active=1 AND last_run_id<>?", (run_id,)
        )
        self.conn.commit()
        return len(rows)

    def interrupt_running_runs(self, now: str) -> int:
        cur = self.conn.execute(
            "UPDATE runs SET status='interrupted',finished_at=? WHERE status='running'",
            (now,),
        )
        self.conn.commit()
        return cur.rowcount

    def enqueue(self, object_ids: list[int], reason: str, now: str, reset: bool = False) -> int:
        before = self.conn.total_changes
        if reset:
            self.conn.executemany(
                """INSERT INTO sync_queue(object_id,reason,status,attempts,queued_at,updated_at)
                   VALUES(?,?,'pending',0,?,?)
                   ON CONFLICT(object_id) DO UPDATE SET
                     reason=excluded.reason,status='pending',attempts=0,last_error=NULL,
                     queued_at=excluded.queued_at,updated_at=excluded.updated_at,completed_at=NULL""",
                ((int(x), reason, now, now) for x in object_ids),
            )
        else:
            self.conn.executemany(
                """INSERT OR IGNORE INTO sync_queue(object_id,reason,status,attempts,queued_at,updated_at)
                   VALUES(?,?,'pending',0,?,?)""",
                ((int(x), reason, now, now) for x in object_ids),
            )
        self.conn.commit()
        return self.conn.total_changes - before

    def retry_failed_queue(self, now: str, max_attempts: int) -> int:
        self.conn.execute(
            "UPDATE sync_queue SET status='dead',updated_at=? WHERE status='failed' AND attempts>=?",
            (now, max_attempts),
        )
        cur = self.conn.execute(
            "UPDATE sync_queue SET status='pending',updated_at=? WHERE status='failed' AND attempts<?",
            (now, max_attempts),
        )
        self.conn.commit()
        return cur.rowcount

    def next_queue_batch(self, limit: int) -> list[int]:
        self.conn.execute(
            """UPDATE sync_queue SET status='completed',last_error='manual_rejected_skip',
               updated_at=CURRENT_TIMESTAMP,completed_at=CURRENT_TIMESTAMP
               WHERE status='pending' AND object_id IN
               (SELECT object_id FROM objects WHERE manual_edge_review='rejected')"""
        )
        self.conn.commit()
        return [
            int(r[0])
            for r in self.conn.execute(
                "SELECT object_id FROM sync_queue WHERE status='pending' ORDER BY priority,object_id LIMIT ?",
                (limit,),
            )
        ]

    def prioritize(self, object_ids: list[int], priority: int, now: str) -> int:
        before = self.conn.total_changes
        self.conn.executemany(
            "UPDATE sync_queue SET priority=MIN(priority,?),updated_at=? WHERE object_id=?",
            ((priority, now, int(x)) for x in object_ids),
        )
        self.conn.commit()
        return self.conn.total_changes - before

    def reset_pending_priority(self, now: str) -> None:
        self.conn.execute(
            "UPDATE sync_queue SET priority=100,updated_at=? WHERE status='pending'", (now,)
        )
        self.conn.commit()

    def queue_completed(self, object_id: int, now: str) -> None:
        self.conn.execute(
            "UPDATE sync_queue SET status='completed',last_error=NULL,updated_at=?,completed_at=? WHERE object_id=?",
            (now, now, object_id),
        )
        self.conn.commit()

    def queue_failed(self, object_id: int, error: str, now: str, max_attempts: int) -> None:
        row = self.conn.execute(
            "SELECT attempts FROM sync_queue WHERE object_id=?", (object_id,)
        ).fetchone()
        attempts = (int(row[0]) if row else 0) + 1
        status = "dead" if attempts >= max_attempts else "failed"
        self.conn.execute(
            "UPDATE sync_queue SET status=?,attempts=?,last_error=?,updated_at=? WHERE object_id=?",
            (status, attempts, error[:2000], now, object_id),
        )
        self.conn.commit()

    def queue_counts(self) -> dict[str, int]:
        result = {"pending": 0, "completed": 0, "failed": 0, "dead": 0}
        for status, count in self.conn.execute(
            "SELECT status,COUNT(*) FROM sync_queue GROUP BY status"
        ):
            result[str(status)] = int(count)
        result["total"] = sum(result.values())
        return result

    def deactivate_ids(self, object_ids: set[int], run_id: str, now: str) -> int:
        for object_id in object_ids:
            self.event(object_id, run_id, "object_missing_from_id_reconcile", "active", "inactive", now)
        if object_ids:
            self.conn.executemany(
                "UPDATE objects SET active=0 WHERE object_id=?", ((x,) for x in object_ids)
            )
        self.conn.commit()
        return len(object_ids)
