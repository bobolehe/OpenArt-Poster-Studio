from __future__ import annotations

import csv
import json
import sqlite3
from pathlib import Path


def export_all(db_path: Path, output: Path) -> dict:
    output.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    compact = """object_id,title,artist,object_date,department,classification,object_name,medium,
      public_domain,rights_and_reproduction,object_url,primary_image_url,metadata_date,
      eligibility_code,eligibility_explanation,is_eligible,image_path,image_sha256,image_width,
      image_height,image_status,duplicate_of_object_id,manual_edge_review,manual_review_note,active"""
    queries = {
        "eligible_objects.csv": f"SELECT {compact} FROM objects WHERE active=1 AND is_eligible=1 ORDER BY object_id",
        "pending_edge_review.csv": f"SELECT {compact} FROM objects WHERE active=1 AND is_eligible=1 AND image_status='downloaded_resolution_passed' AND manual_edge_review='pending' ORDER BY object_id",
        "low_resolution.csv": f"SELECT {compact} FROM objects WHERE active=1 AND image_status='downloaded_low_resolution' ORDER BY object_id",
        "sale_candidates.csv": f"SELECT {compact} FROM objects WHERE active=1 AND is_eligible=1 AND image_status='downloaded_resolution_passed' AND manual_edge_review='approved' ORDER BY object_id",
        "failures.csv": "SELECT * FROM failures ORDER BY id DESC",
        "runs.csv": "SELECT * FROM runs ORDER BY started_at DESC",
    }
    counts = {}
    for filename, sql in queries.items():
        rows = conn.execute(sql).fetchall()
        counts[filename] = len(rows)
        with (output / filename).open("w", newline="", encoding="utf-8-sig") as handle:
            if rows:
                writer = csv.writer(handle)
                writer.writerow(rows[0].keys())
                writer.writerows(tuple(row) for row in rows)
    counts.update({
        "database_objects": conn.execute("SELECT COUNT(*) FROM objects WHERE active=1").fetchone()[0],
        "eligible": conn.execute("SELECT COUNT(*) FROM objects WHERE active=1 AND is_eligible=1").fetchone()[0],
        "images": conn.execute("SELECT COUNT(*) FROM objects WHERE active=1 AND image_path IS NOT NULL").fetchone()[0],
        "queue": {str(r[0]): int(r[1]) for r in conn.execute("SELECT status,COUNT(*) FROM sync_queue GROUP BY status")},
        "integrity": conn.execute("PRAGMA integrity_check").fetchone()[0],
    })
    (output / "summary.json").write_text(json.dumps(counts, ensure_ascii=False, indent=2), encoding="utf-8")
    conn.close()
    return counts
