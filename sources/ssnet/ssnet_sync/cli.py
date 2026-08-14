from __future__ import annotations

import argparse
import json
from pathlib import Path

from .config import Settings
from .database import Database
from .exports import export_all
from .sync import collect_selected_works, discover_authors, enrich_authors, run_auto
from .resolver import resolve_and_download
from .validation import build_validation_report


def main():
    parser = argparse.ArgumentParser(description="SS.NET author-first reference catalog sync")
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--config", type=Path)
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ["authors", "enrich", "works", "resolve", "auto"]:
        command = sub.add_parser(name)
        command.add_argument("--force", action="store_true")
        command.add_argument("--max-authors", type=int)
        command.add_argument("--max-downloads", type=int)
    sub.add_parser("export")
    sub.add_parser("validate")
    args = parser.parse_args()
    root = args.root.resolve()
    settings = Settings.from_file(args.config or root / "config.json")
    if args.command == "authors":
        result = discover_authors(root, settings, force=args.force, max_authors=args.max_authors)
    elif args.command == "enrich":
        result = enrich_authors(root, settings, force=args.force, max_authors=args.max_authors)
    elif args.command == "works":
        result = collect_selected_works(root, settings, force=args.force, max_authors=args.max_authors)
    elif args.command == "resolve":
        result = resolve_and_download(root, settings, max_items=args.max_downloads)
    elif args.command == "auto":
        result = run_auto(root, settings, force=args.force, max_authors=args.max_authors, max_downloads=args.max_downloads)
    elif args.command == "export":
        Database(root / "data" / "ssnet_reference.sqlite3").close()
        result = export_all(root / "data" / "ssnet_reference.sqlite3", root / "data" / "exports")
    else:
        result = build_validation_report(root)
    print(json.dumps(result, ensure_ascii=False, indent=2))
