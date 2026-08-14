from __future__ import annotations

import json
import shutil
from open_source_engine.storage import storage_disk_path
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .client import MetClient
from .config import Settings
from .database import Database
from .exports import export_all
from .sync import _download_one, incremental_date, normalized, utc_now


def _due(last_value: str | None, days: int) -> bool:
    if not last_value:
        return True
    value = datetime.fromisoformat(last_value.replace("Z", "+00:00"))
    return datetime.now(timezone.utc) - value >= timedelta(days=days)


def _write_status(root: Path, data: dict) -> None:
    path = root / "data" / "exports" / "auto_status.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def run_auto(root: Path, settings: Settings, max_items: int | None = None) -> dict:
    """Run initial whole-collection sync or later incremental maintenance automatically."""
    db_path = root / "data" / "met_open_access.sqlite3"
    db = Database(db_path)
    client = MetClient(settings)
    started = utc_now()
    db.interrupt_running_runs(started)
    initial_complete = db.state("auto_initial_full_complete") == "true"
    mode = "auto_incremental" if initial_complete else "auto_initial_full"
    run_id = str(uuid.uuid4())
    stats = {
        "discovered_ids": 0,
        "fetched": 0,
        "changed": 0,
        "eligible": 0,
        "downloaded": 0,
        "failures": 0,
    }
    db.begin_run(run_id, mode, started, None, {"automatic": True, "max_items": max_items})
    effective_since: str | None = None
    try:
        if not initial_complete:
            if db.state("auto_initial_queue_seeded") != "true":
                ids = client.all_ids()
                stats["discovered_ids"] += db.enqueue(ids, "initial_full", utc_now(), reset=False)
                db.set_state("auto_initial_queue_seeded", "true")
                db.set_state("auto_initial_started_at", started)
            if db.state("auto_priority_queue_seeded_v2") != "true":
                db.reset_pending_priority(utc_now())
                for rank, department_id in enumerate(settings.auto_priority_department_ids):
                    priority_ids = client.all_ids([department_id])
                    db.prioritize(priority_ids, rank * 10, utc_now())
                db.set_state("auto_priority_queue_seeded", "true")
                db.set_state("auto_priority_queue_seeded_v2", "true")
        else:
            effective_since = incremental_date(db, None, settings.incremental_overlap_days)
            updated = client.all_ids(metadata_date=effective_since)
            stats["discovered_ids"] += db.enqueue(updated, "incremental_update", utc_now(), reset=True)
            if _due(db.state("last_full_id_reconcile"), settings.full_id_reconcile_days):
                current = set(client.all_ids())
                known = {int(r[0]) for r in db.conn.execute("SELECT object_id FROM objects")}
                stats["discovered_ids"] += db.enqueue(sorted(current - known), "full_id_reconcile_new", utc_now())
                db.deactivate_ids(known - current, run_id, utc_now())
                db.set_state("last_full_id_reconcile", started)

        db.retry_failed_queue(utc_now(), settings.queue_max_attempts)
        processed_this_run = 0
        while True:
            free_gb = shutil.disk_usage(storage_disk_path(root)).free / (1024**3)
            if free_gb < settings.minimum_free_disk_gb:
                raise RuntimeError(
                    f"automatic sync paused: free disk {free_gb:.2f} GB is below "
                    f"the safety reserve {settings.minimum_free_disk_gb:.2f} GB"
                )
            remaining = None if max_items is None else max_items - processed_this_run
            if remaining is not None and remaining <= 0:
                break
            batch_size = settings.queue_batch_size if remaining is None else min(settings.queue_batch_size, remaining)
            ids = db.next_queue_batch(batch_size)
            if not ids:
                break
            image_jobs: list[tuple[int, str]] = []
            with ThreadPoolExecutor(max_workers=max(1, settings.metadata_workers)) as pool:
                futures = {pool.submit(client.object, object_id): object_id for object_id in ids}
                for future in as_completed(futures):
                    object_id = futures[future]
                    try:
                        row, raw = normalized(future.result(), settings)
                        changed, _ = db.save_record(row, raw, run_id, utc_now())
                        stats["fetched"] += 1
                        stats["changed"] += int(changed)
                        stats["eligible"] += int(row["is_eligible"])
                        current = db.object(object_id)
                        if not row["is_eligible"]:
                            db.queue_completed(object_id, utc_now())
                            continue
                        current_path = root / current["image_path"] if current["image_path"] else None
                        downloaded = (
                            current["image_status"] in ("downloaded_resolution_passed", "downloaded_low_resolution")
                            and current_path is not None
                            and current_path.exists()
                        )
                        if downloaded:
                            db.queue_completed(object_id, utc_now())
                        else:
                            image_jobs.append((object_id, row["primary_image_url"]))
                    except Exception as exc:
                        stats["failures"] += 1
                        db.failure(object_id, run_id, "metadata", repr(exc), utc_now())
                        db.queue_failed(object_id, repr(exc), utc_now(), settings.queue_max_attempts)

            if image_jobs:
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
                            _, path, sha, width, height, status = future.result()
                            final_path, duplicate_of = db.save_image(object_id, path, sha, width, height, status, run_id, utc_now())
                            if duplicate_of and final_path != path:
                                (root / path).unlink(missing_ok=True)
                            db.queue_completed(object_id, utc_now())
                            stats["downloaded"] += 1
                        except Exception as exc:
                            stats["failures"] += 1
                            db.failure(object_id, run_id, "image", repr(exc), utc_now())
                            db.queue_failed(object_id, repr(exc), utc_now(), settings.queue_max_attempts)
            processed_this_run += len(ids)
            queue = db.queue_counts()
            progress = {
                "run_id": run_id,
                "mode": mode,
                "processed_this_run": processed_this_run,
                "queue": queue,
                **stats,
            }
            _write_status(root, progress)
            print("[auto] " + json.dumps(progress, ensure_ascii=False), flush=True)

        queue = db.queue_counts()
        stopped_by_limit = max_items is not None and processed_this_run >= max_items and queue["pending"] > 0
        if not stopped_by_limit and queue["pending"] == 0 and queue["failed"] == 0:
            if not initial_complete:
                db.set_state("auto_initial_full_complete", "true")
                db.set_state("last_full_id_reconcile", started)
            db.set_state("last_successful_sync", started)
        if stopped_by_limit:
            status = "partial_test_limit"
        elif queue["failed"]:
            status = "completed_with_retryable_failures"
        elif queue["dead"]:
            status = "completed_with_dead_items"
        else:
            status = "completed"
        db.finish_run(run_id, status, utc_now(), stats)
        exports = export_all(db_path, root / "data" / "exports")
        result = {
            "run_id": run_id,
            "mode": mode,
            "status": status,
            "effective_since": effective_since,
            "processed_this_run": processed_this_run,
            "queue": queue,
            **stats,
            "exports": exports,
        }
        _write_status(root, result)
        return result
    except BaseException:
        db.finish_run(run_id, "failed_or_interrupted", utc_now(), stats)
        raise
    finally:
        db.close()
