from __future__ import annotations

from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from prepare_corpus import (ROOT, Retriever, allowed, canonical_url, collect, digest,
                            excerpt, parse_page, prepare_passages, publish, section_for, source_links, validate, validate_published)

PLAN = json.loads((ROOT / "data/knowledge/sources.json").read_text(encoding="utf-8"))
URL = "https://docs.softline.com/ru-ru/lk/example"
DATE = "2026-11-26T16:00:00+00:00"
TEXT = "Откройте нужный кабинет и проверьте номер заказа, прежде чем применять инструкцию к своей покупке."


def article(text=TEXT):
    return ("<html><body><nav>Чужое меню</nav><article><section>"
            '<div class="breadcrumbs">Главная Раздел</div><h1>Проверка заказа</h1>'
            '<div class="content"></div><div class="common-block"><h2>Порядок действий</h2>'
            f"<p>{text}</p></div></section></article><footer>Рекламный подвал</footer></body></html>").encode()


class CorpusTests(unittest.TestCase):
    def test_docx_seeds_match_the_plan_without_editing_the_input(self):
        docx = ROOT / PLAN["source_document"]
        if not docx.is_file():
            self.skipTest("Supply the source document from the contest materials")
        before = digest(docx.read_bytes())
        manifest_path = ROOT / "data/manifest.json"
        if manifest_path.is_file():
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            self.assertEqual(before, next(item["sha256"] for item in manifest["files"] if item["path"] == PLAN["source_document"]))
        self.assertEqual(source_links(docx), sorted(canonical_url(seed) for seed in PLAN["seeds"]))
        self.assertEqual(before, digest(docx.read_bytes()))

    def test_url_boundaries_drop_anchors_queries_and_reject_untrusted_destinations(self):
        self.assertEqual(canonical_url("../lk/example?utm_source=x#anchor", "https://docs.softline.com/ru-ru/id/about"), URL)
        self.assertEqual(canonical_url("https://store.softline.ru/delivery_info"), "https://store.softline.ru/delivery_info/")
        for url in ("http://docs.softline.com/ru-ru/lk", "javascript:alert(1)", "https://u:secret@docs.softline.com/ru-ru/lk", "https://docs.softline.com:444/ru-ru/lk", "https://docs.softline.com/ru-ru/lk/%2e%2e/payment"):
            self.assertIsNone(canonical_url(url))
        for url in ("https://docs.softline.com.attacker.test/ru-ru/lk", "https://docs.softline.com/ru-ru/lk-other", "https://docs.softline.com/ru-ru/id/oauth2-token"):
            self.assertFalse(allowed(url, PLAN))

    def test_ssr_sibling_blocks_are_extracted_and_navigation_is_removed(self):
        record, _, state = parse_page(URL, article(), PLAN, {"retrieved_at": DATE})
        self.assertEqual(state, "extracted")
        self.assertIn(TEXT, record["text"])
        self.assertNotIn("Чужое меню", record["text"])
        self.assertNotIn("Главная Раздел", record["text"])
        self.assertNotIn("Рекламный подвал", record["text"])
        self.assertEqual(record["semantic_validation"], "not_performed")

    def test_scripts_forms_and_hidden_elements_do_not_become_evidence(self):
        body = article().replace(b"</article>", '<script>Fake price 0</script><form>Secret form</form><p hidden>Hidden</p><p aria-hidden="true">Also hidden</p></article>'.encode())
        record, _, _ = parse_page(URL, body, PLAN, {"retrieved_at": DATE})
        for text in ("Fake price", "Secret form", "Hidden", "Also hidden"):
            self.assertNotIn(text, record["text"])

    def test_store_table_of_contents_and_json_ld_are_removed(self):
        body = ('<main><div class="b-page-content__column_left"><script>{"text":"duplicate"}</script>'
                '<h1>Заказы магазина</h1><ul><li><a href="#a">Меню один</a></li><li><a href="#b">Меню два</a></li></ul>'
                f'<h2>Подтверждение условий</h2><p>{TEXT}</p></div></main>').encode()
        record, _, state = parse_page("https://store.softline.ru/delivery_info/", body, PLAN, {"retrieved_at": DATE})
        self.assertEqual(state, "extracted")
        self.assertEqual(record["service"], "Store")
        self.assertIn(TEXT, record["text"])
        self.assertNotIn("Меню один", record["text"])
        self.assertNotIn("duplicate", record["text"])

    def test_missing_article_never_falls_back_to_a_login_or_error_page_body(self):
        record, _, state = parse_page(URL, b"<main><h1>Login required</h1><p>Not an article</p></main>", PLAN, {"retrieved_at": DATE})
        self.assertIsNone(record)
        self.assertEqual(state, "unexpected_article_structure")

    def test_section_landing_pages_discover_articles_without_becoming_articles(self):
        body = b'<main><a href="/ru-ru/lk/example">Example</a><a href="/ru-ru/vendors/other">Other service</a></main>'
        record, links, state = parse_page("https://docs.softline.com/ru-ru/lk", body, PLAN, {"retrieved_at": DATE})
        self.assertIsNone(record)
        self.assertEqual(state, "index_only")
        self.assertEqual(links, [URL])

    def test_excerpts_are_bounded_and_do_not_cut_sentences(self):
        lines = ["Первое короткое предложение.", "Это предложение не помещается в оставшийся предел совсем."]
        self.assertEqual(excerpt(lines, 6), lines[0])
        record, _, _ = parse_page(URL, article(" ".join([TEXT] * 20)), PLAN, {"retrieved_at": DATE})
        self.assertLessEqual(record["excerpt_words"], PLAN["excerpt_words"])
        self.assertTrue(record["truncated"])
        self.assertTrue(record["text"].endswith("."))

    def test_stable_identity_is_independent_of_text_and_retrieval_time(self):
        first, _, _ = parse_page(URL, article(), PLAN, {"retrieved_at": DATE})
        second, _, _ = parse_page(URL, article(TEXT + " Изменение."), PLAN, {"retrieved_at": "2026-11-27T16:00:00+00:00"})
        self.assertEqual(first["source_id"], second["source_id"])
        self.assertNotEqual(first["text_sha256"], second["text_sha256"])
        validate([first], PLAN)
        with self.assertRaisesRegex(ValueError, "Duplicate"):
            validate([first, first], PLAN)
        with self.assertRaisesRegex(ValueError, "Service"):
            validate([{**first, "service": "Store"}], PLAN)

    def test_collection_is_bounded_and_keeps_failed_pages_out_of_the_corpus(self):
        failed = "https://docs.softline.com/ru-ru/lk/missing"
        root = canonical_url(PLAN["seeds"][0])
        landing = f'<a href="{URL}">Article</a><a href="{failed}">Missing</a>'.encode()
        def fetch(url):
            if url == root:
                return landing, {"status": "retrieved", "retrieved_at": DATE}
            if url == URL:
                return article(), {"status": "retrieved", "retrieved_at": DATE}
            return None, {"status": "http_error", "http_status": 404}
        with redirect_stdout(io.StringIO()):
            records, report = collect(PLAN, fetch, max_pages=20)
        self.assertEqual(len(records), 1)
        self.assertTrue(any(row["url"] == failed for row in report["failures"]))
        with redirect_stdout(io.StringIO()):
            _, limited = collect(PLAN, fetch, max_pages=2)
        self.assertTrue(limited["limit_reached"])

    def test_a_redirect_uses_the_final_service_instead_of_the_original_service(self):
        target = "https://docs.softline.com/ru-ru/subscriptions/example"
        plan = {**PLAN, "seeds": [URL]}
        def fetch(url):
            return article(), {"status": "retrieved", "retrieved_at": DATE, "final_url": target}
        with redirect_stdout(io.StringIO()):
            records, _ = collect(plan, fetch, max_pages=1)
        self.assertEqual(records[0]["service"], "Softline Подписки")
        self.assertEqual(records[0]["url"], target)

    def test_tls_failure_is_recorded_without_bypassing_certificate_verification(self):
        with tempfile.TemporaryDirectory() as directory, patch("prepare_corpus.shutil.which", return_value="curl"), patch("prepare_corpus.subprocess.run") as run:
            run.return_value = subprocess.CompletedProcess([], 60, "", "certificate error")
            body, meta = Retriever(PLAN, Path(directory))(URL)
            self.assertIsNone(body)
            self.assertEqual(meta["status"], "tls_error")
            command = run.call_args.args[0]
            self.assertNotIn("--insecure", command)
            self.assertNotIn("-k", command)
            self.assertNotIn("--location", command)

    def test_redirects_outside_the_scope_are_not_followed(self):
        def redirect(command, **kwargs):
            Path(command[command.index("--dump-header") + 1]).write_text("HTTP/1.1 302 Found\nLocation: https://attacker.test/\n", encoding="ascii")
            return subprocess.CompletedProcess(command, 0, "302\ntext/html", "")
        with tempfile.TemporaryDirectory() as directory, patch("prepare_corpus.shutil.which", return_value="curl"), patch("prepare_corpus.subprocess.run", side_effect=redirect) as run:
            body, meta = Retriever(PLAN, Path(directory))(URL)
            self.assertIsNone(body)
            self.assertEqual(meta["status"], "redirect_out_of_scope")
            self.assertEqual(run.call_count, 1)

    def test_cache_is_reused_only_when_the_raw_hash_and_trust_metadata_match(self):
        def fetched(command, **kwargs):
            Path(command[command.index("--output") + 1]).write_bytes(article())
            return subprocess.CompletedProcess(command, 0, "200\ntext/html; charset=utf-8", "")
        with tempfile.TemporaryDirectory() as directory, patch("prepare_corpus.shutil.which", return_value="curl"), patch("prepare_corpus.subprocess.run", side_effect=fetched) as run:
            retriever = Retriever(PLAN, Path(directory))
            first, meta = retriever(URL)
            second, cached = retriever(URL)
            self.assertEqual(first, second)
            self.assertEqual(meta["retrieved_at"], cached["retrieved_at"])
            self.assertTrue(cached["cache_hit"])
            self.assertEqual(run.call_count, 1)
            next(Path(directory).glob("*.html")).write_bytes(b"tampered")
            retriever(URL)
            self.assertEqual(run.call_count, 2)

    def test_summary_is_bound_to_its_source_and_never_publishes_the_full_article(self):
        record, _, _ = parse_page(URL, article(), PLAN, {"retrieved_at": DATE})
        notes = {"notes": [{"url": URL, "clean_sha256": record["clean_sha256"],
                            "summary": "Краткий тестовый пересказ процесса для владельца заказа с указанием сервиса и необходимости сверки условий.",
                            "evidence_quote": "Откройте нужный кабинет", "scope_limit": "Тестовая область."}]}
        passages, errors = prepare_passages([record], notes)
        self.assertEqual(errors, [])
        self.assertEqual(passages[0]["text"], notes["notes"][0]["summary"])
        self.assertNotIn("_clean_text", passages[0])
        self.assertEqual(passages[0]["semantic_validation"], "pending_review")
        self.assertLessEqual(len(passages[0]["evidence_quote"].split()), 12)
        changed = {**record, "clean_sha256": "changed"}
        self.assertEqual(prepare_passages([changed], notes)[0], [])

    def test_a_failed_refresh_preserves_the_previous_corpus_and_its_timestamp(self):
        record, _, _ = parse_page(URL, article(), PLAN, {"retrieved_at": DATE})
        note = {"url": URL, "clean_sha256": record["clean_sha256"],
                "summary": "Краткий тестовый пересказ процесса для владельца заказа с указанием сервиса и необходимости сверки условий.",
                "evidence_quote": "Откройте нужный кабинет", "scope_limit": "Тестовая область."}
        report = {"failures": [], "limit_reached": False}
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory)
            published = publish(output, [record], report, {"notes": [note]})
            before = (output / "passages.jsonl").read_bytes()
            self.assertEqual(published["publication"], "published")
            failed = publish(output, [], {**report, "failures": [{"url": URL, "status": "tls_error"}]}, {"notes": [note]})
            self.assertEqual(failed["publication"], "previous_corpus_preserved")
            self.assertEqual((output / "passages.jsonl").read_bytes(), before)
            self.assertEqual(json.loads(before)["retrieved_at"], DATE)
            self.assertEqual(failed["active_corpus_sha256"], digest(before))

    def test_wrong_literal_evidence_is_not_treated_as_a_verified_summary(self):
        record, _, _ = parse_page(URL, article(), PLAN, {"retrieved_at": DATE})
        notes = {"notes": [{"url": URL, "clean_sha256": record["clean_sha256"],
                            "summary": TEXT, "evidence_quote": "Этого утверждения нет в статье", "scope_limit": "Тест"}]}
        passages, errors = prepare_passages([record], notes)
        self.assertEqual(passages, [])
        self.assertEqual(errors[0]["error"], "literal_evidence_not_found_or_too_long")

    def test_an_empty_first_run_does_not_publish_an_empty_index_file(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory)
            result = publish(output, [], {"failures": [], "limit_reached": False}, {"notes": []})
            self.assertEqual(result["publication"], "no_corpus_published")
            self.assertFalse((output / "passages.jsonl").exists())

    def test_committed_artifacts_can_be_checked_offline_and_detect_tampering(self):
        record, _, _ = parse_page(URL, article(), PLAN, {"retrieved_at": DATE})
        notes = {"notes": [{"url": URL, "clean_sha256": record["clean_sha256"],
                            "summary": "Краткий тестовый пересказ процесса для владельца заказа с указанием сервиса и необходимости сверки условий.",
                            "evidence_quote": "Откройте нужный кабинет", "scope_limit": "Тестовая область."}]}
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory)
            publish(output, [record], {"failures": [], "limit_reached": False}, notes)
            result = validate_published(output, PLAN, notes)
            self.assertEqual(result["indexable_summaries"], 1)
            destination = output / "passages.jsonl"
            destination.write_bytes(destination.read_bytes().replace(b"source_summary", b"other_content"))
            with self.assertRaisesRegex(ValueError, "hash mismatch"):
                validate_published(output, PLAN, notes)


if __name__ == "__main__":
    unittest.main()
