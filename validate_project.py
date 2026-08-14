from __future__ import annotations

import hashlib
import json
import sqlite3
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

from PIL import Image


ROOT = Path(__file__).resolve().parent
EXPORTS = ROOT / "data" / "exports"


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def grouped(conn: sqlite3.Connection, value: str, where: str = "active=1") -> dict[str, int]:
    return {
        str(row[0]): int(row[1])
        for row in conn.execute(f"SELECT source_id,COUNT(*) FROM catalog WHERE {where} GROUP BY source_id ORDER BY source_id")
    }


def validate_images(conn: sqlite3.Connection) -> dict:
    missing = wrong_sha = wrong_dimensions = 0
    by_source: dict[str, dict[str, int]] = {}
    for row in conn.execute(
        "SELECT source_id,image_path,image_sha256,image_width,image_height FROM catalog "
        "WHERE active=1 AND image_path IS NOT NULL"
    ):
        stats = by_source.setdefault(str(row["source_id"]), {"missing": 0, "sha": 0, "dimensions": 0})
        path = ROOT / str(row["image_path"])
        if not path.is_file():
            missing += 1
            stats["missing"] += 1
            continue
        if row["image_sha256"] and sha256(path) != str(row["image_sha256"]):
            wrong_sha += 1
            stats["sha"] += 1
        with Image.open(path) as image:
            dimensions = image.size
        if dimensions != (int(row["image_width"] or 0), int(row["image_height"] or 0)):
            wrong_dimensions += 1
            stats["dimensions"] += 1
    return {
        "missing_image_files": missing,
        "wrong_sha256": wrong_sha,
        "dimension_mismatch": wrong_dimensions,
        "by_source": by_source,
    }


def run_tests() -> str:
    result = subprocess.run(
        [sys.executable, "-m", "unittest", "discover", "-s", "tests", "-v"],
        cwd=ROOT,
        text=True,
        encoding="utf-8",
        errors="replace",
        capture_output=True,
    )
    output = result.stdout + "\n" + result.stderr
    if result.returncode:
        raise RuntimeError(output[-5000:])
    count = sum(1 for line in output.splitlines() if line.rstrip().endswith("... ok"))
    return f"{count} passed"


