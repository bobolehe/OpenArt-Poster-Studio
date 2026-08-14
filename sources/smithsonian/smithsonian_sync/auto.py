from __future__ import annotations

import json
import shutil
from open_source_engine.storage import storage_disk_path
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .client import SourceFile, SmithsonianClient
from .config import Settings
from .database import Database
from .exports import export_all
from .sync import download_one, normalized, utc_now


TRIAL_UNIT_PRIORITY = ["SAAM", "FSG", "NPG", "NMAFA", "CHNDM", "SIA", "SIL", "NMAH", "ACM"]


def _write_status(root: Path, data: dict) -> None:
    path = root / "data" / "exports" / "auto_status.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def _refresh_due(value: str | None, hours: int) -> bool:
    if not value:
        return True
    try:
        previous = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return True
    return datetime.now(timezone.utc) - previous >= timedelta(hours=hours)


def refresh_manifest(
    root: Path, db: Database, client: SmithsonianClient, settings: Settings, run_id: str, *, force: bool = False
) -> dict:
    if not force and not _refresh_due(db.state("last_manifest_refresh"), settings.manifest_refresh_hours):
        total = db.conn.execute("SELECT COUNT(*) FROM source_files WHERE status<>'removed'").fetchone()[0]
        changed = db.conn.execute(
            "SELECT COUNT(*) FROM source_files WHERE status<>'removed' AND (processed_etag IS NULL OR processed_etag<>etag OR status<>'completed')"
        ).fetchone()[0]
        return {"manifest_files": int(total), "manifest_changed": int(changed), "manifest_cached": True}
    sources = client.list_metadata_files()
    result = db.save_manifest(sources, run_id, utc_now())
    result["manifest_bytes"] = sum(x.size for x in sources)
    result["manifest_cached"] = False
    db.set_state("last_manifest_refresh", utc_now())
    return result


def _trial_sources(db: Database, max_files: int) -> list:
    rows = db.pending_sources()
    rank = {unit: i for i, unit in enumerate(TRIAL_UNIT_PRIORITY)}
    eligible = [row for row in rows if str(row["unit_code"]) in rank]
    eligible.sort(key=lambda row: (rank[str(row["unit_code"])], int(row["size"]), str(row["source_key"])))
    return eligible[:max_files]


def process_source(
    root: Path,
    db: Database,
    client: SmithsonianClient,
    settings: Settings,
    run_id: str,
    source,
) -> dict:
    source_key = str(source["source_key"])
    scan_token = f"{run_id}:{source['etag']}"
    records = changed = eligible = failures = 0
    queued: list[str] = []
    db.begin_source(source_key)
    try:
        source_file = SourceFile(
            key=source_key,
            url=str(source["source_url"]),
            etag=str(source["etag"]),
            last_modified=str(source["last_modified"] or ""),
            size=int(source["size"]),
            unit_code=str(source["unit_code"]),
        )
        for line_number, record, raw_line, parse_error in client.iter_json_lines(source_file):
            if parse_error or record is None:
                failures += 1
                db.failure(None, run_id, f"metadata_json:{source_key}:{line_number}", parse_error or "invalid record", utc_now(), commit=False)
                continue
            records += 1
            try:
                row, raw = normalized(
                    record,
                    settings,
                    client,
                    source_key=source_key,
                    source_scan_token=scan_token,
                )
                row["metadata_date"] = str(source["last_modified"] or "") or None
                was_changed, _ = db.save_record(row, raw, run_id, utc_now(), commit=False)
                changed += int(was_changed)
                eligible += int(row["is_eligible"])
                current = db.object(row["object_id"])
                image_path = root / current["image_path"] if current and current["image_path"] else None
                has_local = bool(
                    current
                    and current["image_status"] in {"downloaded_resolution_passed", "downloaded_low_resolution"}
                    and image_path is not None
                    and image_path.exists()
                )
                if row["is_eligible"] and not has_local:
                    queued.append(row["object_id"])
            except Exception as exc:
                failures += 1
                object_id = str(record.get("id") or "") or None
                db.failure(object_id, run_id, f"metadata_record:{source_key}:{line_number}", repr(exc), utc_now(), commit=False)
            if records % 250 == 0:
                db.conn.commit()
        db.conn.commit()
        db.finish_source(
            source_key, str(source["etag"]), scan_token, records, eligible, failures, run_id, utc_now()
        )
        if queued:
            db.enqueue(sorted(set(queued)), "smithsonian_s3_image", utc_now(), reset=True)
        result = {
            "source_key": source_key,
            "source_records": records,
            "source_changed": changed,
            "source_eligible": eligible,
            "source_failures": failures,
            "source_queued": len(set(queued)),
        }
        print("[metadata] " + json.dumps(result, ensure_ascii=False), flush=True)
        return result
    except BaseException as exc:
        db.conn.rollback()
        db.fail_source(source_key, repr(exc))
        raise


