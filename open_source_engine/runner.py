from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import uuid
from datetime import datetime, timezone
from pathlib import Path

from .database import Database
from .exports import export_all
from .images import inspect_image, save_atomic
from .storage import image_destination, resolve_stored_path, storage_disk_path


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def record_hash(raw: dict) -> tuple[str, str]:
    text = json.dumps(raw, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode("utf-8")).hexdigest(), text


def run_sync(root: Path, provider, config: dict, *, trial: bool, max_items: int | None, max_records: int | None) -> dict:
    db_path = root / "data" / provider.database_name
    db = Database(db_path)
    run_id = str(uuid.uuid4())
    started = now()
    stats = {"discovered_ids": 0, "fetched": 0, "changed": 0, "eligible": 0, "downloaded": 0, "failures": 0}
    stale_image_paths: dict[str, tuple[Path, str]] = {}
    configured_limit = config.get("max_downloads_per_run") if not trial and max_items is None else None
    effective_max_items = max_items if max_items is not None else (
        max(0, int(configured_limit)) if configured_limit is not None else None
    )
    db.begin_run(
        run_id,
        "trial" if trial else "auto",
        started,
        {
            "trial": trial,
            "max_items": max_items,
            "max_records": max_records,
            "effective_max_items": effective_max_items,
            "configured_download_limit": configured_limit,
        },
    )
    try:
        for source_record in provider.iter_records(root, config, trial=trial):
            if max_records is not None and stats["fetched"] >= max_records:
                break
            object_id = None
            try:
                row, raw = provider.normalize(source_record, config)
                object_id = str(row["object_id"])
                digest, raw_json = record_hash(raw)
                row["metadata_hash"] = digest
                previous = db.object(object_id)
                changed, remote_changed = db.save_record(row, raw_json, run_id, now(), commit=False)
                if remote_changed and previous and previous["image_path"]:
                    previous_stored = str(previous["image_path"])
                    stale_image_paths[object_id] = (resolve_stored_path(root, previous_stored), previous_stored)
                stats["discovered_ids"] += 1
                stats["fetched"] += 1
                stats["changed"] += int(changed)
                stats["eligible"] += int(row["is_eligible"])
                current = db.object(object_id)
                if current and current["manual_edge_review"] == "rejected":
                    db.conn.execute(
                        """UPDATE sync_queue SET status='completed',last_error='manual_rejected_skip',
                           updated_at=?,completed_at=? WHERE object_id=?""",
                        (now(), now(), object_id),
                    )
                    continue
                local = resolve_stored_path(root, str(current["image_path"] or ""))
                has_local = bool(current["image_path"] and local.is_file() and str(current["image_status"]).startswith("downloaded_"))
                if row["is_eligible"] and row["primary_image_url"] and (remote_changed or not has_local):
                    db.enqueue(object_id, "metadata_image", now(), reset=remote_changed, commit=False)
                if stats["fetched"] % int(config.get("metadata_commit_batch", 500)) == 0:
                    db.conn.commit()
            except Exception as exc:
                stats["failures"] += 1
                db.failure(object_id, run_id, "metadata", repr(exc), now())
        db.conn.commit()
        if not trial and max_records is None and getattr(provider, "mark_unseen_inactive", True):
            db.mark_unseen_inactive(run_id, now())

        db.retry_failed(now(), int(config.get("queue_max_attempts", 5)))
        processed = 0
        while effective_max_items is None or processed < effective_max_items:
            if shutil.disk_usage(storage_disk_path(root)).free / (1024 ** 3) < float(config.get("minimum_free_disk_gb", 10)):
                raise RuntimeError("free disk below configured reserve")
            batch = db.next_pending(
                min(
                    int(config.get("queue_batch_size", 10)),
                    (effective_max_items - processed) if effective_max_items is not None else 10,
                )
            )
            if not batch:
                break
            for object_id in batch:
                try:
                    row = db.object(object_id)
                    if row is not None and row["manual_edge_review"] == "rejected":
                        db.conn.execute(
                            """UPDATE sync_queue SET status='completed',last_error='manual_rejected_skip',
                               updated_at=?,completed_at=? WHERE object_id=?""",
                            (now(), now(), object_id),
                        )
                        db.conn.commit()
                        continue
                    if row is None or not row["is_eligible"] or not row["primary_image_url"]:
                        db.queue_completed(object_id, now())
                        continue
                    downloaded = provider.download_image(str(row["primary_image_url"]), object_id, root, config)
                    derivation = None
                    if isinstance(downloaded, tuple):
                        data, derivation = downloaded
                    else:
                        data = downloaded
                    sha, width, height, extension = inspect_image(data)
                    status = "downloaded_resolution_passed" if min(width, height) >= int(config.get("min_short_side_px", 1200)) else "downloaded_low_resolution"
                    folder = "pending_edge_review" if status.endswith("passed") else "review_low_resolution"
                    safe_id = "".join(c if c.isalnum() or c in "-_" else "_" for c in object_id)
                    target, stored_path = image_destination(
                        root, provider.source_id, folder, f"{provider.source_id}_{safe_id}_{sha[:12]}{extension}"
                    )
                    save_atomic(target, data)
                    final_path, duplicate = db.save_image(object_id, stored_path, sha, width, height, status, run_id, now())
                    if duplicate and final_path != stored_path:
                        target.unlink(missing_ok=True)
                    if derivation:
                        db.save_derivation(object_id, str(row["primary_image_url"]), final_path, sha, derivation, now())
                    stale = stale_image_paths.get(object_id)
                    if stale and stale[0] != resolve_stored_path(root, final_path):
                        stale_path, stale_stored = stale
                        references = db.conn.execute(
                            "SELECT COUNT(*) FROM objects WHERE image_path=?", (stale_stored,)
                        ).fetchone()[0]
                        if not references:
                            stale_path.unlink(missing_ok=True)
                    db.queue_completed(object_id, now())
                    stats["downloaded"] += 1
                except Exception as exc:
                    stats["failures"] += 1
                    db.failure(object_id, run_id, "image", repr(exc), now())
                    db.queue_failed(object_id, repr(exc), now(), int(config.get("queue_max_attempts", 5)))
                processed += 1
                if effective_max_items is not None and processed >= effective_max_items:
                    break
        queue = db.queue_counts()
        if max_items is not None and queue["pending"]:
            status = "partial_test_limit"
        elif configured_limit is not None and queue["pending"]:
            status = "partial_configured_download_limit"
        elif queue["failed"]:
            status = "completed_with_retryable_failures"
        else:
            status = "completed"
        db.finish_run(run_id, status, now(), stats)
        exports = export_all(db_path, root / "data/exports")
        return {"run_id": run_id, "status": status, "processed_this_run": processed, "queue": queue, **stats, "exports": exports}
    except BaseException:
        db.finish_run(run_id, "failed_or_interrupted", now(), stats)
        raise
    finally:
        db.close()


def main(provider) -> None:
    parser = argparse.ArgumentParser(description=f"Synchronize {provider.source_id} official open images")
    parser.add_argument("--root", type=Path, default=Path(provider.__file__).resolve().parent)
    sub = parser.add_subparsers(dest="command", required=True)
    auto = sub.add_parser("auto")
    auto.add_argument("--max-items", type=int)
    auto.add_argument("--max-records", type=int)
    trial = sub.add_parser("trial")
    trial.add_argument("--max-items", type=int, default=4)
    trial.add_argument("--max-records", type=int, default=100)
    sub.add_parser("export")
    args = parser.parse_args()
    root = args.root.resolve()
    config_path = root / "config.json"
    config = json.loads(config_path.read_text(encoding="utf-8"))
    if args.command == "export":
        db = Database(root / "data" / provider.database_name)
        db.close()
        result = export_all(root / "data" / provider.database_name, root / "data/exports")
    else:
        result = run_sync(root, provider, config, trial=args.command == "trial", max_items=args.max_items, max_records=args.max_records)
    print(json.dumps(result, ensure_ascii=False, indent=2))