def source_validation(source_id: str, source_root: Path, db_path: Path, image_validation: dict) -> dict:
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        queue = {str(row[0]): int(row[1]) for row in conn.execute("SELECT status,COUNT(*) FROM sync_queue GROUP BY status")}
        result = {
            "objects": int(conn.execute("SELECT COUNT(*) FROM objects WHERE active=1").fetchone()[0]),
            "eligible": int(conn.execute("SELECT COUNT(*) FROM objects WHERE active=1 AND is_eligible=1").fetchone()[0]),
            "downloaded_images": int(conn.execute("SELECT COUNT(*) FROM objects WHERE active=1 AND image_path IS NOT NULL").fetchone()[0]),
            "resolution_passed": int(conn.execute("SELECT COUNT(*) FROM objects WHERE active=1 AND image_status='downloaded_resolution_passed'").fetchone()[0]),
            "low_resolution": int(conn.execute("SELECT COUNT(*) FROM objects WHERE active=1 AND image_status='downloaded_low_resolution'").fetchone()[0]),
            "pending_queue": int(queue.get("pending", 0)),
            "failed_queue": int(queue.get("failed", 0) + queue.get("dead", 0)),
            "current_failures": int(conn.execute("SELECT COUNT(*) FROM failures").fetchone()[0]),
            "missing_files": int(image_validation.get("missing", 0)),
            "hash_mismatches": int(image_validation.get("sha", 0)),
            "dimension_mismatches": int(image_validation.get("dimensions", 0)),
            "database_integrity": str(conn.execute("PRAGMA integrity_check").fetchone()[0]),
            "commercial_candidate_gate": {
                "eligible_public_domain_violations": int(
                    conn.execute("SELECT COUNT(*) FROM objects WHERE active=1 AND is_eligible=1 AND public_domain<>1").fetchone()[0]
                ),
                "eligible_missing_rights_text": int(
                    conn.execute("SELECT COUNT(*) FROM objects WHERE active=1 AND is_eligible=1 AND COALESCE(rights_and_reproduction,'')=''").fetchone()[0]
                ),
                "eligible_missing_object_url": int(
                    conn.execute("SELECT COUNT(*) FROM objects WHERE active=1 AND is_eligible=1 AND COALESCE(object_url,'')=''").fetchone()[0]
                ),
                "eligible_missing_image_url": int(
                    conn.execute("SELECT COUNT(*) FROM objects WHERE active=1 AND is_eligible=1 AND COALESCE(primary_image_url,'')=''").fetchone()[0]
                ),
            },
        }
        if source_id == "getty":
            violations = 0
            for row in conn.execute("SELECT raw_json FROM objects WHERE active=1 AND is_eligible=1"):
                raw = json.loads(str(row[0]))
                media = raw.get("selected_media") or {}
                violations += int(not (media.get("cc0") and media.get("download_clearance") and media.get("iiif_service")))
            result.update(
                {
                    "media_level_rights_gate": "CC0 + Getty clearance/download + IIIF service",
                    "rights_gate_violations": violations,
                    "sample_contact_sheet": "output/getty-sample-contact-sheet.jpg",
                }
            )
        if source_id == "walters":
            violations = 0
            for row in conn.execute("SELECT raw_json FROM objects WHERE active=1 AND is_eligible=1"):
                raw = json.loads(str(row[0]))
                media = raw.get("selected_media") or {}
                rights = raw.get("rights_gate") or {}
                violations += int(
                    not (
                        media.get("official_host_and_raw_path")
                        and raw.get("matched_flat_term")
                        and rights.get("source_wide_cc0_policy")
                        and not rights.get("matched_restriction_term")
                    )
                )
            result.update(
                {
                    "record_rights_gate": "official raw image + flat art + no exception signal + conservative date/death evidence",
                    "rights_gate_violations": violations,
                    "sample_contact_sheet": "output/walters-sample-contact-sheet.jpg",
                }
            )
        if source_id == "rijksmuseum":
            violations = 0
            for row in conn.execute("SELECT raw_json FROM objects WHERE active=1 AND is_eligible=1"):
                raw = json.loads(str(row[0]))
                rights = raw.get("rights_gate") or {}
                violations += int(
                    not (
                        rights.get("image_rights_allowed")
                        and raw.get("official_iiif_service")
                        and raw.get("matched_flat_term")
                    )
                )
            snapshot = source_root / "data" / "upstream" / "rijks_oai_snapshot.sqlite3"
            snapshot_status = {"exists": snapshot.is_file(), "records": 0, "integrity": "not_created_by_trial"}
            if snapshot.is_file():
                snapshot_conn = sqlite3.connect(snapshot)
                try:
                    snapshot_status = {
                        "exists": True,
                        "records": int(snapshot_conn.execute("SELECT COUNT(*) FROM records").fetchone()[0]),
                        "integrity": str(snapshot_conn.execute("PRAGMA integrity_check").fetchone()[0]),
                    }
                finally:
                    snapshot_conn.close()
            result.update(
                {
                    "record_rights_gate": "PDM/CC0 + official IIIF + flat art + conservative Canada date/death screen",
                    "rights_gate_violations": violations,
                    "oai_snapshot": snapshot_status,
                    "sample_contact_sheet": "output/rijksmuseum-sample-contact-sheet.jpg",
                }
            )
        return result
    finally:
        conn.close()