def import_changed_sources(
    root: Path,
    db: Database,
    client: SmithsonianClient,
    settings: Settings,
    run_id: str,
    *,
    trial: bool = False,
    after_source=None,
) -> dict:
    if trial:
        sources = _trial_sources(db, settings.trial_max_source_files)
    else:
        sources = db.pending_sources()
    totals = {
        "source_files_selected": len(sources), "source_files_processed": 0,
        "metadata_records": 0, "metadata_changed": 0, "metadata_eligible": 0,
        "metadata_failures": 0, "queued_images": 0, "source_file_failures": 0,
    }
    for index, source in enumerate(sources, 1):
        try:
            result = process_source(root, db, client, settings, run_id, source)
            totals["source_files_processed"] += 1
            totals["metadata_records"] += result["source_records"]
            totals["metadata_changed"] += result["source_changed"]
            totals["metadata_eligible"] += result["source_eligible"]
            totals["metadata_failures"] += result["source_failures"]
            totals["queued_images"] += result["source_queued"]
        except Exception as exc:
            totals["source_file_failures"] += 1
            totals["metadata_failures"] += 1
            db.failure(None, run_id, f"source_file:{source['source_key']}", repr(exc), utc_now())
        progress = {"mode": "trial" if trial else "full", "source_index": index, **totals}
        _write_status(root, progress)
        if after_source is not None:
            after_source(progress)
        if trial and (
            totals["metadata_records"] >= settings.trial_metadata_limit
            or db.queue_counts()["pending"] >= 24
        ):
            break
    return totals


def _download_images(
    root: Path,
    db: Database,
    client: SmithsonianClient,
    settings: Settings,
    run_id: str,
    mode: str,
    stats: dict,
    progress_context,
    *,
    limit: int | None,
) -> int:
    processed = 0
    while limit is None or processed < limit:
        free_gb = shutil.disk_usage(storage_disk_path(root)).free / (1024**3)
        if free_gb < settings.minimum_free_disk_gb:
            raise RuntimeError(
                f"automatic sync paused: free disk {free_gb:.2f} GB is below reserve {settings.minimum_free_disk_gb:.2f} GB"
            )
        batch_limit = settings.queue_batch_size
        if limit is not None:
            batch_limit = min(batch_limit, limit - processed)
        if batch_limit <= 0:
            break
        object_ids = db.next_queue_batch(batch_limit)
        if not object_ids:
            break
        for object_id in object_ids:
            try:
                current = db.object(object_id)
                if current is None or not current["is_eligible"] or not current["primary_image_url"]:
                    db.queue_completed(object_id, utc_now())
                    continue
                _, path, sha, width, height, status = download_one(
                    client, object_id, current["primary_image_url"], settings.min_short_side_px, root
                )
                final_path, duplicate_of = db.save_image(
                    object_id, path, sha, width, height, status, run_id, utc_now()
                )
                if duplicate_of and final_path != path:
                    (root / path).unlink(missing_ok=True)
                db.queue_completed(object_id, utc_now())
                stats["downloaded"] += 1
            except Exception as exc:
                stats["failures"] += 1
                db.failure(object_id, run_id, "image", repr(exc), utc_now())
                db.queue_failed(object_id, repr(exc), utc_now(), settings.queue_max_attempts)
            processed += 1
            progress = {
                "run_id": run_id, "mode": mode, "processed_this_batch": processed,
                "queue": db.queue_counts(), **stats, **(progress_context() or {}),
            }
            _write_status(root, progress)
            print("[auto] " + json.dumps(progress, ensure_ascii=False), flush=True)
            if limit is not None and processed >= limit:
                break
    return processed


