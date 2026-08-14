from __future__ import annotations

import importlib.util
import io
import sys
import tempfile
import unittest
from pathlib import Path

from PIL import Image, ImageDraw

from open_source_engine.database import Database


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def load_provider(name: str):
    path = ROOT / "sources" / name / "provider.py"
    spec = importlib.util.spec_from_file_location(f"test_provider_{name}", path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


class NewSourceTests(unittest.TestCase):
    @staticmethod
    def _rijks_config():
        return {
            "about_page": "https://data.rijksmuseum.nl/about/",
            "rights_policy": "https://data.rijksmuseum.nl/policy/",
            "oai_documentation": "https://data.rijksmuseum.nl/docs/oai-pmh/",
            "iiif_documentation": "https://data.rijksmuseum.nl/tutorials/iiif/",
            "allowed_rights": [
                "http://creativecommons.org/publicdomain/mark/1.0/",
                "http://creativecommons.org/publicdomain/zero/1.0/",
            ],
            "allowed_image_hosts": ["iiif.micr.io"],
            "allowed_flat_terms": ["painting", "drawing", "print", "poster", "map", "photograph"],
            "rejected_physical_terms": ["sculpture", "coin", "vase"],
            "evaluation_year": 2026,
            "copyright_term_years": 70,
            "conservative_anonymous_age_years": 171,
            "iiif_max_edge": 4000,
        }

    @staticmethod
    def _rijks_oai_xml(rights="http://creativecommons.org/publicdomain/mark/1.0/", type_label="painting", death="1928-03-03"):
        return f"""<?xml version="1.0" encoding="UTF-8"?>
<OAI-PMH xmlns="http://www.openarchives.org/OAI/2.0/"
 xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#"
 xmlns:ore="http://www.openarchives.org/ore/terms/"
 xmlns:edm="http://www.europeana.eu/schemas/edm/"
 xmlns:dc="http://purl.org/dc/elements/1.1/"
 xmlns:dcterms="http://purl.org/dc/terms/"
 xmlns:skos="http://www.w3.org/2004/02/skos/core#"
 xmlns:svcs="http://rdfs.org/sioc/services#"
 xmlns:rda="http://rdvocab.info/ElementsGr2/">
 <responseDate>2026-08-14T00:00:00Z</responseDate>
 <GetRecord><record>
  <header><identifier>https://id.rijksmuseum.nl/200100988</identifier><datestamp>2026-08-13T00:00:00Z</datestamp></header>
  <metadata><rdf:RDF>
   <ore:Aggregation rdf:about="https://id.rijksmuseum.nl/200100988-aggregation">
    <edm:aggregatedCHO rdf:resource="https://id.rijksmuseum.nl/200100988"/>
    <edm:isShownAt rdf:resource="https://www.rijksmuseum.nl/en/collection/object/example"/>
    <edm:isShownBy rdf:resource="https://iiif.micr.io/mPymb/full/max/0/default.jpg"/>
    <edm:rights rdf:resource="{rights}"/>
   </ore:Aggregation>
   <edm:ProvidedCHO rdf:about="https://id.rijksmuseum.nl/200100988">
    <dc:title xml:lang="en">Misty Sea</dc:title>
    <dcterms:created>1899</dcterms:created>
    <dc:type rdf:resource="https://id.rijksmuseum.nl/type-one"/>
    <dc:creator rdf:resource="https://id.rijksmuseum.nl/artist-one"/>
    <dcterms:medium>oil on canvas</dcterms:medium>
   </edm:ProvidedCHO>
   <edm:Agent rdf:about="https://id.rijksmuseum.nl/artist-one">
    <skos:prefLabel xml:lang="en">Example Artist</skos:prefLabel>
    <rda:dateOfDeath>{death}</rda:dateOfDeath>
   </edm:Agent>
   <skos:Concept rdf:about="https://id.rijksmuseum.nl/type-one">
    <skos:prefLabel xml:lang="en">{type_label}</skos:prefLabel>
   </skos:Concept>
   <edm:WebResource rdf:about="https://iiif.micr.io/mPymb/full/max/0/default.jpg">
    <svcs:has_service rdf:resource="https://iiif.micr.io/mPymb"/>
   </edm:WebResource>
  </rdf:RDF></metadata>
 </record></GetRecord>
</OAI-PMH>""".encode("utf-8")

    def test_rijksmuseum_parses_oai_and_accepts_strict_public_domain_flat_art(self):
        provider = load_provider("rijksmuseum")
        records, token, response_date = provider._parse_oai(self._rijks_oai_xml())
        self.assertEqual(token, "")
        self.assertEqual(response_date, "2026-08-14T00:00:00Z")
        row, raw = provider.normalize(records[0], self._rijks_config())
        self.assertEqual(row["is_eligible"], 1)
        self.assertEqual(row["public_domain"], 1)
        self.assertEqual(row["artist"], "Example Artist")
        self.assertEqual(row["classification"], "painting")
        self.assertEqual(
            row["primary_image_url"],
            "https://iiif.micr.io/mPymb/full/!4000,4000/0/default.jpg",
        )
        self.assertEqual(raw["rights_gate"]["creator_evidence"][0]["death_year"], 1928)

    def test_rijksmuseum_rejects_in_copyright_physical_or_canada_protected_records(self):
        provider = load_provider("rijksmuseum")
        config = self._rijks_config()
        in_copyright = provider._parse_oai(
            self._rijks_oai_xml(rights="http://rightsstatements.org/vocab/InC/1.0/")
        )[0][0]
        sculpture = provider._parse_oai(self._rijks_oai_xml(type_label="sculpture"))[0][0]
        protected = provider._parse_oai(self._rijks_oai_xml(death="1970-01-01"))[0][0]
        self.assertEqual(provider.normalize(in_copyright, config)[0]["is_eligible"], 0)
        self.assertEqual(provider.normalize(sculpture, config)[0]["is_eligible"], 0)
        self.assertEqual(provider.normalize(protected, config)[0]["is_eligible"], 0)
        self.assertEqual(provider.normalize(protected, config)[0]["public_domain"], 0)

    def test_rijksmuseum_snapshot_removes_record_when_rights_change(self):
        provider = load_provider("rijksmuseum")
        config = self._rijks_config()
        accepted = provider._parse_oai(self._rijks_oai_xml())[0][0]
        restricted = provider._parse_oai(
            self._rijks_oai_xml(rights="http://rightsstatements.org/vocab/InC/1.0/")
        )[0][0]
        with tempfile.TemporaryDirectory() as directory:
            connection = __import__("sqlite3").connect(Path(directory) / "snapshot.sqlite3")
            connection.executescript(provider.SNAPSHOT_SCHEMA)
            saved, removed = provider._apply_snapshot_page(connection, [accepted], config, "now")
            self.assertEqual((saved, removed), (1, 0))
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM records").fetchone()[0], 1)
            saved, removed = provider._apply_snapshot_page(connection, [restricted], config, "later")
            self.assertEqual((saved, removed), (0, 1))
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM records").fetchone()[0], 0)
            connection.close()

    def test_rijksmuseum_full_then_incremental_snapshot_checkpoint(self):
        provider = load_provider("rijksmuseum")
        config = {
            **self._rijks_config(),
            "oai_endpoint": "https://example.test/oai",
            "metadata_prefix": "edm",
            "request_delay_seconds": 0,
        }
        full_page = self._rijks_oai_xml().replace(b"<GetRecord>", b"<ListRecords>").replace(
            b"</GetRecord>", b"</ListRecords>"
        )
        empty_increment = b"""<?xml version="1.0" encoding="UTF-8"?>
<OAI-PMH xmlns="http://www.openarchives.org/OAI/2.0/">
 <responseDate>2026-08-14T00:01:00Z</responseDate>
 <error code="noRecordsMatch">No matching records</error>
</OAI-PMH>"""
        original_fetch = provider.fetch
        try:
            with tempfile.TemporaryDirectory() as directory:
                calls = []

                def fake_fetch(url, fetch_config, accept="*/*"):
                    del fetch_config, accept
                    calls.append(url)
                    return (full_page if len(calls) == 1 else empty_increment), {}

                provider.fetch = fake_fetch
                root = Path(directory)
                snapshot = provider._sync_snapshot(root, config)
                snapshot = provider._sync_snapshot(root, config)
                connection = __import__("sqlite3").connect(snapshot)
                state = dict(connection.execute("SELECT key,value FROM state"))
                self.assertEqual(state["initial_complete"], "1")
                self.assertTrue(state["last_complete_datestamp"].endswith("Z"))
                self.assertEqual(connection.execute("SELECT COUNT(*) FROM records").fetchone()[0], 1)
                self.assertEqual(
                    connection.execute("SELECT COUNT(*) FROM harvest_runs WHERE status='completed'").fetchone()[0], 2
                )
                connection.close()
                self.assertIn("metadataPrefix=edm", calls[0])
                self.assertIn("from=", calls[1])
        finally:
            provider.fetch = original_fetch

    def test_loc_curated_manifest_record_handles_list_date(self):
        provider = load_provider("loc")
        record = {
            "object_id": "abc",
            "metadata": {
                "Title": "Example Map", "Date_text": [], "Date": [], "Digitized": True,
                "Type_of_resource": ["Cartographic"], "Original_format": ["Map"],
                "Id": "https://www.loc.gov/item/abc/", "Url": "https://www.loc.gov/item/abc/",
                "Rights": ["No known restrictions"], "Set": ["Maps"],
            },
            "manifest": {"object_key": "data.labs.loc.gov/free-to-use/data/abc_1.jpg", "size": 100},
        }
        row, raw = provider.normalize(record, {"dataset_page": "https://data.labs.loc.gov/free-to-use/"})
        self.assertEqual(row["object_date"], "")
        self.assertEqual(row["is_eligible"], 1)
        self.assertEqual(row["primary_image_url"], "https://data.labs.loc.gov/free-to-use/data/abc_1.jpg")
        self.assertIn("free_to_use_manifest", raw)

    def test_nga_accepts_open_flat_art_and_rejects_sculpture(self):
        provider = load_provider("nga")
        config = {
            "iiif_max_edge": 4000,
            "open_access_policy": "https://www.nga.gov/artworks/free-images-and-open-access",
            "allowed_flat_terms": ["painting", "print"],
            "rejected_terms": ["sculpture", "bronze"],
        }
        image = {"openaccess": "1", "iiifurl": "https://api.nga.gov/iiif/uuid", "modified": "2026", "assistivetext": ""}
        painting = {"objectid": "1", "title": "Work", "classification": "Painting", "medium": "oil on canvas", "attribution": "Artist"}
        sculpture = {"objectid": "2", "title": "Work", "classification": "Sculpture", "medium": "bronze", "attribution": "Artist"}
        accepted, _ = provider.normalize({"artwork": painting, "image": image}, config)
        rejected, _ = provider.normalize({"artwork": sculpture, "image": image}, config)
        self.assertEqual(accepted["is_eligible"], 1)
        self.assertIn("/full/!4000,4000/", accepted["primary_image_url"])
        self.assertEqual(rejected["is_eligible"], 0)

    def test_landsat_requires_official_jpg_download(self):
        provider = load_provider("landsat")
        config = {
            "catalog_url": "https://eros.usgs.gov/media-gallery/media-gallery-search",
            "public_domain_evidence": "https://www.usgs.gov/faqs/are-there-any-restrictions-use-or-redistribution-landsat-data",
        }
        base = {"title": "Island", "object_url": "https://eros.usgs.gov/media-gallery/earth-as-art/1/island", "source_sensor": "Landsat 8"}
        accepted, _ = provider.normalize({**base, "jpg_download": "https://example.test/island_jpg.zip"}, config)
        rejected, _ = provider.normalize({**base, "jpg_download": ""}, config)
        self.assertEqual(accepted["is_eligible"], 1)
        self.assertEqual(accepted["public_domain"], 1)
        self.assertEqual(rejected["is_eligible"], 0)

    def test_landsat_derives_art_only_crop_from_branded_layout(self):
        provider = load_provider("landsat")
        source = Image.new("RGB", (1000, 1200), "black")
        draw = ImageDraw.Draw(source)
        draw.rectangle((100, 200, 899, 999), fill=(75, 130, 180))
        draw.rectangle((350, 70, 650, 90), fill="white")
        draw.rectangle((50, 1100, 250, 1140), fill="white")
        buffer = io.BytesIO()
        source.save(buffer, format="JPEG", quality=95)
        cropped, evidence = provider._art_only_crop(buffer.getvalue())
        with Image.open(io.BytesIO(cropped)) as result:
            self.assertGreaterEqual(result.width, 790)
            self.assertLessEqual(result.width, 820)
            self.assertGreaterEqual(result.height, 790)
            self.assertLessEqual(result.height, 820)
        self.assertEqual(evidence["recipe"], "art_only_crop_v1")
        self.assertTrue(evidence["excluded_branded_layout"])

    def test_getty_requires_cc0_on_media_not_only_object_metadata(self):
        provider = load_provider("getty")
        config = {
            "object_api_prefix": "https://data.getty.edu/museum/collection/object/",
            "media_api_prefix": "https://data.getty.edu/media/image/",
            "api_documentation": "https://data.getty.edu/museum/collection/docs/",
            "open_content_program": "https://www.getty.edu/projects/open-content-program/",
            "iiif_max_edge": 4000,
            "allowed_flat_terms": ["painting", "drawing", "photograph", "print"],
            "rejected_terms": ["sculpture"],
        }
        artwork = {
            "id": "https://data.getty.edu/museum/collection/object/one",
            "_label": "Example",
            "classified_as": [{"id": "http://vocab.getty.edu/aat/300033618", "_label": "Paintings"}],
            "identified_by": [{"type": "Name", "_label": "Preferred Title", "content": "Example"}],
            "subject_to": [{"classified_as": [{"id": "http://creativecommons.org/publicdomain/zero/1.0/"}]}],
        }
        rejected, _ = provider.normalize(
            {"object_id": "one", "object_url": artwork["id"], "artwork": artwork, "selected_media": None}, config
        )
        accepted, raw = provider.normalize(
            {
                "object_id": "one", "object_url": artwork["id"], "artwork": artwork,
                "selected_media": {
                    "media_id": "https://data.getty.edu/media/image/one", "cc0": True,
                    "download_clearance": True, "iiif_service": "https://media.getty.edu/iiif/image/one",
                    "rights_holders": ["The J. Paul Getty Museum"], "width": 5000, "height": 4000,
                },
            }, config
        )
        self.assertEqual(rejected["is_eligible"], 0)
        self.assertEqual(rejected["public_domain"], 0)
        self.assertEqual(accepted["is_eligible"], 1)
        self.assertIn("/full/4000,/", accepted["primary_image_url"])
        self.assertIn("selected_media", raw)

    def test_getty_media_evidence_requires_download_clearance(self):
        provider = load_provider("getty")
        config = {
            "cc0_ids": ["http://creativecommons.org/publicdomain/zero/1.0/"],
            "download_clearance_ids": ["https://data.getty.edu/local/thesaurus/clearance/download"],
        }
        digital = {
            "id": "digital", "format": "image/tiff",
            "dimension": [
                {"_label": "Width", "value": 5000}, {"_label": "Height", "value": 4000},
            ],
            "access_point": [{
                "id": "https://media.getty.edu/iiif/image/example", "conforms_to": "http://iiif.io/api/image"
            }],
        }
        media = {
            "id": "media", "digitally_shown_by": [digital],
            "subject_to": [{"classified_as": [{"id": "http://creativecommons.org/publicdomain/zero/1.0/"}]}],
        }
        evidence = provider._media_evidence(media, config)
        self.assertTrue(evidence["cc0"])
        self.assertFalse(evidence["download_clearance"])
        media["subject_to"][0]["classified_as"].append(
            {"id": "https://data.getty.edu/local/thesaurus/clearance/download"}
        )
        self.assertTrue(provider._media_evidence(media, config)["download_clearance"])

    def test_walters_requires_flat_art_official_image_and_conservative_rights_evidence(self):
        provider = load_provider("walters")
        config = {
            "rights_policy": "https://thewalters.org/about/policies/rights-reproductions/",
            "open_data_page": "https://api.thewalters.org/index.html",
            "repository_url": "https://github.com/WaltersArtMuseum/api-thewalters-org",
            "allowed_image_hosts": ["art.thewalters.org"],
            "evaluation_year": 2026,
            "copyright_term_years": 70,
            "conservative_anonymous_age_years": 171,
            "allowed_flat_terms": ["painting", "drawing", "print", "folio"],
            "rejected_physical_terms": ["sculpture", "statue", "vase", "album", "binding"],
            "restricted_rights_terms": ["copyright", "all rights reserved", "on loan", "lent by"],
        }
        artwork = {
            "ObjectID": "one", "Title": "River Landscape", "ObjectName": "oil paintings (visual works)",
            "Classification": "Painting & Drawing", "Medium": "oil on canvas", "DateEndYear": "1900",
            "DateText": "ca. 1900", "ResourceURL": "https://purl.thewalters.org/art/one",
            "CreditLine": "Walters Art Museum", "Description": "", "Inscriptions": "", "Creators": "7",
        }
        media = {
            "ObjectID": "one", "ImageURL": "https://art.thewalters.org/images/raw/example.jpg",
            "MediaType": "Image", "MediaView": "Front", "Rank": "1", "IsPrimary": "1",
            "official_host_and_raw_path": True,
        }
        creator = {"id": "7", "name": "Example Artist", "date": "(1840-1910)", "death_year": 1910}
        accepted, raw = provider.normalize(
            {"artwork": artwork, "selected_media": media, "creators": [creator]}, config
        )
        self.assertEqual(accepted["is_eligible"], 1)
        self.assertEqual(accepted["public_domain"], 1)
        self.assertIn("conservative", accepted["eligibility_explanation"])
        self.assertEqual(raw["rights_gate"]["creator_evidence"][0]["death_year"], 1910)

        bad_host, _ = provider.normalize(
            {"artwork": artwork, "selected_media": {**media, "ImageURL": "https://example.test/example.jpg"},
             "creators": [creator]}, config
        )
        sculpture, _ = provider.normalize(
            {"artwork": {**artwork, "Classification": "Sculpture", "ObjectName": "statue"},
             "selected_media": media, "creators": [creator]}, config
        )
        self.assertEqual(bad_host["is_eligible"], 0)
        self.assertEqual(sculpture["is_eligible"], 0)

    def test_walters_source_policy_does_not_override_record_exceptions(self):
        provider = load_provider("walters")
        config = {
            "rights_policy": "https://thewalters.org/about/policies/rights-reproductions/",
            "open_data_page": "https://api.thewalters.org/index.html",
            "repository_url": "https://github.com/WaltersArtMuseum/api-thewalters-org",
            "allowed_image_hosts": ["art.thewalters.org"],
            "evaluation_year": 2026, "copyright_term_years": 70,
            "conservative_anonymous_age_years": 171,
            "allowed_flat_terms": ["painting"], "rejected_physical_terms": ["sculpture"],
            "restricted_rights_terms": ["copyright", "on loan", "lent by"],
        }
        artwork = {
            "ObjectID": "two", "Title": "Recent Work", "ObjectName": "painting",
            "Classification": "Painting & Drawing", "Medium": "oil", "DateEndYear": "1960",
            "DateText": "1960", "ResourceURL": "https://purl.thewalters.org/art/two",
            "CreditLine": "On loan from a private owner", "Description": "", "Inscriptions": "", "Creators": "9",
        }
        media = {
            "ImageURL": "https://art.thewalters.org/images/raw/two.jpg",
            "official_host_and_raw_path": True,
        }
        protected = {"id": "9", "name": "Recent Artist", "date": "(1900-1970)", "death_year": 1970}
        rejected, raw = provider.normalize(
            {"artwork": artwork, "selected_media": media, "creators": [protected]}, config
        )
        self.assertEqual(rejected["is_eligible"], 0)
        self.assertEqual(rejected["public_domain"], 0)
        self.assertEqual(raw["rights_gate"]["matched_restriction_term"], "on loan")
        self.assertIsNone(provider._death_year("(French, active 1890-1910)"))

    def test_image_recipe_change_invalidates_old_local_asset(self):
        with tempfile.TemporaryDirectory() as directory:
            db = Database(Path(directory) / "test.sqlite3")
            row = {
                "object_id": "one", "title": "One", "artist": None, "object_date": None,
                "department": None, "classification": "Image", "object_name": "Image",
                "medium": None, "public_domain": 1, "rights_and_reproduction": "Public domain",
                "object_url": "https://example.test/one", "primary_image_url": "https://example.test/one.jpg",
                "metadata_date": None, "metadata_hash": "same", "eligibility_code": "ok",
                "eligibility_explanation": "test", "is_eligible": 1,
                "image_recipe": "official_original_v1",
            }
            db.save_record(row, "{}", "run-1", "2026-01-01T00:00:00Z")
            db.save_image("one", "data/images/old.jpg", "abc", 2000, 2000,
                          "downloaded_resolution_passed", "run-1", "2026-01-01T00:00:01Z")
            changed, refresh = db.save_record(
                {**row, "image_recipe": "art_only_crop_v1"}, "{}", "run-2", "2026-01-02T00:00:00Z"
            )
            current = db.object("one")
            self.assertFalse(changed)
            self.assertTrue(refresh)
            self.assertIsNone(current["image_path"])
            self.assertEqual(current["image_status"], "remote_image_changed")
            db.close()

    def test_manual_rejection_survives_remote_image_change(self):
        with tempfile.TemporaryDirectory() as directory:
            db = Database(Path(directory) / "test.sqlite3")
            row = {
                "object_id": "excluded", "title": "Excluded", "artist": None, "object_date": None,
                "department": None, "classification": "Image", "object_name": "Image", "medium": None,
                "public_domain": 1, "rights_and_reproduction": "Public domain",
                "object_url": "https://example.test/excluded",
                "primary_image_url": "https://example.test/old.jpg", "metadata_date": None,
                "metadata_hash": "old", "eligibility_code": "ok", "eligibility_explanation": "test",
                "is_eligible": 1, "image_recipe": "official_original_v1",
            }
            db.save_record(row, "{}", "run-1", "2026-01-01T00:00:00Z")
            db.conn.execute(
                "UPDATE objects SET manual_edge_review='rejected',manual_review_note='edge' WHERE object_id='excluded'"
            )
            db.conn.commit()
            db.save_record(
                {**row, "primary_image_url": "https://example.test/new.jpg", "metadata_hash": "new"},
                "{}", "run-2", "2026-01-02T00:00:00Z",
            )
            self.assertEqual(db.object("excluded")["manual_edge_review"], "rejected")
            db.close()

    def test_wikimedia_accepts_strict_cc0_theme_candidate_and_rejects_search_noise(self):
        provider = load_provider("wikimedia")
        config = __import__("json").loads((ROOT / "sources" / "wikimedia" / "config.json").read_text(encoding="utf-8"))

        def metadata(description, *, license_short="CC0"):
            return {
                "LicenseShortName": {"value": license_short},
                "LicenseUrl": {"value": "https://creativecommons.org/publicdomain/zero/1.0/"},
                "UsageTerms": {"value": "CC0 1.0"},
                "AttributionRequired": {"value": "false"},
                "Copyrighted": {"value": "false"},
                "Restrictions": {"value": ""},
                "ImageDescription": {"value": description},
                "Artist": {"value": "Example creator"},
                "Source": {"value": "Own work"},
            }

        base = {
            "pageid": "M1", "title": "File:Pixel city.png", "theme": "game",
            "search_query": "pixel art", "canonical_url": "https://commons.wikimedia.org/wiki/File:Pixel_city.png",
            "categories": [{"title": "Category:Buildings in pixel art"}],
            "imageinfo": [{
                "url": "https://upload.wikimedia.org/wikipedia/commons/a/aa/Pixel_city.png",
                "descriptionurl": "https://commons.wikimedia.org/wiki/File:Pixel_city.png",
                "mime": "image/png", "width": 2000, "height": 1600,
                "extmetadata": metadata("Original pixel art game background"),
            }],
        }
        accepted, raw = provider.normalize(base, config)
        self.assertEqual(accepted["is_eligible"], 1)
        self.assertEqual(accepted["public_domain"], 1)
        self.assertEqual(raw["theme"], "game")

        cc_by = __import__("copy").deepcopy(base)
        cc_by["pageid"] = "M2"
        cc_by["imageinfo"][0]["extmetadata"] = metadata("Original pixel art game background", license_short="CC BY 4.0")
        self.assertEqual(provider.normalize(cc_by, config)[0]["is_eligible"], 0)

        advertising = __import__("copy").deepcopy(base)
        advertising["pageid"] = "M3"
        advertising["imageinfo"][0]["extmetadata"] = metadata("Best home tuition. Contact us 9988786422")
        self.assertEqual(provider.normalize(advertising, config)[0]["is_eligible"], 0)

        ai_style_reference = __import__("copy").deepcopy(base)
        ai_style_reference["pageid"] = "M4"
        ai_style_reference["imageinfo"][0]["extmetadata"] = metadata(
            "Text-to-image FLUX 1.1 artwork in the style of Yoshitaka Amano"
        )
        self.assertEqual(provider.normalize(ai_style_reference, config)[0]["is_eligible"], 0)

    def test_wikimedia_ranked_discovery_does_not_deactivate_unseen_records(self):
        provider = load_provider("wikimedia")
        self.assertFalse(provider.mark_unseen_inactive)


if __name__ == "__main__":
    unittest.main()
