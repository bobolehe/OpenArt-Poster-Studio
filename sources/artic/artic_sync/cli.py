from __future__ import annotations

import argparse
import json
from pathlib import Path

from .auto import run_auto
from .config import Settings
from .database import Database
from .exports import export_all
from .sync import utc_now


def parser() -> argparse.ArgumentParser:
    command = argparse.ArgumentParser(description="Synchronize Art Institute of Chicago CC0 metadata and images")
    command.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    command.add_argument("--config", type=Path)
    sub = command.add_subparsers(dest="command", required=True)
    auto = sub.add_parser("auto", help="use the official full data dump and continue the image queue")
    auto.add_argument("--max-items", type=int, help=argparse.SUPPRESS)
    trial = sub.add_parser("trial", help="small real-API test without downloading the full dump")
    trial.add_argument("--max-items", type=int, default=6)
    review = sub.add_parser("review")
    review.add_argument("--object-id", type=int, required=True)
    review.add_argument("--decision", choices=["approved", "rejected"], required=True)
    review.add_argument("--note")
    sub.add_parser("export")
    return command


def main() -> None:
    args = parser().parse_args()
    root = args.root.resolve()
    settings = Settings.from_file(args.config or root / "config.json")
    db_path = root / "data" / "artic_open_access.sqlite3"
    if args.command == "auto":
        result = run_auto(root, settings, max_items=args.max_items, trial=False)
    elif args.command == "trial":
        result = run_auto(root, settings, max_items=args.max_items, trial=True)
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
