from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

from .catalog import sync_catalog
from .config import Settings
from .server import HubService


def main() -> None:
    parser = argparse.ArgumentParser(description="OpenArt Poster Studio")
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    sub = parser.add_subparsers(dest="command", required=True)
    imp = sub.add_parser("import", help="import all embedded source databases into the unified catalog")
    imp.add_argument("--source", default="all")
    sync = sub.add_parser("sync", help="run one or all embedded collectors")
    sync.add_argument("--source", default="all")
    sub.add_parser("export")
    args = parser.parse_args()
    root = args.root.resolve()
    settings = Settings.from_file(root / "config.json")
    if args.command == "import":
        result = sync_catalog(root, settings, None if args.source == "all" else args.source)
    elif args.command == "sync":
        selected = settings.sources if args.source == "all" else [settings.source(args.source)]
        runs = []
        for source in selected:
            completed = subprocess.run([sys.executable, str(source.root(root) / "run.py"), "auto"], cwd=source.root(root))
            runs.append({"source_id": source.source_id, "exit_code": completed.returncode})
        result = {"runs": runs, "catalog": sync_catalog(root, settings)}
    else:
        service = HubService(root, settings)
        try:
            result = service.export()
        finally:
            service.close()
    print(json.dumps(result, ensure_ascii=False, indent=2))
