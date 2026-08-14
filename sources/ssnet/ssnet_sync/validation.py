from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from PIL import Image

from .resolver import SOURCE_DATABASES


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while block := handle.read(1024 * 1024):
            digest.update(block)
    return digest.hexdigest()


def build_validation_report(root: Path, output: Path | None = None) -> dict:
    """Verify the current reference catalog, resolved assets, and hub import."""
    source_db = root / "data" / "ssnet_reference.sqlite3"
    project_root = root.parents[1]
    central_db = project_root / "data" / "poster_hub.sqlite3"
    conn = sqlite3.connect(source_db)
    conn.row_factory = sqlite3.Row
    one = lambda sql, params=(): conn.execute(sql, params).fetchone()[0]

    selected_counts = {
        str(row["artist_id"]): int(row["actual"])
        for row in conn.execute(
            """SELECT a.artist_id,COUNT(o.object_id) AS actual
               FROM authors a LEFT JOIN objects o ON o.artist_id=a.artist_id AND o.active=1
               WHERE a.active=1 AND a.selected=1 GROUP BY a.artist_id"""
        )
    }
    mismatches = 0
    for row in conn.execute("SELECT artist_id,work_count FROM authors WHERE active=1 AND selected=1"):
        if int(row["work_count"] or 0) != selected_counts.get(str(row["artist_id"]), 0):
            mismatches += 1

    bad_reference_pairs = 0
    missing_match_evidence = 0
    missing_files = 0
    hash_mismatches = 0
    dimension_mismatches = 0
    for row in conn.execute(
        """SELECT o.*,m.open_source_id,m.open_object_id,m.open_object_url,m.open_image_url,
                  m.match_score,m.evidence_json,m.status AS match_status
           FROM objects o LEFT JOIN asset_matches m ON m.object_id=o.object_id
           WHERE o.active=1"""
    ):
        raw = json.loads(row["raw_json"] or "{}")
        site_image = str(raw.get("site_preview_image_url") or "")
        if site_image and str(row["object_id"]) not in site_image:
            bad_reference_pairs += 1
        if row["is_eligible"]:
            try:
                evidence = json.loads(row["evidence_json"] or "{}")
            except json.JSONDecodeError:
                evidence = {}
            required = [row["open_source_id"], row["open_object_id"], row["open_object_url"], row["open_image_url"], evidence.get("ssnet_reference_url")]
            if not all(required):
                missing_match_evidence += 1
            path = root / str(row["image_path"] or "")
            if not row["image_path"] or not path.is_file():
                missing_files += 1
                continue
            if _sha256(path) != row["image_sha256"]:
                hash_mismatches += 1
            with Image.open(path) as image:
                if image.size != (row["image_width"], row["image_height"]):
                    dimension_mismatches += 1

    open_catalog_candidates = 0
    for engine_path, database in SOURCE_DATABASES.values():
        path = project_root / engine_path / database
        if path.exists():
            candidate_db = sqlite3.connect(path)
            open_catalog_candidates += candidate_db.execute(
                "SELECT COUNT(*) FROM objects WHERE active=1 AND is_eligible=1"
            ).fetchone()[0]
            candidate_db.close()

    report = {
        "verified_at": datetime.now(timezone.utc).isoformat(),
        "source": "https://www.ss.net.tw",
        "directory_entries": one("SELECT COUNT(*) FROM authors WHERE active=1"),
        "authors": one("SELECT COUNT(*) FROM authors WHERE active=1 AND enrichment_status<>'group_not_person'"),
        "excluded_directory_groups": one("SELECT COUNT(*) FROM authors WHERE active=1 AND enrichment_status='group_not_person'"),
        "authors_enriched": one("SELECT COUNT(*) FROM authors WHERE active=1 AND enrichment_status IN ('matched','verified_override')"),
        "authors_dbpedia": one("SELECT COUNT(*) FROM authors WHERE active=1 AND external_source='DBpedia Lookup'"),
        "authors_authoritative_overrides": one("SELECT COUNT(*) FROM authors WHERE active=1 AND enrichment_status='verified_override'"),
        "selected_authors": one("SELECT COUNT(*) FROM authors WHERE active=1 AND selected=1"),
        "protected_authors_ca": one("SELECT COUNT(*) FROM authors WHERE active=1 AND copyright_status_ca='protected'"),
        "manual_review_authors": one("SELECT COUNT(*) FROM authors WHERE active=1 AND copyright_status_ca='review'"),
        "qualified_reference_works": one("SELECT COUNT(*) FROM objects WHERE active=1"),
        "selected_author_reported_works": one("SELECT COALESCE(SUM(work_count),0) FROM authors WHERE active=1 AND selected=1"),
        "per_author_work_count_mismatches": mismatches,
        "bad_object_url_pairs": bad_reference_pairs,
        "missing_work_fields": one("SELECT COUNT(*) FROM objects WHERE active=1 AND (object_id='' OR title='' OR artist_id IS NULL)"),
        "protected_author_active_works": one("""SELECT COUNT(*) FROM objects o JOIN authors a ON a.artist_id=o.artist_id
                                                   WHERE o.active=1 AND a.copyright_status_ca='protected'"""),
        "open_catalog_candidates": open_catalog_candidates,
        "resolved_open_assets": one("SELECT COUNT(*) FROM objects WHERE active=1 AND is_eligible=1"),
        "resolution_passed_assets": one("SELECT COUNT(*) FROM objects WHERE active=1 AND image_status='downloaded_resolution_passed'"),
        "low_resolution_assets": one("SELECT COUNT(*) FROM objects WHERE active=1 AND image_status='downloaded_low_resolution'"),
        "open_asset_sources": {row[0]: row[1] for row in conn.execute("""SELECT open_source_id,COUNT(*) FROM asset_matches
                                                                          WHERE status<>'stale_source_or_match' GROUP BY open_source_id""")},
        "missing_match_evidence": missing_match_evidence,
        "missing_downloaded_files": missing_files,
        "image_hash_mismatches": hash_mismatches,
        "image_dimension_mismatches": dimension_mismatches,
        "source_failures": one("SELECT COUNT(*) FROM failures"),
        "source_database_integrity": conn.execute("PRAGMA integrity_check").fetchone()[0],
        "outputs": {
            "selected_authors": "sources/ssnet/data/exports/authors_selected.csv",
            "qualified_works": "sources/ssnet/data/exports/qualified_works_ca_reference.csv",
            "resolved_assets": "sources/ssnet/data/exports/open_assets_resolved.csv",
            "pending_edge_review": "sources/ssnet/data/exports/open_assets_pending_review.csv",
            "low_resolution": "sources/ssnet/data/exports/open_assets_low_resolution.csv",
        },
        "evidence": {
            "canada_term": "https://ised-isde.canada.ca/site/canadian-intellectual-property-office/en/guide-copyright",
            "ssnet_copyright_page": "https://www.ss.net.tw/art8.html",
            "met_image_resources": "https://www.metmuseum.org/policies/image-resources",
            "artic_open_access": "https://www.artic.edu/open-access/open-access-images",
            "cma_open_access": "https://www.clevelandart.org/open-access",
        },
    }
    conn.close()

    if central_db.exists():
        central = sqlite3.connect(central_db)
        report.update({
            "central_database_integrity": central.execute("PRAGMA integrity_check").fetchone()[0],
            "central_catalog_objects": central.execute("SELECT COUNT(*) FROM catalog WHERE active=1").fetchone()[0],
            "central_ssnet_objects": central.execute("SELECT COUNT(*) FROM catalog WHERE active=1 AND source_id='ssnet'").fetchone()[0],
            "central_ssnet_images": central.execute("SELECT COUNT(*) FROM catalog WHERE active=1 AND source_id='ssnet' AND image_path IS NOT NULL").fetchone()[0],
            "central_ssnet_analyses": central.execute("""SELECT COUNT(*) FROM visual_analysis v JOIN catalog c ON c.uid=v.uid
                                                            WHERE c.active=1 AND c.source_id='ssnet'""").fetchone()[0],
            "central_ssnet_title_drafts": central.execute("""SELECT COUNT(*) FROM title_drafts t JOIN catalog c ON c.uid=t.uid
                                                                WHERE c.active=1 AND c.source_id='ssnet'""").fetchone()[0],
        })
        central.close()

    destination = output or (project_root / "data" / "ssnet-validation-report.json")
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return report
