from __future__ import annotations

import argparse
import json
import mimetypes
import os
import sqlite3
import subprocess
import sys
import threading
import time
import urllib.parse
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from .browser_connector import BrowserConnectorManager
from .catalog import sync_catalog, utc_now, write_review_to_source
from .config import Settings, SourceConfig
from .database import Database, json_list
from .runtime_settings import choose_directory, describe_settings, save_settings
from .studio_core import analyse_object, analysis_from_row, generate_title
from open_source_engine.storage import configure_environment, configured_image_roots


class DeferredExportQueue:
    """Coalesce small UI-triggered exports and run them off the request thread."""

    def __init__(self, exporter, debounce_seconds: float = 0.8):
        self.exporter = exporter
        self.debounce_seconds = max(0.0, float(debounce_seconds))
        self.condition = threading.Condition()
        self.pending: set[str] = set()
        self.deadline = 0.0
        self.running = False
        self.closed = False
        self.last_error: str | None = None
        self.last_completed_at: str | None = None
        self.thread = threading.Thread(target=self._run, name="poster-export", daemon=True)
        self.thread.start()

    def schedule(self, names: set[str] | list[str] | tuple[str, ...]) -> None:
        selected = {str(name) for name in names if name}
        if not selected:
            return
        with self.condition:
            if self.closed:
                raise RuntimeError("export queue is closed")
            self.pending.update(selected)
            self.deadline = time.monotonic() + self.debounce_seconds
            self.condition.notify_all()

    def _run(self) -> None:
        while True:
            with self.condition:
                while not self.pending and not self.closed:
                    self.condition.wait()
                if self.closed and not self.pending:
                    return
                remaining = self.deadline - time.monotonic()
                if not self.closed and remaining > 0:
                    self.condition.wait(remaining)
                    continue
                names = set(self.pending)
                self.pending.clear()
                self.running = True
            error = None
            try:
                self.exporter(names)
            except Exception as exc:  # Background failures are exposed via /api/status.
                error = f"{type(exc).__name__}: {exc}"
            with self.condition:
                self.running = False
                self.last_error = error
                if error is None:
                    self.last_completed_at = utc_now()
                self.condition.notify_all()
                if self.closed and not self.pending:
                    return

    def flush(self, timeout: float = 30.0) -> bool:
        end = time.monotonic() + max(0.0, timeout)
        with self.condition:
            if self.pending:
                self.deadline = 0.0
                self.condition.notify_all()
            while self.pending or self.running:
                remaining = end - time.monotonic()
                if remaining <= 0:
                    return False
                self.condition.wait(remaining)
            return True

    def status(self) -> dict:
        with self.condition:
            return {
                "queued_files": sorted(self.pending),
                "running": self.running,
                "last_error": self.last_error,
                "last_completed_at": self.last_completed_at,
            }

    def close(self, flush: bool = True, timeout: float = 30.0) -> None:
        if flush:
            self.flush(timeout)
        with self.condition:
            self.closed = True
            self.pending.clear()
            self.condition.notify_all()
        self.thread.join(timeout=max(0.0, timeout))