def run_auto(root: Path, settings: Settings, max_items: int | None = None, trial: bool = False) -> dict:
    db_path = root / "data" / "smithsonian_open_access.sqlite3"
    db = Database(db_path)
    client = SmithsonianClient(settings)
    started = utc_now()
    db.interrupt_running_runs(started)
    run_id = str(uuid.uuid4())
    mode = "smithsonian_s3_trial" if trial else "smithsonian_s3_auto"
    stats = {"discovered_ids": 0, "fetched": 0, "changed": 0, "eligible": 0, "downloaded": 0, "failures": 0}
    db.begin_run(run_id, mode, started, None, {"automatic": True, "max_items": max_items, "trial": trial})
    metadata_result: dict = {}
    try:
        manifest_result = refresh_manifest(root, db, client, settings, run_id, force=trial)
        processed_this_run = 0

        def remaining_limit(cap: int | None = None) -> int | None:
            if max_items is None:
                return cap
            remaining = max(0, max_items - processed_this_run)
            return remaining if cap is None else min(remaining, cap)

        # Resume already discovered images immediately, so the review screen keeps
        # receiving work while the large first metadata scan continues.
        if not trial:
            limit = remaining_limit(settings.queue_batch_size)
            processed_this_run += _download_images(
                root, db, client, settings, run_id, mode, stats,
                lambda: {**manifest_result, **metadata_result}, limit=limit,
            )

        latest_metadata_progress: dict = {}

        def after_source(progress: dict) -> None:
            nonlocal processed_this_run, latest_metadata_progress
            latest_metadata_progress = progress
            limit = remaining_limit(2)
            if limit == 0:
                return
            processed_this_run += _download_images(
                root, db, client, settings, run_id, mode, stats,
                lambda: {**manifest_result, **latest_metadata_progress}, limit=limit,
            )

        metadata_result = import_changed_sources(
            root, db, client, settings, run_id, trial=trial, after_source=after_source
        )
        stats["discovered_ids"] = int(metadata_result.get("metadata_records", 0))
        stats["fetched"] = stats["discovered_ids"]
        stats["changed"] = int(metadata_result.get("metadata_changed", 0))
        stats["eligible"] = int(metadata_result.get("metadata_eligible", 0))
        stats["failures"] += int(metadata_result.get("metadata_failures", 0))

        db.retry_failed_queue(utc_now(), settings.queue_max_attempts)
        limit = remaining_limit(None)
        processed_this_run += _download_images(
            root, db, client, settings, run_id, mode, stats,
            lambda: {**manifest_result, **metadata_result}, limit=limit,
        )

        queue = db.queue_counts()
        pending_sources = db.conn.execute(
            "SELECT COUNT(*) FROM source_files WHERE status<>'removed' AND (processed_etag IS NULL OR processed_etag<>etag OR status<>'completed')"
        ).fetchone()[0]
        partial = trial or (max_items is not None and (queue["pending"] > 0 or pending_sources > 0))
        if partial:
            status = "partial_test_limit"
        elif metadata_result.get("source_file_failures") or queue["failed"]:
            status = "completed_with_retryable_failures"
        else:
            status = "completed"
            db.set_state("last_successful_sync", started)
        db.finish_run(run_id, status, utc_now(), stats)
        exports = export_all(db_path, root / "data" / "exports")
        result = {
            "run_id": run_id, "mode": mode, "status": status,
            "processed_this_run": processed_this_run, "pending_source_files": int(pending_sources),
            "queue": queue, **stats, **manifest_result, **metadata_result, "exports": exports,
        }
        _write_status(root, result)
        return result
    except BaseException:
        db.finish_run(run_id, "failed_or_interrupted", utc_now(), stats)
        raise
    finally:
        client.close()
        db.close()
