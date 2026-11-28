"""Operator/customer flows through real HTTP routes and a disposable PostgreSQL DB."""
import os
import unittest
from unittest.mock import AsyncMock

DSN = os.getenv("SUPPORT_CHAT_TEST_DSN")


@unittest.skipUnless(DSN, "Set a disposable SUPPORT_CHAT_TEST_DSN; tables are cleared")
class OperatorMessagingTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        from fastapi import FastAPI
        from httpx import ASGITransport, AsyncClient
        from apps.api.app.agent import TurnResult
        from apps.api.app.api.chat import create_chat_router
        from apps.api.app.storage import PostgresChatStorage
        self.storage = PostgresChatStorage(DSN)
        await self.storage.migrate()
        async with self.storage.connect() as connection:
            await connection.execute("TRUNCATE support_chat.operator_replies, support_chat.turn_failures, "
                                     "support_chat.manager_requests, support_chat.turns, support_chat.conversations")
        self.engine = type("SyntheticEngine", (), {})()
        self.engine.run = AsyncMock(return_value=TurnResult(response={
            "text": "Синтетическое уточнение", "status": "clarify", "offers": [], "sources": [],
            "requirements": {}, "manager_reason": None}, trace=[], usage=[], latency_ms=0))
        app = FastAPI()
        app.state.internal_api_token = "test-operator-key"
        app.include_router(create_chat_router(engine=self.engine, storage=self.storage))
        self.client = AsyncClient(transport=ASGITransport(app=app), base_url="http://test")
        self.addAsyncCleanup(self.client.aclose)
        self.auth = {"Authorization": "Bearer test-operator-key"}

    async def chat(self, text="Синтетический вопрос", request_id="chat-1", conversation_id=None):
        return await self.client.post("/api/v1/chat", json={
            "conversation_id": conversation_id, "request_id": request_id, "message": text})

    async def handoff(self, cid=None, request_id="handoff-1"):
        response = await self.client.post("/api/v1/manager-requests", json={
            "conversation_id": cid, "request_id": request_id, "reason": "Синтетическая проверка", "offer_ids": []})
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    async def reply(self, cid, text="Ответ оператора", request_id="reply-1", auth=True):
        return await self.client.post(f"/api/v1/internal/conversations/{cid}/messages",
            headers=self.auth if auth else {}, json={"text": text, "request_id": request_id})

    async def test_two_bot_dialogues_are_listed_and_handoff_moves_only_one(self):
        first = (await self.chat()).json()["conversation_id"]
        second = (await self.chat("Второй вопрос", "chat-2")).json()["conversation_id"]
        url = "/api/v1/internal/conversations?mode=bot&limit=100"
        denied = await self.client.get(url)
        self.assertEqual(denied.status_code, 401)
        self.assertEqual(denied.headers["cache-control"], "no-store")
        rows = (await self.client.get(url, headers=self.auth)).json()["conversations"]
        self.assertEqual({row["conversation_id"] for row in rows}, {first, second})
        self.assertTrue(all(row["mode"] == "bot" and row["title"] for row in rows))
        await self.handoff(first)
        rows = (await self.client.get(url, headers=self.auth)).json()["conversations"]
        self.assertEqual([row["conversation_id"] for row in rows], [second])
        queued = (await self.client.get("/api/v1/internal/manager-requests", headers=self.auth)).json()["requests"]
        self.assertEqual([row["conversation_id"] for row in queued], [first])
        for suffix in ("limit=0", "limit=101", "mode=unexpected"):
            self.assertEqual((await self.client.get("/api/v1/internal/conversations?" + suffix,
                                                   headers=self.auth)).status_code, 422)

    async def test_reply_is_durable_idempotent_and_customer_replies_do_not_call_model(self):
        cid = (await self.chat()).json()["conversation_id"]
        saved = await self.handoff(cid)
        snapshot = await self.storage.read_manager_request(saved["manager_request_id"])
        sent = await self.reply(cid)
        self.assertEqual(sent.status_code, 200, sent.text)
        self.assertEqual(sent.json()["delivery"], "saved")
        self.assertEqual(sent.json()["message"]["role"], "operator")
        self.assertEqual((await self.reply(cid)).json(), sent.json())
        self.assertEqual((await self.reply(cid, "Другой текст")).status_code, 409)
        history = (await self.client.get(f"/api/v1/conversations/{cid}")).json()
        self.assertEqual(history["mode"], "operator")
        self.assertEqual(history["messages"][-1], sent.json()["message"])
        following = await self.chat("Спасибо, уточню условия", "customer-after-handoff", cid)
        self.assertEqual(following.status_code, 200, following.text)
        self.assertEqual(following.json()["role"], "user")
        self.assertEqual(following.json()["mode"], "operator")
        self.assertEqual((await self.chat("Спасибо, уточню условия", "customer-after-handoff", cid)).json(), following.json())
        self.engine.run.assert_awaited_once()
        from apps.api.app.storage import PostgresChatStorage
        fresh = PostgresChatStorage(DSN)
        restored = await fresh.read_conversation(cid)
        self.assertEqual([m.role for m in restored.messages], ["user", "assistant", "operator", "user"])
        self.assertEqual(restored.messages[-1].message_id, following.json()["message_id"])
        self.assertEqual(await fresh.read_manager_request(saved["manager_request_id"]), snapshot)

    async def test_reply_requires_authentication_explicit_handoff_and_valid_text(self):
        cid = (await self.chat()).json()["conversation_id"]
        self.assertEqual((await self.reply(cid, auth=False)).status_code, 401)
        self.assertEqual((await self.reply(cid)).status_code, 409)
        self.assertEqual((await self.reply("missing")).status_code, 404)
        await self.handoff(cid)
        for text in ("", "   ", "x" * 12001):
            self.assertEqual((await self.reply(cid, text)).status_code, 422)
        injected = await self.client.post(f"/api/v1/internal/conversations/{cid}/messages", headers=self.auth,
                                         json={"text": "Ответ", "request_id": "injected", "role": "assistant"})
        self.assertEqual(injected.status_code, 422)
        history = await self.storage.read_conversation(cid)
        self.assertEqual(len(history.messages), 2)

    async def test_busy_conversation_can_retry_without_duplicate_or_wrong_dialogue(self):
        first = (await self.handoff())["conversation_id"]
        second = (await self.handoff(request_id="handoff-2"))["conversation_id"]
        async with self.storage.connect() as held:
            await self.storage._reserve(held, "conversation", first)
            busy = await self.reply(first)
            self.assertEqual(busy.status_code, 409)
            self.assertEqual(busy.json()["code"], "turn_in_progress")
        sent = await self.reply(first)
        self.assertEqual(sent.status_code, 200)
        self.assertEqual((await self.reply(first)).json(), sent.json())
        self.assertEqual((await self.reply(second)).status_code, 409)
        self.assertEqual((await self.storage.read_conversation(second)).messages, [])
        self.assertEqual(len((await self.storage.read_conversation(first)).messages), 1)

    async def test_migration_marks_old_requests_without_rewriting_their_snapshot(self):
        saved = await self.handoff()
        original = await self.storage.read_manager_request(saved["manager_request_id"])
        async with self.storage.connect() as connection:
            await connection.execute("UPDATE support_chat.conversations SET mode = 'bot'")
        await self.storage.migrate()
        self.assertEqual((await self.storage.read_conversation(saved["conversation_id"])).mode, "operator")
        self.assertEqual(await self.storage.read_manager_request(saved["manager_request_id"]), original)
