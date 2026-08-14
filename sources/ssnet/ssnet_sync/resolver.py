from __future__ import annotations

import hashlib
import json
import re
import shutil
import sqlite3
import sys
import time
import unicodedata
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from PIL import Image
from open_source_engine.storage import image_destination, resolve_stored_path, storage_disk_path

from .config import Settings
from .database import Database


SOURCE_DATABASES = {
    "met": ("sources/met", "data/met_open_access.sqlite3"),
    "artic": ("sources/artic", "data/artic_open_access.sqlite3"),
    "cma": ("sources/cma", "data/cma_open_access.sqlite3"),
    "smithsonian": ("sources/smithsonian", "data/smithsonian_open_access.sqlite3"),
}

SOURCE_ALIASES = {
    "met": ["metropolitan museum", "大都會美術館"],
    "artic": ["art institute of chicago", "芝加哥藝術博物館"],
    "cma": ["cleveland museum", "克里夫蘭藝術博物館"],
    "smithsonian": ["smithsonian", "史密森"],
}


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _ascii(value: object) -> str:
    return unicodedata.normalize("NFKD", str(value or "")).encode("ascii", "ignore").decode().lower()


def normalized(value: object) -> str:
    return re.sub(r"[^a-z0-9]", "", _ascii(value))


def artist_anchor(value: object) -> str:
    tokens = re.findall(r"[a-z]+", _ascii(value))
    ignored = {"the", "elder", "younger", "junior", "senior", "van", "von", "de", "da", "di", "del", "der", "la", "le", "sir", "alias", "artist", "unknown"}
    useful = [item for item in tokens if item not in ignored and len(item) >= 4]
    fallback = [item for item in tokens if item not in ignored]
    return useful[-1] if useful else (fallback[-1] if fallback else "")


def years(value: object) -> set[int]:
    return {int(x) for x in re.findall(r"(?<!\d)(1[0-9]{3}|20[0-2][0-9])(?!\d)", str(value or ""))}


def dimensions(value: object) -> list[tuple[float, float]]:
    text = str(value or "").replace(",", ".")
    found = []
    for left, right in re.findall(r"(\d+(?:\.\d+)?)\s*[x×]\s*(\d+(?:\.\d+)?)\s*cm", text, re.I):
        found.append((float(left), float(right)))
    return found


def dimension_match(left: object, right: object) -> bool:
    for a, b in dimensions(left):
        for x, y in dimensions(right):
            direct = max(abs(a - x) / max(a, x), abs(b - y) / max(b, y))
            rotated = max(abs(a - y) / max(a, y), abs(b - x) / max(b, x))
            if min(direct, rotated) <= 0.035:
                return True
    return False


def _open_dimensions(source_id: str, raw: dict) -> str:
    if source_id == "met":
        return str(raw.get("dimensions") or "")
    if source_id == "cma":
        return str(raw.get("measurements") or "")
    if source_id == "artic":
        return str(raw.get("dimensions") or "")
    return ""


@dataclass
class Candidate:
    source_id: str
    source_root: Path
    row: sqlite3.Row
    raw: dict

    @property
    def key(self) -> str:
        return f"{self.source_id}:{self.row['object_id']}"


def _candidate_score(reference: sqlite3.Row, raw: dict, candidate: Candidate) -> tuple[float, list[str]]:
    title = raw.get("title_en") or reference["title"]
    open_title = candidate.row["title"]
    if not normalized(title) or normalized(title) != normalized(open_title):
        return 0.0, []
    score = 0.45
    reasons = ["normalized_title_exact"]

    anchor = artist_anchor(reference["artist"])
    if not anchor or anchor not in normalized(candidate.row["artist"]):
        return 0.0, []
    score += 0.25
    reasons.append(f"artist_anchor:{anchor}")

    collection = str(raw.get("collection") or "").lower()
    if any(alias.lower() in collection for alias in SOURCE_ALIASES[candidate.source_id]):
        score += 0.18
        reasons.append("repository_exact")

    reference_years = years(reference["object_date"])
    candidate_years = years(candidate.row["object_date"])
    if reference_years and candidate_years and reference_years.intersection(candidate_years):
        score += 0.07
        reasons.append("date_overlap")

    reference_dimensions = raw.get("dimensions")
    open_dimensions = _open_dimensions(candidate.source_id, candidate.raw)
    if dimensions(reference_dimensions) and dimensions(open_dimensions) and not dimension_match(reference_dimensions, open_dimensions):
        return 0.0, []
    if dimension_match(reference_dimensions, open_dimensions):
        score += 0.15
        reasons.append("dimensions_match")

    reference_medium = normalized(reference["medium"])
    candidate_medium = normalized(candidate.row["medium"])
    if reference_medium and candidate_medium and any(x in reference_medium and x in candidate_medium for x in ["oil", "tempera", "watercolor", "engraving", "etching"]):
        score += 0.03
        reasons.append("medium_match")
    return min(score, 1.0), reasons


