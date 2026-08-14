from __future__ import annotations

import json
import shutil
from open_source_engine.storage import storage_disk_path
import tarfile
import uuid
from email.utils import parsedate_to_datetime
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .client import AICClient
from .config import Settings
from .database import Database
from .exports import export_all
from .sync import download_one, normalized, utc_now


def _write_status(root: Path, data: dict) -> None:
    path = root / "data" / "exports" / "auto_status.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def _dump_check_due(value: str | None, hours: int) -> bool:
    if not value:
        return True
    try:
        previous = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return True
    return datetime.now(timezone.utc) - previous >= timedelta(hours=hours)


def _as_utc(value: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        parsed = parsedate_to_datetime(value)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _iso(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def refresh_live_changes(
    root: Path,
    db: Database,
    client: AICClient,
    settings: Settings,
    run_id: str,
    start: datetime,
    end: datetime,
) -> dict:
    """Overlay the dump with current API records changed in the source system.

    AIC search cannot page beyond 10,000 results. Time ranges are therefore
    bisected automatically until every query is within that documented limit.
    All changed artworks are fetched—not only currently public-domain ones—so
    rights revocations and removed image IDs are also applied locally.
    """
    processed = changed = eligible = failures = 0
    queued: list[int] = []
    intervals: list[tuple[datetime, datetime]] = [(start, end)]
    completed_intervals = 0
    while intervals:
        left, right = intervals.pop(0)
        first = client.changed_artworks_page(_iso(left), _iso(right), 1)
        pagination = first.get("pagination") or {}
        total = int(pagination.get("total") or 0)
        if total > 10_000:
            if right - left <= timedelta(minutes=1):
                raise RuntimeError(
                    f"AIC changed-artwork interval still exceeds 10,000 records: {_iso(left)} to {_iso(right)}"
                )
            middle = left + (right - left) / 2
            intervals[0:0] = [(left, middle), (middle, right)]
            print(
                "[live] " + json.dumps(
                    {
                        "split_range": [_iso(left), _iso(right)],
                        "total": total,
                        "pending_intervals": len(intervals),
                    },
                    ensure_ascii=False,
                ),
                flush=True,
            )
            continue
        total_pages = max(1, int(pagination.get("total_pages") or 1)) if total else 0
        for page_number in range(1, total_pages + 1):
            payload = first if page_number == 1 else client.changed_artworks_page(
                _iso(left), _iso(right), page_number
            )
            for record in payload.get("data") or []:
                try:
                    row, raw = normalized(record, settings, client)
                    was_changed, _ = db.save_record(row, raw, run_id, utc_now(), commit=False)
                    processed += 1
                    changed += int(was_changed)
                    eligible += int(row["is_eligible"])
                    current = db.object(row["object_id"])
                    image_path = root / current["image_path"] if current["image_path"] else None
                    has_current_local = bool(
                        current["image_status"] in {
                            "downloaded_resolution_passed", "downloaded_low_resolution"
                        }
                        and image_path is not None
                        and image_path.exists()
                    )
                    if row["is_eligible"] and not has_current_local:
                        queued.append(row["object_id"])
                except Exception as exc:
                    failures += 1
                    db.failure(
                        int(record["id"]) if record.get("id") else None,
                        run_id,
                        "live_overlay_record",
                        repr(exc),
                        utc_now(),
                        commit=False,
                    )
            db.conn.commit()
            progress = {
                "mode": "live_api_overlay",
                "range_start": _iso(start),
                "range_end": _iso(end),
                "completed_intervals": completed_intervals,
                "pending_intervals": len(intervals),
                "current_page": page_number,
                "current_pages": total_pages,
                "processed_metadata": processed,
                "changed_metadata": changed,
                "eligible_metadata": eligible,
            }
            _write_status(root, progress)
            print("[live] " + json.dumps(progress, ensure_ascii=False), flush=True)
        completed_intervals += 1
    if queued:
        db.enqueue(sorted(set(queued)), "live_api_overlay", utc_now(), reset=True)
    return {
        "live_range_start": _iso(start),
        "live_range_end": _iso(end),
        "live_metadata_records": processed,
        "live_metadata_changed": changed,
        "live_metadata_eligible": eligible,
        "live_metadata_failures": failures,
        "live_queued_images": len(set(queued)),
    }


def import_dump(root: Path, db: Database, client: AICClient, settings: Settings, run_id: str) -> dict:
    archive = root / "data" / "cache" / "artic-api-data.tar.bz2"
    client.download_dump(archive)
    processed = changed = eligible = failures = 0
    queued: list[int] = []
    now = utc_now()
    with tarfile.open(archive, mode="r:bz2") as bundle:
        for member in bundle:
            name = member.name.replace("\\", "/")
            if not member.isfile() or "/artworks/" not in f"/{name}" or not name.endswith(".json"):
                continue
            extracted = bundle.extractfile(member)
            if extracted is None:
                continue
            try:
                payload = json.load(extracted)
                record = payload.get("data", payload) if isinstance(payload, dict) else {}
                if not isinstance(record, dict) or not record.get("id"):
                    continue
                row, raw = normalized(record, settings, client)
                was_changed, _ = db.save_record(row, raw, run_id, now, commit=False)
                processed += 1
                changed += int(was_changed)
                eligible += int(row["is_eligible"])
                current = db.object(row["object_id"])
                image_path = root / current["image_path"] if current["image_path"] else None
                has_local = bool(
                    current["image_status"] in {"downloaded_resolution_passed", "downloaded_low_resolution"}
                    and image_path is not None
                    and image_path.exists()
                )
                if row["is_eligible"] and not has_local:
                    queued.append(row["object_id"])
                if processed % 500 == 0:
                    db.conn.commit()
                    _write_status(
                        root,
                        {
                            "mode": "metadata_dump_import",
                            "processed_metadata": processed,
                            "eligible_metadata": eligible,
                            "changed_metadata": changed,
                        },
                    )
            except Exception as exc:
                failures += 1
                db.failure(None, run_id, "dump_record", f"{name}: {exc!r}", utc_now(), commit=False)
    db.conn.commit()
    db.mark_unseen_inactive(run_id, utc_now())
    if queued:
        db.enqueue(queued, "metadata_dump_image", utc_now(), reset=True)
    return {"metadata_records": processed, "metadata_changed": changed, "metadata_eligible": eligible, "metadata_failures": failures, "queued_images": len(queued)}


def seed_trial(root: Path, db: Database, client: AICClient, settings: Settings, run_id: str, sample_size: int = 100) -> dict:
    records = client.public_domain_sample(sample_size)
    eligible_ids = []
    for record in records:
        row, raw = normalized(record, settings, client)
        db.save_record(row, raw, run_id, utc_now())
        if row["is_eligible"]:
            eligible_ids.append(row["object_id"])
    db.enqueue(eligible_ids, "api_trial", utc_now(), reset=True)
    return {"metadata_records": len(records), "metadata_eligible": len(eligible_ids), "queued_images": len(eligible_ids)}


def run_auto(root: Path, settings: Settings, max_items: int | None = None, trial: bool = False) -> dict:
    db_path = root / "data" / "artic_open_access.sqlite3"
    db = Database(db_path)
    client = AICClient(settings)
    started = utc_now()
    db.interrupt_running_runs(started)
    run_id = str(uuid.uuid4())
    mode = "api_trial" if trial else "full_dump_auto"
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
            remote: dict = {}
            imported_dump = False
            if _dump_check_due(db.state("last_dump_check"), settings.dump_check_hours):
                remote = client.remote_dump_info()
                db.set_state("last_dump_check", started)
                if db.state("dump_etag") != remote.get("etag") or db.state("full_dump_import_complete") != "true":
                    metadata_result = import_dump(root, db, client, settings, run_id)
                    imported_dump = True
                    db.set_state("dump_etag", remote.get("etag") or "unknown")
                    db.set_state("dump_last_modified", remote.get("last_modified") or "")
                    db.set_state("full_dump_import_complete", "true")
                    db.set_state("last_successful_metadata_import", started)
            if _dump_check_due(db.state("last_live_refresh"), settings.live_refresh_hours):
                anchor = None if imported_dump else db.state("last_live_refresh")
                if anchor:
                    live_start = _as_utc(anchor) - timedelta(days=1)
                else:
                    dump_modified = remote.get("last_modified") or db.state("dump_last_modified")
                    if not dump_modified:
                        raise RuntimeError("official dump timestamp is unavailable; cannot establish live refresh range")
                    live_start = _as_utc(str(dump_modified))
                live_end = datetime.now(timezone.utc) + timedelta(minutes=1)
                live_result = refresh_live_changes(
                    root, db, client, settings, run_id, live_start, live_end
                )
                metadata_result.update(live_result)
                db.set_state("last_live_refresh", started)

        dump_records = int(metadata_result.get("metadata_records", 0))
        live_records = int(metadata_result.get("live_metadata_records", 0))
        stats["discovered_ids"] = dump_records + live_records
        stats["fetched"] = dump_records + live_records
        stats["changed"] = int(metadata_result.get("metadata_changed", 0)) + int(
            metadata_result.get("live_metadata_changed", 0)
        )
        stats["eligible"] = int(metadata_result.get("metadata_eligible", 0)) + int(
            metadata_result.get("live_metadata_eligible", 0)
        )
        stats["failures"] += int(metadata_result.get("metadata_failures", 0)) + int(
            metadata_result.get("live_metadata_failures", 0)
        )
        db.retry_failed_queue(utc_now(), settings.queue_max_attempts)
        processed_this_run = 0
        while True:
            free_gb = shutil.disk_usage(storage_disk_path(root)).free / (1024**3)
            if free_gb < settings.minimum_free_disk_gb:
                raise RuntimeError(
                    f"automatic sync paused: free disk {free_gb:.2f} GB is below safety reserve {settings.minimum_free_disk_gb:.2f} GB"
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
                        client,
                        object_id,
                        current["primary_image_url"],
                        settings.min_short_side_px,
                        root,
                    )
                    _, path, sha, width, height, status = result
                    final_path, duplicate_of = db.save_image(object_id, path, sha, width, height, status, run_id, utc_now())
                    if duplicate_of and final_path != path:
                        (root / path).unlink(missing_ok=True)
                    db.queue_completed(object_id, utc_now())
                    stats["downloaded"] += 1
                except Exception as exc:
                    stats["failures"] += 1
                    db.failure(object_id, run_id, "image", repr(exc), utc_now())
                    db.queue_failed(object_id, repr(exc), utc_now(), settings.queue_max_attempts)
                processed_this_run += 1
                progress = {"run_id": run_id, "mode": mode, "processed_this_run": processed_this_run, "queue": db.queue_counts(), **stats, **metadata_result}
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
