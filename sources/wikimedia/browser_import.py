from __future__ import annotations

import argparse
import base64
import json
import sys
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
PROJECT_ROOT = HERE.parents[1]
sys.path[:0] = [str(PROJECT_ROOT), str(HERE)]

import provider
from open_source_engine.images import inspect_image


def proxy_eval(target: str, expression: str, timeout: int = 120):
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


def browser_fetch(target: str, url: str, output: Path) -> int:
    script = f"""(async()=>{{
      const r=await fetch({json.dumps(url)},{{credentials:'omit'}});
      if(!r.ok) throw new Error(`HTTP ${{r.status}}`);
      const b=await r.arrayBuffer();
      window.__posterStudioBuffer=new Uint8Array(b);
      return JSON.stringify({{length:b.byteLength,type:r.headers.get('content-type')}});
    }})()"""
    info = json.loads(proxy_eval(target, script, timeout=180))
    total = int(info["length"])
    output.parent.mkdir(parents=True, exist_ok=True)
    partial = output.with_suffix(output.suffix + ".part")
    with partial.open("wb") as handle:
        for start in range(0, total, 1024 * 1024):
            end = min(total, start + 1024 * 1024)
            chunk = f"""(()=>{{
              const a=window.__posterStudioBuffer,s={start},e={end};let binary='';
              for(let i=s;i<e;i+=32768) binary+=String.fromCharCode(...a.subarray(i,Math.min(e,i+32768)));
              return btoa(binary);
            }})()"""
            handle.write(base64.b64decode(proxy_eval(target, chunk)))
    partial.replace(output)
    return total


def main() -> None:
    parser = argparse.ArgumentParser(description="Import browser-verified Commons CC0 files into the trial manifest")
    parser.add_argument("--target", required=True, help="CDP proxy tab id on commons.wikimedia.org")
    parser.add_argument("--records", type=Path, default=HERE / "data/browser_selected_10_effect.json")
    args = parser.parse_args()

    config = json.loads((HERE / "config.json").read_text(encoding="utf-8"))
    selected = json.loads(args.records.read_text(encoding="utf-8"))
    manifest_path = HERE / str(config.get("browser_trial_manifest") or "data/browser_trial_records.json")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8")) if manifest_path.is_file() else {"records": []}
    existing = {str(record.get("pageid") or record.get("mediainfo_id")): record for record in manifest.get("records") or []}
    results = []

    for record in selected:
        row, _ = provider.normalize(record, config)
        if not row["is_eligible"]:
            results.append({"object_id": row["object_id"], "status": "rejected", "reason": row["eligibility_explanation"]})
            continue
        imageinfo = (record.get("imageinfo") or [{}])[0]
        mime = str(imageinfo.get("mime") or "").lower()
        extension = {"image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp", "image/tiff": ".tif"}.get(mime)
        if not extension:
            results.append({"object_id": row["object_id"], "status": "rejected", "reason": f"unsupported MIME {mime}"})
            continue
        relative = Path("data/browser_cache") / f"wikimedia_{row['object_id']}{extension}"
        output = HERE / relative
        size = output.stat().st_size if output.is_file() else browser_fetch(args.target, str(imageinfo["url"]), output)
        sha, width, height, actual_extension = inspect_image(output.read_bytes())
        expected = (int(imageinfo.get("width") or 0), int(imageinfo.get("height") or 0))
        if expected != (width, height):
            output.unlink(missing_ok=True)
            raise RuntimeError(f"dimension mismatch for {row['object_id']}: expected {expected}, got {(width, height)}")
        if min(width, height) < int(config.get("min_short_side_px", 1200)):
            output.unlink(missing_ok=True)
            raise RuntimeError(f"resolution below threshold for {row['object_id']}: {width}x{height}")
        if actual_extension != extension and not ({actual_extension, extension} <= {".jpg", ".jpeg"}):
            output.unlink(missing_ok=True)
            raise RuntimeError(f"file extension mismatch for {row['object_id']}: {actual_extension} vs {extension}")
        record["browser_cache_path"] = relative.as_posix()
        record["browser_capture_sha256"] = sha
        record["browser_capture_bytes"] = size
        record["canonical_url"] = imageinfo.get("descriptionurl")
        existing[str(row["object_id"])] = record
        results.append({"object_id": row["object_id"], "theme": record.get("theme"), "width": width, "height": height, "bytes": size, "sha256": sha})
        print(json.dumps(results[-1], ensure_ascii=False), flush=True)

    manifest.update({
        "source": "Wikimedia Commons",
        "captured_at": datetime.now(timezone.utc).isoformat(),
        "capture_method": "Commons Action API and original media read through the existing Chrome session; per-file metadata and bytes verified.",
        "license_scope": "Per-file CC0 only; search category alone never determines eligibility.",
        "records": list(existing.values()),
    })
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"imported": len(results), "manifest_records": len(existing), "results": results}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
