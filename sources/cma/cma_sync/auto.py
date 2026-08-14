from __future__ import annotations

import json
import shutil
from open_source_engine.storage import storage_disk_path
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .client import CMAClient
from .config import Settings
from .database import Database
from .exports import export_all
from .sync import download_one, normalized, utc_now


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


def _iso(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _save_page(
    root: Path,
    db: Database,
    client: CMAClient,
    settings: Settings,
    run_id: str,
    records: list[dict],
    *,
    mode: str,
    processed: int,
    total: int,
) -> tuple[int, int, list[int], int]:
    changed = eligible = failures = 0
    queued: list[int] = []
    for record in records:
        try:
            row, raw = normalized(record, settings, client)
            was_changed, _ = db.save_record(row, raw, run_id, utc_now(), commit=False)
            changed += int(was_changed)
            eligible += int(row["is_eligible"])
            current = db.object(row["object_id"])
            image_path = root / current["image_path"] if current["image_path"] else None
            has_local = bool(
                current["image_status"] in {
                    "downloaded_resolution_passed", "downloaded_low_resolution"
                }
                and image_path is not None
                and image_path.exists()
            )
            if row["is_eligible"] and not has_local:
                queued.append(row["object_id"])
        except Exception as exc:
            failures += 1
            db.failure(
                int(record["id"]) if record.get("id") else None,
                run_id,
                f"{mode}_record",
                repr(exc),
                utc_now(),
                commit=False,
            )
    db.conn.commit()
    progress = {
        "mode": mode,
        "processed_metadata": processed + len(records),
        "total_metadata": total,
        "changed_this_page": changed,
        "eligible_this_page": eligible,
        "failures_this_page": failures,
    }
    _write_status(root, progress)
    print("[metadata] " + json.dumps(progress, ensure_ascii=False), flush=True)
    return changed, eligible, queued, failures


def import_all_metadata(
    root: Path, db: Database, client: CMAClient, settings: Settings, run_id: str
) -> dict:
    skip = processed = changed = eligible = failures = 0
    queued: list[int] = []
    total: int | None = None
    while total is None or skip < total:
        payload = client.artworks_page(skip, settings.metadata_page_size)
        records = list(payload.get("data") or [])
        page_total = int((payload.get("info") or {}).get("total") or 0)
        total = page_total if total is None else max(total, page_total)
        if not records:
            if skip < total:
                raise RuntimeError(f"CMA API returned an empty page at skip={skip}, total={total}")
            break
        c, e, q, f = _save_page(
            root, db, client, settings, run_id, records,
            mode="full_metadata_import", processed=processed, total=total,
        )
        processed += len(records)
        changed += c
        eligible += e
        failures += f
        queued.extend(q)
        skip += len(records)
    db.mark_unseen_inactive(run_id, utc_now())
    if queued:
        db.enqueue(sorted(set(queued)), "full_metadata_image", utc_now(), reset=True)
    return {
        "metadata_records": processed,
        "metadata_changed": changed,
        "metadata_eligible": eligible,
        "metadata_failures": failures,
        "queued_images": len(set(queued)),
        "remote_total": total or 0,
    }


def import_incremental_metadata(
    root: Path,
    db: Database,
    client: CMAClient,
    settings: Settings,
    run_id: str,
    since: str,
) -> dict:
    skip = processed = changed = eligible = failures = 0
    queued: list[int] = []
    total: int | None = None
    while total is None or skip < total:
        payload = client.artworks_page(skip, settings.metadata_page_size, updated_since=since)
        records = list(payload.get("data") or [])
        page_total = int((payload.get("info") or {}).get("total") or 0)
        total = page_total if total is None else max(total, page_total)
        if not records:
            break
        c, e, q, f = _save_page(
            root, db, client, settings, run_id, records,
            mode="incremental_metadata_import", processed=processed, total=total,
        )
        processed += len(records)
        changed += c
        eligible += e
        failures += f
        queued.extend(q)
        skip += len(records)
    if queued:
        db.enqueue(sorted(set(queued)), "incremental_metadata_image", utc_now(), reset=True)
    return {
        "incremental_since": since,
        "incremental_records": processed,
        "incremental_changed": changed,
        "incremental_eligible": eligible,
        "incremental_failures": failures,
        "incremental_queued_images": len(set(queued)),
    }


def seed_trial(
    root: Path,
    db: Database,
    client: CMAClient,
    settings: Settings,
    run_id: str,
    sample_size: int = 100,
) -> dict:
    records = client.public_domain_sample(sample_size)
    eligible_ids = []
    for record in records:
        row, raw = normalized(record, settings, client)
        db.save_record(row, raw, run_id, utc_now())
        if row["is_eligible"]:
            eligible_ids.append(row["object_id"])
    db.enqueue(eligible_ids, "api_trial", utc_now(), reset=True)
    return {
        "metadata_records": len(records),
        "metadata_eligible": len(eligible_ids),
        "queued_images": len(eligible_ids),
    }


def run_auto(root: Path, settings: Settings, max_items: int | None = None, trial: bool = False) -> dict:
    db_path = root / "data" / "cma_open_access.sqlite3"
    db = Database(db_path)
    client = CMAClient(settings)
    started = utc_now()
    db.interrupt_running_runs(started)
    run_id = str(uuid.uuid4())
    mode = "api_trial" if trial else "cma_api_auto"
    stats = {
        "discovered_ids": 0, "fetched": 0, "changed": 0,
        "eligible": 0, "downloaded": 0, "failures": 0,
    }
    db.begin_run(run_id, mode, started, None, {"automatic": True, "max_items": max_items, "trial": trial})
    metadata_result: dict = {}
    try:
        if trial:
            metadata_result = seed_trial(root, db, client, settings, run_id)
        else:
            object_count = int(db.conn.execute("SELECT COUNT(*) FROM objects").fetchone()[0])
            full_due = object_count == 0 or _refresh_due(
                db.state("last_full_refresh"), settings.full_refresh_days * 24
            )
            if full_due:
                metadata_result = import_all_metadata(root, db, client, settings, run_id)
                db.set_state("last_full_refresh", started)
                incremental_start = started
            else:
                previous = db.state("last_incremental_refresh") or db.state("last_full_refresh") or started
                try:
                    parsed = datetime.fromisoformat(previous.replace("Z", "+00:00"))
                    incremental_start = _iso(parsed - timedelta(days=1))
                except ValueError:
                    incremental_start = previous
            if full_due or _refresh_due(
                db.state("last_incremental_refresh"), settings.incremental_refresh_hours
            ):
                incremental_result = import_incremental_metadata(
                    root, db, client, settings, run_id, incremental_start
                )
                metadata_result.update(incremental_result)
                db.set_state("last_incremental_refresh", started)

        base_records = int(metadata_result.get("metadata_records", 0))
        inc_records = int(metadata_result.get("incremental_records", 0))
        stats["discovered_ids"] = base_records + inc_records
        stats["fetched"] = base_records + inc_records
        stats["changed"] = int(metadata_result.get("metadata_changed", 0)) + int(
            metadata_result.get("incremental_changed", 0)
        )
        stats["eligible"] = int(metadata_result.get("metadata_eligible", 0)) + int(
            metadata_result.get("incremental_eligible", 0)
        )
        stats["failures"] += int(metadata_result.get("metadata_failures", 0)) + int(
            metadata_result.get("incremental_failures", 0)
        )

        db.retry_failed_queue(utc_now(), settings.queue_max_attempts)
        processed_this_run = 0
        while True:
            free_gb = shutil.disk_usage(storage_disk_path(root)).free / (1024**3)
            if free_gb < settings.minimum_free_disk_gb:
                raise RuntimeError(
                    f"automatic sync paused: free disk {free_gb:.2f} GB is below safety reserve "
                    f"{settings.minimum_free_disk_gb:.2f} GB"
                )
            if max_items is not None and processed_this_run >= max_items:
                break
            batch_limit = settings.queue_batch_size
            if max_items is not None:
                batch_limit = min(batch_limit, max_items - processed_this_run)
            object_ids = db.next_queue_batch(batch_limit)
            if not object_ids:
                break
            for object_id in object_ids:
                try:
                    current = db.object(object_id)
                    if current is None or not current["is_eligible"] or not current["primary_image_url"]:
                        db.queue_completed(object_id, utc_now())
                        continue
                    result = download_one(
                        client, object_id, current["primary_image_url"], settings.min_short_side_px, root
                    )
                    _, path, sha, width, height, status = result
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
                processed_this_run += 1
                progress = {
                    "run_id": run_id, "mode": mode, "processed_this_run": processed_this_run,
                    "queue": db.queue_counts(), **stats, **metadata_result,
                }
                _write_status(root, progress)
                print("[auto] " + json.dumps(progress, ensure_ascii=False), flush=True)
                if max_items is not None and processed_this_run >= max_items:
                    break

        queue = db.queue_counts()
        partial = max_items is not None and processed_this_run >= max_items and queue["pending"] > 0
        status = "partial_test_limit" if partial else "completed_with_retryable_failures" if queue["failed"] else "completed"
        if status == "completed":
            db.set_state("last_successful_sync", started)
        db.finish_run(run_id, status, utc_now(), stats)
        exports = export_all(db_path, root / "data" / "exports")
        result = {
            "run_id": run_id, "mode": mode, "status": status,
            "processed_this_run": processed_this_run, "queue": queue,
            **stats, **metadata_result, "exports": exports,
        }
        _write_status(root, result)
        return result
    except BaseException:
        db.finish_run(run_id, "failed_or_interrupted", utc_now(), stats)
        raise
    finally:
        client.close()
        db.close()
