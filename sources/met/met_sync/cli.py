from __future__ import annotations

import argparse
import json
from pathlib import Path

from .config import Settings
from .auto import run_auto
from .database import Database
from .exports import export_all
from .sync import run_sync, utc_now


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Synchronize The Met Open Access metadata and images")
    p.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    p.add_argument("--config", type=Path)
    sub = p.add_subparsers(dest="command", required=True)

    auto = sub.add_parser("auto", help="automatically sync the entire collection and later updates")
    auto.add_argument("--max-items", type=int, help=argparse.SUPPRESS)

    sync = sub.add_parser("sync")
    sync.add_argument("--mode", choices=["bootstrap", "incremental", "full"], default="bootstrap")
    sync.add_argument("--query", action="append", default=[])
    sync.add_argument("--department", type=int, action="append", default=[])
    sync.add_argument("--since")
    sync.add_argument("--max-objects", type=int)
    sync.add_argument("--download-images", action="store_true")

    review = sub.add_parser("review")
    review.add_argument("--object-id", type=int, required=True)
    review.add_argument("--decision", choices=["approved", "rejected"], required=True)
    review.add_argument("--note")

    sub.add_parser("export")
    return p


def main() -> None:
    args = parser().parse_args()
    root = args.root.resolve()
    config_path = args.config or root / "config.json"
    settings = Settings.from_file(config_path)
    db_path = root / "data" / "met_open_access.sqlite3"
    if args.command == "auto":
        result = run_auto(root, settings, max_items=args.max_items)
    elif args.command == "sync":
        result = run_sync(
            root=root,
            settings=settings,
            mode=args.mode,
            queries=args.query,
            departments=args.department,
            since=args.since,
            max_objects=args.max_objects,
            download_images=args.download_images,
        )
    elif args.command == "review":
        db = Database(db_path)
        try:
            db.review(args.object_id, args.decision, args.note, utc_now())
        finally:
            db.close()
        result = export_all(db_path, root / "data" / "exports")
    else:
        db = Database(db_path)
        db.close()
        result = export_all(db_path, root / "data" / "exports")
    print(json.dumps(result, ensure_ascii=False, indent=2))
