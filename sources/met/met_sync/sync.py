from __future__ import annotations

import hashlib
import json
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from pathlib import Path

from open_source_engine.storage import image_destination

from .client import MetClient
from .config import Settings
from .database import Database
from .exports import export_all
from .images import inspect_image, save_atomic
from .rules import evaluate


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def metadata_hash(record: dict) -> tuple[str, str]:
    raw = json.dumps(record, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest(), raw


def normalized(record: dict, settings: Settings) -> tuple[dict, str]:
    decision = evaluate(record, settings)
    digest, raw = metadata_hash(record)
    rights = record.get("rightsAndReproduction")
    if decision.eligible and not str(rights or "").strip():
        rights = (
            "The Metropolitan Museum of Art Open Access; record isPublicDomain=true and carries no "
            "additional rights notice; image is released under CC0 for commercial and non-commercial reuse."
        )
    return {
        "object_id": int(record["objectID"]),
        "title": record.get("title"),
        "artist": record.get("artistDisplayName"),
        "object_date": record.get("objectDate"),
        "department": record.get("department"),
        "classification": record.get("classification"),
        "object_name": record.get("objectName"),
        "medium": record.get("medium"),
        "public_domain": int(record.get("isPublicDomain") is True),
        "rights_and_reproduction": rights,
        "object_url": record.get("objectURL"),
        "primary_image_url": record.get("primaryImage"),
        "metadata_date": record.get("metadataDate"),
        "metadata_hash": digest,
        "eligibility_code": decision.code,
        "eligibility_explanation": decision.explanation,
        "is_eligible": int(decision.eligible),
    }, raw


def incremental_date(db: Database, explicit_since: str | None, overlap_days: int) -> str:
    source = explicit_since or db.state("last_successful_sync")
    if not source:
        raise ValueError("no successful watermark exists; run bootstrap or full first, or pass --since")
    try:
        value = datetime.fromisoformat(source.replace("Z", "+00:00"))
    except ValueError:
        value = datetime.strptime(source[:10], "%Y-%m-%d").replace(tzinfo=timezone.utc)
    return (value - timedelta(days=overlap_days)).date().isoformat()


def discover_ids(
    client: MetClient,
    db: Database,
    mode: str,
    queries: list[str],
    departments: list[int],
    since: str | None,
    settings: Settings,
) -> tuple[list[int], str | None]:
    if mode == "incremental":
        effective = incremental_date(db, since, settings.incremental_overlap_days)
        saved_queries = queries
        if not saved_queries:
            saved_queries = json.loads(db.state("bootstrap_queries") or "[]")
        saved_departments = departments
        if not saved_departments:
            saved_departments = json.loads(db.state("bootstrap_departments") or "[]")
        updated = set(client.all_ids(saved_departments or None, effective))
        pending_download = {
            int(r[0])
            for r in db.conn.execute(
                """SELECT object_id FROM objects WHERE active=1 AND is_eligible=1
                   AND image_status NOT IN ('downloaded_resolution_passed','downloaded_low_resolution')"""
            )
        }
        retry_failures = {
            int(r[0])
            for r in db.conn.execute(
                """SELECT DISTINCT f.object_id FROM failures f
                   LEFT JOIN objects o ON o.object_id=f.object_id
                   WHERE f.object_id IS NOT NULL
                     AND (o.object_id IS NULL OR f.created_at > o.last_seen_at)"""
            )
        }
        if not saved_queries:
            return sorted(updated | pending_download | retry_failures), effective
        current_scope: set[int] = set()
        for query in saved_queries:
            if saved_departments:
                for department in saved_departments:
                    current_scope.update(client.search_ids(query, int(department)))
            else:
                current_scope.update(client.search_ids(query))
        known = {int(r[0]) for r in db.conn.execute("SELECT object_id FROM objects")}
        # Refresh known records that changed, and fetch records newly entering the configured scope.
        selected = (updated & known) | (current_scope - known) | pending_download | retry_failures
        return sorted(selected), effective
    if mode == "full":
        return client.all_ids(departments or None), None
    ids: list[int] = []
    selected = queries or settings.bootstrap_queries
    for query in selected:
        if departments:
            for department in departments:
                ids.extend(client.search_ids(query, department))
        else:
            ids.extend(client.search_ids(query))
    return list(dict.fromkeys(ids)), None


def _download_one(client: MetClient, object_id: int, url: str, min_short_side: int, root: Path):
    data = client.download(url)
    sha, width, height, ext = inspect_image(data)
    quality = "downloaded_resolution_passed" if min(width, height) >= min_short_side else "downloaded_low_resolution"
    folder = "pending_edge_review" if quality.endswith("passed") else "review_low_resolution"
    target, stored_path = image_destination(root, "met", folder, f"met_{object_id}_{sha[:12]}{ext}")
    save_atomic(target, data)
    return object_id, stored_path, sha, width, height, quality


def run_sync(
    root: Path,
    settings: Settings,
    mode: str,
    queries: list[str] | None = None,
    departments: list[int] | None = None,
    since: str | None = None,
    max_objects: int | None = None,
    download_images: bool = False,
) -> dict:
    db_path = root / "data" / "met_open_access.sqlite3"
    db = Database(db_path)
    client = MetClient(settings)
    started = utc_now()
    run_id = str(uuid.uuid4())
    options = {
        "queries": queries or [],
        "departments": departments or [],
        "since": since,
        "max_objects": max_objects,
        "download_images": download_images,
    }
    effective_since = None
    stats = {"discovered_ids": 0, "fetched": 0, "changed": 0, "eligible": 0, "downloaded": 0, "failures": 0}
    db.begin_run(run_id, mode, started, None, options)
    try:
        ids, effective_since = discover_ids(
            client, db, mode, queries or [], departments or [], since, settings
        )
        if max_objects is not None:
            ids = ids[: max(0, max_objects)]
        stats["discovered_ids"] = len(ids)
        db.conn.execute("UPDATE runs SET effective_since=?,discovered_ids=? WHERE run_id=?", (effective_since, len(ids), run_id))
        db.conn.commit()

        image_jobs: list[tuple[int, str]] = []
        with ThreadPoolExecutor(max_workers=max(1, settings.metadata_workers)) as pool:
            futures = {pool.submit(client.object, object_id): object_id for object_id in ids}
            for future in as_completed(futures):
                object_id = futures[future]
                try:
                    record = future.result()
                    row, raw = normalized(record, settings)
                    changed, _ = db.save_record(row, raw, run_id, utc_now())
                    stats["fetched"] += 1
                    stats["changed"] += int(changed)
                    stats["eligible"] += int(row["is_eligible"])
                    current = db.object(object_id)
                    if download_images and row["is_eligible"]:
                        current_path = root / current["image_path"] if current["image_path"] else None
                        already_good = (
                            current["image_status"] in ("downloaded_resolution_passed", "downloaded_low_resolution")
                            and current_path is not None
                            and current_path.exists()
                        )
                        if not already_good:
                            image_jobs.append((object_id, row["primary_image_url"]))
                except Exception as exc:
                    stats["failures"] += 1
                    db.failure(object_id, run_id, "metadata", repr(exc), utc_now())

        if download_images and image_jobs:
            with ThreadPoolExecutor(max_workers=max(1, settings.image_workers)) as pool:
                futures = {
                    pool.submit(
                        _download_one,
                        client,
                        object_id,
                        url,
                        settings.min_short_side_px,
                        root,
                    ): object_id
                    for object_id, url in image_jobs
                }
                for future in as_completed(futures):
                    object_id = futures[future]
                    try:
                        result = future.result()
                        _, path, sha, width, height, status = result
                        final_path, duplicate_of = db.save_image(object_id, path, sha, width, height, status, run_id, utc_now())
                        if duplicate_of and final_path != path:
                            (root / path).unlink(missing_ok=True)
                        stats["downloaded"] += 1
                    except Exception as exc:
                        stats["failures"] += 1
                        db.failure(object_id, run_id, "image", repr(exc), utc_now())

        if mode == "full" and max_objects is None and not departments:
            db.mark_unseen_inactive(run_id, utc_now())
        finished = utc_now()
        status = "completed" if stats["failures"] == 0 else "completed_with_failures"
        db.finish_run(run_id, status, finished, stats)
        db.set_state("last_successful_sync", started)
        if mode == "bootstrap":
            db.set_state("bootstrap_queries", json.dumps(queries or settings.bootstrap_queries, ensure_ascii=False))
            db.set_state("bootstrap_departments", json.dumps(departments or []))
        if mode == "full" and max_objects is None and not departments:
            db.set_state("last_successful_full_scan", started)
        exports = export_all(db_path, root / "data" / "exports")
        return {"run_id": run_id, "mode": mode, "effective_since": effective_since, **stats, "exports": exports}
    except Exception:
        db.finish_run(run_id, "failed", utc_now(), stats)
        raise
    finally:
        db.close()
