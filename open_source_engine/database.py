from __future__ import annotations

import json
import sqlite3
from pathlib import Path


SCHEMA = """
PRAGMA journal_mode=WAL;
CREATE TABLE IF NOT EXISTS runs (
  run_id TEXT PRIMARY KEY, mode TEXT NOT NULL, started_at TEXT NOT NULL,
  finished_at TEXT, status TEXT NOT NULL, discovered_ids INTEGER NOT NULL DEFAULT 0,
  fetched INTEGER NOT NULL DEFAULT 0, changed INTEGER NOT NULL DEFAULT 0,
  eligible INTEGER NOT NULL DEFAULT 0, downloaded INTEGER NOT NULL DEFAULT 0,
  failures INTEGER NOT NULL DEFAULT 0, options_json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS state (key TEXT PRIMARY KEY,value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS objects (
  object_id TEXT PRIMARY KEY,title TEXT,artist TEXT,object_date TEXT,department TEXT,
  classification TEXT,object_name TEXT,medium TEXT,public_domain INTEGER NOT NULL,
  rights_and_reproduction TEXT,object_url TEXT,primary_image_url TEXT,image_recipe TEXT,metadata_date TEXT,
  metadata_hash TEXT NOT NULL,raw_json TEXT NOT NULL,eligibility_code TEXT NOT NULL,
  eligibility_explanation TEXT NOT NULL,is_eligible INTEGER NOT NULL,
  first_seen_at TEXT NOT NULL,last_seen_at TEXT NOT NULL,last_changed_at TEXT NOT NULL,
  last_run_id TEXT NOT NULL,image_path TEXT,image_sha256 TEXT,image_width INTEGER,
  image_height INTEGER,image_status TEXT NOT NULL DEFAULT 'not_downloaded',
  duplicate_of_object_id TEXT,manual_edge_review TEXT NOT NULL DEFAULT 'pending',
  manual_review_note TEXT,active INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS object_versions (
  id INTEGER PRIMARY KEY AUTOINCREMENT,object_id TEXT NOT NULL,run_id TEXT NOT NULL,
  metadata_hash TEXT NOT NULL,captured_at TEXT NOT NULL,raw_json TEXT NOT NULL,
  UNIQUE(object_id,metadata_hash)
);
CREATE TABLE IF NOT EXISTS events (
  id INTEGER PRIMARY KEY AUTOINCREMENT,object_id TEXT,run_id TEXT NOT NULL,
  event_type TEXT NOT NULL,old_value TEXT,new_value TEXT,created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS failures (
  id INTEGER PRIMARY KEY AUTOINCREMENT,object_id TEXT,run_id TEXT NOT NULL,
  stage TEXT NOT NULL,error TEXT NOT NULL,created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS sync_queue (
  object_id TEXT PRIMARY KEY,reason TEXT NOT NULL,priority INTEGER NOT NULL DEFAULT 100,
  status TEXT NOT NULL DEFAULT 'pending',attempts INTEGER NOT NULL DEFAULT 0,
  last_error TEXT,queued_at TEXT NOT NULL,updated_at TEXT NOT NULL,completed_at TEXT
);
CREATE TABLE IF NOT EXISTS image_derivations (
  object_id TEXT PRIMARY KEY,recipe TEXT NOT NULL,source_url TEXT NOT NULL,
  source_sha256 TEXT NOT NULL,source_width INTEGER NOT NULL,source_height INTEGER NOT NULL,
  crop_left INTEGER NOT NULL,crop_top INTEGER NOT NULL,crop_right INTEGER NOT NULL,crop_bottom INTEGER NOT NULL,
  output_path TEXT NOT NULL,output_sha256 TEXT NOT NULL,details_json TEXT NOT NULL,created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_objects_eligible ON objects(active,is_eligible,image_status);
CREATE INDEX IF NOT EXISTS idx_queue_status ON sync_queue(status,priority,object_id);
"""