class ProcessManager:
    def __init__(self, root: Path, settings: Settings, on_complete):
        self.root = root
        self.settings = settings
        self.on_complete = on_complete
        self.processes: dict[str, subprocess.Popen] = {}
        self.logs: dict[str, object] = {}
        self.lock = threading.Lock()

    def _cleanup(self) -> None:
        for source_id, process in list(self.processes.items()):
            if process.poll() is not None:
                self.processes.pop(source_id, None)
                handle = self.logs.pop(source_id, None)
                if handle:
                    handle.close()

    def _watch(self, source_id: str, process: subprocess.Popen) -> None:
        process.wait()
        with self.lock:
            handle = self.logs.pop(source_id, None)
            if handle:
                handle.close()
            self.processes.pop(source_id, None)
        try:
            self.on_complete(source_id)
        except Exception:
            pass

    def start(self, source: SourceConfig, quantity: int | None = None) -> dict:
        if quantity is not None:
            quantity = int(quantity)
            if not 1 <= quantity <= 1000:
                raise ValueError("本轮获取数量应在 1 到 1000 之间")
        with self.lock:
            self._cleanup()
            current = self.processes.get(source.source_id)
            if current and current.poll() is None:
                return {"started": False, "source_id": source.source_id, "message": "???????????"}
            engine_root = source.root(self.root)
            log_path = self.root / "data" / "logs" / f"{source.source_id}.log"
            log_path.parent.mkdir(parents=True, exist_ok=True)
            handle = log_path.open("a", encoding="utf-8")
            flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
            command = [sys.executable, str(engine_root / "run.py"), "auto"]
            if quantity is not None:
                command.extend(["--max-downloads" if source.source_id == "ssnet" else "--max-items", str(quantity)])
            process = subprocess.Popen(
                command,
                cwd=engine_root,
                stdout=handle,
                stderr=subprocess.STDOUT,
                creationflags=flags,
            )
            self.processes[source.source_id] = process
            self.logs[source.source_id] = handle
            threading.Thread(target=self._watch, args=(source.source_id, process), daemon=True).start()
            return {
                "started": True,
                "source_id": source.source_id,
                "pid": process.pid,
                "quantity": quantity,
                "quantity_mode": "download_queue_limit" if quantity is not None else "configured_default",
            }

    def start_many(self, source_id: str, quantity: int | None = None) -> list[dict]:
        selected = self.settings.sources if source_id == "all" else [self.settings.source(source_id)]
        effective_quantity = self.settings.default_download_quantity if quantity is None else quantity
        return [self.start(source, effective_quantity) for source in selected if source.enabled]

    def stop(self, source_id: str) -> list[dict]:
        with self.lock:
            self._cleanup()
            ids = list(self.processes) if source_id == "all" else [source_id]
            result = []
            for item in ids:
                process = self.processes.get(item)
                if not process or process.poll() is not None:
                    result.append({"source_id": item, "stopped": False})
                    continue
                process.terminate()
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    process.kill()
                result.append({"source_id": item, "stopped": True, "pid": process.pid})
            self._cleanup()
            return result

    def status(self) -> dict[str, dict]:
        with self.lock:
            self._cleanup()
            return {
                source.source_id: {
                    "running": bool(self.processes.get(source.source_id) and self.processes[source.source_id].poll() is None),
                    "pid": self.processes[source.source_id].pid if source.source_id in self.processes else None,
                }
                for source in self.settings.sources
            }

    def log_tail(self, source_id: str, lines: int = 80) -> str:
        path = self.root / "data" / "logs" / f"{source_id}.log"
        if not path.exists():
            return ""
        return "\n".join(path.read_text(encoding="utf-8", errors="replace").splitlines()[-lines:])