def _load_candidates(project_root: Path) -> list[Candidate]:
    result = []
    for source_id, (engine_path, database) in SOURCE_DATABASES.items():
        source_root = project_root / engine_path
        db_path = source_root / database
        if not db_path.exists():
            continue
        conn = sqlite3.connect(db_path)
        conn.row_factory = sqlite3.Row
        try:
            for row in conn.execute("SELECT * FROM objects WHERE active=1 AND is_eligible=1"):
                try:
                    raw = json.loads(row["raw_json"] or "{}")
                except json.JSONDecodeError:
                    raw = {}
                result.append(Candidate(source_id, source_root, row, raw))
        finally:
            conn.close()
    return result


def match_open_assets(root: Path, settings: Settings) -> dict:
    project_root = root.parents[1]
    db = Database(root / "data" / "ssnet_reference.sqlite3")
    candidates = _load_candidates(project_root)
    by_title: dict[str, list[Candidate]] = {}
    for candidate in candidates:
        by_title.setdefault(normalized(candidate.row["title"]), []).append(candidate)

    proposals = []
    for reference in db.conn.execute("SELECT * FROM objects WHERE active=1"):
        raw = json.loads(reference["raw_json"] or "{}")
        title = normalized(raw.get("title_en") or reference["title"])
        ranked = []
        for candidate in by_title.get(title, []):
            score, reasons = _candidate_score(reference, raw, candidate)
            if score >= settings.open_asset_match_threshold:
                ranked.append((score, candidate, reasons, raw))
        ranked.sort(key=lambda x: (-x[0], x[1].key))
        if ranked and (len(ranked) == 1 or ranked[0][0] - ranked[1][0] >= 0.04):
            proposals.append((ranked[0][0], reference, ranked[0][1], ranked[0][2], ranked[0][3]))

    # One open museum object represents one exact artwork. Greedy assignment
    # prevents generic titles from being attached to several SS.NET records.
    proposals.sort(key=lambda x: (-x[0], str(x[1]["object_id"])))
    used_open = set()
    accepted = []
    for proposal in proposals:
        if proposal[2].key not in used_open:
            accepted.append(proposal)
            used_open.add(proposal[2].key)

    timestamp = now()
    accepted_ids = {str(item[1]["object_id"]) for item in accepted}
    old_ids = {str(row[0]) for row in db.conn.execute("SELECT object_id FROM asset_matches")}
    stale_ids = old_ids - accepted_ids
    for object_id in stale_ids:
        stale_object = db.conn.execute("SELECT image_path FROM objects WHERE object_id=?", (object_id,)).fetchone()
        if stale_object and stale_object["image_path"]:
            old_path = (root / stale_object["image_path"]).resolve()
            quarantine = (root / "data" / "images" / "quarantined_match_change").resolve()
            if root.resolve() in old_path.parents and old_path.exists():
                quarantine.mkdir(parents=True, exist_ok=True)
                destination = quarantine / old_path.name
                if destination.exists():
                    destination.unlink()
                old_path.replace(destination)
        db.conn.execute("UPDATE asset_matches SET status='stale_source_or_match' WHERE object_id=?", (object_id,))
        db.conn.execute(
            """UPDATE objects SET is_eligible=0,eligibility_code='open_asset_match_stale',
                 eligibility_explanation='Previously resolved open asset is no longer present in the current eligible source catalog.',
                 image_path=NULL,image_sha256=NULL,image_width=NULL,image_height=NULL,
                 image_status='quarantined_rights_or_match_change'
               WHERE object_id=?""",
            (object_id,),
        )
    for score, reference, candidate, reasons, raw in accepted:
        open_image = str(candidate.row["primary_image_url"] or "")
        open_page = str(candidate.row["object_url"] or "")
        if not open_image or not open_page:
            continue
        prior_evidence = raw.get("open_asset") if isinstance(raw.get("open_asset"), dict) else {}
        ssnet_reference_url = str(prior_evidence.get("ssnet_reference_url") or reference["object_url"] or "")
        if "ss.net.tw" not in ssnet_reference_url.lower():
            ssnet_reference_url = f"{settings.site_base.rstrip('/')}/page.asp?id={reference['object_id']}"
        ssnet_reference_image_url = str(raw.get("site_preview_image_url") or prior_evidence.get("ssnet_reference_image_url") or "")
        evidence = {
            "ssnet_reference_url": ssnet_reference_url,
            "ssnet_reference_image_url": ssnet_reference_image_url,
            "open_source_id": candidate.source_id,
            "open_object_id": str(candidate.row["object_id"]),
            "open_object_url": open_page,
            "open_image_url": open_image,
            "open_metadata_hash": candidate.row["metadata_hash"],
            "open_eligibility_code": candidate.row["eligibility_code"],
            "open_eligibility_explanation": candidate.row["eligibility_explanation"],
            "match_score": round(score, 4),
            "match_reasons": reasons,
        }
        raw["open_asset"] = evidence
        raw["open_image_status"] = "resolved_official_open_access"
        rights = str(candidate.row["rights_and_reproduction"] or "CC0 / Public Domain Open Access")
        db.conn.execute(
            """INSERT INTO asset_matches(object_id,open_source_id,open_object_id,open_object_url,
                 open_image_url,rights_statement,match_score,match_reasons_json,evidence_json,status,matched_at)
               VALUES(?,?,?,?,?,?,?,?,?,'matched',?) ON CONFLICT(object_id) DO UPDATE SET
                 open_source_id=excluded.open_source_id,open_object_id=excluded.open_object_id,
                 open_object_url=excluded.open_object_url,open_image_url=excluded.open_image_url,
                 rights_statement=excluded.rights_statement,match_score=excluded.match_score,
                 match_reasons_json=excluded.match_reasons_json,evidence_json=excluded.evidence_json,
                 status=CASE WHEN asset_matches.status LIKE 'downloaded%' AND asset_matches.open_image_url=excluded.open_image_url THEN asset_matches.status ELSE 'matched' END,
                 matched_at=excluded.matched_at""",
            (
                reference["object_id"], candidate.source_id, str(candidate.row["object_id"]), open_page,
                open_image, rights, score, json.dumps(reasons, ensure_ascii=False),
                json.dumps(evidence, ensure_ascii=False, sort_keys=True), timestamp,
            ),
        )
        match_status = db.conn.execute("SELECT status FROM asset_matches WHERE object_id=?", (reference["object_id"],)).fetchone()[0]
        db.conn.execute(
            """UPDATE objects SET rights_and_reproduction=?,object_url=?,primary_image_url=?,raw_json=?,
                 eligibility_code=?,eligibility_explanation=?,is_eligible=1,
                 image_status=?
               WHERE object_id=?""",
            (
                rights, open_page, open_image, json.dumps(raw, ensure_ascii=False, sort_keys=True),
                f"resolved_{candidate.source_id}_open_access",
                f"Exact work match to {candidate.source_id} Open Access object {candidate.row['object_id']}; evidence stored in asset_matches.",
                match_status,
                reference["object_id"],
            ),
        )
    db.conn.commit()
    stats = {"open_candidates": len(candidates), "proposals": len(proposals), "matched": len(accepted), "stale": len(stale_ids)}
    db.close()
    return stats


