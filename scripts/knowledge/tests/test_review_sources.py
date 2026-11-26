import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from prepare_corpus import ROOT, digest, write_json
from refresh_review_sources import refresh

PLAN = json.loads((ROOT / "data/knowledge/sources.json").read_text(encoding="utf-8"))
URL = "https://docs.softline.com/ru-ru/lk/example"


class ReviewSourceTests(unittest.TestCase):
    def fixture(self, root):
        review, cache = root / "review", root / "cache"
        review.mkdir(); cache.mkdir()
        write_json(review / "source_check_plan.json", {"sources": [{"source_id": "example", "url": URL, "title": "Test", "quotes": ["Сверьте кабинет"], "scope_limit": "Test scope"}]})
        write_json(review / "source_checks.json", {"sources": [{"source_id": "example", "access_status": "network_error", "checked_at": "old", "error": "TLS error"}]})
        key = digest(URL.encode())
        body = "<p>Сверьте кабинет перед применением.</p>".encode()
        (cache / (key + ".html")).write_bytes(body)
        write_json(cache / (key + ".json"), {"url": URL, "final_url": URL, "raw_sha256": digest(body), "tls_verification": True, "status": "retrieved", "retrieved_at": "2026-11-26T16:00:00+00:00"})
        return review, cache, key

    def test_cached_refresh_is_idempotent_and_keeps_the_real_retrieval_date(self):
        with tempfile.TemporaryDirectory() as directory:
            review, cache, _ = self.fixture(Path(directory))
            refresh(review, cache, PLAN)
            before = (review / "source_checks.json").read_bytes()
            refresh(review, cache, PLAN)
            self.assertEqual((review / "source_checks.json").read_bytes(), before)
            row = json.loads(before)["sources"][0]
            self.assertEqual(row["checked_at"], "2026-11-26T16:00:00+00:00")
            self.assertEqual(row["previous_check"]["error"], "TLS error")
            self.assertTrue(row["quotes"][0]["found"])
            self.assertEqual(row["semantic_validation"], "not_performed")

    def test_tampered_snapshot_does_not_overwrite_the_previous_checks(self):
        with tempfile.TemporaryDirectory() as directory:
            review, cache, key = self.fixture(Path(directory))
            before = (review / "source_checks.json").read_bytes()
            (cache / (key + ".html")).write_bytes(b"tampered")
            with self.assertRaisesRegex(ValueError, "mismatch"):
                refresh(review, cache, PLAN)
            self.assertEqual((review / "source_checks.json").read_bytes(), before)

    def test_browser_observation_is_not_reused_after_the_related_snapshot_changes(self):
        with tempfile.TemporaryDirectory() as directory:
            review, cache, key = self.fixture(Path(directory))
            snapshot_hash = digest((cache / (key + ".html")).read_bytes())
            observation = {"source_id": "example", "url": URL, "quote_visible": True,
                           "related_collection_snapshot_sha256": snapshot_hash, "observed_at": "2026-11-26T16:00:00+00:00"}
            refresh(review, cache, PLAN, {"sources": [observation]})
            self.assertTrue(json.loads((review / "source_checks.json").read_text(encoding="utf-8"))["sources"][0]["browser_check"]["quote_visible"])
            observation["related_collection_snapshot_sha256"] = "changed"
            refresh(review, cache, PLAN, {"sources": [observation]})
            row = json.loads((review / "source_checks.json").read_text(encoding="utf-8"))["sources"][0]
            self.assertNotIn("browser_check", row)
            self.assertEqual(row["browser_check_status"], "source_snapshot_changed_recheck_required")


if __name__ == "__main__":
    unittest.main()
