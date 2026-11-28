"""Real PostgreSQL tests. SUPPORT_CHAT_TEST_DSN must be a disposable database."""

import asyncio
import os
import signal
import subprocess
import sys
import unittest
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import test_chat_api as route_tests
from apps.api.app.agent import AgentError, TurnResult

DSN = os.getenv("SUPPORT_CHAT_TEST_DSN")


@unittest.skipUnless(DSN, "Set SUPPORT_CHAT_TEST_DSN; tests clear support_chat tables")
class PostgresStorageTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        await route_tests.ChatAPITests.asyncSetUp(self)
        from fastapi import FastAPI
        from httpx import ASGITransport, AsyncClient
        from apps.api.app.api.chat import create_chat_router
        from apps.api.app.storage import PostgresChatStorage

        self.storage = PostgresChatStorage(DSN)
        await self.storage.migrate()
        async with self.storage.connect() as connection:
            await connection.execute("TRUNCATE support_chat.operator_replies, support_chat.turn_failures, support_chat.manager_requests, "
                                     "support_chat.turns, support_chat.conversations")
        app = FastAPI()
        app.include_router(create_chat_router(engine=self.engine, storage=self.storage,
                                               catalog_ready=self.catalog_ready))
        self.client = AsyncClient(transport=ASGITransport(app=app), base_url="http://test")
        self.addAsyncCleanup(self.client.aclose)

    post = route_tests.ChatAPITests.post

    async def test_http_two_turns_replay_conflict_history_and_manager_snapshot(self):
        first = await self.post("Нужен MDaemon")
        self.assertEqual(first.status_code, 200)
        self.assertEqual((await self.post("Нужен MDaemon")).json(), first.json())
        self.assertEqual((await self.post("Другой запрос")).status_code, 409)
        conversation_id = first.json()["conversation_id"]
        second = await self.post("10 пользователей", "r2", conversation_id)
        self.assertEqual(second.status_code, 200)
        self.assertEqual(second.json()["offers"][0]["offer_id"], "19575")
        history = await self.client.get(f"/api/v1/conversations/{conversation_id}")
        self.assertEqual(len(history.json()["messages"]), 4)
        self.assertEqual(history.headers["cache-control"], "no-store")
        payload = {"conversation_id": conversation_id, "reason": "Уточнить", "offer_ids": ["injected"], "request_id": "q1"}
        self.assertEqual((await self.client.post("/api/v1/manager-requests", json=payload)).status_code, 422)
        payload["offer_ids"] = ["19575"]
        queue = await self.client.post("/api/v1/manager-requests", json=payload)
        self.assertEqual(queue.status_code, 200)
        self.assertEqual(queue.json()["status"], "saved")
        self.assertEqual((await self.client.post("/api/v1/manager-requests", json=payload)).json(), queue.json())
        payload["reason"] = "Изменённая причина"
        self.assertEqual((await self.client.post("/api/v1/manager-requests", json=payload)).status_code, 409)
        self.assertEqual((await self.post("Привет", "missing", "unknown")).status_code, 404)

    def result(self):
        return TurnResult(response={
            "text": "Уточните количество пользователей.", "status": "clarify", "offers": [],
            "sources": [], "requirements": {"product": {"value": "MDaemon", "evidence_quote": "MDaemon"}},
            "manager_reason": None,
        }, trace=[{"tool": "test"}], usage=[{"model": "scripted", "input_tokens": 12}], latency_ms=7)

    async def test_reopen_migrate_and_replay_preserve_ids_and_metrics(self):
        from apps.api.app.storage import PostgresChatStorage
        first = await self.storage.execute_turn(conversation_id=None, request_id="persist", message="MDaemon",
                                                run=AsyncMock(return_value=self.result()))
        fresh = PostgresChatStorage(DSN)
        await fresh.migrate()
        never = AsyncMock(side_effect=AssertionError("must not call model on retry"))
        replay = await fresh.execute_turn(conversation_id=None, request_id="persist", message="MDaemon", run=never)
        self.assertEqual(first, replay)
        self.assertEqual(len((await fresh.read_conversation(first.conversation_id)).messages), 2)
        async with fresh.connect() as connection:
            row = await (await connection.execute("SELECT trace, usage, latency_ms FROM support_chat.turns")).fetchone()
        self.assertEqual(row, {"trace": self.result().trace, "usage": self.result().usage, "latency_ms": 7})

    async def test_concurrent_requests_and_conversation_have_one_writer_without_transaction(self):
        from apps.api.app.api.chat import TurnInProgress
        first = await self.storage.execute_turn(conversation_id=None, request_id="first", message="MDaemon",
                                                run=AsyncMock(return_value=self.result()))
        started, release = asyncio.Event(), asyncio.Event()

        async def stalled(history, requirements):
            self.assertEqual(len(history), 2)
            self.assertEqual(requirements, self.result().response["requirements"])
            async with self.storage.connect() as connection:
                rows = await (await connection.execute(
                    "SELECT state, xact_start FROM pg_stat_activity WHERE application_name = 'support-chat-storage' "
                    "AND pid <> pg_backend_pid()"
                )).fetchall()
            self.assertTrue(rows)
            self.assertTrue(all(row["state"] == "idle" and row["xact_start"] is None for row in rows))
            started.set()
            await release.wait()
            return self.result()

        task = asyncio.create_task(self.storage.execute_turn(conversation_id=first.conversation_id,
                                  request_id="second", message="10 пользователей", run=stalled))
        try:
            await asyncio.wait_for(started.wait(), 5)
            for request_id in ("second", "third"):
                with self.assertRaises(TurnInProgress):
                    await self.storage.execute_turn(conversation_id=first.conversation_id, request_id=request_id,
                                                    message="10 пользователей", run=AsyncMock())
        finally:
            release.set()
            await task
        self.assertEqual(len((await self.storage.read_conversation(first.conversation_id)).messages), 4)

    async def test_cancellation_releases_first_request_and_saves_no_partial_rows(self):
        started = asyncio.Event()

        async def stalled(*args):
            started.set()
            await asyncio.Event().wait()

        task = asyncio.create_task(self.storage.execute_turn(conversation_id=None, request_id="cancel",
                                                            message="MDaemon", run=stalled))
        await asyncio.wait_for(started.wait(), 5)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        async with self.storage.connect() as connection:
            row = await (await connection.execute("SELECT count(*) AS n FROM support_chat.conversations")).fetchone()
        self.assertEqual(row["n"], 0)
        await self.storage.execute_turn(conversation_id=None, request_id="cancel", message="MDaemon",
                                        run=AsyncMock(return_value=self.result()))

    async def test_database_failure_rolls_back_history_and_allows_retry(self):
        broken = self.result()
        broken.latency_ms = None  # NOT NULL fails after the conversation INSERT.
        with self.assertRaises(Exception):
            await self.storage.execute_turn(conversation_id=None, request_id="rollback", message="MDaemon",
                                            run=AsyncMock(return_value=broken))
        async with self.storage.connect() as connection:
            row = await (await connection.execute("SELECT count(*) AS n FROM support_chat.conversations")).fetchone()
        self.assertEqual(row["n"], 0)
        await self.storage.execute_turn(conversation_id=None, request_id="rollback", message="MDaemon",
                                        run=AsyncMock(return_value=self.result()))

    async def test_failed_model_keeps_known_usage_without_history(self):
        with self.assertRaises(AgentError):
            await self.storage.execute_turn(conversation_id=None, request_id="failed", message="MDaemon",
                run=AsyncMock(side_effect=AgentError("step_limit", trace=[{"tool": "test"}], usage=[{"input_tokens": 5}])))
        async with self.storage.connect() as connection:
            row = await (await connection.execute("SELECT error_code, usage FROM support_chat.turn_failures")).fetchone()
        self.assertEqual(row, {"error_code": "step_limit", "usage": [{"input_tokens": 5}]})
        await self.storage.execute_turn(conversation_id=None, request_id="failed", message="MDaemon",
                                        run=AsyncMock(return_value=self.result()))

    async def test_manager_retry_keeps_original_snapshot_after_another_turn(self):
        from apps.api.app.api.chat import ManagerRequest, manager_snapshot
        first = await self.storage.execute_turn(conversation_id=None, request_id="first", message="MDaemon",
                                                run=AsyncMock(return_value=self.result()))
        request = ManagerRequest(conversation_id=first.conversation_id, request_id="queue", reason="Уточнить", offer_ids=[])
        manager_id = await self.storage.save_manager_request(request=request, build_snapshot=lambda h: manager_snapshot(h, request))
        await self.storage.execute_turn(conversation_id=first.conversation_id, request_id="second", message="10 пользователей",
                                        run=AsyncMock(return_value=self.result()))
        self.assertEqual(manager_id, await self.storage.save_manager_request(
            request=request, build_snapshot=lambda h: self.fail("retry must not rebuild snapshot")))
        async with self.storage.connect() as connection:
            row = await (await connection.execute("SELECT snapshot FROM support_chat.manager_requests")).fetchone()
        self.assertEqual(len(row["snapshot"]["messages"]), 2)

    async def test_process_death_releases_reservation(self):
        program = '''
import asyncio, os, sys
if sys.platform == "win32":
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
from apps.api.app.storage import PostgresChatStorage
async def stalled(*args):
    print("reserved", flush=True)
    await asyncio.Event().wait()
asyncio.run(PostgresChatStorage(os.environ["SUPPORT_CHAT_TEST_DSN"]).execute_turn(
    conversation_id=None, request_id="killed", message="MDaemon", run=stalled))
'''
        child = subprocess.Popen([sys.executable, "-c", program], stdout=subprocess.PIPE)
        try:
            self.assertEqual((await asyncio.wait_for(asyncio.to_thread(child.stdout.readline), 10)).strip(), b"reserved")
        finally:
            if child.poll() is None:
                child.kill()
            await asyncio.to_thread(child.wait)
            child.stdout.close()
        await self.storage.execute_turn(conversation_id=None, request_id="killed", message="MDaemon",
                                        run=AsyncMock(return_value=self.result()))