class HubService:
    def __init__(self, root: Path, settings: Settings):
        self.root = root.resolve()
        self.settings = settings
        configure_environment(self.root)
        os.environ["POSTER_HUB_BROWSER_PROXY"] = settings.amazon_browser_proxy
        self.browser_connector = BrowserConnectorManager(self.root, settings.amazon_browser_proxy)
        self.db_path = self.root / "data" / "poster_hub.sqlite3"
        Database(self.db_path).close()
        self.import_lock = threading.Lock()
        self.export_lock = threading.Lock()
        self.last_import: dict = {}
        self.process_manager = ProcessManager(self.root, settings, self.import_catalog)
        self.import_catalog()
        self.export_queue = DeferredExportQueue(self._export_files)

    def _connect(self):
        conn = sqlite3.connect(self.db_path, timeout=30)
        conn.row_factory = sqlite3.Row
        return conn

    def import_catalog(self, source_id: str | None = None) -> dict:
        with self.import_lock:
            self.last_import = sync_catalog(self.root, self.settings, source_id)
            return self.last_import

    def sources(self) -> list[dict]:
        process = self.process_manager.status()
        with self._connect() as conn:
            rows = {str(row["source_id"]): dict(row) for row in conn.execute("SELECT * FROM sources")}
        result = []
        for source in self.settings.sources:
            item = rows.get(source.source_id) or {
                "source_id": source.source_id, "label": source.label, "color": source.color,
                "object_count": 0, "eligible_count": 0, "image_count": 0,
                "pending_review_count": 0, "approved_count": 0, "last_error": None,
            }
            item.update(process.get(source.source_id) or {})
            result.append(item)
        return result

    def status(self) -> dict:
        db = Database(self.db_path)
        try:
            summary = db.summary()
        finally:
            db.close()
        running = self.process_manager.status()
        return {
            "counts": summary,
            "running_sources": sum(1 for x in running.values() if x["running"]),
            "processes": running,
            "last_import": self.last_import,
            "export_queue": self.export_queue.status(),
            "browser_connector": self.browser_connector.status(),
        }

    def list_items(self, state: str, source_id: str, search: str, limit: int, offset: int) -> dict:
        conditions = {
            "pending": "c.image_status='downloaded_resolution_passed' AND c.manual_edge_review='pending' AND c.exact_duplicate_of_uid IS NULL",
            "approved": "c.manual_edge_review='approved'",
            "rejected": "c.manual_edge_review='rejected'",
            "lowres": "c.image_status='downloaded_low_resolution'",
            "duplicates": "(c.exact_duplicate_of_uid IS NOT NULL OR c.near_duplicate_of_uid IS NOT NULL)",
            "eligible": "c.is_eligible=1",
            "images": "c.image_path IS NOT NULL",
        }
        clauses = ["c.active=1", conditions.get(state, conditions["pending"])]
        params: list[object] = []
        if source_id and source_id != "all":
            clauses.append("c.source_id=?")
            params.append(source_id)
        if search:
            clauses.append("(c.title LIKE ? OR c.artist LIKE ? OR c.classification LIKE ? OR c.tags_json LIKE ?)")
            pattern = f"%{search}%"
            params.extend([pattern] * 4)
        where = " AND ".join(clauses)
        sql = f"""
          SELECT c.*,s.label AS source_label,s.color AS source_color,
                 va.uid AS analysis_uid,va.orientation,va.dominant_colors_json,
                 va.color_names_json,va.subject_tags_json,va.style_tags_json,
                 va.mood_tags_json,va.room_tags_json,va.user_tags_json,
                 td.title AS draft_title,td.keywords_json,
                 tr.query AS amazon_query,tr.source_url AS amazon_source_url,
                 tr.sample_count AS amazon_sample_count,tr.sample_titles_json,
                 tr.phrases_json AS amazon_phrases_json,tr.source_status AS amazon_source_status,
                 tr.collected_at AS amazon_collected_at
          FROM catalog c JOIN sources s ON s.source_id=c.source_id
          LEFT JOIN visual_analysis va ON va.uid=c.uid
          LEFT JOIN title_drafts td ON td.uid=c.uid
          LEFT JOIN title_research tr ON tr.uid=c.uid
          WHERE {where}
          ORDER BY c.source_last_changed_at DESC,c.uid DESC LIMIT ? OFFSET ?
        """
        with self._connect() as conn:
            total = conn.execute(f"SELECT COUNT(*) FROM catalog c WHERE {where}", params).fetchone()[0]
            rows = conn.execute(sql, [*params, limit, offset]).fetchall()
            items = []
            for row in rows:
                research = None
                if row["amazon_query"]:
                    research = {
                        "query": row["amazon_query"], "source_url": row["amazon_source_url"],
                        "sample_count": row["amazon_sample_count"] or 0,
                        "sample_titles": json_list(row["sample_titles_json"]),
                        "phrases": json_list(row["amazon_phrases_json"]),
                        "source_status": row["amazon_source_status"], "collected_at": row["amazon_collected_at"],
                    }
                items.append(
                    {
                        "uid": row["uid"], "source_id": row["source_id"],
                        "source_label": row["source_label"], "source_color": row["source_color"],
                        "object_id": row["object_id"], "title": row["title"], "artist": row["artist"],
                        "object_date": row["object_date"], "department": row["department"],
                        "classification": row["classification"], "medium": row["medium"],
                        "rights": row["rights_and_reproduction"], "object_url": row["object_url"],
                        "width": row["image_width"], "height": row["image_height"],
                        "image_status": row["image_status"], "review": row["manual_edge_review"],
                        "review_note": row["manual_review_note"],
                        "exact_duplicate_of_uid": row["exact_duplicate_of_uid"],
                        "near_duplicate_of_uid": row["near_duplicate_of_uid"],
                        "image_url": f"/api/image/{urllib.parse.quote(str(row['uid']), safe='')}?v={str(row['image_sha256'] or '')[:12]}" if row["image_path"] else None,
                        "analysis": analysis_from_row(row), "draft_title": row["draft_title"],
                        "keywords": json_list(row["keywords_json"]), "amazon_research": research,
                    }
                )
        return {"state": state, "source_id": source_id, "search": search, "total": total, "limit": limit, "offset": offset, "items": items}

    def list_authors(self, source_id: str, state: str, search: str, limit: int, offset: int) -> dict:
        states = {
            "all": "a.active=1",
            "selected": "a.active=1 AND a.selected=1",
            "protected": "a.active=1 AND a.copyright_status_ca='protected'",
            "review": "a.active=1 AND a.copyright_status_ca='review'",
        }
        clauses = [states.get(state, states["all"])]
        params: list[object] = []
        if source_id and source_id != "all":
            clauses.append("a.source_id=?")
            params.append(source_id)
        if search:
            clauses.append("(a.name_zh LIKE ? OR a.name_en LIKE ? OR a.display_name LIKE ? OR a.movement LIKE ?)")
            params.extend([f"%{search}%"] * 4)
        where = " AND ".join(clauses)
        with self._connect() as conn:
            total = conn.execute(f"SELECT COUNT(*) FROM source_authors a WHERE {where}", params).fetchone()[0]
            rows = conn.execute(
                f"""SELECT a.* FROM source_authors a WHERE {where}
                    ORDER BY a.selected DESC,a.death_year DESC,a.name_en,a.name_zh LIMIT ? OFFSET ?""",
                [*params, limit, offset],
            ).fetchall()
        items = []
        for row in rows:
            item = dict(row)
            try:
                item["evidence"] = json.loads(item.pop("evidence_json") or "{}")
            except json.JSONDecodeError:
                item["evidence"] = {}
            items.append(item)
        return {"source_id": source_id, "state": state, "search": search, "total": total, "limit": limit, "offset": offset, "authors": items}

    def image(self, uid: str) -> tuple[Path, str]:
        with self._connect() as conn:
            row = conn.execute("SELECT image_path FROM catalog WHERE uid=?", (uid,)).fetchone()
        if row is None or not row[0]:
            raise FileNotFoundError(uid)
        path = (self.root / str(row[0])).resolve()
        source_root = (self.root / "sources").resolve()
        allowed_roots = [source_root, *configured_image_roots(self.root)]
        if not any(path == allowed or allowed in path.parents for allowed in allowed_roots) or not path.exists():
            raise FileNotFoundError(path)
        return path, mimetypes.guess_type(path.name)[0] or "image/jpeg"

    def review(self, uid: str, decision: str, note: str | None) -> dict:
        db = Database(self.db_path)
        try:
            source_row = db.review(uid, decision, note, utc_now())
            write_review_to_source(self.root, self.settings, source_row, decision, note)
        finally:
            db.close()
        generated = generate_title(self.root, uid) if decision == "approved" else None
        export_files = {"pending_review.csv"}
        if decision == "approved":
            export_files.add("sale_candidates.csv")
        self.export_queue.schedule(export_files)
        return {"uid": uid, "decision": decision, "generated": generated, "export_queued": True}

    def runtime_settings(self) -> dict:
        result = describe_settings(self.root, self.settings)
        result["browser_connector"] = self.browser_connector.status()
        return result

    def update_runtime_settings(self, payload: dict) -> dict:
        running = [source_id for source_id, item in self.process_manager.status().items() if item.get("running")]
        if running:
            raise ValueError("请先停止正在采集的来源，再保存运行设置")
        save_settings(self.root, self.settings, payload)
        self.browser_connector.configure(self.settings.amazon_browser_proxy)
        return self.runtime_settings()

    def analyze(self, uid: str, tags: list[str] | None) -> dict:
        return analyse_object(self.root, uid, tags)

    def title(self, uid: str, tags: list[str] | None, force_amazon: bool) -> dict:
        self.browser_connector.ensure(wait_seconds=10.0)
        result = generate_title(self.root, uid, tags, force_amazon=force_amazon)
        self.export_queue.schedule({"sale_candidates.csv"})
        return result

    def save_title(self, uid: str, title: str) -> dict:
        title = " ".join(title.split())[:195]
        if not title:
            raise ValueError("title is empty")
        with self._connect() as conn:
            if conn.execute("SELECT 1 FROM catalog WHERE uid=?", (uid,)).fetchone() is None:
                raise ValueError("unknown catalog item")
            timestamp = utc_now()
            conn.execute(
                """INSERT INTO title_drafts(uid,title,keywords_json,status,generated_at,updated_at)
                   VALUES(?,?,'[]','edited',?,?) ON CONFLICT(uid) DO UPDATE SET
                   title=excluded.title,status='edited',updated_at=excluded.updated_at""",
                (uid, title, timestamp, timestamp),
            )
            conn.commit()
        self.export_queue.schedule({"sale_candidates.csv"})
        return {"uid": uid, "title": title}

    @staticmethod
    def _export_queries() -> dict[str, str]:
        return {
            "unified_catalog.csv": "SELECT * FROM catalog WHERE active=1 ORDER BY source_id,object_id",
            "pending_review.csv": "SELECT * FROM catalog WHERE active=1 AND image_status='downloaded_resolution_passed' AND manual_edge_review='pending' AND exact_duplicate_of_uid IS NULL ORDER BY source_id,title",
            "sale_candidates.csv": """SELECT c.*,t.title AS product_title,t.keywords_json,r.query AS amazon_query,
                r.sample_count AS amazon_sample_count,r.phrases_json AS amazon_phrases_json
                FROM catalog c LEFT JOIN title_drafts t ON t.uid=c.uid LEFT JOIN title_research r ON r.uid=c.uid
                WHERE c.active=1 AND c.manual_edge_review='approved' ORDER BY c.source_id,c.title""",
            "duplicates.csv": "SELECT * FROM catalog WHERE active=1 AND (exact_duplicate_of_uid IS NOT NULL OR near_duplicate_of_uid IS NOT NULL) ORDER BY source_id,uid",
            "authors_all.csv": "SELECT * FROM source_authors WHERE active=1 ORDER BY source_id,selected DESC,death_year,name_en,name_zh",
            "authors_selected.csv": "SELECT * FROM source_authors WHERE active=1 AND selected=1 ORDER BY source_id,death_year,name_en,name_zh",
            "authors_protected_ca.csv": "SELECT * FROM source_authors WHERE active=1 AND copyright_status_ca='protected' ORDER BY source_id,copyright_expiry_year_ca,name_en",
            "authors_manual_review.csv": "SELECT * FROM source_authors WHERE active=1 AND copyright_status_ca='review' ORDER BY source_id,name_en,name_zh",
        }

    def _export_files(self, requested: set[str] | None = None) -> dict:
        export_dir = self.root / "data" / "exports"
        export_dir.mkdir(parents=True, exist_ok=True)
        queries = self._export_queries()
        unknown = set(requested or ()) - set(queries)
        if unknown:
            raise ValueError(f"unknown export files: {', '.join(sorted(unknown))}")
        selected = [name for name in queries if requested is None or name in requested]
        import csv
        counts: dict[str, int] = {}
        with self.export_lock:
            with self._connect() as conn:
                for name in selected:
                    cursor = conn.execute(queries[name])
                    path = export_dir / name
                    temporary = path.with_name(path.name + ".tmp")
                    count = 0
                    try:
                        with temporary.open("w", newline="", encoding="utf-8-sig") as handle:
                            writer = csv.writer(handle)
                            writer.writerow([x[0] for x in cursor.description])
                            while True:
                                rows = cursor.fetchmany(2000)
                                if not rows:
                                    break
                                writer.writerows(tuple(x) for x in rows)
                                count += len(rows)
                        os.replace(temporary, path)
                    finally:
                        if temporary.exists():
                            temporary.unlink()
                    counts[name] = count

            summary_path = export_dir / "summary.json"
            existing_files: dict[str, int] = {}
            if summary_path.exists():
                try:
                    existing_files = dict(json.loads(summary_path.read_text(encoding="utf-8")).get("files") or {})
                except (OSError, ValueError, TypeError):
                    existing_files = {}
            existing_files.update(counts)
            payload = {"counts": self.status()["counts"], "files": existing_files}
            summary_tmp = summary_path.with_name(summary_path.name + ".tmp")
            summary_tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(summary_tmp, summary_path)
        return counts

    def export(self) -> dict:
        self.export_queue.flush()
        return self._export_files()

    def close(self) -> None:
        self.export_queue.close(flush=True)
        self.browser_connector.close()


