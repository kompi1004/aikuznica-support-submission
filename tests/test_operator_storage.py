"""Storage-only acceptance of agreed operator contract; HTTP integration stays with captain."""

import os
import unittest
from unittest.mock import patch

DSN = os.getenv("SUPPORT_CHAT_TEST_DSN")


@unittest.skipUnless(DSN, "Set disposable SUPPORT_CHAT_TEST_DSN; support_chat tables are cleared")
class OperatorStorageTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        from apps.api.app.storage import PostgresChatStorage
        self.storage = PostgresChatStorage(DSN)
        await self.storage.migrate()
        async with self.storage.connect() as connection:
            await connection.execute("TRUNCATE support_chat.operator_replies, support_chat.turn_failures, support_chat.manager_requests, "
                                     "support_chat.turns, support_chat.conversations")

    def request(self, request_id="direct", reason="Нужна отсрочка", offer_ids=None):
        from apps.api.app.api.chat import ManagerRequest
        # The main branch HTTP schema still forbids null. Exercise only the new storage
        # behavior until the captain integrates the nullable schema from contract PR #32.
        return ManagerRequest.model_construct(conversation_id=None, request_id=request_id,
                                              reason=reason, offer_ids=offer_ids or [])

    async def save(self, request):
        from apps.api.app.api.chat import manager_snapshot
        return await self.storage.save_manager_request(request=request, build_snapshot=lambda h: manager_snapshot(h, request))

    async def counts(self):
        async with self.storage.connect() as connection:
            row = await (await connection.execute(
                "SELECT (SELECT count(*) FROM support_chat.conversations) AS conversations, "
                "(SELECT count(*) FROM support_chat.manager_requests) AS requests"
            )).fetchone()
        return row

    async def test_empty_chat_creates_one_conversation_and_replays_original_ids(self):
        from apps.api.app.api.chat import RequestConflict
        from apps.api.app.storage import PostgresChatStorage
        request = self.request()
        manager_id = await self.save(request)
        record = await self.storage.read_manager_request(manager_id)
        self.assertEqual(record["reason"], request.reason)
        self.assertEqual(record["status"], "saved")
        self.assertTrue(record["conversation_id"])
        self.assertEqual(record["snapshot"]["conversation_id"], record["conversation_id"])
        self.assertEqual(record["snapshot"]["messages"], [])
        self.assertEqual(record["snapshot"]["offers"], [])
        reopened = PostgresChatStorage(DSN)
        replay = await reopened.save_manager_request(request=request, build_snapshot=lambda h: self.fail("retry rebuilt snapshot"))
        self.assertEqual(replay, manager_id)
        self.assertEqual(await reopened.read_manager_request(replay), record)
        with self.assertRaises(RequestConflict):
            await self.save(self.request(reason="Изменённая причина"))
        self.assertEqual(await self.counts(), {"conversations": 1, "requests": 1})

    async def test_invalid_direct_offer_or_snapshot_failure_creates_no_orphan(self):
        from apps.api.app.api.chat import UnknownConversationOffer
        with self.assertRaises(UnknownConversationOffer):
            await self.save(self.request(offer_ids=["19575"]))
        def fail(history):
            raise ValueError("snapshot failed")
        with self.assertRaises(ValueError):
            await self.storage.save_manager_request(request=self.request(), build_snapshot=fail)
        self.assertEqual(await self.counts(), {"conversations": 0, "requests": 0})

    async def test_queue_insert_failure_rolls_back_new_conversation(self):
        # JSON encoding fails during the queue INSERT after the conversation INSERT.
        with self.assertRaises(TypeError):
            await self.storage.save_manager_request(request=self.request(), build_snapshot=lambda h: {
                "conversation_id": h.conversation_id, "unserializable": object()})
        self.assertEqual(await self.counts(), {"conversations": 0, "requests": 0})

    async def test_queue_is_newest_first_bounded_and_snapshot_is_immutable(self):
        from apps.api.app.agent import TurnResult
        from apps.api.app.storage import ManagerRequestNotFound
        first = await self.save(self.request("one"))
        second = await self.save(self.request("two", "Проверить документы"))
        records = await self.storage.list_manager_requests(limit=1)
        self.assertEqual([r["manager_request_id"] for r in records], [second])
        self.assertNotIn("snapshot", records[0])
        original = await self.storage.read_manager_request(first)
        async def run(history, requirements):
            self.assertEqual(history, [])
            return TurnResult(response={"text": "Уточните задачу", "status": "clarify", "offers": [], "sources": [],
                                        "requirements": {}, "manager_reason": None}, trace=[], usage=[], latency_ms=1)
        await self.storage.execute_turn(conversation_id=original["conversation_id"], request_id="later",
                                        message="Нужен MDaemon", run=run)
        self.assertEqual(await self.storage.read_manager_request(first), original)
        self.assertEqual(len((await self.storage.read_conversation(original["conversation_id"])).messages), 1)
        with self.assertRaises(ManagerRequestNotFound):
            await self.storage.read_manager_request("missing")
        for limit in (0, 101, True, "1"):
            with self.subTest(limit=limit), self.assertRaises(ValueError):
                await self.storage.list_manager_requests(limit=limit)


class OperatorConfigurationTests(unittest.IsolatedAsyncioTestCase):
    def test_optional_cloudflare_gateway_header_is_passed_to_sdk(self):
        from apps.api.app.main import create_app
        from apps.api.app.settings import Settings
        with patch.dict(os.environ, {
            "SUPPORT_DATA_DSN": "postgresql://unused/test",
            "SUPPORT_LLM_MODEL": "@cf/google/gemma-4-26b-a4b-it",
            "SUPPORT_LLM_API_KEY": "test-key",
            "SUPPORT_LLM_BASE_URL": "https://example.org/ai/v1",
            "SUPPORT_LLM_CLOUDFLARE_GATEWAY_ID": "default",
        }), patch("apps.api.app.main.AsyncOpenAI") as client:
            create_app(Settings.from_env())
        self.assertEqual(client.call_args.kwargs["default_headers"], {"cf-aig-gateway-id": "default"})

    async def test_separate_secret_is_private_and_authorization_preflight_allowed(self):
        from httpx import ASGITransport, AsyncClient
        from apps.api.app.main import create_app
        from apps.api.app.settings import Settings
        with patch.dict(os.environ, {"SUPPORT_DATA_DSN": "postgresql://unused/test", "SUPPORT_LLM_MODEL": "",
                                     "SUPPORT_LLM_API_KEY": "", "SUPPORT_INTERNAL_API_TOKEN": "operator-test-secret",
                                     "SUPPORT_CORS_ORIGINS": "http://localhost:4173"}):
            settings = Settings.from_env()
        self.assertNotIn("operator-test-secret", repr(settings))
        app = create_app(settings)
        self.assertEqual(app.state.internal_api_token, "operator-test-secret")
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.options("/api/v1/internal/manager-requests", headers={
                "Origin": "http://localhost:4173", "Access-Control-Request-Method": "GET",
                "Access-Control-Request-Headers": "Authorization"})
            self.assertEqual(response.status_code, 200)
            self.assertIn("authorization", response.headers["access-control-allow-headers"].lower())
