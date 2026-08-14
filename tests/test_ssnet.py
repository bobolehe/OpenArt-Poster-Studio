from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path


SSNET_ROOT = Path(__file__).resolve().parents[1] / "sources" / "ssnet"
sys.path.insert(0, str(SSNET_ROOT))

from ssnet_sync.parsing import choose_dbpedia, parse_home_authors, parse_legacy_artist_page
from ssnet_sync.database import Database
from ssnet_sync.sync import enrich_authors
from ssnet_sync.config import Settings
from ssnet_sync.resolver import Candidate, _candidate_score


class SSNetTests(unittest.TestCase):
    def test_open_asset_candidate_accepts_strong_exact_evidence(self):
        reference = {
            "title": "Water Lilies",
            "artist": "Claude Monet",
            "object_date": "1906",
            "medium": "Oil on canvas",
        }
        raw = {
            "title_en": "Water Lilies",
            "collection": "The Art Institute of Chicago",
            "dimensions": "100 x 80 cm",
        }
        candidate = Candidate(
            "artic",
            Path("."),
            {
                "object_id": "1",
                "title": "Water-Lilies",
                "artist": "Claude Monet (French, 1840-1926)",
                "object_date": "1906",
                "medium": "Oil on canvas",
            },
            {"dimensions": "100 x 80 cm"},
        )
        score, evidence = _candidate_score(reference, raw, candidate)
        self.assertGreaterEqual(score, 0.83)
        self.assertIn("artist_anchor:monet", evidence)
        self.assertIn("normalized_title_exact", evidence)

    def test_open_asset_candidate_rejects_dimension_conflict(self):
        reference = {"title": "Example", "artist": "Artist", "object_date": "1900", "medium": "Oil"}
        raw = {"title_en": "Example", "collection": "Museum", "dimensions": "100 x 80 cm"}
        candidate = Candidate(
            "met",
            Path("."),
            {"object_id": "2", "title": "Example", "artist": "Artist", "object_date": "1900", "medium": "Oil"},
            {"dimensions": "50 x 40 cm"},
        )
        score, evidence = _candidate_score(reference, raw, candidate)
        self.assertEqual(score, 0.0)
        self.assertEqual(evidence, [])

    def test_open_asset_candidate_rejects_artist_mismatch(self):
        reference = {"title": "Example", "artist": "Artist One", "object_date": "1900", "medium": "Oil"}
        raw = {"title_en": "Example", "collection": "Museum"}
        candidate = Candidate(
            "cma",
            Path("."),
            {"object_id": "3", "title": "Example", "artist": "Artist Two", "object_date": "1900", "medium": "Oil"},
            {},
        )
        score, evidence = _candidate_score(reference, raw, candidate)
        self.assertEqual(score, 0.0)
        self.assertEqual(evidence, [])

    def test_card_directory_uses_nearest_movement_heading(self):
        html = """
        <h5 class="mb-1">印象主義</h5><div><div class="form-row">
          <div><a href="https://www.ss.net.tw/list1.asp?num=169" title="哈山姆">哈山姆</a></div>
        </div></div>
        """
        rows = parse_home_authors(html, "https://www.ss.net.tw")
        self.assertEqual(rows[0]["movement"], "印象主義")

    def test_nested_legacy_table_does_not_mix_record_and_image_ids(self):
        html = """
        <table><tr><td><table>
          <tr><td><a href="page.asp?id=Work001"><img src="file/Work001/file1.jpg"></a>
            <ul><li>編 號：Work001</li><li>畫 名：第一幅 First</li><li>作 者：作者 Artist</li></ul></td></tr>
          <tr><td><a href="page.asp?id=Work002"><img src="file/Work002/file1.jpg"></a>
            <ul><li>編 號：Work002</li><li>畫 名：第二幅 Second</li><li>作 者：作者 Artist</li></ul></td></tr>
        </table></td></tr></table>
        """
        parsed = parse_legacy_artist_page(html, "https://www.ss.net.tw")
        self.assertEqual([x["object_id"] for x in parsed["records"]], ["Work001", "Work002"])
        for row in parsed["records"]:
            self.assertIn(row["object_id"], row["preview_image_url"])
            self.assertIn(row["object_id"], row["detail_url"])

    def test_dbpedia_uses_explicit_death_category_not_truncated_birth_range(self):
        payload = {"docs": [{
            "label": ["<B>Duccio</B>"],
            "redirectlabel": ["Duccio di Buoninsegna"],
            "typeName": ["Person", "Artist"],
            "comment": ["Duccio di Buoninsegna; c. 1255–1260 – c"],
            "category": ["http://dbpedia.org/resource/Category:1310s_deaths"],
            "resource": ["http://dbpedia.org/resource/Duccio"],
        }]}
        result = choose_dbpedia("Duccio di Buoninsegna", payload)
        self.assertIsNotNone(result)
        self.assertIsNone(result["death_year"])

    def test_other_directory_group_is_not_selected_as_an_author(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "config.json").write_text((SSNET_ROOT / "config.json").read_text(encoding="utf-8"), encoding="utf-8")
            db = Database(root / "data" / "ssnet_reference.sqlite3")
            db.conn.execute(
                """INSERT INTO authors(
                     artist_id,name_zh,name_en,display_name,movement,artist_url,
                     discovered_at,last_seen_at,active)
                   VALUES('100','其他','Other','其他 Other','其他','https://example.test',
                          '2026','2026',1)"""
            )
            db.conn.commit()
            db.close()
            result = enrich_authors(root, Settings.from_file(root / "config.json"))
            db = Database(root / "data" / "ssnet_reference.sqlite3")
            row = db.conn.execute("SELECT * FROM authors WHERE artist_id='100'").fetchone()
            db.close()
            self.assertEqual(result["excluded_groups"], 1)
            self.assertEqual(row["enrichment_status"], "group_not_person")
            self.assertEqual(row["selected"], 0)


if __name__ == "__main__":
    unittest.main()
