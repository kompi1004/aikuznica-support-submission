"""ASGI tests run the real router and engine with scripted search/model and storage."""

from copy import deepcopy
from datetime import datetime, timezone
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
        from apps.api.app.api.chat import (
            ConversationHistory, ConversationNotFound, ManagerRequestNotFound, RequestConflict, StoredTurn,
            create_chat_router,
        )

        class TestStorage:
            def __init__(self):
                self.conversations = {}
                self.responses = {}
                self.manager_requests = {}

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
                created_at = datetime.now(timezone.utc)
                history = history + [
                    {"role": "user", "text": message, "message_id": "user-" + request_id, "created_at": created_at},
                    {"role": "assistant", **result.response, "message_id": saved.message_id, "created_at": created_at},
                ]
                self.conversations[conversation_id] = (history, result.response["requirements"])
                self.responses[request_id] = (original_input, saved)
                return saved

            async def read_conversation(self, conversation_id):
                if conversation_id not in self.conversations:
                    raise ConversationNotFound
                messages, requirements = self.conversations[conversation_id]
                return ConversationHistory(conversation_id=conversation_id, messages=messages, requirements=requirements)

            async def save_manager_request(self, *, request, build_snapshot):
                original = request.model_dump()
                if request.request_id in self.manager_requests:
                    earlier, saved_id, _ = self.manager_requests[request.request_id]
                    if earlier != original:
                        raise RequestConflict
                    return saved_id
                target = request.conversation_id
                if target is None:
                    target = f"test-conversation-{len(self.conversations) + 1}"
                    snapshot = build_snapshot(ConversationHistory(conversation_id=target, messages=[], requirements={}))
                    self.conversations[target] = ([], {})
                else:
                    snapshot = build_snapshot(await self.read_conversation(target))
                saved_id = f"queue-{len(self.manager_requests) + 1}"
                self.manager_requests[request.request_id] = (original, saved_id, snapshot)
                return saved_id

            async def read_manager_request(self, manager_request_id):
                for _, saved_id, snapshot in self.manager_requests.values():
                    if saved_id == manager_request_id:
                        return {"manager_request_id": saved_id, "conversation_id": snapshot["conversation_id"],
                                "reason": snapshot["reason"], "status": "saved",
                                "created_at": datetime.now(timezone.utc), "snapshot": snapshot}
                raise ManagerRequestNotFound

            async def list_manager_requests(self, limit=100):
                recent = list(reversed(self.manager_requests.values()))[:limit]
                return [await self.read_manager_request(saved_id) for _, saved_id, _ in recent]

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
            {"offer_id": "19575", "group_id": "16940", "name": "MDaemon с обновлениями на 1 год, 10 пользователей",
             "price": "61698", "currency": "RUR", "availability": True},
            {"offer_id": "477650", "group_id": "16940", "name": "MDaemon (лицензия на 2 года), 10 пользователей",
             "price": "50000", "currency": "RUR", "availability": True},
        ]})
        self.products = AsyncMock(return_value={"catalog_snapshot": "fixture-catalog", "products": [
            {"group_id": "16940", "name": "MDaemon Messaging Server"},
        ]})
        self.engine = ConsultationEngine(self.model, SearchTools(self.products, self.options, AsyncMock()))
        self.catalog_ready = AsyncMock(return_value=True)
        app = FastAPI()
        app.include_router(create_chat_router(engine=self.engine, storage=self.storage, catalog_ready=self.catalog_ready))
        self.app = app
        self.app.state.internal_api_token = "test-operator-token"
        self.operator_auth = {"Authorization": "Bearer test-operator-token"}
        self.client = AsyncClient(transport=ASGITransport(app=app), base_url="http://test")
        self.addAsyncCleanup(self.client.aclose)

    async def post(self, message, request_id="r1", conversation_id=None):
        return await self.client.post("/api/v1/chat", json={
            "conversation_id": conversation_id, "message": message, "request_id": request_id})

    async def test_readiness_uses_catalog_status_and_hides_backend_error_details(self):
        response = await self.client.get("/api/v1/health")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"status": "ready", "catalog_ready": True})
        self.assertEqual(response.headers["cache-control"], "no-store")
        self.catalog_ready.return_value = False
        response = await self.client.get("/api/v1/health")
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json(), {"status": "not_ready", "catalog_ready": False})
        self.catalog_ready.side_effect = RuntimeError("private connection information")
        response = await self.client.get("/api/v1/health")
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json(), {"status": "not_ready", "catalog_ready": False})
        self.assertEqual(self.model.messages, [])

    async def test_second_http_turn_uses_history_and_returns_catalog_card(self):
        self.model.script.insert(-1, finish(text="Подойдёт лицензия на два года.",
                                          status="recommendation", offer_ids=["477650"]))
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
        self.assertEqual(self.options.await_count, 2)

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

    async def test_history_reconstructs_both_turns_with_cards_and_requirements(self):
        first = (await self.post("Нужен MDaemon")).json()
        conversation_id = first["conversation_id"]
        second = (await self.post("10 пользователей", request_id="r2", conversation_id=conversation_id)).json()
        response = await self.client.get(f"/api/v1/conversations/{conversation_id}")
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.headers["cache-control"], "no-store")
        history = response.json()
        self.assertEqual(history["requirements"]["users"]["value"], "10")
        self.assertEqual([message["role"] for message in history["messages"]],
                         ["user", "assistant", "user", "assistant"])
        message = history["messages"][-1]
        self.assertEqual(message["message_id"], second["message_id"])
        self.assertEqual(message["offers"][0]["offer_id"], "19575")
        self.assertEqual(message["status"], "recommendation")
        self.assertTrue(message["created_at"])
        missing = await self.client.get("/api/v1/conversations/unknown")
        self.assertEqual(missing.status_code, 404)

    async def test_manager_saves_snapshot_and_replays_the_same_id(self):
        first = (await self.post("Нужен MDaemon")).json()
        conversation_id = first["conversation_id"]
        await self.post("10 пользователей", request_id="r2", conversation_id=conversation_id)
        body = {"conversation_id": conversation_id, "request_id": "queue-request",
                "reason": "Уточнить условия покупки", "offer_ids": ["19575"]}
        first_saved = await self.client.post("/api/v1/manager-requests", json=body)
        self.assertEqual(first_saved.status_code, 200, first_saved.text)
        self.assertEqual(first_saved.json(), {"manager_request_id": "queue-1", "conversation_id": conversation_id,
                                              "status": "saved", "mode": "operator"})
        snapshot = self.storage.manager_requests["queue-request"][2]
        self.assertEqual(snapshot["offers"][0]["price"], "61698")
        self.assertEqual(snapshot["requirements"]["users"]["value"], "10")
        self.assertEqual(len(snapshot["messages"]), 4)
        self.assertEqual(snapshot["operator_brief"]["known_requirements"]["users"], "10")
        self.assertEqual(snapshot["operator_brief"]["customer_question"], "10 пользователей")
        self.assertEqual(snapshot["operator_brief"]["question_for_operator"], "Уточнить условия покупки")
        self.storage.conversations[conversation_id] = ([], {})
        detail = await self.client.get("/api/v1/internal/manager-requests/queue-1", headers=self.operator_auth)
        self.assertEqual(detail.status_code, 200, detail.text)
        self.assertEqual(detail.json()["snapshot"], snapshot)
        history = await self.client.get(f"/api/v1/internal/conversations/{conversation_id}",
                                        headers=self.operator_auth)
        self.assertEqual(history.json()["messages"], [])
        replay = await self.client.post("/api/v1/manager-requests", json=body)
        self.assertEqual(replay.json(), first_saved.json())
        conflict = await self.client.post("/api/v1/manager-requests", json={**body, "reason": "Другая причина"})
        self.assertEqual(conflict.status_code, 409)
        self.assertEqual(len(self.storage.manager_requests), 1)

    async def test_direct_operator_request_replays_original_null_and_never_calls_model(self):
        body = {"conversation_id": None, "request_id": "direct", "reason": "Условия тендера", "offer_ids": []}
        first = await self.client.post("/api/v1/manager-requests", json=body)
        self.assertEqual(first.status_code, 200, first.text)
        saved = first.json()
        replay = await self.client.post("/api/v1/manager-requests", json=body)
        self.assertEqual(replay.json(), saved)
        conflict = await self.client.post("/api/v1/manager-requests",
                                          json={**body, "conversation_id": saved["conversation_id"]})
        self.assertEqual(conflict.status_code, 409)
        rejected = await self.client.post("/api/v1/manager-requests",
                                          json={**body, "request_id": "bad", "offer_ids": ["19575"]})
        self.assertEqual(rejected.status_code, 422)
        self.assertEqual(rejected.json()["code"], "unknown_offer")
        self.assertEqual(len(self.storage.conversations), 1)
        self.assertEqual(len(self.storage.manager_requests), 1)
        self.assertEqual(self.model.messages, [])

        listing = await self.client.get("/api/v1/internal/manager-requests?limit=1", headers=self.operator_auth)
        self.assertEqual(listing.status_code, 200, listing.text)
        self.assertEqual(listing.headers["cache-control"], "no-store")
        summary, = listing.json()["requests"]
        self.assertEqual(summary["manager_request_id"], saved["manager_request_id"])
        self.assertEqual(summary["conversation_id"], saved["conversation_id"])
        self.assertNotIn("snapshot", summary)
        detail = await self.client.get(f"/api/v1/internal/manager-requests/{saved['manager_request_id']}",
                                       headers=self.operator_auth)
        self.assertEqual(detail.headers["cache-control"], "no-store")
        self.assertEqual(detail.json()["snapshot"]["messages"], [])
        self.assertEqual(detail.json()["snapshot"]["operator_brief"]["question_for_operator"], body["reason"])

    async def test_operator_routes_require_configured_token_and_never_cache_responses(self):
        queue = "/api/v1/internal/manager-requests"
        for path in (queue + "?limit=0", queue + "/missing", "/api/v1/internal/conversations/missing"):
            for headers in ({}, {"Authorization": "Bearer wrong"}):
                response = await self.client.get(path, headers=headers)
                self.assertEqual(response.status_code, 401)
                self.assertEqual(response.headers["www-authenticate"], "Bearer")
                self.assertEqual(response.headers["cache-control"], "no-store")
        missing = await self.client.get(queue + "/missing", headers=self.operator_auth)
        self.assertEqual(missing.status_code, 404)
        self.assertEqual(missing.json()["code"], "manager_request_not_found")
        self.assertEqual(missing.headers["cache-control"], "no-store")
        invalid = await self.client.get(queue + "?limit=101", headers=self.operator_auth)
        self.assertEqual(invalid.status_code, 422)
        self.assertEqual(invalid.headers["cache-control"], "no-store")
        self.app.state.internal_api_token = None
        disabled = await self.client.get(queue, headers=self.operator_auth)
        self.assertEqual(disabled.status_code, 401)

    async def test_manager_rejects_injected_offer_and_accepts_empty_selection(self):
        first = (await self.post("Нужен MDaemon")).json()
        body = {"conversation_id": first["conversation_id"], "request_id": "queue-request",
                "reason": "Нужен специалист", "offer_ids": ["unverified-offer"]}
        invalid = await self.client.post("/api/v1/manager-requests", json=body)
        self.assertEqual(invalid.status_code, 422)
        self.assertEqual(invalid.json()["code"], "unknown_offer")
        self.assertEqual(self.storage.manager_requests, {})
        empty = await self.client.post("/api/v1/manager-requests", json={**body, "offer_ids": []})
        self.assertEqual(empty.status_code, 200)
        self.assertEqual(self.storage.manager_requests["queue-request"][2]["offers"], [])
