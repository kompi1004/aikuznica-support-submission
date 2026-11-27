"""Integration tests for an isolated PostgreSQL seeded with the supplied data."""

import asyncio
from contextlib import asynccontextmanager
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from xml.etree.ElementTree import ParseError

from test_agent import ScriptedModel, call, finish
from apps.api.app.catalog.licensing import customer_conditions, customer_handoff_requirements, explicit_offer_id, license_issues


DSN = os.getenv("SUPPORT_DATA_TEST_DSN")


class LicenseConditionTests(unittest.TestCase):
    def test_explicit_offer_lookup_ignores_versions_and_multiple_choices(self):
        self.assertEqual(explicit_offer_id("GStarCAD 2027 LT, позиция 532973."), "532973")
        self.assertIsNone(explicit_offer_id("GStarCAD 2027 LT на 12 ПК"))
        self.assertIsNone(explicit_offer_id("Сравни позицию 532973 и позицию 532977"))

    def test_update_period_does_not_set_the_license_duration(self):
        self.assertEqual(customer_conditions([
            "Нужен MDaemon с обновлениями на год.", "На 10 пользователей.",
        ]), {"updates": 12, "users": 10})

    def test_license_duration_and_updates_are_independent(self):
        self.assertEqual(customer_conditions([
            "Лицензия на два года, обновления на один год.",
            "Теперь обновления на 6 месяцев.",
        ]), {"term": 24, "updates": 6})
        self.assertEqual(customer_conditions(["Без обновлений на год, нужна поддержка на год."]), {})

    def test_catalog_offer_requires_separate_evidence_for_updates(self):
        conditions = {"updates": 12, "users": 10}
        annual = {"name": "MDaemon (лицензия с подпиской на обновления на 1 год), 10 пользователей",
                  "params": {"Срок действия": "12 мес."}}
        duration_only = {"name": "MDaemon (лицензия на 2 года), 10 пользователей",
                         "params": {"Срок действия": "24 мес."}}
        self.assertEqual(license_issues(annual, conditions), [])
        self.assertEqual(license_issues(duration_only, conditions),
                         [{"field": "срок обновлений", "status": "unknown"}])
        self.assertEqual(license_issues(annual, conditions | {"updates": 24}),
                         [{"field": "срок обновлений", "status": "mismatch"}])

    def test_follow_up_replaces_explicit_license_duration(self):
        self.assertEqual(customer_conditions([
            "Нужна годовая лицензия для 10 пользователей.",
            "Теперь бессрочная лицензия для 5 пользователей.",
        ]), {"term": "perpetual", "users": 5})

    def test_quantity_on_price_does_not_prove_device_capacity(self):
        offer = {"name": "Цена за 1 ПК", "description": "Минимальная покупка: от 16 шт."}
        self.assertEqual(license_issues(offer, {"devices": 1, "order": 12}), [
            {"field": "количество компьютеров или узлов", "status": "unknown"},
            {"field": "размер заказа", "status": "mismatch"},
        ])

    def test_operator_device_facts_are_recovered_from_multiple_turns(self):
        facts = customer_handoff_requirements(["Нужна РЕД ОС для 500 планшетов.", "Они на ARM. Можно одну лицензию на все?"])
        self.assertEqual(facts["devices"], {"value": "500", "evidence_quote": "500 планшетов"})
        self.assertEqual(facts["architecture"], {"value": "ARM", "evidence_quote": "ARM"})
        self.assertEqual(customer_handoff_requirements(["Пока сравниваем ARM и x86_64."]), {})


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

    def test_search_by_exact_catalog_vendor_finds_product_groups(self):
        result = self.run_async(self.catalog.search_products("МойОфис", limit=5))
        self.assertTrue(result["products"])
        self.assertTrue(any("мойофис" in product["name"].casefold() for product in result["products"]))

    def test_catalog_checks_mdaemon_update_period_before_ranking_offers(self):
        async def check():
            conditions = customer_conditions(["MDaemon с обновлениями на год", "На 10 пользователей"])
            options = await self.catalog.get_product_options(
                group_id="16940", filters={"license_conditions": conditions})
            self.assertIn("19575", {item["offer_id"] for item in options["offers"]})
            selected = (await self.catalog.get_product_options(offer_id="477650"))["offers"][0]
            self.assertTrue(license_issues(selected, conditions))

        self.run_async(check())

    def test_knowledge_scope_and_source(self):
        async def check():
            keys = await self.knowledge.search_knowledge("где скачать ключи", service="lk", limit=1)
            self.assertEqual(keys["passages"][0]["url"].split("#")[0],
                             "https://docs.softline.com/ru-ru/lk/fulfillment")
            self.assertEqual(keys["warnings"], [])
            delivery = await self.knowledge.search_knowledge("доставка и оплата", service="Store")
            self.assertEqual(delivery["passages"][0]["url"], "https://store.softline.ru/delivery_info/")
            self.assertEqual({p["service"] for p in delivery["passages"]}, {"Store"})
            ambiguous = await self.knowledge.search_knowledge("как оплатить заказ", limit=1)
            self.assertIn("service_scope_not_confirmed", ambiguous["warnings"])
            missing = await self.knowledge.search_knowledge("как оплатить заказ", service="другой сервис")
            self.assertEqual(missing["passages"], [])

        self.run_async(check())

    def test_knowledge_search_limits_same_article_and_keeps_specialized_services_out(self):
        import psycopg
        from psycopg.types.json import Jsonb

        with psycopg.connect(DSN, autocommit=True) as connection:
            rows = [(f"scope-test-{i}", "Store", f"https://example.org/page#{i}") for i in range(4)]
            rows += [("scope-test-other", "Store", "https://example.org/other"),
                     ("scope-test-vendor", "Softline Vendors", "https://example.org/vendor")]
            try:
                for key, service, url in rows:
                    connection.execute("""INSERT INTO support_data.knowledge(source_id, service, group_ids, title, text, payload)
                                           VALUES (%s, %s, '{}', 'zxscopeexample123', 'zxscopeexample123', %s)""",
                                       (key, service, Jsonb({"source_id": key, "url": url, "service": service})))
                public = self.run_async(self.knowledge.search_knowledge("zxscopeexample123", limit=5))["passages"]
                self.assertEqual(sum(p["url"].split("#")[0] == "https://example.org/page" for p in public), 2)
                self.assertIn("scope-test-other", {p["source_id"] for p in public})
                self.assertNotIn("scope-test-vendor", {p["source_id"] for p in public})
                explicit = self.run_async(self.knowledge.search_knowledge("zxscopeexample123", service="softline vendors"))
                self.assertEqual([p["source_id"] for p in explicit["passages"]], ["scope-test-vendor"])
            finally:
                connection.execute("DELETE FROM support_data.knowledge WHERE source_id LIKE 'scope-test-%'")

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

    def test_group_license_conditions_are_applied_before_the_result_limit(self):
        async def check():
            conditions = customer_conditions([
                "Нужны чертежи DWG. Нельзя использовать сетевую лицензию. Ищем локальный бессрочный вариант.",
            ])
            self.assertEqual(conditions, {"term": "perpetual", "mode": "local"})
            matching = (await self.catalog.get_product_options(
                group_id="39952", filters={"license_conditions": conditions}, limit=2))["offers"]
            self.assertEqual(len(matching), 2)
            for offer in matching:
                self.assertIn("локальная", offer["name"])
                self.assertFalse(license_issues(offer, conditions))
            annual = (await self.catalog.get_product_options(offer_id="532977"))["offers"][0]
            self.assertEqual(license_issues(annual, conditions), [{"field": "срок лицензии", "status": "mismatch"}])
            protection = (await self.catalog.get_product_options(group_id="419620", filters={
                "license_conditions": customer_conditions(["12 рабочих станций, Windows, новая лицензия на два года"])
            }, limit=2))["offers"]
            self.assertIn("503504", {offer["offer_id"] for offer in protection})
            self.assertNotIn("503505", {offer["offer_id"] for offer in protection})
        self.run_async(check())

    def test_agent_rejects_recommendation_for_real_offer_with_minimum_purchase(self):
        from apps.api.app.agent import ConsultationEngine, SearchTools

        model = ScriptedModel(
            finish(status="recommendation", offer_ids=["451862"]),
            finish(status="answer", offer_ids=["451862"],
                   source_ids=["catalog:2026-11-25 14:12:451862"],
                   text="Для этой позиции минимальная покупка — 16000 штук."),
        )
        engine = ConsultationEngine(model, SearchTools(
            self.catalog.search_products, self.catalog.get_product_options, self.knowledge.search_knowledge))
        result = self.run_async(engine.run("Подходит ли позиция 451862? Заказываем 12 штук."))
        self.assertEqual(result.response["status"], "answer")
        self.assertEqual(result.response["offers"][0]["offer_id"], "451862")
        self.assertNotIn("license_issues", result.response["offers"][0])
        self.assertEqual(result.trace[0]["trigger"], "explicit_offer_id")
        self.assertEqual(result.trace[0]["result_ids"]["offers"], ["451862"])
        self.assertIn('"exact_offer_from_catalog"', model.messages[0][-1]["content"])
        self.assertTrue(any(row["status"] == "invalid_arguments_or_evidence" for row in result.trace))
        self.assertTrue(any(row.get("error_detail") == "offer_license_conditions_not_confirmed"
                            for row in result.trace))
        self.assertTrue(any("offer_license_conditions_not_confirmed" in (m.get("content") or "")
                            for m in model.messages[-1] if m["role"] == "tool"))

    def test_named_catalog_search_returns_filtered_group_options_to_agent(self):
        from apps.api.app.agent import ConsultationEngine, SearchTools

        model = ScriptedModel(
            call("search_products", query="GStarCAD", limit=5),
            finish(status="recommendation", offer_ids=["532973"], text="Подходит локальная постоянная лицензия."),
        )
        engine = ConsultationEngine(model, SearchTools(
            self.catalog.search_products, self.catalog.get_product_options, self.knowledge.search_knowledge))
        result = self.run_async(engine.run("Нужна локальная бессрочная лицензия GStarCAD."))
        self.assertEqual(result.response["status"], "recommendation")
        self.assertEqual(result.response["offers"][0]["offer_id"], "532973")
        self.assertTrue(any(row.get("trigger") == "single_search_result" for row in result.trace))

    def test_exact_sku_card_can_be_shown_with_unknown_platform(self):
        from apps.api.app.agent import ConsultationEngine, SearchTools

        sku = "g2027-lt-лок-пост-11-20"
        model = ScriptedModel(
            call("search_products", query=sku, limit=2),
            call("get_product_options", group_id="null", offer_id="532973", limit=1),
            call("search_knowledge", query="GStarCAD 2027 LT Linux", group_ids=["39952"], service=None, limit=3),
            finish(status="clarify", text="Для этой позиции нужно подтвердить поддержку Linux.",
                   offer_ids=["532973"]),
        )
        engine = ConsultationEngine(model, SearchTools(
            self.catalog.search_products, self.catalog.get_product_options, self.knowledge.search_knowledge))
        result = self.run_async(engine.run(f"Артикул {sku}. Подойдёт для Linux?"))
        self.assertEqual(result.response["status"], "clarify")
        self.assertEqual(result.response["offers"][0]["offer_id"], "532973")
        self.assertIn('"field": "платформа", "status": "unknown"', " ".join(
            m.get("content") or "" for m in model.messages[-1] if m["role"] == "tool"))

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
