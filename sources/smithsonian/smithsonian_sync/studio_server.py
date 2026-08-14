from __future__ import annotations

import argparse
import json
import mimetypes
import os
import sqlite3
import subprocess
import sys
import threading
import urllib.parse
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from .database import Database
from .exports import export_all
from .studio_core import analysis_from_row, analyse_object, generate_title, now


class StudioService:
    def __init__(self, root: Path):
        self.root = root.resolve()
        self.db_path = self.root / "data" / "smithsonian_open_access.sqlite3"
        db = Database(self.db_path)
        db.close()
        self.process: subprocess.Popen | None = None
        self.log_handle = None
        self.lock = threading.Lock()
        self.log_path = self.root / "data" / "logs" / "studio-auto-sync.log"

    def _connect(self):
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def process_running(self) -> bool:
        with self.lock:
            if self.process and self.process.poll() is not None:
                self.process = None
                if self.log_handle:
                    self.log_handle.close()
                    self.log_handle = None
            return self.process is not None

    def start_sync(self) -> dict:
        with self.lock:
            if self.process and self.process.poll() is None:
                return {"started": False, "message": "采集任务已经运行"}
            self.log_path.parent.mkdir(parents=True, exist_ok=True)
            self.log_handle = self.log_path.open("a", encoding="utf-8")
            flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
            self.process = subprocess.Popen(
                [sys.executable, str(self.root / "run.py"), "auto"],
                cwd=self.root,
                stdout=self.log_handle,
                stderr=subprocess.STDOUT,
                creationflags=flags,
            )
            return {"started": True, "pid": self.process.pid}

    def stop_sync(self) -> dict:
        with self.lock:
            if not self.process or self.process.poll() is not None:
                self.process = None
                return {"stopped": False, "message": "当前没有运行中的采集任务"}
            pid = self.process.pid
            self.process.terminate()
            try:
                self.process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.process.kill()
            self.process = None
            if self.log_handle:
                self.log_handle.close()
                self.log_handle = None
            return {"stopped": True, "pid": pid}

    def status(self) -> dict:
        with self._connect() as conn:
            queue = {str(r[0]): int(r[1]) for r in conn.execute("SELECT status,COUNT(*) FROM sync_queue GROUP BY status")}
            counts = {
                "objects": conn.execute("SELECT COUNT(*) FROM objects").fetchone()[0],
                "eligible": conn.execute("SELECT COUNT(*) FROM objects WHERE is_eligible=1").fetchone()[0],
                "pending_review": conn.execute("SELECT COUNT(*) FROM objects WHERE image_status='downloaded_resolution_passed' AND manual_edge_review='pending'").fetchone()[0],
                "approved": conn.execute("SELECT COUNT(*) FROM objects WHERE manual_edge_review='approved'").fetchone()[0],
                "rejected": conn.execute("SELECT COUNT(*) FROM objects WHERE manual_edge_review='rejected'").fetchone()[0],
                "low_resolution": conn.execute("SELECT COUNT(*) FROM objects WHERE image_status='downloaded_low_resolution'").fetchone()[0],
                "title_drafts": conn.execute("SELECT COUNT(*) FROM title_drafts").fetchone()[0],
                "amazon_queries": conn.execute("SELECT COUNT(*) FROM amazon_search_cache WHERE status='ok'").fetchone()[0],
                "amazon_samples": conn.execute("SELECT COALESCE(SUM(result_count),0) FROM amazon_search_cache WHERE status='ok'").fetchone()[0],
                "source_files": conn.execute("SELECT COUNT(*) FROM source_files WHERE status<>'removed'").fetchone()[0],
                "pending_source_files": conn.execute(
                    "SELECT COUNT(*) FROM source_files WHERE status<>'removed' AND (processed_etag IS NULL OR processed_etag<>etag OR status<>'completed')"
                ).fetchone()[0],
            }
        auto_status = {}
        path = self.root / "data" / "exports" / "auto_status.json"
        if path.exists():
            try:
                auto_status = json.loads(path.read_text(encoding="utf-8"))
            except Exception:
                auto_status = {}
        return {"running": self.process_running(), "queue": queue, "counts": counts, "auto_status": auto_status}

    def list_items(self, state: str, limit: int, offset: int) -> dict:
        conditions = {
            "pending": "o.image_status='downloaded_resolution_passed' AND o.manual_edge_review='pending'",
            "approved": "o.manual_edge_review='approved'",
            "rejected": "o.manual_edge_review='rejected'",
            "lowres": "o.image_status='downloaded_low_resolution'",
            "eligible": "o.is_eligible=1",
        }
        where = conditions.get(state, conditions["pending"])
        sql = f"""
          SELECT o.object_id,o.title,o.artist,o.object_date,o.department,o.classification,o.medium,
                 o.object_url,o.image_width,o.image_height,o.image_sha256,o.image_status,
                 o.manual_edge_review,o.manual_review_note,
                 va.object_id AS analysis_object_id,va.orientation,va.dominant_colors_json,
                 va.color_names_json,va.subject_tags_json,va.style_tags_json,va.mood_tags_json,
                 va.room_tags_json,va.user_tags_json,
                 td.title AS draft_title,td.keywords_json,
                 tr.query AS amazon_query,tr.source_url AS amazon_source_url,
                 tr.sample_count AS amazon_sample_count,tr.sample_titles_json,
                 tr.phrases_json AS amazon_phrases_json,tr.source_status AS amazon_source_status,
                 tr.collected_at AS amazon_collected_at
          FROM objects o
          LEFT JOIN visual_analysis va ON va.object_id=o.object_id
          LEFT JOIN title_drafts td ON td.object_id=o.object_id
          LEFT JOIN title_research tr ON tr.object_id=o.object_id
          WHERE o.active=1 AND {where}
          ORDER BY o.last_changed_at DESC,o.object_id DESC LIMIT ? OFFSET ?
        """
        with self._connect() as conn:
            total = conn.execute(f"SELECT COUNT(*) FROM objects o WHERE o.active=1 AND {where}").fetchone()[0]
            rows = conn.execute(sql, (limit, offset)).fetchall()
            items = []
            for row in rows:
                items.append(
                    {
                        "object_id": row["object_id"],
                        "title": row["title"],
                        "artist": row["artist"],
                        "object_date": row["object_date"],
                        "department": row["department"],
                        "classification": row["classification"],
                        "medium": row["medium"],
                        "object_url": row["object_url"],
                        "width": row["image_width"],
                        "height": row["image_height"],
                        "image_status": row["image_status"],
                        "review": row["manual_edge_review"],
                        "review_note": row["manual_review_note"],
                        "image_url": f"/api/image/{urllib.parse.quote(str(row['object_id']), safe='')}?v={str(row['image_sha256'] or '')[:12]}",
                        "analysis": analysis_from_row(row),
                        "draft_title": row["draft_title"],
                        "keywords": json.loads(row["keywords_json"] or "[]"),
                        "amazon_research": {
                            "query": row["amazon_query"],
                            "source_url": row["amazon_source_url"],
                            "sample_count": row["amazon_sample_count"] or 0,
                            "sample_titles": json.loads(row["sample_titles_json"] or "[]"),
                            "phrases": json.loads(row["amazon_phrases_json"] or "[]"),
                            "source_status": row["amazon_source_status"],
                            "collected_at": row["amazon_collected_at"],
                        }
                        if row["amazon_query"]
                        else None,
                    }
                )
        return {"state": state, "total": total, "limit": limit, "offset": offset, "items": items}

    def image(self, object_id: str) -> tuple[Path, str]:
        with self._connect() as conn:
            row = conn.execute("SELECT image_path FROM objects WHERE object_id=?", (object_id,)).fetchone()
        if row is None or not row[0]:
            raise FileNotFoundError(object_id)
        path = (self.root / str(row[0])).resolve()
        image_root = (self.root / "data" / "images").resolve()
        if image_root not in path.parents or not path.exists():
            raise FileNotFoundError(path)
        return path, mimetypes.guess_type(path.name)[0] or "image/jpeg"

    def review(self, object_id: str, decision: str, note: str | None) -> dict:
        db = Database(self.db_path)
        try:
            db.review(object_id, decision, note, now())
        finally:
            db.close()
        generated = generate_title(self.root, object_id) if decision == "approved" else None
        export_all(self.db_path, self.root / "data" / "exports")
        return {"object_id": object_id, "decision": decision, "generated": generated}

    def analyze(self, object_id: str, tags: list[str] | None) -> dict:
        return analyse_object(self.root, object_id, tags)

    def title(self, object_id: str, tags: list[str] | None, force_amazon: bool = False) -> dict:
        result = generate_title(self.root, object_id, tags, force_amazon=force_amazon)
        export_all(self.db_path, self.root / "data" / "exports")
        return result

    def save_title(self, object_id: str, title: str) -> dict:
        title = " ".join(title.split())[:195]
        if not title:
            raise ValueError("title is empty")
        with self._connect() as conn:
            if conn.execute("SELECT 1 FROM objects WHERE object_id=?", (object_id,)).fetchone() is None:
                raise ValueError("unknown object")
            timestamp = now()
            conn.execute(
                """INSERT INTO title_drafts(object_id,title,keywords_json,status,generated_at,updated_at)
                   VALUES(?,?,'[]','edited',?,?)
                   ON CONFLICT(object_id) DO UPDATE SET title=excluded.title,status='edited',updated_at=excluded.updated_at""",
                (object_id, title, timestamp, timestamp),
            )
            conn.commit()
        export_all(self.db_path, self.root / "data" / "exports")
        return {"object_id": object_id, "title": title}

    def log_tail(self, lines: int = 80) -> dict:
        if not self.log_path.exists():
            return {"log": ""}
        content = self.log_path.read_text(encoding="utf-8", errors="replace").splitlines()
        return {"log": "\n".join(content[-lines:])}


