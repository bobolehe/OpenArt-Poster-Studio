from __future__ import annotations

import csv
import hashlib
import json
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from PIL import Image, ImageDraw

from poster_hub.amazon_research import build_amazon_query, extract_phrases
from poster_hub.catalog import extract_tags, sync_catalog, uid
from poster_hub.config import Settings, SourceConfig
from poster_hub.database import Database, json_list
from poster_hub.server import HubService, ProcessManager
from poster_hub.runtime_settings import choose_directory, save_settings
from poster_hub.studio_core import _market_title
from open_source_engine.storage import ENV_IMAGE_ROOT, image_destination


OBJECT_COLUMNS = """
object_id TEXT PRIMARY KEY,title TEXT,artist TEXT,object_date TEXT,department TEXT,
classification TEXT,object_name TEXT,medium TEXT,public_domain INTEGER,
rights_and_reproduction TEXT,object_url TEXT,primary_image_url TEXT,metadata_date TEXT,
metadata_hash TEXT,raw_json TEXT,eligibility_code TEXT,eligibility_explanation TEXT,
is_eligible INTEGER,first_seen_at TEXT,last_seen_at TEXT,last_changed_at TEXT,last_run_id TEXT,
image_path TEXT,image_sha256 TEXT,image_width INTEGER,image_height INTEGER,image_status TEXT,
manual_edge_review TEXT,manual_review_note TEXT,active INTEGER,duplicate_of_object_id TEXT
"""


class Row(dict):
    def __getitem__(self, key):
        return self.get(key)


class HubTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.services: list[HubService] = []
        self.root = Path(self.temp.name)
        engine = self.root / "sources" / "test"
        (engine / "data" / "images").mkdir(parents=True)
        self.db_path = engine / "data" / "source.sqlite3"
        conn = sqlite3.connect(self.db_path)
        conn.execute(f"CREATE TABLE objects({OBJECT_COLUMNS})")
        image = Image.new("RGB", (1400, 1800), "#9b805f")
        ImageDraw.Draw(image).rectangle((150, 250, 900, 1300), fill="#3b684d")
        for name in ["one.jpg", "two.jpg"]:
            image.save(engine / "data" / "images" / name, quality=92)
        digest = hashlib.sha256((engine / "data" / "images" / "one.jpg").read_bytes()).hexdigest()
        values = [
            ("1", "Alpine Valley", "Artist A", "1901", "Paintings", "Painting", "Artwork", "Oil on canvas", 1,
             "CC0", "https://example.test/1", "https://example.test/1.jpg", "2026-01-01", "m1",
             json.dumps({"tags":[{"term":"Mountain"}]}), "eligible", "public domain", 1,
             "2026", "2026", "2026", "run", "data/images/one.jpg", digest, 1400, 1800,
             "downloaded_resolution_passed", "pending", None, 1, None),
            ("2", "Second View", "Artist B", "1902", "Paintings", "Painting", "Artwork", "Oil", 1,
             "CC0", "https://example.test/2", "https://example.test/2.jpg", "2026-01-01", "m2", "{}",
             "eligible", "public domain", 1, "2026", "2026", "2026", "run", "data/images/two.jpg",
             digest, 1400, 1800, "downloaded_resolution_passed", "pending", None, 1, None),
        ]
        placeholders = ",".join("?" for _ in values[0])
        conn.executemany(f"INSERT INTO objects VALUES({placeholders})", values)
        conn.commit()
        conn.close()
        self.settings = Settings("127.0.0.1", 0, 1200, 5, [
            SourceConfig("test", "Test Museum", "sources/test", "data/source.sqlite3", "#123456")
        ])

    def tearDown(self):
        for service in reversed(self.services):
            service.close()
        self.temp.cleanup()

    def service(self) -> HubService:
        service = HubService(self.root, self.settings)
        self.services.append(service)
        return service

    def test_uid_is_namespaced(self):
        self.assertEqual(uid("met", 42), "met:42")

    def test_met_tags_are_normalized_and_unique(self):
        row = Row(classification="Painting", object_name="Painting", medium="Oil", department="Art")
        tags = extract_tags("met", '{"tags":[{"term":"Mountain"},{"term":"mountain"}]}', row)
        self.assertEqual(tags.count("Mountain"), 1)
        self.assertIn("Painting", tags)

    def test_import_and_cross_source_exact_duplicate_detection(self):
        result = sync_catalog(self.root, self.settings)
        self.assertEqual(result["summary"]["objects"], 2)
        self.assertEqual(result["summary"]["images"], 2)
        self.assertEqual(result["duplicates"]["exact_duplicates"], 1)

    def test_import_is_idempotent(self):
        sync_catalog(self.root, self.settings)
        second = sync_catalog(self.root, self.settings)
        self.assertEqual(second["summary"]["objects"], 2)
        self.assertEqual(second["summary"]["exact_duplicates"], 1)

    def test_optional_source_authors_are_imported(self):
        with sqlite3.connect(self.db_path) as conn:
            conn.execute("""CREATE TABLE authors(
                artist_id TEXT,name_zh TEXT,name_en TEXT,display_name TEXT,movement TEXT,
                artist_url TEXT,work_count INTEGER,page_count INTEGER,birth_year INTEGER,
                death_year INTEGER,description TEXT,external_url TEXT,external_source TEXT,
                match_confidence REAL,enrichment_status TEXT,copyright_status_ca TEXT,
                copyright_expiry_year_ca INTEGER,selection_reason TEXT,selected INTEGER,
                evidence_json TEXT,active INTEGER)""")
            conn.execute("INSERT INTO authors VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", (
                "a1", "测试作者", "Test Artist", "测试作者 Test Artist", "印象主义",
                "https://example.test/artist", 2, 1, 1880, 1950, "Painter",
                "https://example.test/evidence", "Museum", 1.0, "verified_override",
                "public_domain", 2000, "author died 1950", 1, "{}", 1,
            ))
            conn.commit()
        result = sync_catalog(self.root, self.settings)
        self.assertEqual(result["summary"]["authors"], 1)
        self.assertEqual(result["summary"]["selected_authors"], 1)
        listed = self.service().list_authors("test", "selected", "测试", 10, 0)
        self.assertEqual(listed["total"], 1)
        self.assertEqual(listed["authors"][0]["name_en"], "Test Artist")

    def test_review_writes_central_and_source_database(self):
        with sqlite3.connect(self.db_path) as conn:
            conn.execute("""CREATE TABLE sync_queue(
                object_id TEXT PRIMARY KEY,reason TEXT,priority INTEGER,status TEXT,attempts INTEGER,
                last_error TEXT,queued_at TEXT,updated_at TEXT,completed_at TEXT)""")
            conn.execute(
                "INSERT INTO sync_queue VALUES('1','image',100,'pending',0,NULL,'now','now',NULL)"
            )
            conn.commit()
        service = self.service()
        # Avoid Amazon collection in this review-focused test.
        result = service.review("test:1", "rejected", "edge")
        with sqlite3.connect(self.db_path) as conn:
            source_review = conn.execute("SELECT manual_edge_review FROM objects WHERE object_id='1'").fetchone()[0]
            queue_marker = conn.execute(
                "SELECT status,last_error FROM sync_queue WHERE object_id='1'"
            ).fetchone()
        with sqlite3.connect(self.root / "data" / "poster_hub.sqlite3") as conn:
            central_review = conn.execute("SELECT manual_edge_review FROM catalog WHERE uid='test:1'").fetchone()[0]
        self.assertEqual((source_review, central_review), ("rejected", "rejected"))
        self.assertEqual(queue_marker, ("completed", "manual_rejected_skip"))
        self.assertTrue(result["export_queued"])

    def test_review_keeps_full_catalog_export_out_of_request_path(self):
        service = self.service()
        service.export()
        full_export = self.root / "data" / "exports" / "unified_catalog.csv"
        before_digest = hashlib.sha256(full_export.read_bytes()).hexdigest()
        before_mtime = full_export.stat().st_mtime_ns

        service.review("test:1", "rejected", "edge")
        self.assertTrue(service.export_queue.flush(5))

        self.assertEqual(hashlib.sha256(full_export.read_bytes()).hexdigest(), before_digest)
        self.assertEqual(full_export.stat().st_mtime_ns, before_mtime)
        pending_path = self.root / "data" / "exports" / "pending_review.csv"
        with pending_path.open("r", newline="", encoding="utf-8-sig") as handle:
            pending_uids = {row["uid"] for row in csv.DictReader(handle)}
        self.assertNotIn("test:1", pending_uids)
        queue_status = service.status()["export_queue"]
        self.assertFalse(queue_status["running"])
        self.assertEqual(queue_status["queued_files"], [])
        self.assertIsNone(queue_status["last_error"])

    def test_process_manager_starts_once_and_stops(self):
        engine = self.root / "sources" / "test"
        (engine / "run.py").write_text("import time\ntime.sleep(30)\n", encoding="utf-8")
        manager = ProcessManager(self.root, self.settings, lambda _source_id: None)
        first = manager.start(self.settings.sources[0], 17)
        second = manager.start(self.settings.sources[0])
        self.assertTrue(first["started"])
        self.assertEqual(first["quantity"], 17)
        self.assertEqual(manager.processes["test"].args[-2:], ["--max-items", "17"])
        self.assertFalse(second["started"])
        self.assertTrue(manager.stop("test")[0]["stopped"])

    def test_process_manager_rejects_invalid_quantity(self):
        manager = ProcessManager(self.root, self.settings, lambda _source_id: None)
        with self.assertRaisesRegex(ValueError, "1 到 1000"):
            manager.start(self.settings.sources[0], 0)

    def test_custom_image_storage_destination_is_namespaced_by_source(self):
        external = self.root / "external-images"
        previous = os.environ.get(ENV_IMAGE_ROOT)
        os.environ[ENV_IMAGE_ROOT] = str(external)
        try:
            target, stored = image_destination(
                self.root / "sources" / "test", "test", "pending_edge_review", "one.jpg"
            )
        finally:
            if previous is None:
                os.environ.pop(ENV_IMAGE_ROOT, None)
            else:
                os.environ[ENV_IMAGE_ROOT] = previous
        self.assertEqual(target, external / "test" / "pending_edge_review" / "one.jpg")
        self.assertEqual(Path(stored), target)

    def test_runtime_settings_save_and_propagate_shared_source_limits(self):
        config = {
            "host": "127.0.0.1", "port": 8765, "min_short_side_px": 1200,
            "near_duplicate_hamming": 5, "sources": [],
        }
        (self.root / "config.json").write_text(json.dumps(config), encoding="utf-8")
        source_config = self.root / "sources" / "test" / "config.json"
        source_config.write_text(json.dumps({"source_specific": "kept"}), encoding="utf-8")
        external = self.root / "stored-images"
        try:
            result = save_settings(self.root, self.settings, {
                "image_storage_path": str(external), "default_download_quantity": 23,
                "min_short_side_px": 1800, "near_duplicate_hamming": 7,
                "minimum_free_disk_gb": 2.5, "request_timeout_seconds": 90,
                "retry_attempts": 6, "amazon_browser_proxy": "http://127.0.0.1:3456",
                "host": "127.0.0.1", "port": 8765,
            })
            propagated = json.loads(source_config.read_text(encoding="utf-8"))
            self.assertEqual(result["storage_mode"], "custom")
            self.assertEqual(self.settings.default_download_quantity, 23)
            self.assertEqual(propagated["source_specific"], "kept")
            self.assertEqual(propagated["min_short_side_px"], 1800)
            self.assertEqual(propagated["retry_attempts"], 6)
            second = save_settings(self.root, self.settings, {"image_storage_path": str(self.root / "new-store")})
            self.assertIn(str(external.resolve()), second["previous_image_storage_paths"])
        finally:
            os.environ.pop(ENV_IMAGE_ROOT, None)

    def test_runtime_settings_reject_zero_download_quantity(self):
        (self.root / "config.json").write_text(json.dumps({
            "host": "127.0.0.1", "port": 8765, "default_download_quantity": 10,
            "min_short_side_px": 1200, "near_duplicate_hamming": 5,
            "minimum_free_disk_gb": 1, "request_timeout_seconds": 120,
            "retry_attempts": 4, "amazon_browser_proxy": "http://127.0.0.1:3456",
            "sources": [],
        }), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "default_download_quantity"):
            save_settings(self.root, self.settings, {"default_download_quantity": 0})

    @patch("poster_hub.runtime_settings.subprocess.run")
    def test_choose_directory_returns_native_selection(self, run):
        selected = str(self.root / "poster-images")
        run.return_value = SimpleNamespace(returncode=0, stdout=selected + "\r\n", stderr="")
        result = choose_directory(str(self.root))
        self.assertEqual(result, {"selected": True, "path": selected})
        self.assertEqual(run.call_args.kwargs["env"]["POSTER_STUDIO_INITIAL_DIR"], str(self.root.resolve()))

    @patch("poster_hub.runtime_settings.subprocess.run")
    def test_choose_directory_handles_cancel(self, run):
        run.return_value = SimpleNamespace(returncode=0, stdout="", stderr="")
        self.assertEqual(choose_directory(), {"selected": False, "path": ""})

    def test_hub_serves_an_image_from_configured_external_storage(self):
        external = self.root / "external-images"
        external.mkdir()
        target = external / "test" / "pending_edge_review" / "one.jpg"
        target.parent.mkdir(parents=True)
        target.write_bytes((self.root / "sources" / "test" / "data" / "images" / "one.jpg").read_bytes())
        with sqlite3.connect(self.db_path) as conn:
            conn.execute("UPDATE objects SET image_path=? WHERE object_id='1'", (target.as_posix(),))
            conn.commit()
        (self.root / "config.json").write_text(
            json.dumps({"image_storage_path": str(external)}), encoding="utf-8"
        )
        self.settings.image_storage_path = str(external)
        try:
            path, mime = self.service().image("test:1")
            self.assertEqual(path, target.resolve())
            self.assertEqual(mime, "image/jpeg")
        finally:
            os.environ.pop(ENV_IMAGE_ROOT, None)

    def test_amazon_query_omits_source_title_artist_colour_and_orientation(self):
        analysis = {"style_tags":["Impressionist Art"], "subject_tags":["landscape"], "user_tags":[]}
        query = build_amazon_query(analysis)
        self.assertEqual(query, "impressionist art landscape wall art poster")
        for forbidden in ["alpine valley", "artist a", "blue", "portrait"]:
            self.assertNotIn(forbidden, query)

    def test_phrase_counts_use_multiple_product_titles(self):
        phrases = extract_phrases([
            "Vintage Landscape Wall Art Print for Living Room Decor",
            "Classic Landscape Wall Art Print and Living Room Decor",
            "Botanical Poster Print",
        ])
        counts = {x["term"]: x["count"] for x in phrases}
        self.assertEqual(counts["wall art print"], 2)
        self.assertEqual(counts["living room decor"], 2)

    def test_market_title_recombines_generic_phrases(self):
        analysis = {"style_tags":["Impressionist Art"], "subject_tags":["landscape"], "user_tags":[]}
        research = {"phrases":[{"term":"wall art print","count":4},{"term":"living room decor","count":3}]}
        title = _market_title(analysis, research)
        self.assertIn("Impressionist Art Landscape Wall Art Print", title)
        self.assertIn("Living Room Decor", title)
        self.assertNotIn("Alpine Valley", title)

    def test_json_list_tolerates_invalid_data(self):
        self.assertEqual(json_list("not-json"), [])


if __name__ == "__main__":
    unittest.main()
