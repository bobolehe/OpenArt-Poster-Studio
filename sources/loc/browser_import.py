from __future__ import annotations

import argparse
import base64
import hashlib
import json
import sys
import urllib.request
import uuid
from pathlib import Path

HERE = Path(__file__).resolve().parent
PROJECT_ROOT = HERE.parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import provider
from open_source_engine.database import Database
from open_source_engine.images import inspect_image, save_atomic
from open_source_engine.runner import now
from open_source_engine.storage import image_destination


def proxy_eval(target: str, expression: str, timeout: int = 90):
    request = urllib.request.Request(
        f"http://127.0.0.1:3456/eval?target={target}",
        data=expression.encode("utf-8"),
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        payload = json.loads(response.read().decode("utf-8"))
    if payload.get("error"):
        raise RuntimeError(str(payload["error"]))
    return payload.get("value")


def browser_fetch(target: str, url: str, output: Path, expected_size: int | None) -> dict:
    fetch_script = f"""(async()=>{{
      const r=await fetch({json.dumps(url)},{{credentials:'include'}});
      if(!r.ok) throw new Error(`HTTP ${{r.status}}`);
      const b=await r.arrayBuffer();
      window.__posterStudioBuffer=new Uint8Array(b);
      return JSON.stringify({{length:b.byteLength,type:r.headers.get('content-type')}});
    }})()"""
    info = json.loads(proxy_eval(target, fetch_script, timeout=180))
    total = int(info["length"])
    if expected_size and total != int(expected_size):
        raise RuntimeError(f"download size mismatch: expected {expected_size}, got {total}")
    output.parent.mkdir(parents=True, exist_ok=True)
    partial = output.with_suffix(output.suffix + ".part")
    chunk_size = 1024 * 1024
    with partial.open("wb") as handle:
        for start in range(0, total, chunk_size):
            end = min(total, start + chunk_size)
            chunk_script = f"""(()=>{{
              const a=window.__posterStudioBuffer,s={start},e={end};
              let binary='';
              for(let i=s;i<e;i+=32768) binary+=String.fromCharCode(...a.subarray(i,Math.min(e,i+32768)));
              return btoa(binary);
            }})()"""
            handle.write(base64.b64decode(proxy_eval(target, chunk_script, timeout=90)))
    partial.replace(output)
    return {"bytes": total, "content_type": info.get("type")}


def main() -> None:
    parser = argparse.ArgumentParser(description="Import browser-verified Library of Congress master TIFF files")
    parser.add_argument("--target", required=True, help="CDP proxy tab id whose current origin is https://tile.loc.gov")
    parser.add_argument("--records", type=Path, default=HERE / "data/browser_original_records.json")
    parser.add_argument("--limit", type=int, default=10)
    parser.add_argument("--download-dir", type=Path, default=Path("F:/Downloads"))
    args = parser.parse_args()

    records = json.loads(args.records.read_text(encoding="utf-8"))[: max(0, args.limit)]
    config = json.loads((HERE / "config.json").read_text(encoding="utf-8"))
    original_dir = HERE / "data/upstream/browser_master"
    db = Database(HERE / "data/loc_free_to_use.sqlite3")
    run_id = str(uuid.uuid4())
    stats = {"discovered_ids": 0, "fetched": 0, "changed": 0, "eligible": 0, "downloaded": 0, "failures": 0}
    db.begin_run(run_id, "browser_master_target_10", now(), {"limit": args.limit, "records": str(args.records)})
    results = []
    try:
        for record in records:
            object_id = str(record["id"])
            asset = record["best"]
            source_url = str(asset["url"])
            original = original_dir / f"{object_id}.tif"
            flattened = "master-" + source_url.split("/master/", 1)[-1].replace("/", "-")
            browser_download = args.download_dir / flattened
            try:
                if not original.is_file():
                    if browser_download.is_file() and browser_download.stat().st_size == int(asset.get("size") or 0):
                        original.parent.mkdir(parents=True, exist_ok=True)
                        original.write_bytes(browser_download.read_bytes())
                    else:
                        browser_fetch(args.target, source_url, original, int(asset.get("size") or 0) or None)
                source_data = original.read_bytes()
                converted, derivation = provider.download_image(source_url, object_id, HERE, config)
                sha, width, height, extension = inspect_image(converted)
                if min(width, height) < int(config.get("min_short_side_px", 1200)):
                    raise RuntimeError(f"master conversion is below resolution threshold: {width}x{height}")
                target, stored_path = image_destination(
                    HERE, "loc", "pending_edge_review", f"loc_{object_id}_{sha[:12]}{extension}"
                )
                save_atomic(target, converted)
                final_path, duplicate = db.save_image(
                    object_id, stored_path, sha, width, height,
                    "downloaded_resolution_passed", run_id, now(),
                )
                if duplicate and final_path != stored_path:
                    target.unlink(missing_ok=True)
                db.conn.execute(
                    "UPDATE objects SET primary_image_url=?,image_recipe=? WHERE object_id=?",
                    (source_url, "loc_master_tiff_to_jpeg_v1", object_id),
                )
                db.conn.commit()
                derivation["source_sha256"] = hashlib.sha256(source_data).hexdigest()
                db.save_derivation(object_id, source_url, final_path, sha, derivation, now())
                db.queue_completed(object_id, now())
                stats["downloaded"] += 1
                results.append({
                    "object_id": object_id, "source_url": source_url,
                    "source_bytes": len(source_data), "width": width, "height": height,
                    "image_path": final_path, "duplicate_of": duplicate,
                })
                print(json.dumps(results[-1], ensure_ascii=False), flush=True)
            except Exception as exc:
                stats["failures"] += 1
                db.failure(object_id, run_id, "browser_master", repr(exc), now())
                results.append({"object_id": object_id, "error": repr(exc)})
                print(json.dumps(results[-1], ensure_ascii=False), flush=True)
        status = "completed" if stats["failures"] == 0 else "completed_with_failures"
        db.finish_run(run_id, status, now(), stats)
        print(json.dumps({"run_id": run_id, "status": status, "stats": stats, "results": results}, ensure_ascii=False, indent=2))
    finally:
        db.close()


if __name__ == "__main__":
    main()
