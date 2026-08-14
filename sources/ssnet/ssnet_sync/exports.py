from __future__ import annotations

import csv
import json
import sqlite3
from pathlib import Path


def export_all(db_path: Path, output: Path) -> dict:
    output.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    queries = {
        "authors_all.csv": "SELECT * FROM authors WHERE active=1 AND enrichment_status<>'group_not_person' ORDER BY selected DESC,death_year,name_en,name_zh",
        "directory_entries_all.csv": "SELECT * FROM authors WHERE active=1 ORDER BY selected DESC,death_year,name_en,name_zh",
        "authors_selected.csv": "SELECT * FROM authors WHERE active=1 AND selected=1 ORDER BY death_year,name_en,name_zh",
        "authors_manual_review.csv": "SELECT * FROM authors WHERE active=1 AND copyright_status_ca='review' ORDER BY name_en,name_zh",
        "authors_protected_ca.csv": "SELECT * FROM authors WHERE active=1 AND copyright_status_ca='protected' ORDER BY copyright_expiry_year_ca,name_en",
        "works_reference.csv": "SELECT * FROM objects WHERE active=1 ORDER BY artist_id,object_id",
        "qualified_works_ca_reference.csv": """SELECT
            o.object_id,o.title,a.name_zh AS author_name_zh,a.name_en AS author_name_en,
            a.movement,a.birth_year,a.death_year,a.copyright_status_ca,
            a.selection_reason,a.external_source AS author_evidence_source,
            a.external_url AS author_evidence_url,o.object_date,o.medium,
            json_extract(o.raw_json,'$.dimensions') AS dimensions,
            json_extract(o.raw_json,'$.collection') AS collection,
            COALESCE(json_extract(o.raw_json,'$.open_asset.ssnet_reference_url'),o.object_url) AS ssnet_reference_url,
            COALESCE(json_extract(o.raw_json,'$.site_preview_image_url'),o.primary_image_url) AS ssnet_reference_image_url,
            o.object_url AS resolved_open_object_url,o.primary_image_url AS resolved_open_image_url,o.eligibility_code,
            o.eligibility_explanation,o.image_status,o.is_eligible
          FROM objects o JOIN authors a ON a.artist_id=o.artist_id
          WHERE o.active=1 AND a.active=1 AND a.selected=1
          ORDER BY CAST(a.artist_id AS INTEGER),o.object_id""",
        "open_assets_resolved.csv": """SELECT o.object_id,o.title,o.artist,o.object_date,
            a.open_source_id,a.open_object_id,a.open_object_url,a.open_image_url,
            a.rights_statement,a.match_score,a.match_reasons_json,a.evidence_json,
            a.status,o.image_path,o.image_sha256,o.image_width,o.image_height,
            o.image_status,o.manual_edge_review,o.manual_review_note
          FROM asset_matches a JOIN objects o ON o.object_id=a.object_id
          WHERE o.active=1 AND o.is_eligible=1 ORDER BY a.match_score DESC,o.object_id""",
        "open_assets_pending_review.csv": """SELECT o.*,a.open_source_id,a.open_object_id,
            a.open_object_url,a.match_score,a.match_reasons_json,a.evidence_json
          FROM objects o JOIN asset_matches a ON a.object_id=o.object_id
          WHERE o.active=1 AND o.is_eligible=1 AND o.image_status='downloaded_resolution_passed'
            AND o.manual_edge_review='pending' ORDER BY a.match_score DESC,o.object_id""",
        "open_assets_low_resolution.csv": """SELECT o.*,a.open_source_id,a.open_object_id,
            a.open_object_url,a.match_score,a.match_reasons_json,a.evidence_json
          FROM objects o JOIN asset_matches a ON a.object_id=o.object_id
          WHERE o.active=1 AND o.is_eligible=1 AND o.image_status='downloaded_low_resolution'
          ORDER BY a.match_score DESC,o.object_id""",
        "open_assets_approved.csv": """SELECT o.*,a.open_source_id,a.open_object_id,
            a.open_object_url,a.match_score,a.match_reasons_json,a.evidence_json
          FROM objects o JOIN asset_matches a ON a.object_id=o.object_id
          WHERE o.active=1 AND o.is_eligible=1 AND o.manual_edge_review='approved'
          ORDER BY a.match_score DESC,o.object_id""",
    }
    counts = {}
    for name, sql in queries.items():
        cursor = conn.execute(sql)
        rows = cursor.fetchall()
        with (output / name).open("w", newline="", encoding="utf-8-sig") as handle:
            writer = csv.writer(handle)
            writer.writerow([x[0] for x in cursor.description])
            writer.writerows(tuple(row) for row in rows)
        counts[name] = len(rows)
    summary = {
        "directory_entries": conn.execute("SELECT COUNT(*) FROM authors WHERE active=1").fetchone()[0],
        "authors": conn.execute("SELECT COUNT(*) FROM authors WHERE active=1 AND enrichment_status<>'group_not_person'").fetchone()[0],
        "selected_authors": conn.execute("SELECT COUNT(*) FROM authors WHERE active=1 AND selected=1").fetchone()[0],
        "protected_authors": conn.execute("SELECT COUNT(*) FROM authors WHERE active=1 AND copyright_status_ca='protected'").fetchone()[0],
        "review_authors": conn.execute("SELECT COUNT(*) FROM authors WHERE active=1 AND copyright_status_ca='review'").fetchone()[0],
        "reference_works": conn.execute("SELECT COUNT(*) FROM objects WHERE active=1").fetchone()[0],
        "files": counts,
    }
    (output / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    conn.close()
    return summary