def _hash_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while block := handle.read(1024 * 1024):
            digest.update(block)
    return digest.hexdigest()


def _download(url: str, target: Path, user_agent: str, timeout: int) -> None:
    request = urllib.request.Request(url, headers={"User-Agent": user_agent, "Accept": "image/*"})
    with urllib.request.urlopen(request, timeout=timeout) as response, target.open("wb") as output:
        shutil.copyfileobj(response, output, length=1024 * 1024)


def download_matched_assets(root: Path, settings: Settings, max_items: int | None = None) -> dict:
    project_root = root.parents[1]
    db = Database(root / "data" / "ssnet_reference.sqlite3")
    rows = db.conn.execute(
        """SELECT m.*,o.image_path FROM asset_matches m JOIN objects o ON o.object_id=m.object_id
           WHERE o.active=1 AND o.is_eligible=1 AND o.manual_edge_review<>'rejected'
             AND (o.image_path IS NULL OR m.status NOT LIKE 'downloaded%')
           ORDER BY m.match_score DESC,m.object_id"""
    ).fetchall()
    if max_items is not None:
        rows = rows[:max(0, max_items)]
    stats = {"queued": len(rows), "downloaded": 0, "passed": 0, "low_resolution": 0, "failed": 0}
    temp_dir, _ = image_destination(root, "ssnet", ".partial", ".keep")
    temp_dir = temp_dir.parent
    temp_dir.mkdir(parents=True, exist_ok=True)
    aic_client = None

    for row in rows:
        partial = temp_dir / f"{row['object_id']}.part"
        try:
            free_gb = shutil.disk_usage(storage_disk_path(root)).free / (1024 ** 3)
            if free_gb < settings.minimum_free_disk_gb:
                raise RuntimeError(f"free disk below configured reserve: {free_gb:.2f} GB")
            source_engine, _ = SOURCE_DATABASES[row["open_source_id"]]
            source_db = sqlite3.connect(project_root / source_engine / SOURCE_DATABASES[row["open_source_id"]][1])
            source_db.row_factory = sqlite3.Row
            source_object = source_db.execute("SELECT image_path FROM objects WHERE CAST(object_id AS TEXT)=?", (row["open_object_id"],)).fetchone()
            source_db.close()
            copied = False
            if source_object and source_object["image_path"]:
                existing = resolve_stored_path(project_root / source_engine, source_object["image_path"])
                if existing.exists():
                    shutil.copy2(existing, partial)
                    copied = True
            if not copied:
                if row["open_source_id"] == "artic":
                    if aic_client is None:
                        artic_root = project_root / "sources" / "artic"
                        if str(artic_root) not in sys.path:
                            sys.path.insert(0, str(artic_root))
                        from artic_sync.client import AICClient
                        from artic_sync.config import Settings as AICSettings
                        aic_client = AICClient(AICSettings.from_file(artic_root / "config.json"))
                    partial.write_bytes(aic_client.download_image(row["open_image_url"], int(row["open_object_id"])))
                else:
                    _download(row["open_image_url"], partial, settings.user_agent, settings.request_timeout_seconds)
                time.sleep(0.5)
            with Image.open(partial) as image:
                width, height = image.size
                image.verify()
            digest = _hash_file(partial)
            suffix = ".jpg"
            folder = "pending_edge_review" if min(width, height) >= settings.min_short_side_px else "review_low_resolution"
            status = "downloaded_resolution_passed" if folder == "pending_edge_review" else "downloaded_low_resolution"
            destination, stored_path = image_destination(
                root, "ssnet", folder, f"ssnet_{row['object_id']}_{digest[:12]}{suffix}"
            )
            destination.parent.mkdir(parents=True, exist_ok=True)
            partial.replace(destination)
            timestamp = now()
            db.conn.execute(
                """UPDATE objects SET image_path=?,image_sha256=?,image_width=?,image_height=?,
                     image_status=?,manual_edge_review='pending' WHERE object_id=?""",
                (stored_path, digest, width, height, status, row["object_id"]),
            )
            db.conn.execute(
                "UPDATE asset_matches SET status=?,downloaded_at=? WHERE object_id=?",
                (status, timestamp, row["object_id"]),
            )
            db.conn.execute(
                "DELETE FROM failures WHERE stage='open_asset_download' AND record_id=?",
                (row["object_id"],),
            )
            stats["downloaded"] += 1
            stats["passed" if status == "downloaded_resolution_passed" else "low_resolution"] += 1
        except Exception as exc:
            partial.unlink(missing_ok=True)
            db.conn.execute("UPDATE asset_matches SET status='download_failed' WHERE object_id=?", (row["object_id"],))
            db.conn.execute(
                "INSERT INTO failures(run_id,stage,record_id,error,created_at) VALUES(NULL,'open_asset_download',?,?,?)",
                (row["object_id"], repr(exc)[:2000], now()),
            )
            stats["failed"] += 1
        db.conn.commit()
    if aic_client is not None:
        aic_client.close()
    # A transient HTTP/browser failure can remain from an earlier run even after
    # the corresponding asset was downloaded successfully. Keep the failure
    # queue representative of the current state so retries and the UI do not
    # continue to report already-recovered records.
    db.conn.execute(
        """DELETE FROM failures
           WHERE stage='open_asset_download'
             AND record_id IN (
               SELECT object_id FROM asset_matches WHERE status LIKE 'downloaded%'
             )"""
    )
    db.conn.commit()
    db.close()
    return stats


def resolve_and_download(root: Path, settings: Settings, max_items: int | None = None) -> dict:
    return {"matching": match_open_assets(root, settings), "downloads": download_matched_assets(root, settings, max_items=max_items)}