class Handler(BaseHTTPRequestHandler):
    service: StudioService
    static_dir: Path

    def log_message(self, fmt, *args):
        return

    def _json(self, data, status=200):
        raw = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _body(self):
        length = int(self.headers.get("Content-Length") or 0)
        return json.loads(self.rfile.read(length).decode("utf-8") or "{}")

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        try:
            if parsed.path == "/api/status":
                return self._json(self.service.status())
            if parsed.path == "/api/items":
                query = urllib.parse.parse_qs(parsed.query)
                state = query.get("state", ["pending"])[0]
                limit = min(100, max(1, int(query.get("limit", [24])[0])))
                offset = max(0, int(query.get("offset", [0])[0]))
                return self._json(self.service.list_items(state, limit, offset))
            if parsed.path == "/api/log":
                return self._json(self.service.log_tail())
            if parsed.path.startswith("/api/image/"):
                object_id = urllib.parse.unquote(parsed.path.rsplit("/", 1)[-1])
                path, mime = self.service.image(object_id)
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
            self.send_header("Content-Type", mimetypes.guess_type(path.name)[0] or "text/plain")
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
            if self.path == "/api/start":
                return self._json(self.service.start_sync())
            if self.path == "/api/stop":
                return self._json(self.service.stop_sync())
            if self.path == "/api/review":
                return self._json(self.service.review(str(body["object_id"]), str(body["decision"]), body.get("note")))
            if self.path == "/api/analyze":
                return self._json(self.service.analyze(str(body["object_id"]), body.get("tags")))
            if self.path == "/api/generate-title":
                return self._json(
                    self.service.title(
                        str(body["object_id"]), body.get("tags"), bool(body.get("force_amazon", False))
                    )
                )
            if self.path == "/api/save-title":
                return self._json(self.service.save_title(str(body["object_id"]), str(body["title"])))
            self._json({"error": "not found"}, 404)
        except Exception as exc:
            self._json({"error": str(exc)}, 400)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args()
    service = StudioService(args.root)
    Handler.service = service
    Handler.static_dir = args.root / "studio" / "static"
    server = ThreadingHTTPServer((args.host, args.port), Handler)
    url = f"http://{args.host}:{args.port}/"
    print(f"Smithsonian Poster Studio: {url}")
    if not args.no_browser:
        threading.Timer(0.7, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
