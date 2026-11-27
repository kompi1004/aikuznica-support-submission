import io
import json
from contextlib import redirect_stdout
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from article_sections import Sections, extract_article
from nuxt_payload import read_nuxt_data
from prepare_corpus import ROOT, digest
from prepare_full_corpus import collect_full, fragment_article, load_plan, publish_full

PLAN = load_plan(ROOT / "data/knowledge/full_sources.json")
DATE = "2026-11-27T09:00:00+00:00"
URL = "https://docs.softline.com/ru-ru/lk/example"
META = {"status": "retrieved", "retrieved_at": DATE, "raw_sha256": "a" * 64}


def page(slug="lk/example", blocks=None, extra=None):
    cache = {
        'ROOT_QUERY.articlesCollection({"filter":{"published":true},"lang":"ru-ru","populate":0}).0': {"_id": "example-id", "slug": slug},
        "article": {"slug": slug, "title": "Тестовая инструкция", "content": {"type": "json", "json": blocks or []}},
        "other": {"slug": "lk/unrelated", "title": "Чужая статья", "content": {"type": "json", "json": [{"component": "commonBlock", "settings": {"text": "<p>НЕ СМЕШИВАТЬ</p>"}}]}},
    }
    cache.update(extra or {})
    return ('<nav>Меню</nav><script>window.__NUXT__=' + json.dumps({"apollo": {"defaultClient": cache}}, ensure_ascii=False) + ';</script><footer>Подвал</footer>').encode()