class Database:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(path, timeout=60)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SCHEMA)
        columns = {str(row[1]) for row in self.conn.execute("PRAGMA table_info(objects)")}
        if "image_recipe" not in columns:
            self.conn.execute("ALTER TABLE objects ADD COLUMN image_recipe TEXT")
        # Existing NGA/LOC downloads are official originals.  Assigning the
        # explicit recipe here avoids an unnecessary refresh on first upgrade.
        self.conn.execute("UPDATE objects SET image_recipe='official_original_v1' WHERE image_recipe IS NULL")
        self.conn.commit()

    def close(self) -> None:
        self.conn.close()

    def object(self, object_id: object):
        return self.conn.execute("SELECT * FROM objects WHERE object_id=?", (str(object_id),)).fetchone()

    def begin_run(self, run_id: str, mode: str, now: str, options: dict) -> None:
        self.conn.execute("UPDATE runs SET status='interrupted',finished_at=? WHERE status='running'", (now,))
        self.conn.execute(
            "INSERT INTO runs(run_id,mode,started_at,status,options_json) VALUES(?,?,?,'running',?)",
            (run_id, mode, now, json.dumps(options, ensure_ascii=False)),
        )
        self.conn.commit()

    def finish_run(self, run_id: str, status: str, now: str, stats: dict) -> None:
        self.conn.execute(
            """UPDATE runs SET finished_at=?,status=?,discovered_ids=?,fetched=?,changed=?,
               eligible=?,downloaded=?,failures=? WHERE run_id=?""",
            (now, status, *(int(stats.get(k, 0)) for k in ["discovered_ids", "fetched", "changed", "eligible", "downloaded", "failures"]), run_id),
        )
        self.conn.commit()

    def save_record(self, row: dict, raw_json: str, run_id: str, now: str, *, commit: bool = True) -> tuple[bool, bool]:
        row = {**row, "image_recipe": row.get("image_recipe") or "official_original_v1"}
        object_id = str(row["object_id"])
        previous = self.object(object_id)
        changed = previous is None or previous["metadata_hash"] != row["metadata_hash"]
        remote_changed = bool(previous and (
            previous["primary_image_url"] != row["primary_image_url"]
            or previous["image_recipe"] != row["image_recipe"]
        ))
        if changed:
            self.conn.execute(
                "INSERT OR IGNORE INTO object_versions(object_id,run_id,metadata_hash,captured_at,raw_json) VALUES(?,?,?,?,?)",
                (object_id, run_id, row["metadata_hash"], now, raw_json),
            )
        values = {
            **row, "object_id": object_id, "raw_json": raw_json,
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
        if remote_changed:
            values.update(image_path=None, image_sha256=None, image_width=None, image_height=None,
                          image_status="remote_image_changed", duplicate_of_object_id=None)
            # A manual exclusion is a durable acquisition decision. Metadata or
            # image URL changes must not silently put it back into the queue.
            if not previous or previous["manual_edge_review"] != "rejected":
                values["manual_edge_review"] = "pending"
        if previous and previous["is_eligible"] and not row["is_eligible"]:
            values["image_status"] = "quarantined_rights_or_type_change"
        names = list(values)
        self.conn.execute(
            f"INSERT INTO objects({','.join(names)}) VALUES({','.join('?' for _ in names)}) "
            f"ON CONFLICT(object_id) DO UPDATE SET {','.join(f'{n}=excluded.{n}' for n in names if n != 'object_id')}",
            [values[n] for n in names],
        )
        if previous is None:
            self.event(object_id, run_id, "object_discovered", None, row["eligibility_code"], now)
        elif changed:
            self.event(object_id, run_id, "metadata_changed", previous["metadata_hash"], row["metadata_hash"], now)
        self.conn.execute("DELETE FROM failures WHERE object_id=? AND stage='metadata'", (object_id,))
        if commit:
            self.conn.commit()
        return changed, remote_changed

    def event(self, object_id: str | None, run_id: str, kind: str, old: str | None, new: str | None, now: str) -> None:
        self.conn.execute(
            "INSERT INTO events(object_id,run_id,event_type,old_value,new_value,created_at) VALUES(?,?,?,?,?,?)",
            (object_id, run_id, kind, old, new, now),
        )

    def enqueue(self, object_id: object, reason: str, now: str, reset: bool = False, *, commit: bool = True) -> None:
        if reset:
            self.conn.execute(
                """INSERT INTO sync_queue(object_id,reason,status,attempts,queued_at,updated_at)
                   VALUES(?,?,'pending',0,?,?) ON CONFLICT(object_id) DO UPDATE SET
                   reason=excluded.reason,status='pending',attempts=0,last_error=NULL,
                   queued_at=excluded.queued_at,updated_at=excluded.updated_at,completed_at=NULL""",
                (str(object_id), reason, now, now),
            )
        else:
            self.conn.execute(
                """INSERT OR IGNORE INTO sync_queue(object_id,reason,status,attempts,queued_at,updated_at)
                   VALUES(?,?,'pending',0,?,?)""",
                (str(object_id), reason, now, now),
            )
        if commit:
            self.conn.commit()

    def next_pending(self, limit: int) -> list[str]:
        return [str(r[0]) for r in self.conn.execute(
            "SELECT object_id FROM sync_queue WHERE status='pending' ORDER BY priority,object_id LIMIT ?", (limit,)
        )]

    def queue_completed(self, object_id: str, now: str) -> None:
        self.conn.execute(
            "UPDATE sync_queue SET status='completed',last_error=NULL,updated_at=?,completed_at=? WHERE object_id=?",
            (now, now, object_id),
        )
        self.conn.commit()

    def queue_failed(self, object_id: str, error: str, now: str, max_attempts: int) -> None:
        row = self.conn.execute("SELECT attempts FROM sync_queue WHERE object_id=?", (object_id,)).fetchone()
        attempts = int(row[0] if row else 0) + 1
        status = "dead" if attempts >= max_attempts else "failed"
        self.conn.execute(
            "UPDATE sync_queue SET status=?,attempts=?,last_error=?,updated_at=? WHERE object_id=?",
            (status, attempts, error[:2000], now, object_id),
        )
        self.conn.commit()

    def retry_failed(self, now: str, max_attempts: int) -> None:
        self.conn.execute("UPDATE sync_queue SET status='dead',updated_at=? WHERE status='failed' AND attempts>=?", (now, max_attempts))
        self.conn.execute("UPDATE sync_queue SET status='pending',updated_at=? WHERE status='failed' AND attempts<?", (now, max_attempts))
        self.conn.commit()

    def queue_counts(self) -> dict:
        result = {"pending": 0, "completed": 0, "failed": 0, "dead": 0}
        for status, count in self.conn.execute("SELECT status,COUNT(*) FROM sync_queue GROUP BY status"):
            result[str(status)] = int(count)
        result["total"] = sum(result.values())
        return result

    def save_image(self, object_id: str, path: str, sha: str, width: int, height: int, status: str, run_id: str, now: str) -> tuple[str, str | None]:
        duplicate = self.conn.execute(
            "SELECT object_id,image_path FROM objects WHERE object_id<>? AND image_sha256=? AND image_path IS NOT NULL ORDER BY object_id LIMIT 1",
            (object_id, sha),
        ).fetchone()
        final_path = str(duplicate["image_path"]) if duplicate else path
        duplicate_of = str(duplicate["object_id"]) if duplicate else None
        self.conn.execute(
            """UPDATE objects SET image_path=?,image_sha256=?,image_width=?,image_height=?,
               image_status=?,duplicate_of_object_id=?,manual_edge_review='pending' WHERE object_id=?""",
            (final_path, sha, width, height, status, duplicate_of, object_id),
        )
        if duplicate:
            self.event(object_id, run_id, "exact_image_duplicate", None, duplicate_of, now)
        self.conn.execute("DELETE FROM failures WHERE object_id=? AND stage='image'", (object_id,))
        self.conn.commit()
        return final_path, duplicate_of

    def save_derivation(self, object_id: str, source_url: str, output_path: str, output_sha256: str,
                        details: dict, now: str) -> None:
        crop = details.get("crop_box") or [0, 0, details["source_width"], details["source_height"]]
        self.conn.execute(
            """INSERT INTO image_derivations(
               object_id,recipe,source_url,source_sha256,source_width,source_height,
               crop_left,crop_top,crop_right,crop_bottom,output_path,output_sha256,details_json,created_at
               ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)
               ON CONFLICT(object_id) DO UPDATE SET
               recipe=excluded.recipe,source_url=excluded.source_url,source_sha256=excluded.source_sha256,
               source_width=excluded.source_width,source_height=excluded.source_height,
               crop_left=excluded.crop_left,crop_top=excluded.crop_top,crop_right=excluded.crop_right,
               crop_bottom=excluded.crop_bottom,output_path=excluded.output_path,
               output_sha256=excluded.output_sha256,details_json=excluded.details_json,created_at=excluded.created_at""",
            (object_id, details["recipe"], source_url, details["source_sha256"],
             int(details["source_width"]), int(details["source_height"]), *(int(v) for v in crop),
             output_path, output_sha256, json.dumps(details, ensure_ascii=False, sort_keys=True), now),
        )
        self.conn.commit()

    def failure(self, object_id: str | None, run_id: str, stage: str, error: str, now: str) -> None:
        self.conn.execute(
            "INSERT INTO failures(object_id,run_id,stage,error,created_at) VALUES(?,?,?,?,?)",
            (object_id, run_id, stage, error[:2000], now),
        )
        self.conn.commit()

    def mark_unseen_inactive(self, run_id: str, now: str) -> int:
        rows = self.conn.execute("SELECT object_id FROM objects WHERE active=1 AND last_run_id<>?", (run_id,)).fetchall()
        for row in rows:
            self.event(str(row[0]), run_id, "object_missing_from_full_scan", "active", "inactive", now)
        self.conn.execute("UPDATE objects SET active=0 WHERE active=1 AND last_run_id<>?", (run_id,))
        self.conn.commit()
        return len(rows)