class Handler(BaseHTTPRequestHandler):
    service: HubService
    static_dir: Path

    def log_message(self, fmt, *args):
        return

    def _json(self, data, status: int = 200):
        raw = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _body(self) -> dict:
        length = int(self.headers.get("Content-Length") or 0)
        return json.loads(self.rfile.read(length).decode("utf-8") or "{}")

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        try:
            if parsed.path == "/api/status":
                return self._json(self.service.status())
            if parsed.path == "/api/sources":
                return self._json({"sources": self.service.sources()})
            if parsed.path == "/api/settings":
                return self._json(self.service.runtime_settings())
            if parsed.path == "/api/browser-connector":
                return self._json(self.service.browser_connector.status())
            if parsed.path == "/api/items":
                query = urllib.parse.parse_qs(parsed.query)
                return self._json(self.service.list_items(
                    query.get("state", ["pending"])[0], query.get("source", ["all"])[0],
                    query.get("search", [""])[0], min(100, max(1, int(query.get("limit", [18])[0]))),
                    max(0, int(query.get("offset", [0])[0])),
                ))
            if parsed.path == "/api/authors":
                query = urllib.parse.parse_qs(parsed.query)
                return self._json(self.service.list_authors(
                    query.get("source", ["all"])[0], query.get("state", ["all"])[0],
                    query.get("search", [""])[0], min(500, max(1, int(query.get("limit", [100])[0]))),
                    max(0, int(query.get("offset", [0])[0])),
                ))
            if parsed.path == "/api/log":
                query = urllib.parse.parse_qs(parsed.query)
                source_id = query.get("source", ["met"])[0]
                return self._json({"source_id": source_id, "log": self.service.process_manager.log_tail(source_id)})
            if parsed.path == "/favicon.ico":
                self.send_response(204)
                self.end_headers()
                return
            if parsed.path.startswith("/api/image/"):
                item_uid = urllib.parse.unquote(parsed.path.rsplit("/", 1)[-1])
                path, mime = self.service.image(item_uid)
                raw = path.read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", mime)
                self.send_header("Content-Length", str(len(raw)))
                self.send_header("Cache-Control", "private,max-age=86400")
                self.end_headers()
                self.wfile.write(raw)
                return
            path = self.static_dir / ("index.html" if parsed.path == "/" else parsed.path.lstrip("/"))
            path = path.resolve()
            if self.static_dir.resolve() not in path.parents and path != self.static_dir.resolve():
                raise FileNotFoundError(path)
            raw = path.read_bytes()
            self.send_response(200)
            content_type = mimetypes.guess_type(path.name)[0] or "text/plain"
            if content_type.startswith("text/") or content_type in {"application/javascript", "application/json"}:
                content_type += "; charset=utf-8"
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
        except FileNotFoundError:
            self._json({"error": "not found"}, 404)
        except Exception as exc:
            self._json({"error": str(exc)}, 500)

    def do_POST(self):
        try:
            body = self._body()
            if self.path == "/api/import":
                return self._json(self.service.import_catalog(body.get("source_id")))
            if self.path == "/api/start":
                quantity = body.get("quantity")
                if quantity in (None, ""):
                    quantity = None
                else:
                    quantity = int(quantity)
                return self._json({"results": self.service.process_manager.start_many(
                    str(body.get("source_id") or "all"), quantity
                )})
            if self.path == "/api/settings":
                return self._json(self.service.update_runtime_settings(body))
            if self.path == "/api/select-folder":
                return self._json(choose_directory(str(body.get("initial") or "")))
            if self.path == "/api/browser-connector/start":
                return self._json(self.service.browser_connector.ensure(wait_seconds=15.0))
            if self.path == "/api/stop":
                return self._json({"results": self.service.process_manager.stop(str(body.get("source_id") or "all"))})
            if self.path == "/api/review":
                return self._json(self.service.review(str(body["uid"]), str(body["decision"]), body.get("note")))
            if self.path == "/api/analyze":
                return self._json(self.service.analyze(str(body["uid"]), body.get("tags")))
            if self.path == "/api/generate-title":
                return self._json(self.service.title(str(body["uid"]), body.get("tags"), bool(body.get("force_amazon"))))
            if self.path == "/api/save-title":
                return self._json(self.service.save_title(str(body["uid"]), str(body["title"])))
            if self.path == "/api/export":
                return self._json(self.service.export())
            self._json({"error": "not found"}, 404)
        except Exception as exc:
            self._json({"error": str(exc)}, 400)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--host")
    parser.add_argument("--port", type=int)
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args()
    root = args.root.resolve()
    settings = Settings.from_file(root / "config.json")
    service = HubService(root, settings)
    service.browser_connector.ensure_async()
    Handler.service = service
    Handler.static_dir = root / "studio" / "static"
    host = args.host or settings.host
    port = args.port or settings.port
    server = ThreadingHTTPServer((host, port), Handler)
    url = f"http://{host}:{port}/"
    print(f"OpenArt Poster Studio: {url}")
    if not args.no_browser:
        threading.Timer(0.7, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        service.process_manager.stop("all")
        service.close()
        server.server_close()