class FullCorpusTests(unittest.TestCase):
    def test_literal_wrapper_and_static_descriptors_are_read_as_data(self):
        source = 'window.__NUXT__=(function(a,b){return {text:a,flag:b,cache:Object.create(null,{x:{value:[a,void 0,-2],enumerable:!0}})}})("Текст",!1);'
        self.assertEqual(read_nuxt_data(source), {"text": "Текст", "flag": False, "cache": {"x": ["Текст", None, -2]}})

    def test_executable_payloads_and_getters_are_rejected(self):
        for source in [
            'window.__NUXT__=(function(){fetch("https://example.test");return {}})();',
            'window.__NUXT__={x:fetch("https://example.test")};',
            'window.__NUXT__={get x(){return 1}};',
            'window.__NUXT__={__proto__:{x:1}};',
            'window.__NUXT__={x:unknown};',
            'window.__NUXT__={};other();',
            'window.__NUXT__=Object.create(null,{x:{get:function(){return 1}}});',
            'window.__NUXT__={broken;',
        ]:
            with self.subTest(source=source), self.assertRaises(ValueError):
                read_nuxt_data(source)

    def test_only_current_article_is_extracted_including_collapsed_faq(self):
        body = page(blocks=[
            {"component": "commonBlock", "settings": {"title": "Счета", "heading": "h2", "anchor": "invoices", "text": "<p>Проверьте номер.</p>"}},
            {"component": "repeatedBlock", "settings": {"collapsable": True, "blocks": [{"value": {"title": "Где исключение?", "heading": "h3", "anchor": "exception", "body": '<p>Другой кабинет: <a href="https://example.test/">ссылка</a>.</p>'}}]}},
        ])
        article, registry, details = extract_article(URL, body)
        text = str(article.sections)
        self.assertEqual(registry["example-id"], "lk/example")
        self.assertEqual(details["method"], "static_nuxt_data_ast")
        self.assertEqual(article.faqs, 1)
        self.assertIn("Другой кабинет", text)
        for unwanted in ("НЕ СМЕШИВАТЬ", "Меню", "Подвал"):
            self.assertNotIn(unwanted, text)
        self.assertEqual(article.sections[-1]["path"], ["Счета", "Где исключение?"])
        self.assertEqual(article.sections[-1]["anchor"], "exception")

    def test_nested_columns_and_api_table_values_keep_text_not_editor_metadata(self):
        blocks = [
            {"component": "sectionColumnsBlock", "settings": {"columns": [{"children": [{"component": "sectionContentBlock", "settings": {"content": [
                {"field": {"name": "title", "type": "text", "label": "Редактор"}, "value": "Возможности"},
                {"field": {"name": "text", "type": "html"}, "value": "<p>Полезное описание.</p>"},
                {"field": {"name": "linksblocks", "type": "set"}, "value": {"links": [{"display": "Меню"}]}},
            ]}}]}]}},
            {"component": "apiTableBlock", "settings": {"table": [
                {"field": {"name": "heading"}, "value": {"title": "Параметры", "heading": "h3", "hash": "params"}},
                {"field": {"name": "attr"}, "value": {"name": "order_id", "type": "string", "required": "required", "description": "<p>Номер заказа.</p>"}},
            ]}},
        ]
        article, _, _ = extract_article(URL, page(blocks=blocks))
        text = str(article.sections)
        for wanted in ("Полезное описание", "order_id | string | required", "Номер заказа"):
            self.assertIn(wanted, text)
        self.assertNotIn("Редактор", text)
        self.assertNotIn("Меню", text)
        self.assertEqual(article.gaps, [])

    def test_dom_tables_links_hidden_text_and_navigation_are_handled(self):
        article = Sections("Проверка", URL, {"a": "lk/another"})
        article.html('<h2 id="conditions">Условия</h2><ul><li><a href="#one">Один</a></li><li><a href="#two">Два</a></li></ul><p hidden>Скрыто</p><table><tr><th>Поле</th><th>Значение</th></tr><tr><td>Срок</td><td>Год</td></tr></table><p><a href="collection://articles/a#details">Источник</a></p>')
        text = str(article.sections)
        self.assertIn("Поле | Значение", text)
        self.assertIn("Срок | Год", text)
        self.assertIn("https://docs.softline.com/ru-ru/lk/another#details", text)
        self.assertEqual(article.unresolved_links, set())
        self.assertNotIn("Скрыто", text)
        self.assertNotIn("Один", text)

    def test_fragments_cover_whole_body_and_have_stable_unique_ids_and_service(self):
        article = Sections("Тест", "https://docs.softline.com/ru-ru/vendors/example")
        article.heading("Раздел", anchor="section")
        for index in range(60):
            article.add(f"Уникальный абзац {index} с проверяемым текстом.")
        rows, stats = fragment_article(article, article.url, META, {**PLAN, "chunk_chars": 600})
        again, _ = fragment_article(article, article.url, {**META, "retrieved_at": "2026-11-28T09:00:00+00:00"}, {**PLAN, "chunk_chars": 600})
        self.assertGreater(len(rows), 1)
        self.assertEqual([row["source_id"] for row in rows], [row["source_id"] for row in again])
        self.assertEqual(len(set(row["source_id"] for row in rows)), len(rows))
        self.assertEqual({row["service"] for row in rows}, {"Softline Vendors"})
        self.assertTrue(all(len(row["text"]) <= 600 for row in rows))
        self.assertEqual(stats["text_units_indexed"], 60)
        for index in range(60):
            self.assertIn(f"Уникальный абзац {index} с проверяемым текстом.", "\n".join(row["text"] for row in rows))

    def test_failed_refresh_preserves_previous_file_byte_for_byte(self):
        with tempfile.TemporaryDirectory() as folder:
            output = Path(folder)
            previous = b'{"previous":"corpus"}\n'
            (output / "passages.jsonl").write_bytes(previous)
            report = {"failures": [{"url": URL, "state": "retrieval_failed"}], "limit_reached": False}
            result = publish_full(output, [{"text": "Incomplete candidate"}], report)
            self.assertEqual(result["publication"], "previous_corpus_preserved")
            self.assertEqual(result["active_corpus_sha256"], digest(previous))
            self.assertEqual((output / "passages.jsonl").read_bytes(), previous)
            self.assertTrue((output / "candidate_passages.jsonl").exists())

    def test_unknown_component_is_visible_and_prevents_publication(self):
        def fetch(url):
            return page(blocks=[{"component": "newUnknownBlock", "settings": {"text": "Не терять"}}]), META
        plan = {**PLAN, "seeds": [URL], "sections": [PLAN["sections"][0]], "max_pages": 3}
        with tempfile.TemporaryDirectory() as folder, redirect_stdout(io.StringIO()):
            records, report = collect_full(plan, fetch, Path(folder) / "cache")
            result = publish_full(Path(folder), records, report)
        self.assertTrue(report["failures"])
        self.assertIn("unsupported_component:newUnknownBlock", str(report["failures"]))
        self.assertEqual(result["publication"], "candidate_incomplete")


if __name__ == "__main__":
    unittest.main()