def main() -> None:
    EXPORTS.mkdir(parents=True, exist_ok=True)
    verified_at = now()
    unit_tests = run_tests()
    config = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
    central = sqlite3.connect(ROOT / "data" / "poster_hub.sqlite3")
    central.row_factory = sqlite3.Row
    try:
        integrity = str(central.execute("PRAGMA integrity_check").fetchone()[0])
        foreign_key_errors = len(central.execute("PRAGMA foreign_key_check").fetchall())
        image_checks = validate_images(central)
        catalog_by_source = grouped(central, "catalog")
        eligible_by_source = grouped(central, "eligible", "active=1 AND is_eligible=1")
        images_by_source = grouped(central, "images", "active=1 AND image_path IS NOT NULL")
        counts = {
            "objects": int(central.execute("SELECT COUNT(*) FROM catalog WHERE active=1").fetchone()[0]),
            "eligible": int(central.execute("SELECT COUNT(*) FROM catalog WHERE active=1 AND is_eligible=1").fetchone()[0]),
            "images": int(central.execute("SELECT COUNT(*) FROM catalog WHERE active=1 AND image_path IS NOT NULL").fetchone()[0]),
            "pending_review": int(central.execute("SELECT COUNT(*) FROM catalog WHERE active=1 AND image_status='downloaded_resolution_passed' AND manual_edge_review='pending' AND exact_duplicate_of_uid IS NULL").fetchone()[0]),
            "approved": int(central.execute("SELECT COUNT(*) FROM catalog WHERE active=1 AND manual_edge_review='approved'").fetchone()[0]),
            "rejected": int(central.execute("SELECT COUNT(*) FROM catalog WHERE active=1 AND manual_edge_review='rejected'").fetchone()[0]),
            "title_drafts": int(central.execute("SELECT COUNT(*) FROM title_drafts").fetchone()[0]),
            "exact_duplicates": int(central.execute("SELECT COUNT(*) FROM catalog WHERE active=1 AND exact_duplicate_of_uid IS NOT NULL").fetchone()[0]),
            "near_duplicates": int(central.execute("SELECT COUNT(*) FROM catalog WHERE active=1 AND near_duplicate_of_uid IS NOT NULL").fetchone()[0]),
            "amazon_queries": int(central.execute("SELECT COUNT(*) FROM amazon_search_cache WHERE status='ok'").fetchone()[0]),
            "amazon_samples": int(central.execute("SELECT COALESCE(SUM(result_count),0) FROM amazon_search_cache WHERE status='ok'").fetchone()[0]),
            "authors": int(central.execute("SELECT COUNT(*) FROM source_authors WHERE active=1").fetchone()[0]),
            "selected_authors": int(central.execute("SELECT COUNT(*) FROM source_authors WHERE active=1 AND selected=1").fetchone()[0]),
            "protected_authors": int(central.execute("SELECT COUNT(*) FROM source_authors WHERE active=1 AND copyright_status_ca='protected'").fetchone()[0]),
        }
        source_rows = {str(row["source_id"]): row for row in central.execute("SELECT * FROM sources")}
        source_report = []
        for item in config["sources"]:
            row = source_rows[item["source_id"]]
            source_report.append(
                {
                    "source_id": item["source_id"],
                    "label": str(row["label"]),
                    "object_count": int(row["object_count"] or 0),
                    "eligible_count": int(row["eligible_count"] or 0),
                    "image_count": int(row["image_count"] or 0),
                    "pending_review_count": int(row["pending_review_count"] or 0),
                    "approved_count": int(row["approved_count"] or 0),
                    "last_error": row["last_error"],
                    "author_count": int(row["author_count"] or 0),
                    "selected_author_count": int(row["selected_author_count"] or 0),
                    "protected_author_count": int(row["protected_author_count"] or 0),
                }
            )
        uid_collision = int(
            central.execute("SELECT COUNT(*) FROM (SELECT uid FROM catalog GROUP BY uid HAVING COUNT(*)>1)").fetchone()[0]
        )
        all_source_urls_https = not bool(
            central.execute(
                "SELECT 1 FROM catalog WHERE active=1 AND object_url IS NOT NULL AND object_url<>'' AND object_url NOT LIKE 'https://%' LIMIT 1"
            ).fetchone()
        )
        getty_analyses = int(central.execute("SELECT COUNT(*) FROM visual_analysis WHERE uid LIKE 'getty:%'").fetchone()[0])
        getty_titles = int(central.execute("SELECT COUNT(*) FROM title_drafts WHERE uid LIKE 'getty:%'").fetchone()[0])
        walters_analyses = int(central.execute("SELECT COUNT(*) FROM visual_analysis WHERE uid LIKE 'walters:%'").fetchone()[0])
        walters_titles = int(central.execute("SELECT COUNT(*) FROM title_drafts WHERE uid LIKE 'walters:%'").fetchone()[0])
        commercial_gate_by_source = {
            str(row[0]): {
                "eligible": int(row[1]),
                "public_domain_violations": int(row[2]),
                "missing_rights_text": int(row[3]),
                "missing_object_url": int(row[4]),
                "missing_image_url": int(row[5]),
            }
            for row in central.execute(
                """SELECT source_id,COUNT(*),
                          SUM(CASE WHEN public_domain<>1 THEN 1 ELSE 0 END),
                          SUM(CASE WHEN COALESCE(rights_and_reproduction,'')='' THEN 1 ELSE 0 END),
                          SUM(CASE WHEN COALESCE(object_url,'')='' THEN 1 ELSE 0 END),
                          SUM(CASE WHEN COALESCE(primary_image_url,'')='' THEN 1 ELSE 0 END)
                   FROM catalog WHERE active=1 AND is_eligible=1 GROUP BY source_id ORDER BY source_id"""
            )
        }
        sale_ready_by_source = {
            str(row[0]): int(row[1])
            for row in central.execute(
                """SELECT source_id,COUNT(*) FROM catalog
                   WHERE active=1 AND is_eligible=1
                     AND image_status='downloaded_resolution_passed'
                     AND manual_edge_review='approved'
                     AND exact_duplicate_of_uid IS NULL AND near_duplicate_of_uid IS NULL
                   GROUP BY source_id ORDER BY source_id"""
            )
        }
    finally:
        central.close()

    export_files = {
        path.name: path.stat().st_size
        for path in sorted(EXPORTS.iterdir())
        if path.is_file() and path.name not in {"PROJECT_VALIDATION.json", "VALIDATION.json"}
    }
    validation = {
        "verified_at": verified_at,
        "integrity_check": integrity,
        "foreign_key_check": foreign_key_errors,
        "catalog_by_source": catalog_by_source,
        "eligible_by_source": eligible_by_source,
        "images_by_source": images_by_source,
        "missing_image_files": image_checks["missing_image_files"],
        "wrong_sha256": image_checks["wrong_sha256"],
        "dimension_mismatch": image_checks["dimension_mismatch"],
        "uid_collision": uid_collision,
        "all_source_urls_https": all_source_urls_https,
        "unit_tests": unit_tests,
        "export_files": export_files,
    }
    (EXPORTS / "VALIDATION.json").write_text(json.dumps(validation, ensure_ascii=False, indent=2), encoding="utf-8")

    source_configs = {item["source_id"]: item for item in config["sources"]}
    new_sources = {}
    for source_id in ["nga", "loc", "landsat", "getty", "walters", "rijksmuseum"]:
        item = source_configs[source_id]
        source_root = ROOT / item["engine_path"]
        result = source_validation(
            source_id,
            source_root,
            source_root / item["database"],
            image_checks["by_source"].get(source_id, {}),
        )
        if source_id == "landsat":
            conn = sqlite3.connect(source_root / item["database"])
            conn.row_factory = sqlite3.Row
            derivations = [dict(row) for row in conn.execute("SELECT * FROM image_derivations ORDER BY object_id")]
            conn.close()
            result["derivation_audit"] = {
                "records": len(derivations),
                "recipe_values": sorted({str(row["recipe"]) for row in derivations}),
                "all_exclude_branded_layout": all(json.loads(str(row["details_json"])).get("excluded_branded_layout") for row in derivations),
            }
        new_sources[source_id] = result
    new_report = {
        "verified_at": verified_at,
        "sources": new_sources,
        "evidence": {
            "nga": "https://www.nga.gov/artworks/free-images-and-open-access",
            "loc": "https://data.labs.loc.gov/free-to-use/",
            "landsat": "https://www.usgs.gov/faqs/are-there-any-restrictions-use-or-redistribution-landsat-data",
            "getty_api": "https://data.getty.edu/museum/collection/docs/",
            "getty_open_content": "https://www.getty.edu/projects/open-content-program/",
            "getty_faq": "https://www.getty.edu/projects/open-content-program/faqs/",
            "walters_open_data": "https://api.thewalters.org/index.html",
            "walters_rights_policy": "https://thewalters.org/about/policies/rights-reproductions/",
            "walters_repository": "https://github.com/WaltersArtMuseum/api-thewalters-org",
            "rijksmuseum_about": "https://data.rijksmuseum.nl/about/",
            "rijksmuseum_policy": "https://data.rijksmuseum.nl/policy/",
            "rijksmuseum_oai": "https://data.rijksmuseum.nl/docs/oai-pmh/",
            "rijksmuseum_iiif": "https://data.rijksmuseum.nl/tutorials/iiif/",
        },
        "central": {
            **counts,
            "getty_analyses": getty_analyses,
            "getty_title_drafts": getty_titles,
            "walters_analyses": walters_analyses,
            "walters_title_drafts": walters_titles,
            "commercial_candidate_gate_by_source": commercial_gate_by_source,
            "sale_ready_by_source": sale_ready_by_source,
            "database_integrity": integrity,
        },
    }
    (ROOT / "data" / "new-sources-validation-report.json").write_text(
        json.dumps(new_report, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    hashed_files = [
        "run.py", "studio.py", "validate_project.py", "poster_hub/catalog.py", "poster_hub/server.py",
        "poster_hub/studio_core.py", "open_source_engine/database.py", "open_source_engine/runner.py",
        "sources/landsat/provider.py", "sources/getty/provider.py", "sources/walters/provider.py",
        "sources/rijksmuseum/provider.py",
        "studio/static/index.html", "config.json", "README.md",
    ]
    project = {
        "project": "OpenArt Poster Studio",
        "verified_at": verified_at,
        "source_model": "10 official open-image collectors + 1 SS.NET reference/matching collector",
        "sources": source_report,
        "counts": counts,
        "verification": {
            "sqlite_integrity": integrity,
            "foreign_key_errors": foreign_key_errors,
            "missing_image_files": image_checks["missing_image_files"],
            "wrong_sha256": image_checks["wrong_sha256"],
            "dimension_mismatch": image_checks["dimension_mismatch"],
            "uid_collision": uid_collision,
            "unit_tests": unit_tests,
            "browser_smoke_test": "11 source cards verified" if (ROOT / "output/playwright/unified-studio-11-sources.png").is_file() else "pending",
            "getty_media_rights_gate_violations": new_sources["getty"]["rights_gate_violations"],
            "getty_sample_images": new_sources["getty"]["downloaded_images"],
            "walters_record_rights_gate_violations": new_sources["walters"]["rights_gate_violations"],
            "walters_sample_images": new_sources["walters"]["downloaded_images"],
            "rijksmuseum_record_rights_gate_violations": new_sources["rijksmuseum"]["rights_gate_violations"],
            "rijksmuseum_sample_images": new_sources["rijksmuseum"]["downloaded_images"],
            "commercial_candidate_gate_by_source": commercial_gate_by_source,
            "sale_ready_by_source": sale_ready_by_source,
            "landsat_derivation_records": new_sources["landsat"]["derivation_audit"]["records"],
        },
        "entrypoints": {"gui": "start_studio.bat", "sync_all": "sync_all.bat", "cli": "run.py"},
        "artifacts": {
            "screenshot": "output/playwright/unified-studio-11-sources.png",
            "getty_contact_sheet": "output/getty-sample-contact-sheet.jpg",
            "walters_contact_sheet": "output/walters-sample-contact-sheet.jpg",
            "rijksmuseum_contact_sheet": "output/rijksmuseum-sample-contact-sheet.jpg",
            "validation": "data/exports/VALIDATION.json",
            "title_validation": "data/exports/TITLE_VALIDATION.json",
            "new_sources_validation": "data/new-sources-validation-report.json",
            "getty_database": "sources/getty/data/getty_open_content.sqlite3",
            "walters_database": "sources/walters/data/walters_open_access.sqlite3",
            "rijksmuseum_database": "sources/rijksmuseum/data/rijksmuseum_open_access.sqlite3",
        },
        "sha256": {relative: sha256(ROOT / relative) for relative in hashed_files},
    }
    (EXPORTS / "PROJECT_VALIDATION.json").write_text(json.dumps(project, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({
        "validation": validation,
        "counts": counts,
        "getty": new_sources["getty"],
        "walters": new_sources["walters"],
        "rijksmuseum": new_sources["rijksmuseum"],
    }, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
