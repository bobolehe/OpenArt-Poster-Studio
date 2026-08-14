from __future__ import annotations

import csv
import json
import sqlite3
from html import escape
from pathlib import Path


def export_all(db_path: Path, export_dir: Path) -> dict:
    export_dir.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row

    # Full raw metadata remains in SQLite. CSV exports intentionally stay compact so
    # a 500k-object library does not get rewritten into multi-gigabyte CSVs every day.
    compact = """object_id,title,artist,object_date,department,classification,object_name,
                 medium,public_domain,rights_and_reproduction,object_url,primary_image_url,
                 metadata_date,eligibility_code,eligibility_explanation,is_eligible,
                 first_seen_at,last_seen_at,last_changed_at,image_path,image_sha256,
                 image_width,image_height,image_status,duplicate_of_object_id,
                 manual_edge_review,manual_review_note,active,unit_code,source_key"""
    queries = {
        "eligible_objects.csv": f"SELECT {compact} FROM objects WHERE is_eligible=1 ORDER BY object_id",
        "sale_candidates.csv": """
            SELECT object_id,title,artist,object_date,department,classification,medium,
                   object_url,primary_image_url,image_path,image_sha256,image_width,image_height,
                   eligibility_code,image_status,duplicate_of_object_id,manual_edge_review,manual_review_note
            FROM objects
            WHERE active=1 AND is_eligible=1
              AND image_status='downloaded_resolution_passed'
              AND manual_edge_review='approved'
            ORDER BY title,object_id
        """,
        "title_catalog.csv": """
            SELECT o.object_id,o.title AS source_title,o.artist,o.object_date,o.object_url,
                   o.image_path,o.image_width,o.image_height,td.title AS product_title,
                   td.keywords_json,td.status AS title_status,td.updated_at,
                   va.orientation,va.dominant_colors_json,va.color_names_json,
                   va.subject_tags_json,va.style_tags_json,va.mood_tags_json,
                   va.room_tags_json,va.user_tags_json,
                   tr.query AS amazon_query,tr.source_url AS amazon_source_url,
                   tr.sample_count AS amazon_sample_count,tr.phrases_json AS amazon_phrases_json,
                   tr.source_status AS amazon_source_status,tr.collected_at AS amazon_collected_at
            FROM objects o
            JOIN title_drafts td ON td.object_id=o.object_id
            LEFT JOIN visual_analysis va ON va.object_id=o.object_id
            LEFT JOIN title_research tr ON tr.object_id=o.object_id
            WHERE o.active=1 AND o.is_eligible=1
              AND o.image_status='downloaded_resolution_passed'
              AND o.manual_edge_review='approved'
            ORDER BY td.updated_at DESC,o.object_id
        """,
        "pending_edge_review.csv": """
            SELECT object_id,title,artist,object_date,department,classification,medium,
                   object_url,primary_image_url,image_path,image_sha256,image_width,image_height,
                   eligibility_code,image_status,duplicate_of_object_id,manual_edge_review,manual_review_note
            FROM objects
            WHERE active=1 AND is_eligible=1
              AND image_status='downloaded_resolution_passed'
              AND manual_edge_review='pending'
            ORDER BY title,object_id
        """,
        "quarantined_candidates.csv": f"""
            SELECT {compact} FROM objects
            WHERE image_status LIKE 'quarantined%'
               OR image_status='downloaded_low_resolution'
            ORDER BY object_id
        """,
        "recent_changes.csv": "SELECT * FROM events ORDER BY id DESC LIMIT 10000",
        "failures.csv": """
            SELECT f.*,q.status AS current_queue_status,o.image_status AS current_image_status,
                   CASE WHEN q.status='completed' AND o.image_status LIKE 'downloaded_%' THEN 1 ELSE 0 END AS resolved
            FROM failures f
            LEFT JOIN sync_queue q ON q.object_id=f.object_id
            LEFT JOIN objects o ON o.object_id=f.object_id
            ORDER BY f.id DESC
        """,
        "runs.csv": "SELECT * FROM runs ORDER BY started_at DESC",
        "source_files.csv": "SELECT * FROM source_files ORDER BY source_key",
    }
    for obsolete in ["objects.csv", "quarantined.csv", "changes.csv", "sync_queue.csv"]:
        (export_dir / obsolete).unlink(missing_ok=True)
    counts: dict[str, int] = {}
    for name, sql in queries.items():
        cursor = conn.execute(sql)
        count = 0
        path = export_dir / name
        with path.open("w", newline="", encoding="utf-8-sig") as f:
            writer = csv.writer(f)
            if cursor.description:
                writer.writerow([x[0] for x in cursor.description])
                while True:
                    rows = cursor.fetchmany(2000)
                    if not rows:
                        break
                    writer.writerows(tuple(r) for r in rows)
                    count += len(rows)
        counts[name] = count
    counts.update(
        {
            "database_objects": conn.execute("SELECT COUNT(*) FROM objects").fetchone()[0],
            "database_versions": conn.execute("SELECT COUNT(*) FROM object_versions").fetchone()[0],
            "queue": {str(r[0]): int(r[1]) for r in conn.execute("SELECT status,COUNT(*) FROM sync_queue GROUP BY status")},
            "source_files": conn.execute("SELECT COUNT(*) FROM source_files WHERE status<>'removed'").fetchone()[0],
            "pending_source_files": conn.execute(
                "SELECT COUNT(*) FROM source_files WHERE status<>'removed' AND (processed_etag IS NULL OR processed_etag<>etag OR status<>'completed')"
            ).fetchone()[0],
        }
    )
    (export_dir / "summary.json").write_text(json.dumps(counts, ensure_ascii=False, indent=2), encoding="utf-8")
    pending = conn.execute(
        """SELECT object_id,title,artist,object_url,image_path,image_width,image_height
           FROM objects WHERE active=1 AND is_eligible=1
             AND image_status='downloaded_resolution_passed'
              AND manual_edge_review='pending' ORDER BY title,object_id LIMIT 1000"""
    ).fetchall()
    cards = []
    for row in pending:
        image_path = str(row["image_path"] or "").replace("\\", "/")
        if image_path.startswith("data/"):
            image_path = "../" + image_path[5:]
        cards.append(
            f'<article><img src="{escape(image_path)}"><h2>{escape(row["title"] or "Untitled")}</h2>'
            f'<p>{escape(row["artist"] or "Unknown")} · {row["image_width"]}×{row["image_height"]} px</p>'
            f'<p>Object ID: {row["object_id"]} · <a href="{escape(row["object_url"] or "")}">Smithsonian record</a></p>'
            f'<code>python run.py review --object-id {row["object_id"]} --decision approved</code></article>'
        )
    html = """<!doctype html><meta charset="utf-8"><title>Edge Review</title>
    <style>body{font:14px Arial;margin:24px;background:#f4f6f6;color:#17324d}main{display:grid;grid-template-columns:repeat(auto-fill,minmax(320px,1fr));gap:20px}article{background:white;padding:14px;border-radius:10px;box-shadow:0 2px 8px #ccd6da}img{width:100%;height:300px;object-fit:contain;background:#eee}h2{font-size:16px}code{display:block;white-space:normal;background:#eef4f5;padding:8px}</style>
    <h1>Manual edge-completeness review</h1><p>Only approve images whose complete artwork and all important edges are visible.</p><main>""" + "".join(cards) + "</main>"
    (export_dir / "edge_review.html").write_text(html, encoding="utf-8")
    conn.close()
    return counts

