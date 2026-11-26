"""ASGI tests run the real router and engine with scripted search/model and storage."""

from copy import deepcopy
import importlib.util
import unittest
from unittest.mock import AsyncMock

from apps.api.app.agent import AgentError, ConsultationEngine, SearchTools
from test_agent import ScriptedModel, call, finish


HAS_API_DEPENDENCIES = all(importlib.util.find_spec(name) for name in ("fastapi", "httpx"))


@unittest.skipUnless(HAS_API_DEPENDENCIES, "Install FastAPI and httpx for chat API tests")
class ChatAPITests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        from fastapi import FastAPI
        from httpx import ASGITransport, AsyncClient
        from apps.api.app.api.chat import create_chat_router, StoredTurn, ConversationNotFound, RequestConflict

        class TestStorage:
            def __init__(self):
                self.conversations = {}
                self.responses = {}

            async def execute_turn(self, *, conversation_id, request_id, message, run):
                original_input = (conversation_id, message)
                if request_id in self.responses:
                    earlier_input, earlier_response = self.responses[request_id]
                    if original_input != earlier_input:
                        raise RequestConflict
                    return earlier_response
                if conversation_id is None:
                    conversation_id = f"test-conversation-{len(self.conversations) + 1}"
                    history, requirements = [], {}
                else:
                    if conversation_id not in self.conversations:
                        raise ConversationNotFound
                    history, requirements = self.conversations[conversation_id]
                result = await run(deepcopy(history), deepcopy(requirements))
                saved = StoredTurn(conversation_id, f"test-message-{len(self.responses) + 1}", result.response)
                history = history + [
                    {"role": "user", "text": message},
                    {"role": "assistant", **result.response},
                ]
                self.conversations[conversation_id] = (history, result.response["requirements"])
                self.responses[request_id] = (original_input, saved)
                return saved

        self.storage = TestStorage()
        self.model = ScriptedModel(
            call("search_products", query="MDaemon", limit=3),
            finish(text="Сколько пользователей?", requirement_updates=[{
                "field": "product", "value": "MDaemon", "evidence_quote": "MDaemon"}]),
            call("get_product_options", group_id="16940", offer_id=None, limit=3),
            finish(text="Подойдёт вариант на 10 пользователей.", status="recommendation",
                   offer_ids=["19575"], requirement_updates=[{
                       "field": "users", "value": "10", "evidence_quote": "10 пользователей"}]),
        )
        self.options = AsyncMock(return_value={"catalog_snapshot": "fixture-catalog", "offers": [
            {"offer_id": "19574", "group_id": "16940", "name": "MDaemon, 5 пользователей",
             "price": "47808", "currency": "RUR", "availability": True},
            {"offer_id": "19575", "group_id": "16940", "name": "MDaemon, 10 пользователей",
             "price": "61698", "currency": "RUR", "availability": True},
        ]})
        self.products = AsyncMock(return_value={"catalog_snapshot": "fixture-catalog", "products": [
            {"group_id": "16940", "name": "MDaemon Messaging Server"},
        ]})
        self.engine = ConsultationEngine(self.model, SearchTools(self.products, self.options, AsyncMock()))
        app = FastAPI()
        app.include_router(create_chat_router(engine=self.engine, storage=self.storage))
        self.client = AsyncClient(transport=ASGITransport(app=app), base_url="http://test")
        self.addAsyncCleanup(self.client.aclose)

    async def post(self, message, request_id="r1", conversation_id=None):
        return await self.client.post("/api/v1/chat", json={
            "conversation_id": conversation_id, "message": message, "request_id": request_id})

    async def test_second_http_turn_uses_history_and_returns_catalog_card(self):
        first = await self.post("Нужен MDaemon с обновлениями на год")
        self.assertEqual(first.status_code, 200, first.text)
        conversation_id = first.json()["conversation_id"]
        self.assertEqual(first.json()["status"], "clarify")
        second = await self.post("10 пользователей", request_id="r2", conversation_id=conversation_id)
        self.assertEqual(second.status_code, 200, second.text)
        reply = second.json()
        self.assertEqual(reply["conversation_id"], conversation_id)
        self.assertEqual(reply["status"], "recommendation")
        self.assertEqual([row["offer_id"] for row in reply["offers"]], ["19575"])
        self.assertEqual(reply["requirements"]["users"]["value"], "10")
        self.assertEqual(reply["sources"][0]["source_id"], "catalog:fixture-catalog:19575")
        self.assertIn("Нужен MDaemon", self.model.messages[2][1]["content"])
        self.assertIn('"value": "MDaemon"', self.model.messages[2][-1]["content"])
        self.assertEqual(len(self.storage.conversations[conversation_id][0]), 4)
        self.assertNotIn("trace", reply)
        self.products.assert_awaited_once()
        self.options.assert_awaited_once()

    async def test_repeated_first_request_replays_reply_and_conflicting_input_is_rejected(self):
        first = await self.post("Нужен MDaemon")
        self.assertEqual(first.status_code, 200, first.text)
        replay = await self.post("Нужен MDaemon")
        self.assertEqual(replay.json(), first.json())
        conflict = await self.post("Другой вопрос")
        self.assertEqual(conflict.status_code, 409)
        self.assertEqual(conflict.json()["code"], "request_conflict")
        self.assertEqual(len(self.model.messages), 2)
        self.assertEqual(len(self.storage.conversations), 1)

    async def test_invalid_request_and_unknown_conversation_use_public_error_format(self):
        blank = await self.post("   ")
        self.assertEqual(blank.status_code, 422)
        self.assertEqual(blank.json(), {
            "code": "invalid_request", "message": "Проверьте сообщение и параметры чата.", "request_id": "r1"})
        malformed = await self.client.post("/api/v1/chat", content="{", headers={"content-type": "application/json"})
        self.assertEqual(malformed.status_code, 422)
        self.assertEqual(malformed.json()["code"], "invalid_request")
        self.assertIsNone(malformed.json()["request_id"])
        missing = await self.post("Сообщение", conversation_id="unknown")
        self.assertEqual(missing.status_code, 404)
        self.assertEqual(missing.json()["code"], "conversation_not_found")
        self.assertEqual(self.model.messages, [])

    async def test_failed_turn_returns_retryable_error_without_success_record(self):
        original_run = self.engine.run
        self.engine.run = AsyncMock(side_effect=AgentError("turn_timeout"))
        failed = await self.post("Нужен MDaemon")
        self.assertEqual(failed.status_code, 504)
        self.assertEqual(failed.json()["code"], "turn_timeout")
        self.assertEqual(self.storage.responses, {})
        self.engine.run = original_run
        retried = await self.post("Нужен MDaemon")
        self.assertEqual(retried.status_code, 200)
