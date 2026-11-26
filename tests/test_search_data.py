"""Integration tests for an isolated PostgreSQL seeded with the supplied data."""

import asyncio
from contextlib import asynccontextmanager
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from xml.etree.ElementTree import ParseError

from test_agent import ScriptedModel, call, finish


DSN = os.getenv("SUPPORT_DATA_TEST_DSN")


@unittest.skipUnless(DSN, "Set SUPPORT_DATA_TEST_DSN to a test DB seeded with catalog and knowledge")
class SearchDataTests(unittest.TestCase):
    def run_async(self, coroutine):
        loop = asyncio.SelectorEventLoop()
        try:
            return loop.run_until_complete(coroutine)
        finally:
            loop.close()

    def setUp(self):
        import psycopg
        from psycopg.rows import dict_row

        from apps.api.app.catalog.service import CatalogSearch
        from apps.api.app.knowledge.service import KnowledgeSearch

        @asynccontextmanager
        async def connect():
            async with await psycopg.AsyncConnection.connect(DSN, row_factory=dict_row) as connection:
                yield connection

        self.catalog = CatalogSearch(connect)
        self.knowledge = KnowledgeSearch(connect)

    def test_exact_identifiers_and_availability(self):
        async def check():
            self.assertTrue(await self.catalog.catalog_ready())
            group = await self.catalog.search_products("MDaemon Messaging Server")
            self.assertEqual([p["group_id"] for p in group["products"]], ["16940"])
            by_id = await self.catalog.search_products("16940")
            self.assertEqual(by_id["products"][0]["group_id"], "16940")
            by_sku = await self.catalog.search_products("x5-p1-std-nb-1rnl-a")
            self.assertEqual([p["offer_id"] for p in by_sku["products"]], ["463432"])
            options = await self.catalog.get_product_options(group_id="16940", limit=2)
            self.assertEqual(options["catalog_snapshot"], "2026-11-25 14:12")
            self.assertEqual([(p["offer_id"], p["price"], p["params"]["К-во пользователей до"])
                              for p in options["offers"]], [("19574", "47808", "5"), ("19575", "61698", "10")])
            by_seats = await self.catalog.get_product_options(group_id="16940", filters={
                "params": {"К-во пользователей до": "10"}, "availability": True})
            self.assertIn("19575", {p["offer_id"] for p in by_seats["offers"]})
            for offer in by_seats["offers"]:
                self.assertEqual(offer["params"]["К-во пользователей до"], "10")
                self.assertIs(offer["availability"], True)
            for offer_id, price in [("424574", None), ("463432", "5020")]:
                offer = (await self.catalog.get_product_options(offer_id=offer_id))["offers"][0]
                self.assertEqual(offer["price"], price)
                self.assertIs(offer["availability"], False)

        self.run_async(check())

    def test_search_by_need_returns_catalog_candidates(self):
        async def check():
            result = await self.catalog.search_products("почтовый сервер для компании", limit=5)
            self.assertTrue(any("почтовый сервер" in item["name"].lower() or item["group_id"] == "16940"
                                for item in result["products"]))
            no_match = await self.catalog.search_products("zxnovalidproductidxx")
            self.assertEqual(no_match["products"], [])

        self.run_async(check())

    def test_knowledge_scope_and_source(self):
        async def check():
            keys = await self.knowledge.search_knowledge("где скачать ключи", service="lk", limit=1)
            self.assertEqual(keys["passages"][0]["source_id"], "kb-4a07a7d7152afa3b81bb")
            self.assertEqual(keys["warnings"], [])
            delivery = await self.knowledge.search_knowledge("доставка и оплата", service="Store")
            self.assertEqual([p["service"] for p in delivery["passages"]], ["Store"])
            ambiguous = await self.knowledge.search_knowledge("как оплатить заказ", limit=1)
            self.assertIn("service_scope_not_confirmed", ambiguous["warnings"])
            missing = await self.knowledge.search_knowledge("как оплатить заказ", service="другой сервис")
            self.assertEqual(missing["passages"], [])

        self.run_async(check())

    def test_agent_uses_real_catalog_tools(self):
        from apps.api.app.agent import ConsultationEngine, SearchTools

        engine = ConsultationEngine(ScriptedModel(
            call("search_products", query="MDaemon Messaging Server", limit=3),
            call("get_product_options", group_id="16940", offer_id=None, limit=2),
            finish(status="recommendation", text="Вот вариант на десять пользователей.", offer_ids=["19575"]),
        ), SearchTools(self.catalog.search_products, self.catalog.get_product_options,
                       self.knowledge.search_knowledge))
        result = self.run_async(engine.run("Нужен MDaemon на 10 пользователей"))
        self.assertEqual(result.response["status"], "recommendation")
        self.assertEqual(result.response["offers"][0]["price"], "61698")
        self.assertEqual(result.response["sources"][0]["source_id"], "catalog:2026-11-25 14:12:19575")

    def test_failed_candidate_keeps_active_snapshot_and_new_candidate_replaces_it(self):
        import psycopg

        from apps.api.app.catalog.importer import import_catalog
        from apps.api.app.catalog.service import ACTIVE

        start = '<yml_catalog date="2026-11-26 17:00"><shop><offers>'
        offer = '<offer id="1" available="false"><name>Контрольный товар</name><price>0.00</price></offer>'
        end = '</offers></shop></yml_catalog>'
        with TemporaryDirectory() as temporary, psycopg.connect(DSN, autocommit=True) as connection:
            path = Path(temporary) / "candidate.xml"
            with connection.transaction(force_rollback=True):
                earlier = connection.execute(ACTIVE).fetchone()
                path.write_text(start + offer, encoding="utf-8")
                with self.assertRaises(ParseError):
                    import_catalog(connection, path)
                path.write_text(start + offer + offer + end, encoding="utf-8")
                with self.assertRaises(psycopg.errors.UniqueViolation):
                    import_catalog(connection, path)
                path.write_text(start + offer + end, encoding="utf-8")
                with self.assertRaisesRegex(ValueError, "count requirements"):
                    import_catalog(connection, path, minimum_ratio=0.85)
                self.assertEqual(connection.execute(ACTIVE).fetchone(), earlier)
                self.assertTrue(import_catalog(connection, path)["changed"])
                self.assertFalse(import_catalog(connection, path)["changed"])
                path.write_text(start.replace("2026-11-26", "2026-11-24") + offer + end, encoding="utf-8")
                with self.assertRaisesRegex(ValueError, "older than active"):
                    import_catalog(connection, path)
            self.assertEqual(connection.execute(ACTIVE).fetchone(), earlier)