@unittest.skipUnless(DSN, "Set SUPPORT_CHAT_TEST_DSN to test server startup")
class ServerStartupTests(unittest.IsolatedAsyncioTestCase):
    @unittest.skipUnless(os.getenv("SUPPORT_DATA_TEST_DSN"), "Seed the test DB with the supplied catalog")
    async def test_composed_app_two_turns_real_search_and_reopen(self):
        from httpx import ASGITransport, AsyncClient
        from apps.api.app.main import create_app
        from apps.api.app.settings import Settings
        from test_agent import ScriptedModel, call, finish

        scripted = ScriptedModel(
            call("search_products", query="MDaemon Messaging Server", limit=3),
            finish(text="Сколько пользователей?", requirement_updates=[{
                "field": "product", "value": "MDaemon", "evidence_quote": "MDaemon"}]),
            call("get_product_options", group_id="16940", offer_id=None, limit=3),
            finish(text="Вариант на десять пользователей.", status="recommendation", offer_ids=["19575"]),
        )
        settings = Settings(data_dsn=DSN, model="scripted-test", api_key="test-only-unused")
        with patch("apps.api.app.main.OpenAIChatModel", return_value=scripted):
            app = create_app(settings)
        first_body = {"message": "Нужен MDaemon Messaging Server с обновлениями на год",
                      "request_id": str(uuid4()), "conversation_id": None}
        async with app.router.lifespan_context(app):
            async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
                self.assertEqual((await client.get("/api/v1/health")).status_code, 200)
                first = await client.post("/api/v1/chat", json=first_body)
                self.assertEqual(first.status_code, 200, first.text)
                self.assertEqual(first.json()["status"], "clarify")
                conversation_id = first.json()["conversation_id"]
                second = await client.post("/api/v1/chat", json={
                    "message": "10 пользователей", "request_id": str(uuid4()), "conversation_id": conversation_id})
                self.assertEqual(second.status_code, 200, second.text)
                self.assertEqual(second.json()["offers"][0]["offer_id"], "19575")
                self.assertEqual(second.json()["offers"][0]["price"], "61698")
                self.assertEqual(second.json()["offers"][0]["catalog_snapshot"], "2026-11-25 14:12")
        # A new application without any model configuration still replays the stored reply.
        restarted = create_app(Settings(data_dsn=DSN))
        async with restarted.router.lifespan_context(restarted):
            async with AsyncClient(transport=ASGITransport(app=restarted), base_url="http://test") as client:
                self.assertEqual((await client.post("/api/v1/chat", json=first_body)).json(), first.json())
                history = await client.get(f"/api/v1/conversations/{conversation_id}")
                self.assertEqual(len(history.json()["messages"]), 4)
                self.assertEqual(history.json()["messages"][-1]["offers"][0]["offer_id"], "19575")

    async def test_lifespan_cors_and_missing_model_are_real_api_responses(self):
        from httpx import ASGITransport, AsyncClient
        from apps.api.app.main import create_app
        from apps.api.app.settings import Settings
        app = create_app(Settings(data_dsn=DSN, cors_origins=("http://localhost:4173",)))
        async with app.router.lifespan_context(app):
            async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
                response = await client.options("/api/v1/chat", headers={
                    "Origin": "http://localhost:4173", "Access-Control-Request-Method": "POST"})
                self.assertEqual(response.headers["access-control-allow-origin"], "http://localhost:4173")
                denied = await client.options("/api/v1/chat", headers={
                    "Origin": "http://untrusted.example", "Access-Control-Request-Method": "POST"})
                self.assertNotIn("access-control-allow-origin", denied.headers)
                response = await client.post("/api/v1/chat", json={"message": "MDaemon", "request_id": "no-model"})
                self.assertEqual(response.status_code, 503)
                self.assertEqual(response.json()["code"], "model_unavailable")
                health = await client.get("/api/v1/health")
                self.assertIn(health.status_code, (200, 503))
                self.assertEqual(health.headers["cache-control"], "no-store")
